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

from kaya.brain.client import LlamaServerClient
from kaya.brain.conformal import ConformalAction, SplitConformalZoomGate
from kaya.brain.dsl_parser import DslParseError
from kaya.brain.gbnf import compile_gbnf_from_observation, validate_gbnf_grammar
from kaya.brain.prompt_builder import (
    DEFAULT_SYSTEM1_PROMPT_PATH,
    HistoryTurn,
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
        gbnf = compile_gbnf_from_observation(
            obs,
            mode=ExecutionMode.GUIDE,
            vision_enabled=vision_ok,
            allow_zoom=vision_ok and not already_refined,
        )
        validate_gbnf_grammar(gbnf)

        grant = self._ledger.get_grant(grant_id)
        perm_view = PermissionView(
            grant_id=grant_id,
            mode=ExecutionMode.GUIDE,
            allowed_sources=tuple(sorted(grant.allowed_sources)) if grant else (),
            allowed_verbs=tuple(sorted(grant.allowed_verbs)) if grant else (),
            remaining_budget=self._ledger.remaining_budget(grant_id),
        )
        try:
            prompt = build_turn_prompt(
                system_prompt=self._sys1_prompt,
                user_goal=user_goal,
                history=self._history,
                permissions=perm_view,
                observation=obs,
                context_limit=props.n_ctx,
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

        comp = self._llm_client.complete_sys1(
            prompt=prompt,
            grammar=gbnf,
            has_images=vision_ok,
        )
        infer_ms = max(0, int((time.monotonic() - t_inf) * 1000))

        raw_cmd = comp.content.strip().splitlines()[0].strip()
        if comp.token_logprobs:
            c_dec = self._conformal.decide(
                token_logprobs=[t.logprob for t in comp.token_logprobs],
                already_refined=already_refined,
                vision_enabled=vision_ok,
            )
            if c_dec.action is ConformalAction.ABSTAIN_ASK and raw_cmd.startswith("mark "):
                raw_cmd = "ask Which control would you like me to highlight?"

        # 5. Parse + deterministic PolicyShield + TurnOrchestrator (mode=GUIDE, actuator=None).
        t_pol = time.monotonic()
        try:
            ast, proposal = self._gate.build_proposal(
                raw_cmd,
                observation=obs,
                mode=ExecutionMode.GUIDE,
                vision_enabled=vision_ok,
                allow_zoom=vision_ok and not already_refined,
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
