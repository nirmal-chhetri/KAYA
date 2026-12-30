"""Integrated read-only GuideSessionRunner coordinating perception, brain, policy, and HUD.

Strictly enforces ExecutionMode.GUIDE (zero OS actuation, zero cleanup injection):
- Preempts via HaltProbe before observing or calling inference.
- Fails closed on RESTRICTED/UNKNOWN observations or UIA timeouts without calling LLM.
- Compiles dynamic per-observation Guide GBNF, builds budget-checked 4-segment prompts,
  queries authenticated loopback LlamaServerClient, evaluates SplitConformalZoomGate,
  routes through PolicyShieldGate + TurnOrchestrator(mode=GUIDE, actuator=None),
  updates OverlayController + ControlPillController, and records redacted StepTraces.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from kaya.brain.client import LlamaServerClient
from kaya.brain.conformal import ConformalAction, SplitConformalZoomGate
from kaya.brain.dsl_parser import ActionVerb, DslParseError
from kaya.brain.gbnf import compile_gbnf_from_observation, validate_gbnf_grammar
from kaya.brain.prompt_builder import (
    DEFAULT_SYSTEM1_PROMPT_PATH,
    HistoryTurn,
    ImageAttachmentSpec,
    PermissionView,
    PromptBudgetExceededError,
    build_guide_chat_prompt,
    build_turn_prompt,
    load_prompt_template,
)
from kaya.config import DEFAULT_PROFILE_VERSION
from kaya.core.coords import MonitorGeometry
from kaya.core.orchestrator import (
    ActionProposal,
    HaltProbe,
    TurnOrchestrator,
    TurnStatus,
)
from kaya.core.schemas import (
    DeviceOperator,
    ExecutionMode,
    HudViewModel,
    ObservationBundle,
    RuntimeState,
)
from kaya.core.statechart import TransitionEvent, TransitionEventKind
from kaya.memory.flight_recorder import FlightRecorder, StepTrace
from kaya.runtime_adapters import AuthLedgerJournal, PolicyShieldGate
from kaya.safety.ledger import AuthLedger
from kaya.safety.policy_shield import PolicyRules, PolicyShield
from kaya.ui.control_pill import ControlPillController
from kaya.ui.overlay_canvas import OverlayController


class FrameImageProvider(Protocol):
    """Encodes pinned WGC frame leases / 384px ZoomClick crops for multimodal Sys1."""

    def encode_full_frame(self, lease_id: str) -> ImageAttachmentSpec | None: ...

    def encode_zoom_crop(
        self, lease_id: str, *, x_phys: int, y_phys: int
    ) -> ImageAttachmentSpec | None: ...

    def release_lease(self, lease_id: str) -> None: ...


@dataclass(frozen=True, slots=True)
class GuideTurnSummary:
    """Redacted result of one read-only Guide turn."""

    status: TurnStatus
    state: RuntimeState
    reason_code: str
    command: str | None
    target_ref: str | None
    obs_ms: int
    infer_ms: int
    policy_ms: int
    zoom_refined: bool = False


class _GuideTargetPassthrough:
    def verify_live_target(
        self, *, proposal: ActionProposal, observation: ObservationBundle
    ) -> bool:
        if proposal.target_ref is None:
            return True
        return proposal.target_ref in observation.node_map


class _RunnerHudSink:
    def __init__(
        self,
        *,
        operator: DeviceOperator,
        overlay: OverlayController,
        control_pill: ControlPillController,
        monitors: Sequence[MonitorGeometry],
    ) -> None:
        self._operator = operator
        self._overlay = overlay
        self._control_pill = control_pill
        self._monitors = tuple(monitors)
        self.now_ms: int = 0

    def render_hud(self, view_model: HudViewModel) -> None:
        self._operator.render_hud(view_model)
        self._overlay.apply_hud_view(view_model, monitors=self._monitors)
        self._control_pill.apply_hud_view(view_model, now_ms=self.now_ms)


class GuideSessionRunner:
    """End-to-end read-only Slice 2 Guide orchestrator (actuator strictly forbidden)."""

    def __init__(
        self,
        *,
        operator: DeviceOperator,
        ledger: AuthLedger,
        rules: PolicyRules,
        halt_probe: HaltProbe,
        llm_client: LlamaServerClient,
        overlay: OverlayController,
        control_pill: ControlPillController,
        flight_recorder: FlightRecorder,
        monitors: Sequence[MonitorGeometry],
        conformal_gate: SplitConformalZoomGate | None = None,
        image_provider: FrameImageProvider | None = None,
        system1_prompt: str | None = None,
        profile_version: str = DEFAULT_PROFILE_VERSION,
    ) -> None:
        self._operator = operator
        self._ledger = ledger
        self._rules = rules
        self._llm_client = llm_client
        self._overlay = overlay
        self._control_pill = control_pill
        self._recorder = flight_recorder
        self._conformal = SplitConformalZoomGate() if conformal_gate is None else conformal_gate
        self._image_provider = image_provider
        self._sys1_prompt = (
            load_prompt_template(DEFAULT_SYSTEM1_PROMPT_PATH)
            if system1_prompt is None
            else system1_prompt
        )
        self._profile_version = profile_version
        self._hud_sink = _RunnerHudSink(
            operator=operator,
            overlay=overlay,
            control_pill=control_pill,
            monitors=monitors,
        )
        self._journal = AuthLedgerJournal(ledger)
        self._gate = PolicyShieldGate(
            shield=PolicyShield(rules),
            ledger=ledger,
            journal=self._journal,
        )
        self._orchestrator = TurnOrchestrator(
            mode=ExecutionMode.GUIDE,
            halt_probe=halt_probe,
            hud=self._hud_sink,
            policy_gate=self._gate,
            journal=self._journal,
            target_verifier=_GuideTargetPassthrough(),
            actuator=None,
        )
        self._history: list[HistoryTurn] = []
        self._chat_history: list[tuple[str, str]] = []
        self._step_seq: int = 0

    @property
    def orchestrator(self) -> TurnOrchestrator:
        return self._orchestrator

    def notify_user_clicked_guide_mark(self, *, now_ms: int) -> None:
        """Retire active Guide highlight and advance statechart after user click."""
        self._hud_sink.now_ms = now_ms
        self._overlay.on_user_click()
        self._orchestrator.apply_global_events(
            (TransitionEvent(TransitionEventKind.RELEVANT_USER_ACTION),)
        )

    def _record_trace(
        self,
        *,
        session_id: str,
        task_id: str,
        now_ms: int,
        verb: str,
        classification: str,
        reason_code: str,
        obs_ms: int,
        infer_ms: int,
        policy_ms: int,
    ) -> None:
        self._step_seq += 1
        self._recorder.record(
            StepTrace(
                step_id=f"guide-{self._step_seq}",
                session_id=session_id,
                task_id=task_id,
                timestamp_ms=now_ms,
                epoch_pair=self._orchestrator.epoch_pair,
                turn_gen=self._orchestrator.turn_gen,
                profile_version=self._profile_version,
                policy_version=str(self._rules.schema_version),
                mode=ExecutionMode.GUIDE,
                state=self._orchestrator.state,
                verb=verb,
                classification=classification,
                reason_code=reason_code,
                receipt_id=None,
                duration_ms=obs_ms + infer_ms + policy_ms,
                obs_ms=obs_ms,
                infer_ms=infer_ms,
                policy_ms=policy_ms,
                dispatch_ms=0,
            )
        )

    async def run_guide_turn(
        self,
        *,
        grant_id: str,
        user_goal: str,
        now_ms: int,
        need_image: bool = False,
        force_ocr: bool = False,
        already_refined: bool = False,
    ) -> GuideTurnSummary:
        """Run one end-to-end read-only Guide turn (0 OS inputs injected)."""
        self._hud_sink.now_ms = now_ms

        # 1. Priority-1 watchdog STOP check BEFORE observing or calling LLM.
        if self._orchestrator.poll_halt() is not None or (
            self._orchestrator.state is RuntimeState.HALTED
        ):
            return GuideTurnSummary(
                status=TurnStatus.HALTED,
                state=self._orchestrator.state,
                reason_code="halted_by_watchdog",
                command=None,
                target_ref=None,
                obs_ms=0,
                infer_ms=0,
                policy_ms=0,
            )

        # 2. Scoped read-only observation.
        t_obs = time.monotonic()
        obs = await self._operator.observe(
            grant_id=grant_id,
            need_image=need_image,
            force_ocr=force_ocr,
        )
        obs_ms = max(0, int((time.monotonic() - t_obs) * 1000))

        try:
            return self._execute_after_observe(
                obs=obs,
                obs_ms=obs_ms,
                grant_id=grant_id,
                user_goal=user_goal,
                now_ms=now_ms,
                need_image=need_image,
                already_refined=already_refined,
            )
        finally:
            if obs.frame_lease_id is not None and self._image_provider is not None:
                self._image_provider.release_lease(obs.frame_lease_id)

    def _execute_after_observe(
        self,
        *,
        obs: ObservationBundle,
        obs_ms: int,
        grant_id: str,
        user_goal: str,
        now_ms: int,
        need_image: bool,
        already_refined: bool,
    ) -> GuideTurnSummary:
        # 3. Fail closed on protected/restricted/game/unknown surfaces BEFORE LLM call.
        if (
            obs.protection == "RESTRICTED"
            or obs.is_elevated is True
            or obs.focused_is_password is True
            or obs.has_auth_or_password_screen is True
        ):
            self._orchestrator.apply_global_events(
                (TransitionEvent(TransitionEventKind.PROTECTED_SURFACE),)
            )
            self._record_trace(
                session_id=obs.session_id,
                task_id=obs.task_id,
                now_ms=now_ms,
                verb="observe",
                classification="RESTRICTED",
                reason_code="protected_surface",
                obs_ms=obs_ms,
                infer_ms=0,
                policy_ms=0,
            )
            return GuideTurnSummary(
                status=TurnStatus.HALTED,
                state=self._orchestrator.state,
                reason_code="protected_surface",
                command=None,
                target_ref=None,
                obs_ms=obs_ms,
                infer_ms=0,
                policy_ms=0,
            )

        if obs.is_secure_or_fullscreen_game is True:
            self._orchestrator.apply_global_events(
                (TransitionEvent(TransitionEventKind.GAME_CONFLICT),)
            )
            return GuideTurnSummary(
                status=TurnStatus.SUSPENDED_GAME,
                state=self._orchestrator.state,
                reason_code="suspended_game",
                command=None,
                target_ref=None,
                obs_ms=obs_ms,
                infer_ms=0,
                policy_ms=0,
            )

        if obs.protection != "PERMITTED" or obs.uia_timed_out:
            return GuideTurnSummary(
                status=TurnStatus.HANDOFF,
                state=self._orchestrator.state,
                reason_code="uia_timed_out" if obs.uia_timed_out else "unknown_protection_state",
                command=None,
                target_ref=None,
                obs_ms=obs_ms,
                infer_ms=0,
                policy_ms=0,
            )

        # 4. Query server /props, compile dynamic Guide GBNF, build 4-segment prompt.
        t_inf = time.monotonic()
        props = self._llm_client.fetch_props()
        vision_ok = bool(need_image and props.vision_enabled)
        grant = self._ledger.get_grant(grant_id)
        perm_view = PermissionView(
            grant_id=grant_id,
            mode=ExecutionMode.GUIDE,
            allowed_sources=tuple(sorted(grant.allowed_sources)) if grant else (),
            allowed_verbs=tuple(sorted(grant.allowed_verbs)) if grant else (),
            remaining_budget=self._ledger.remaining_budget(grant_id),
        )

        def _infer_pass(
            *,
            images: tuple[ImageAttachmentSpec, ...],
            allow_zoom: bool,
        ) -> tuple[str, tuple[float, ...]] | None:
            gbnf = compile_gbnf_from_observation(
                obs,
                mode=ExecutionMode.GUIDE,
                vision_enabled=vision_ok,
                allow_zoom=allow_zoom,
            )
            validate_gbnf_grammar(gbnf)
            prompt = build_turn_prompt(
                system_prompt=self._sys1_prompt,
                user_goal=user_goal,
                history=self._history,
                permissions=perm_view,
                observation=obs,
                context_limit=props.n_ctx,
                images=images,
            )
            comp = self._llm_client.complete_sys1(
                prompt=prompt,
                grammar=gbnf,
                has_images=bool(images),
            )
            line = comp.content.strip().splitlines()[0].strip()
            logprobs = tuple(t.logprob for t in comp.token_logprobs)
            return (line, logprobs)

        full_images: tuple[ImageAttachmentSpec, ...] = ()
        if vision_ok and obs.frame_lease_id is not None and self._image_provider is not None:
            full_spec = self._image_provider.encode_full_frame(obs.frame_lease_id)
            if full_spec is not None:
                full_images = (full_spec,)

        try:
            pass1 = _infer_pass(
                images=full_images,
                allow_zoom=vision_ok and not already_refined,
            )
        except PromptBudgetExceededError:
            return GuideTurnSummary(
                status=TurnStatus.HANDOFF,
                state=self._orchestrator.state,
                reason_code="prompt_budget_exceeded",
                command=None,
                target_ref=None,
                obs_ms=obs_ms,
                infer_ms=0,
                policy_ms=0,
            )
        assert pass1 is not None
        raw_cmd, logprobs = pass1
        zoom_refined = False

        # Optional single-pass bounded ZoomClick refinement (never loops).
        zoom_xy_phys: tuple[int, int] | None = None
        can_zoom = (
            vision_ok
            and not already_refined
            and obs.frame_lease_id is not None
            and self._image_provider is not None
        )
        if can_zoom and raw_cmd.startswith("zoom "):
            try:
                zoom_ast, _ = self._gate.build_proposal(
                    raw_cmd,
                    observation=obs,
                    mode=ExecutionMode.GUIDE,
                    vision_enabled=True,
                    allow_zoom=True,
                )
            except DslParseError:
                zoom_ast = None
            if zoom_ast is not None and zoom_ast.verb is ActionVerb.ZOOM and zoom_ast.coords:
                rect = obs.capture_rect_phys
                zoom_xy_phys = (
                    rect.left + round(zoom_ast.coords[0] * rect.width / 1000),
                    rect.top + round(zoom_ast.coords[1] * rect.height / 1000),
                )
        elif logprobs:
            c_dec = self._conformal.decide(
                token_logprobs=logprobs,
                already_refined=already_refined,
                vision_enabled=vision_ok,
            )
            if c_dec.action is ConformalAction.ZOOM_REFINE and can_zoom:
                rect = obs.capture_rect_phys
                zoom_xy_phys = (rect.left + rect.width // 2, rect.top + rect.height // 2)
                if raw_cmd.startswith("mark "):
                    parts = raw_cmd.split(" ", 2)
                    if len(parts) >= 2 and parts[1] in obs.node_map:
                        nr = obs.node_map[parts[1]].rect_phys
                        zoom_xy_phys = (nr.left + nr.width // 2, nr.top + nr.height // 2)
            elif c_dec.action is ConformalAction.ABSTAIN_ASK and raw_cmd.startswith("mark "):
                raw_cmd = "ask Which control would you like me to highlight?"

        if (
            zoom_xy_phys is not None
            and obs.frame_lease_id is not None
            and self._image_provider is not None
        ):
            zoom_spec = self._image_provider.encode_zoom_crop(
                obs.frame_lease_id,
                x_phys=zoom_xy_phys[0],
                y_phys=zoom_xy_phys[1],
            )
            if zoom_spec is not None:
                try:
                    pass2 = _infer_pass(images=(zoom_spec,), allow_zoom=False)
                except PromptBudgetExceededError:
                    pass2 = None
                if pass2 is not None:
                    raw_cmd, logprobs = pass2
                    zoom_refined = True
                    if logprobs:
                        c_dec2 = self._conformal.decide(
                            token_logprobs=logprobs,
                            already_refined=True,
                            vision_enabled=vision_ok,
                        )
                        if (
                            c_dec2.action is ConformalAction.ABSTAIN_ASK
                            and raw_cmd.startswith("mark ")
                        ):
                            raw_cmd = "ask Which control would you like me to highlight?"

        infer_ms = max(0, int((time.monotonic() - t_inf) * 1000))

        # 5. Parse + deterministic PolicyShield + TurnOrchestrator (mode=GUIDE, actuator=None).
        t_pol = time.monotonic()
        try:
            ast, proposal = self._gate.build_proposal(
                raw_cmd,
                observation=obs,
                mode=ExecutionMode.GUIDE,
                vision_enabled=vision_ok,
                allow_zoom=False if zoom_refined else (vision_ok and not already_refined),
            )
        except DslParseError:
            return GuideTurnSummary(
                status=TurnStatus.HANDOFF,
                state=self._orchestrator.state,
                reason_code="dsl_parse_failed",
                command=None,
                target_ref=None,
                obs_ms=obs_ms,
                infer_ms=infer_ms,
                policy_ms=max(0, int((time.monotonic() - t_pol) * 1000)),
                zoom_refined=zoom_refined,
            )

        turn = self._orchestrator.execute_turn(
            grant_id=grant_id,
            observation=obs,
            proposal=proposal,
            operation_id=None,
            now_ms=now_ms,
        )
        policy_ms = max(0, int((time.monotonic() - t_pol) * 1000))
        self._history.append(
            HistoryTurn(
                step_index=len(self._history) + 1,
                redacted_action=ast.verb.value,
                redacted_outcome=turn.status.value,
            )
        )
        self._record_trace(
            session_id=obs.session_id,
            task_id=obs.task_id,
            now_ms=now_ms,
            verb=ast.verb.value,
            classification=turn.status.value,
            reason_code=turn.reason_code,
            obs_ms=obs_ms,
            infer_ms=infer_ms,
            policy_ms=policy_ms,
        )
        return GuideTurnSummary(
            status=turn.status,
            state=turn.state,
            reason_code=turn.reason_code,
            command=ast.raw_command,
            target_ref=ast.target_ref,
            obs_ms=obs_ms,
            infer_ms=infer_ms,
            policy_ms=policy_ms,
            zoom_refined=zoom_refined,
        )

    def run_chat_turn(self, *, user_message: str, now_ms: int) -> str:
        """Run one read-only conversational reply carrying zero execution authority."""
        self._hud_sink.now_ms = now_ms
        props = self._llm_client.fetch_props()
        prompt = build_guide_chat_prompt(
            system_prompt="You are KAYA, a concise local assistant.",
            user_goal=user_message,
            conversation_turns=self._chat_history,
            context_limit=props.n_ctx,
        )
        reply = self._llm_client.complete_chat(prompt=prompt).content.strip()
        self._chat_history.append(("user", user_message))
        self._chat_history.append(("assistant", reply))
        self._control_pill.apply_hud_view(
            HudViewModel(
                mode=ExecutionMode.GUIDE,
                state=RuntimeState.IDLE,
                message=reply[:120],
            ),
            now_ms=now_ms,
        )
        return reply
