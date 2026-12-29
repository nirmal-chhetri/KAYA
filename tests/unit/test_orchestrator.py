"""Synthetic offline unit and integration tests for kaya.core.orchestrator.

Covers docs/06 §5 first acceptance scenario, docs/13 synthetic toggle boundaries,
AC-01 (TOCTOU target replacement), AC-02 (k_max = 1 & crash recovery), AC-09 (Guide
isolation), AC-11 (global STOP preemption & late verification), AC-19 (single action
per fresh observation), AC-30 (LoopBreaker A/A and A/B/A/B), and end-to-end
integration with real parse_dsl_command, PolicyShield, and AuthLedger.
"""

from __future__ import annotations

import unittest
from collections.abc import Callable
from dataclasses import dataclass

from kaya.brain.dsl_parser import ActionAST, ParseContext, parse_dsl_command
from kaya.core.orchestrator import (
    ActionProposal,
    DispatchResult,
    LoopBreaker,
    PolicyCheckOutcome,
    PolicyVerdictKind,
    PostconditionEvidence,
    TurnOrchestrator,
    TurnStatus,
    compute_observation_fingerprint,
)
from kaya.core.schemas import (
    AffordanceNode,
    EffectLevel,
    EpochPair,
    ExecutionMode,
    HudViewModel,
    ObservationBundle,
    RectPhys,
    RuntimeState,
)
from kaya.core.statechart import HaltCause, SuspensionCause, TransitionEvent, TransitionEventKind
from kaya.safety.ledger import (
    ApprovalRequest,
    AuthLedger,
    ReceiptStatus,
    TaskCapabilities,
    ValidityKey,
)
from kaya.safety.policy_shield import (
    PolicyDecisionKind,
    PolicyShield,
    ProposalSource,
)

K = TransitionEventKind


def _make_toggle_node(
    *,
    ref: str = "#1",
    name: str = "Dark Mode: Off",
    automation_id: str = "toggle_dark_mode",
    rect: RectPhys | None = None,
) -> AffordanceNode:
    return AffordanceNode(
        ref=ref,
        source="uia",
        role="CheckBox",
        name=name,
        automation_id=automation_id,
        help_text="Toggle consenting settings fixture",
        rect_phys=rect or RectPhys(100, 200, 260, 240),
        is_enabled=True,
        is_password=False,
        is_scrollable=False,
        supports_invoke=True,
        supports_set_value=False,
    )


def _make_obs(
    *,
    obs_id: str = "obs-1",
    session_id: str = "sess-1",
    task_id: str = "task-1",
    source_id: str = "app:settings_fixture",
    protection: str = "PERMITTED",
    epoch_pair: EpochPair = (0, 0),
    turn_gen: int = 0,
    captured_qpc: int = 1000,
    fg_exe: str = "settings_fixture.exe",
    is_elevated: bool | None = False,
    focused_is_password: bool | None = False,
    has_auth_or_password_screen: bool | None = False,
    is_secure_or_fullscreen_game: bool | None = False,
    uia_timed_out: bool = False,
    nodes: tuple[AffordanceNode, ...] | None = None,
    thumb_hash: int | None = 0x123456,
) -> ObservationBundle:
    return ObservationBundle(
        obs_id=obs_id,
        session_id=session_id,
        task_id=task_id,
        source_id=source_id,
        protection=protection,
        epoch_pair=epoch_pair,
        turn_gen=turn_gen,
        captured_qpc=captured_qpc,
        capture_rect_phys=RectPhys(0, 0, 1920, 1020),
        fg_hwnd=1001,
        fg_pid=4242,
        fg_exe=fg_exe,
        fg_title="Settings Fixture",
        fg_verified_origin=None,
        fg_display_address=None,
        is_elevated=is_elevated,
        focused_is_password=focused_is_password,
        has_auth_or_password_screen=has_auth_or_password_screen,
        is_secure_or_fullscreen_game=is_secure_or_fullscreen_game,
        uia_timed_out=uia_timed_out,
        nodes=(_make_toggle_node(),) if nodes is None else nodes,
        frame_lease_id="lease-1",
        thumb_160x90_hash=thumb_hash,
    )


class FakeHaltProbe:
    def __init__(
        self,
        *,
        halted: bool = False,
        epoch: int = 0,
        halt_on_call: int | None = None,
    ) -> None:
        self.halted = halted
        self.epoch = epoch
        self.halt_on_call = halt_on_call
        self.calls = 0

    def trigger_stop(self) -> None:
        self.epoch += 1
        self.halted = True

    def clear_stop(self) -> None:
        self.halted = False

    def is_halted(self) -> bool:
        self.calls += 1
        if self.halt_on_call is not None and self.calls >= self.halt_on_call and not self.halted:
            self.trigger_stop()
        return self.halted

    def watchdog_epoch(self) -> int:
        return self.epoch


class FakeHud:
    def __init__(self) -> None:
        self.views: list[HudViewModel] = []

    def render_hud(self, view_model: HudViewModel) -> None:
        self.views.append(view_model)


class FakePolicyGate:
    def __init__(
        self,
        *,
        verdict: PolicyVerdictKind = PolicyVerdictKind.ALLOW,
        reason_code: str = "allowed",
        effect_level: EffectLevel | None = None,
        override_digest: str | None = None,
        detail: str = "",
    ) -> None:
        self.verdict = verdict
        self.reason_code = reason_code
        self.effect_level = effect_level
        self.override_digest = override_digest
        self.detail = detail
        self.calls: list[tuple[ActionProposal, ExecutionMode, str | None]] = []

    def evaluate(
        self,
        *,
        proposal: ActionProposal,
        observation: ObservationBundle,
        grant_id: str,
        now_ms: int,
        mode: ExecutionMode,
        approval_request_id: str | None = None,
    ) -> PolicyCheckOutcome:
        del observation, grant_id, now_ms
        self.calls.append((proposal, mode, approval_request_id))
        return PolicyCheckOutcome(
            decision=self.verdict,
            effect_level=(
                proposal.effect_level if self.effect_level is None else self.effect_level
            ),
            reason_code=self.reason_code,
            action_digest=(
                proposal.action_digest if self.override_digest is None else self.override_digest
            ),
            detail=self.detail,
        )


@dataclass
class _FakeReceipt:
    status: str
    generation: int
    accepted_input_count: int = 0
    unresolved_ownership: bool = False


class FakeJournal:
    def __init__(self) -> None:
        self.generation = 1
        self.receipts: dict[str, _FakeReceipt] = {}
        self.events: list[str] = []

    def has_unresolved(self) -> bool:
        return any(
            r.status in ("prepared", "pending", "released_unknown")
            for r in self.receipts.values()
        )

    def prepare(
        self, *, operation_id: str, grant_id: str, action_digest: str, now_ms: int
    ) -> None:
        del grant_id, action_digest, now_ms
        if operation_id in self.receipts:
            raise ValueError(f"duplicate operation_id: {operation_id}")
        if self.has_unresolved():
            raise ValueError("active operation already exists")
        self.receipts[operation_id] = _FakeReceipt(status="prepared", generation=self.generation)
        self.events.append(f"prepare:{operation_id}")

    def acknowledge_persisted(self, operation_id: str) -> None:
        rec = self.receipts[operation_id]
        if rec.status != "prepared" or rec.generation != self.generation:
            raise ValueError("cannot acknowledge")
        rec.status = "pending"
        self.events.append(f"ack:{operation_id}")

    def cancel_unreleased(self, operation_id: str) -> None:
        rec = self.receipts[operation_id]
        if rec.generation != self.generation or rec.status not in ("prepared", "pending"):
            raise ValueError("cannot cancel")
        rec.status = "cancelled"
        self.events.append(f"cancel:{operation_id}")

    def record_release(
        self,
        operation_id: str,
        *,
        now_ms: int,
        accepted_input_count: int,
        unresolved_ownership: bool,
    ) -> None:
        del now_ms
        rec = self.receipts[operation_id]
        if rec.status != "pending" or rec.generation != self.generation:
            raise ValueError("not releasable")
        rec.status = "released_unknown"
        rec.accepted_input_count = accepted_input_count
        rec.unresolved_ownership = unresolved_ownership
        self.events.append(f"release:{operation_id}")

    def on_crash(self) -> int:
        self.generation += 1
        for rec in self.receipts.values():
            if rec.status == "prepared":
                rec.status = "cancelled"
            elif rec.status == "pending":
                rec.status = "released_unknown"
                rec.unresolved_ownership = True
        self.events.append(f"crash:gen={self.generation}")
        return self.generation

    def reconcile_verified(self, operation_id: str, *, evidence_generation: int) -> None:
        rec = self.receipts[operation_id]
        if evidence_generation != self.generation:
            raise ValueError("stale evidence generation")
        if rec.status != "released_unknown":
            raise ValueError("not awaiting reconciliation")
        rec.status = "verified"
        rec.unresolved_ownership = False
        self.events.append(f"verified:{operation_id}")

    def record_no_effect(self, operation_id: str, *, evidence_generation: int) -> None:
        rec = self.receipts[operation_id]
        if evidence_generation != self.generation:
            raise ValueError("stale evidence generation")
        if rec.status != "released_unknown":
            raise ValueError("not awaiting reconciliation")
        rec.status = "failed_no_effect"
        rec.unresolved_ownership = False
        self.events.append(f"no_effect:{operation_id}")


class FakeTargetVerifier:
    def __init__(
        self,
        *,
        ok: bool = True,
        hook: Callable[[ActionProposal, ObservationBundle], bool] | None = None,
    ) -> None:
        self.ok = ok
        self.hook = hook
        self.calls = 0

    def verify_live_target(
        self, *, proposal: ActionProposal, observation: ObservationBundle
    ) -> bool:
        self.calls += 1
        if self.hook is not None:
            return self.hook(proposal, observation)
        return self.ok


class FakeActuator:
    def __init__(
        self,
        *,
        submitted: bool = True,
        accepted_input_count: int = 1,
        unresolved_ownership: bool = False,
        raise_error: Exception | None = None,
    ) -> None:
        self.submitted = submitted
        self.accepted_input_count = accepted_input_count
        self.unresolved_ownership = unresolved_ownership
        self.raise_error = raise_error
        self.dispatches: list[tuple[str, ActionProposal]] = []

    def dispatch(
        self,
        *,
        operation_id: str,
        proposal: ActionProposal,
        observation: ObservationBundle,
    ) -> DispatchResult:
        del observation
        self.dispatches.append((operation_id, proposal))
        if self.raise_error is not None:
            raise self.raise_error
        return DispatchResult(
            operation_id=operation_id,
            submitted=self.submitted,
            accepted_input_count=self.accepted_input_count,
            unresolved_ownership=self.unresolved_ownership,
            detail="synthetic dispatch",
        )


# ---------------------------------------------------------------------------
# Thin adapters wiring real parse_dsl_command + PolicyShield + AuthLedger
# ---------------------------------------------------------------------------

_DECISION_MAP: dict[PolicyDecisionKind, PolicyVerdictKind] = {
    PolicyDecisionKind.ALLOW: PolicyVerdictKind.ALLOW,
    PolicyDecisionKind.REQUIRE_APPROVAL: PolicyVerdictKind.REQUIRE_APPROVAL,
    PolicyDecisionKind.HANDOFF: PolicyVerdictKind.HANDOFF,
    PolicyDecisionKind.DENY: PolicyVerdictKind.DENY,
}


@dataclass(frozen=True, slots=True)
class _PreparedContext:
    validity_key: ValidityKey
    source: str
    verb: str
    effect_level: EffectLevel
    destination: str | None


class RealPolicyShieldAdapter:
    """Thin PolicyGate adapter backed by real parse_dsl_command + PolicyShield + AuthLedger."""

    def __init__(
        self,
        *,
        shield: PolicyShield,
        ledger: AuthLedger,
        prepared_ctx_by_digest: dict[str, _PreparedContext],
        source: ProposalSource = ProposalSource.SYSTEM1,
        vision_enabled: bool = False,
        fs_enabled: bool = False,
    ) -> None:
        self._shield = shield
        self._ledger = ledger
        self._prepared_ctx = prepared_ctx_by_digest
        self._source = source
        self._vision_enabled = vision_enabled
        self._fs_enabled = fs_enabled

    def build_proposal(
        self,
        raw_command: str,
        *,
        observation: ObservationBundle,
        mode: ExecutionMode,
    ) -> tuple[ActionAST, ActionProposal]:
        ctx = ParseContext.from_observation(
            observation,
            mode=mode,
            vision_enabled=self._vision_enabled,
            fs_enabled=self._fs_enabled,
        )
        ast = parse_dsl_command(raw_command, ctx=ctx)
        binding = self._shield.compute_binding(proposal=ast, observation=observation)
        effect_level = (
            EffectLevel.PURE_READ
            if ast.verb.value in ("mark", "say", "wait", "ask", "done", "zoom", "recall")
            else EffectLevel.IN_APP_REVERSIBLE
        )
        proposal = ActionProposal(
            verb=ast.verb.value,
            target_ref=ast.target_ref,
            action_digest=binding.action_digest,
            effect_level=effect_level,
            label=ast.label,
            coords_norm=ast.coords,
            rect_norm=ast.rect_norm,
            text=ast.text,
            raw_command=ast.raw_command,
        )
        return (ast, proposal)

    def evaluate(
        self,
        *,
        proposal: ActionProposal,
        observation: ObservationBundle,
        grant_id: str,
        now_ms: int,
        mode: ExecutionMode,
        approval_request_id: str | None = None,
    ) -> PolicyCheckOutcome:
        ctx = ParseContext.from_observation(
            observation,
            mode=mode,
            vision_enabled=self._vision_enabled,
            fs_enabled=self._fs_enabled,
        )
        ast = parse_dsl_command(proposal.raw_command, ctx=ctx)
        vkey = ValidityKey(
            session_id=observation.session_id,
            task_id=observation.task_id,
            epoch_pair=observation.epoch_pair,
            turn_gen=observation.turn_gen,
            obs_id=observation.obs_id,
        )
        decision = self._shield.evaluate(
            proposal=ast,
            source=self._source,
            observation=observation,
            ledger=self._ledger,
            grant_id=grant_id,
            now_ms=now_ms,
            mode=mode,
            validity_key=vkey,
            approval_request_id=approval_request_id,
        )
        binding = self._shield.compute_binding(proposal=ast, observation=observation)
        if decision.decision is PolicyDecisionKind.ALLOW:
            dest = (
                binding.destination
                if decision.effect_level is EffectLevel.EXTERNAL_IRREVERSIBLE
                else None
            )
            self._prepared_ctx[decision.action_digest] = _PreparedContext(
                validity_key=vkey,
                source=observation.source_id,
                verb=ast.verb.value,
                effect_level=decision.effect_level,
                destination=dest,
            )
        return PolicyCheckOutcome(
            decision=_DECISION_MAP[decision.decision],
            effect_level=decision.effect_level,
            reason_code=decision.reason_code,
            action_digest=decision.action_digest,
            requires_fresh_observation=decision.requires_fresh_observation,
            detail=decision.detail,
        )


class RealAuthLedgerJournalAdapter:
    """Thin ReceiptJournal adapter backed by real AuthLedger."""

    def __init__(
        self,
        *,
        ledger: AuthLedger,
        prepared_ctx_by_digest: dict[str, _PreparedContext],
    ) -> None:
        self._ledger = ledger
        self._prepared_ctx = prepared_ctx_by_digest

    def has_unresolved(self) -> bool:
        return bool(self._ledger.active_operations)

    def prepare(
        self, *, operation_id: str, grant_id: str, action_digest: str, now_ms: int
    ) -> None:
        ctx = self._prepared_ctx[action_digest]
        self._ledger.prepare_operation(
            operation_id=operation_id,
            grant_id=grant_id,
            validity_key=ctx.validity_key,
            action_digest=action_digest,
            now_ms=now_ms,
            source=ctx.source,
            verb=ctx.verb,
            effect_level=ctx.effect_level,
            destination=ctx.destination,
        )

    def acknowledge_persisted(self, operation_id: str) -> None:
        self._ledger.acknowledge_persisted(operation_id)

    def cancel_unreleased(self, operation_id: str) -> None:
        self._ledger.cancel_unreleased(operation_id)

    def record_release(
        self,
        operation_id: str,
        *,
        now_ms: int,
        accepted_input_count: int,
        unresolved_ownership: bool,
    ) -> None:
        self._ledger.record_release(
            operation_id,
            now_ms=now_ms,
            accepted_input_count=accepted_input_count,
            unresolved_ownership=unresolved_ownership,
        )

    def on_crash(self) -> int:
        return self._ledger.on_crash()

    def reconcile_verified(self, operation_id: str, *, evidence_generation: int) -> None:
        self._ledger.reconcile_verified(
            operation_id,
            evidence_generation=evidence_generation,
            postcondition_observed=True,
        )

    def record_no_effect(self, operation_id: str, *, evidence_generation: int) -> None:
        self._ledger.record_known_failure_no_effect(
            operation_id,
            evidence_generation=evidence_generation,
        )


# ---------------------------------------------------------------------------
# Unit & Integration Tests
# ---------------------------------------------------------------------------


class ValueTypeAndLoopBreakerTests(unittest.TestCase):
    def test_postcondition_evidence_rejects_contradictory_flags_and_bad_gen(self) -> None:
        with self.assertRaises(ValueError):
            PostconditionEvidence(
                operation_id="op-1",
                evidence_generation=1,
                verified=True,
                proved_no_effect=True,
            )
        with self.assertRaises(ValueError):
            PostconditionEvidence(
                operation_id="op-1",
                evidence_generation=0,
                verified=True,
                proved_no_effect=False,
            )
        # Uncertain evidence (both False) is allowed.
        uncertain = PostconditionEvidence(
            operation_id="op-1",
            evidence_generation=1,
            verified=False,
            proved_no_effect=False,
        )
        self.assertFalse(uncertain.verified)
        self.assertFalse(uncertain.proved_no_effect)

    def test_action_proposal_and_dispatch_validation(self) -> None:
        with self.assertRaises(ValueError):
            ActionProposal(
                verb="mark",
                target_ref=None,
                action_digest="d1",
                effect_level=EffectLevel.PURE_READ,
                rect_norm=(500, 500, 500, 600),  # zero width
            )
        with self.assertRaises(TypeError):
            DispatchResult(
                operation_id="op-1",
                submitted=True,
                accepted_input_count=True,  # bool is not int
                unresolved_ownership=False,
            )

    def test_loop_breaker_catches_aa_repeat_abab_oscillation_and_resets(self) -> None:
        lb = LoopBreaker(max_history=16, max_same_repeat=2)

        # Immediate repeat A, A on unchanged state -> blocked on 2nd A.
        self.assertTrue(lb.check_and_record("obs-A", "act-1"))
        self.assertFalse(lb.check_and_record("obs-A", "act-1"))

        # Progress when observation changes -> allowed.
        self.assertTrue(lb.check_and_record("obs-B", "act-1"))
        self.assertTrue(lb.check_and_record("obs-C", "act-1"))

        # Alternating cycle A, B, A, B -> blocked on 4th step.
        lb.reset()
        self.assertTrue(lb.check_and_record("obs-off", "toggle"))
        self.assertTrue(lb.check_and_record("obs-on", "toggle"))
        self.assertTrue(lb.check_and_record("obs-off", "toggle"))
        self.assertFalse(lb.check_and_record("obs-on", "toggle"))

        # Period-3 cycle A, B, C, A, B, C -> blocked on 6th step.
        lb.reset()
        for step in ("s1", "s2", "s3", "s1", "s2"):
            self.assertTrue(lb.check_and_record(step, "next"))
        self.assertFalse(lb.check_and_record("s3", "next"))

        # Bounded window retains at most max_history items.
        lb.reset()
        for i in range(25):
            self.assertTrue(lb.check_and_record(f"obs-{i}", f"act-{i}"))
        self.assertEqual(len(lb.history), 16)

    def test_observation_fingerprint_ignores_volatile_metadata(self) -> None:
        obs1 = _make_obs(obs_id="obs-1", turn_gen=1, epoch_pair=(0, 1), captured_qpc=100)
        obs2 = _make_obs(obs_id="obs-2", turn_gen=2, epoch_pair=(0, 2), captured_qpc=999)
        self.assertEqual(
            compute_observation_fingerprint(obs1),
            compute_observation_fingerprint(obs2),
        )

        changed_node = _make_toggle_node(name="Dark Mode: On")
        obs3 = _make_obs(obs_id="obs-3", turn_gen=3, nodes=(changed_node,))
        self.assertNotEqual(
            compute_observation_fingerprint(obs1),
            compute_observation_fingerprint(obs3),
        )


class GuideModeIsolationTests(unittest.TestCase):
    def test_guide_rejects_actuator_at_construction(self) -> None:
        with self.assertRaisesRegex(ValueError, "GUIDE mode forbids an EffectActuator"):
            TurnOrchestrator(
                mode=ExecutionMode.GUIDE,
                halt_probe=FakeHaltProbe(),
                hud=FakeHud(),
                policy_gate=FakePolicyGate(),
                journal=FakeJournal(),
                target_verifier=FakeTargetVerifier(),
                actuator=FakeActuator(),
            )

    def test_guide_highlights_toggle_retires_on_user_action_and_injects_zero(self) -> None:
        hud = FakeHud()
        journal = FakeJournal()
        orch = TurnOrchestrator(
            mode=ExecutionMode.GUIDE,
            halt_probe=FakeHaltProbe(),
            hud=hud,
            policy_gate=FakePolicyGate(
                verdict=PolicyVerdictKind.ALLOW, reason_code="allowed_pure_read"
            ),
            journal=journal,
            target_verifier=FakeTargetVerifier(),
            actuator=None,
        )
        obs = _make_obs()
        proposal = ActionProposal(
            verb="mark",
            target_ref="#1",
            action_digest="digest-mark-1",
            effect_level=EffectLevel.PURE_READ,
            label="Click Dark Mode",
            raw_command="mark #1 Click Dark Mode",
        )

        out = orch.execute_turn(
            grant_id="grant-guide",
            observation=obs,
            proposal=proposal,
            operation_id=None,
            now_ms=100,
        )
        self.assertEqual(out.status, TurnStatus.GUIDE_MARKED)
        self.assertEqual(out.state, RuntimeState.GUIDE_WAIT_CLICK)
        self.assertFalse(out.dispatched)
        self.assertEqual(journal.events, [])
        self.assertIsNotNone(out.hud_view)
        assert out.hud_view is not None
        self.assertEqual(out.hud_view.highlight_rect_phys, RectPhys(100, 200, 260, 240))
        self.assertEqual(out.hud_view.highlight_label, "Click Dark Mode")
        self.assertEqual(out.hud_view.target_ref, "#1")

        # RELEVANT_USER_ACTION retires mark and advances turn_gen -> OBSERVING.
        gen_before = orch.turn_gen
        retire = orch.apply_global_events((TransitionEvent(K.RELEVANT_USER_ACTION),))
        self.assertEqual(retire.snapshot.state, RuntimeState.OBSERVING)
        self.assertEqual(orch.turn_gen, gen_before + 1)
        self.assertIsNone(hud.views[-1].highlight_rect_phys)
        self.assertIsNone(hud.views[-1].highlight_label)
        self.assertIsNone(hud.views[-1].target_ref)

        # Normalized rect mark also projects into physical coordinates.
        rect_prop = ActionProposal(
            verb="mark",
            target_ref=None,
            action_digest="digest-mark-rect",
            effect_level=EffectLevel.PURE_READ,
            label="Highlight region",
            rect_norm=(100, 200, 300, 400),
            raw_command="mark 100 200 300 400 Highlight region",
        )
        rect_out = orch.execute_turn(
            grant_id="grant-guide",
            observation=_make_obs(obs_id="obs-2", turn_gen=orch.turn_gen),
            proposal=rect_prop,
            operation_id=None,
            now_ms=200,
        )
        self.assertEqual(rect_out.status, TurnStatus.GUIDE_MARKED)
        assert rect_out.hud_view is not None and rect_out.hud_view.highlight_rect_phys is not None
        self.assertGreater(rect_out.hud_view.highlight_rect_phys.width, 0)
        self.assertGreater(rect_out.hud_view.highlight_rect_phys.height, 0)

    def test_guide_pure_read_verbs_and_effectful_refusal(self) -> None:
        hud = FakeHud()
        orch = TurnOrchestrator(
            mode=ExecutionMode.GUIDE,
            halt_probe=FakeHaltProbe(),
            hud=hud,
            policy_gate=FakePolicyGate(verdict=PolicyVerdictKind.ALLOW),
            journal=FakeJournal(),
            target_verifier=FakeTargetVerifier(),
            actuator=None,
        )
        obs = _make_obs()

        # say -> OBSERVING
        out_say = orch.execute_turn(
            grant_id="g1",
            observation=obs,
            proposal=ActionProposal(
                verb="say",
                target_ref=None,
                action_digest="d-say",
                effect_level=EffectLevel.PURE_READ,
                text="Ready to help",
                raw_command="say Ready to help",
            ),
            operation_id=None,
            now_ms=10,
        )
        self.assertEqual(out_say.status, TurnStatus.PURE_READ_COMPLETED)
        self.assertEqual(orch.state, RuntimeState.OBSERVING)
        self.assertEqual(hud.views[-1].message, "Ready to help")

        # wait -> OBSERVING
        out_wait = orch.execute_turn(
            grant_id="g1",
            observation=obs,
            proposal=ActionProposal(
                verb="wait",
                target_ref=None,
                action_digest="d-wait",
                effect_level=EffectLevel.PURE_READ,
                raw_command="wait 500",
            ),
            operation_id=None,
            now_ms=20,
        )
        self.assertEqual(out_wait.status, TurnStatus.PURE_READ_COMPLETED)
        self.assertEqual(orch.state, RuntimeState.OBSERVING)

        # zoom -> OBSERVING
        out_zoom = orch.execute_turn(
            grant_id="g1",
            observation=obs,
            proposal=ActionProposal(
                verb="zoom",
                target_ref=None,
                action_digest="d-zoom",
                effect_level=EffectLevel.PURE_READ,
                coords_norm=(500, 500),
                raw_command="zoom 500 500",
            ),
            operation_id=None,
            now_ms=30,
        )
        self.assertEqual(out_zoom.status, TurnStatus.PURE_READ_COMPLETED)
        self.assertEqual(orch.state, RuntimeState.OBSERVING)

        # ask -> AWAIT_HUMAN
        out_ask = orch.execute_turn(
            grant_id="g1",
            observation=obs,
            proposal=ActionProposal(
                verb="ask",
                target_ref=None,
                action_digest="d-ask",
                effect_level=EffectLevel.PURE_READ,
                text="Which toggle?",
                raw_command="ask Which toggle?",
            ),
            operation_id=None,
            now_ms=40,
        )
        self.assertEqual(out_ask.status, TurnStatus.PURE_READ_COMPLETED)
        self.assertEqual(orch.state, RuntimeState.AWAIT_HUMAN)
        self.assertEqual(hud.views[-1].message, "Which toggle?")

        # Context changes -> OBSERVING, then done -> IDLE
        orch.apply_global_events((TransitionEvent(K.CONTEXT_CHANGED),))
        out_done = orch.execute_turn(
            grant_id="g1",
            observation=obs,
            proposal=ActionProposal(
                verb="done",
                target_ref=None,
                action_digest="d-done",
                effect_level=EffectLevel.PURE_READ,
                text="All finished",
                raw_command="done All finished",
            ),
            operation_id=None,
            now_ms=50,
        )
        self.assertEqual(out_done.status, TurnStatus.PURE_READ_COMPLETED)
        self.assertEqual(orch.state, RuntimeState.IDLE)

        # Defense-in-depth: even if PolicyGate erroneously returns ALLOW on an effect in GUIDE,
        # TurnOrchestrator refuses with 0 dispatches.
        bad_effect = orch.execute_turn(
            grant_id="g1",
            observation=obs,
            proposal=ActionProposal(
                verb="click",
                target_ref="#1",
                action_digest="d-click",
                effect_level=EffectLevel.IN_APP_REVERSIBLE,
                raw_command="click #1",
            ),
            operation_id="op-forbidden",
            now_ms=60,
        )
        self.assertEqual(bad_effect.status, TurnStatus.DENIED)
        self.assertEqual(bad_effect.reason_code, "guide_forbids_effects")
        self.assertEqual(orch.state, RuntimeState.IDLE)
        self.assertFalse(bad_effect.dispatched)


class PreReleaseToctouStopAndCrashTests(unittest.TestCase):
    def _make_smart_assist(
        self,
        *,
        halt_probe: FakeHaltProbe | None = None,
        policy_gate: FakePolicyGate | None = None,
        journal: FakeJournal | None = None,
        target_verifier: FakeTargetVerifier | None = None,
        actuator: FakeActuator | None = None,
    ) -> tuple[
        TurnOrchestrator,
        FakeHaltProbe,
        FakeHud,
        FakePolicyGate,
        FakeJournal,
        FakeTargetVerifier,
        FakeActuator,
    ]:
        probe = halt_probe or FakeHaltProbe()
        hud = FakeHud()
        gate = policy_gate or FakePolicyGate()
        j = journal or FakeJournal()
        verifier = target_verifier or FakeTargetVerifier(ok=True)
        act = actuator or FakeActuator()
        orch = TurnOrchestrator(
            mode=ExecutionMode.SMART_ASSIST,
            halt_probe=probe,
            hud=hud,
            policy_gate=gate,
            journal=j,
            target_verifier=verifier,
            actuator=act,
        )
        return (orch, probe, hud, gate, j, verifier, act)

    def _click_proposal(self, digest: str = "digest-click-1") -> ActionProposal:
        return ActionProposal(
            verb="click",
            target_ref="#1",
            action_digest=digest,
            effect_level=EffectLevel.IN_APP_REVERSIBLE,
            raw_command="click #1",
        )

    def test_same_pid_target_replacement_after_persist_ack_cancels_with_zero_dispatches(
        self,
    ) -> None:
        orch, _probe, _hud, _gate, journal, verifier, actuator = self._make_smart_assist(
            target_verifier=FakeTargetVerifier(ok=False)
        )
        out = orch.execute_turn(
            grant_id="grant-1",
            observation=_make_obs(),
            proposal=self._click_proposal(),
            operation_id="op-toctou",
            now_ms=100,
        )
        self.assertEqual(out.status, TurnStatus.GUARD_FAILED)
        self.assertEqual(out.reason_code, "target_changed_before_release")
        self.assertEqual(orch.state, RuntimeState.OBSERVING)
        self.assertFalse(out.dispatched)
        self.assertEqual(len(actuator.dispatches), 0)
        self.assertEqual(verifier.calls, 1)
        self.assertEqual(
            journal.events,
            ["prepare:op-toctou", "ack:op-toctou", "cancel:op-toctou"],
        )
        self.assertFalse(journal.has_unresolved())

    def test_persist_ack_false_cancels_before_release_with_zero_dispatches(self) -> None:
        orch, _probe, _hud, _gate, journal, verifier, actuator = self._make_smart_assist()
        out = orch.execute_turn(
            grant_id="grant-1",
            observation=_make_obs(),
            proposal=self._click_proposal(),
            operation_id="op-noack",
            now_ms=100,
            persist_ack=False,
        )
        self.assertEqual(out.status, TurnStatus.GUARD_FAILED)
        self.assertEqual(out.reason_code, "persistence_not_acknowledged")
        self.assertEqual(orch.state, RuntimeState.OBSERVING)
        self.assertFalse(out.dispatched)
        self.assertEqual(len(actuator.dispatches), 0)
        self.assertEqual(verifier.calls, 0)
        self.assertEqual(journal.events, ["prepare:op-noack", "cancel:op-noack"])

    def test_stop_before_turn_and_right_after_persist_ack_yield_zero_dispatches(self) -> None:
        # Case 1: STOP already active before execute_turn.
        probe1 = FakeHaltProbe(halted=True, epoch=3)
        orch1, _, _, gate1, journal1, verifier1, actuator1 = self._make_smart_assist(
            halt_probe=probe1
        )
        out1 = orch1.execute_turn(
            grant_id="grant-1",
            observation=_make_obs(),
            proposal=self._click_proposal(),
            operation_id="op-stop-pre",
            now_ms=100,
        )
        self.assertEqual(out1.status, TurnStatus.HALTED)
        self.assertEqual(orch1.state, RuntimeState.HALTED)
        self.assertEqual(orch1.epoch_pair[0], 3)
        self.assertEqual(len(gate1.calls), 0)
        self.assertEqual(len(actuator1.dispatches), 0)
        self.assertEqual(verifier1.calls, 0)
        self.assertEqual(journal1.events, [])

        # Restart blocked while HaltProbe still halted.
        blocked_restart = orch1.apply_global_events(
            (
                TransitionEvent(K.CLEAR_HALT_CAUSE, halt_cause=HaltCause.STOP),
                TransitionEvent(K.EXPLICIT_RESTART),
            )
        )
        self.assertEqual(blocked_restart.snapshot.state, RuntimeState.HALTED)

        # Case 2: STOP fires right AFTER persistence ack (2nd is_halted call), before dispatch.
        probe2 = FakeHaltProbe(halted=False, epoch=0, halt_on_call=2)
        orch2, _, _, _gate2, journal2, verifier2, actuator2 = self._make_smart_assist(
            halt_probe=probe2
        )
        out2 = orch2.execute_turn(
            grant_id="grant-1",
            observation=_make_obs(),
            proposal=self._click_proposal(),
            operation_id="op-stop-postack",
            now_ms=100,
        )
        self.assertEqual(out2.status, TurnStatus.HALTED)
        self.assertEqual(out2.reason_code, "halted_after_persist_ack")
        self.assertEqual(orch2.state, RuntimeState.HALTED)
        self.assertFalse(out2.dispatched)
        self.assertEqual(len(actuator2.dispatches), 0)
        self.assertEqual(verifier2.calls, 0)
        self.assertEqual(
            journal2.events,
            ["prepare:op-stop-postack", "ack:op-stop-postack", "cancel:op-stop-postack"],
        )
        self.assertFalse(journal2.has_unresolved())

    def test_delayed_confirmation_single_dispatch_and_stop_after_submission_late_verified(
        self,
    ) -> None:
        orch, probe, _hud, _gate, journal, _verifier, actuator = self._make_smart_assist()
        obs = _make_obs()

        # Submit once -> SETTLE_VERIFY, exactly 1 dispatch.
        out = orch.execute_turn(
            grant_id="grant-1",
            observation=obs,
            proposal=self._click_proposal(),
            operation_id="op-delayed",
            now_ms=100,
        )
        self.assertEqual(out.status, TurnStatus.SUBMITTED)
        self.assertEqual(orch.state, RuntimeState.SETTLE_VERIFY)
        self.assertTrue(out.dispatched)
        self.assertEqual(len(actuator.dispatches), 1)
        self.assertTrue(journal.has_unresolved())

        # Any attempt to submit a second action before settling is blocked (0 extra dispatches).
        second = orch.execute_turn(
            grant_id="grant-1",
            observation=_make_obs(obs_id="obs-2"),
            proposal=self._click_proposal(digest="digest-click-2"),
            operation_id="op-second",
            now_ms=200,
        )
        self.assertEqual(second.status, TurnStatus.HANDOFF)
        self.assertEqual(second.reason_code, "unresolved_operation_pending")
        self.assertEqual(len(actuator.dispatches), 1)

        # STOP after submission transitions to HALTED while keeping receipt unresolved.
        probe.trigger_stop()
        halt_out = orch.poll_halt()
        self.assertIsNotNone(halt_out)
        self.assertEqual(orch.state, RuntimeState.HALTED)
        self.assertEqual(orch.snapshot.unresolved_operations, frozenset({"op-delayed"}))

        # Delayed LATE_VERIFIED closes original receipt WITHOUT rearming or leaving HALTED.
        late = orch.settle_postcondition(
            PostconditionEvidence(
                operation_id="op-delayed",
                evidence_generation=1,
                verified=True,
            )
        )
        self.assertEqual(late.snapshot.state, RuntimeState.HALTED)
        self.assertEqual(late.effects.resolved_operations, ("op-delayed",))
        self.assertFalse(journal.has_unresolved())
        self.assertEqual(journal.receipts["op-delayed"].status, "verified")
        self.assertEqual(len(actuator.dispatches), 1)

    def test_proved_no_effect_enters_sys2_recover_and_uncertain_enters_reconciling(self) -> None:
        orch, _probe, _hud, _gate, journal, _verifier, actuator = self._make_smart_assist()
        orch.execute_turn(
            grant_id="grant-1",
            observation=_make_obs(),
            proposal=self._click_proposal(),
            operation_id="op-noeff",
            now_ms=100,
        )
        rec = orch.settle_postcondition(
            PostconditionEvidence(
                operation_id="op-noeff",
                evidence_generation=1,
                verified=False,
                proved_no_effect=True,
            )
        )
        self.assertEqual(rec.snapshot.state, RuntimeState.SYS2_RECOVER)
        self.assertEqual(journal.receipts["op-noeff"].status, "failed_no_effect")
        self.assertEqual(len(actuator.dispatches), 1)

        # Uncertain outcome from SETTLE_VERIFY moves to RECONCILING, then verified closes it.
        orch2, _, _, _, journal2, _, _ = self._make_smart_assist()
        orch2.execute_turn(
            grant_id="grant-1",
            observation=_make_obs(),
            proposal=self._click_proposal(),
            operation_id="op-unc",
            now_ms=100,
        )
        unc = orch2.settle_postcondition(
            PostconditionEvidence(
                operation_id="op-unc",
                evidence_generation=1,
                verified=False,
                proved_no_effect=False,
            )
        )
        self.assertEqual(unc.snapshot.state, RuntimeState.RECONCILING)
        self.assertTrue(journal2.has_unresolved())

        done = orch2.settle_postcondition(
            PostconditionEvidence(
                operation_id="op-unc",
                evidence_generation=1,
                verified=True,
            )
        )
        self.assertEqual(done.snapshot.state, RuntimeState.OBSERVING)
        self.assertFalse(journal2.has_unresolved())

    def test_partial_or_exception_dispatch_enters_reconciling_without_retry(self) -> None:
        # Case 1: Unresolved ownership from actuator.
        orch1, _, _, _, journal1, _, actuator1 = self._make_smart_assist(
            actuator=FakeActuator(submitted=True, accepted_input_count=1, unresolved_ownership=True)
        )
        out1 = orch1.execute_turn(
            grant_id="grant-1",
            observation=_make_obs(),
            proposal=self._click_proposal(),
            operation_id="op-partial",
            now_ms=100,
        )
        self.assertEqual(out1.status, TurnStatus.RECONCILING)
        self.assertEqual(orch1.state, RuntimeState.RECONCILING)
        self.assertTrue(journal1.receipts["op-partial"].unresolved_ownership)
        self.assertEqual(len(actuator1.dispatches), 1)

        # Case 2: Exception thrown by actuator after crossing uncertainty boundary.
        orch2, _, _, _, journal2, _, actuator2 = self._make_smart_assist(
            actuator=FakeActuator(raise_error=RuntimeError("simulated COM timeout"))
        )
        out2 = orch2.execute_turn(
            grant_id="grant-1",
            observation=_make_obs(),
            proposal=self._click_proposal(),
            operation_id="op-exc",
            now_ms=100,
        )
        self.assertEqual(out2.status, TurnStatus.RECONCILING)
        self.assertEqual(out2.reason_code, "dispatch_exception_unknown_outcome")
        self.assertEqual(orch2.state, RuntimeState.RECONCILING)
        self.assertTrue(journal2.has_unresolved())
        self.assertEqual(len(actuator2.dispatches), 1)

    def test_crash_after_ack_before_release_blocks_new_ops_until_current_gen_reconcile(
        self,
    ) -> None:
        orch_ref: list[TurnOrchestrator] = []
        crash_gen: list[int] = []

        def _crash_on_recheck(
            proposal: ActionProposal, observation: ObservationBundle
        ) -> bool:
            del proposal, observation
            crash_gen.append(orch_ref[0].on_crash())
            return True

        orch, _probe, _hud, _gate, journal, _verifier, actuator = self._make_smart_assist(
            target_verifier=FakeTargetVerifier(hook=_crash_on_recheck)
        )
        orch_ref.append(orch)

        out = orch.execute_turn(
            grant_id="grant-1",
            observation=_make_obs(),
            proposal=self._click_proposal(),
            operation_id="op-crash-mid",
            now_ms=100,
        )
        self.assertEqual(out.status, TurnStatus.HALTED)
        self.assertEqual(orch.state, RuntimeState.HALTED)
        self.assertFalse(out.dispatched)
        self.assertEqual(len(actuator.dispatches), 0)
        self.assertEqual(crash_gen, [2])
        self.assertEqual(journal.receipts["op-crash-mid"].status, "released_unknown")
        self.assertTrue(journal.has_unresolved())

        # Explicit restart after crash enters RECONCILING (never IDLE while unresolved).
        restarted = orch.apply_global_events(
            (
                TransitionEvent(K.CLEAR_HALT_CAUSE, halt_cause=HaltCause.PEER_LOST),
                TransitionEvent(K.EXPLICIT_RESTART),
            )
        )
        self.assertEqual(restarted.snapshot.state, RuntimeState.RECONCILING)

        # Any new operation is blocked until op-crash-mid is reconciled in generation 2.
        blocked = orch.execute_turn(
            grant_id="grant-1",
            observation=_make_obs(obs_id="obs-after-restart"),
            proposal=self._click_proposal(digest="digest-new"),
            operation_id="op-new",
            now_ms=200,
        )
        self.assertEqual(blocked.status, TurnStatus.HANDOFF)
        self.assertEqual(blocked.reason_code, "unresolved_operation_pending")
        self.assertEqual(len(actuator.dispatches), 0)

        # Stale-generation (gen=1) reconciliation is rejected.
        with self.assertRaises(ValueError):
            orch.settle_postcondition(
                PostconditionEvidence(
                    operation_id="op-crash-mid",
                    evidence_generation=1,
                    verified=True,
                )
            )
        self.assertEqual(orch.state, RuntimeState.RECONCILING)

        # Current-generation (gen=2) reconciliation unblocks future operations.
        reconciled = orch.settle_postcondition(
            PostconditionEvidence(
                operation_id="op-crash-mid",
                evidence_generation=2,
                verified=True,
            )
        )
        self.assertEqual(reconciled.snapshot.state, RuntimeState.OBSERVING)
        self.assertFalse(journal.has_unresolved())

        # Now a fresh operation can proceed (with target_verifier restored).
        _verifier.hook = None
        _verifier.ok = True
        fresh = orch.execute_turn(
            grant_id="grant-1",
            observation=_make_obs(obs_id="obs-fresh"),
            proposal=self._click_proposal(digest="digest-after-reconcile"),
            operation_id="op-after-reconcile",
            now_ms=300,
        )
        self.assertEqual(fresh.status, TurnStatus.SUBMITTED)
        self.assertEqual(len(actuator.dispatches), 1)

    def test_stale_pre_stop_observation_internal_event_bypass_and_missing_actuator(self) -> None:
        # 1. Pre-STOP stale observation (watchdog_epoch=0 < 1) rejected after STOP + restart.
        probe = FakeHaltProbe()
        orch, _, _, gate, _, _, actuator = self._make_smart_assist(halt_probe=probe)
        probe.trigger_stop()
        orch.poll_halt()
        probe.clear_stop()
        orch.apply_global_events(
            (
                TransitionEvent(K.CLEAR_HALT_CAUSE, halt_cause=HaltCause.STOP),
                TransitionEvent(K.EXPLICIT_RESTART),
            )
        )
        self.assertEqual(orch.state, RuntimeState.IDLE)
        self.assertEqual(orch.epoch_pair[0], 1)

        stale_obs = _make_obs(epoch_pair=(0, 0))
        stale_out = orch.execute_turn(
            grant_id="grant-1",
            observation=stale_obs,
            proposal=self._click_proposal(),
            operation_id="op-stale-obs",
            now_ms=100,
        )
        self.assertEqual(stale_out.status, TurnStatus.HANDOFF)
        self.assertEqual(stale_out.reason_code, "stale_watchdog_epoch")
        self.assertEqual(len(gate.calls), 0)
        self.assertEqual(len(actuator.dispatches), 0)

        # 2. Internal execution events cannot bypass execute_turn via apply_global_events.
        with self.assertRaises(ValueError):
            orch.apply_global_events((TransitionEvent(K.EFFECT_PERMIT_ISSUED),))

        # 3. Missing actuator or operation_id on effectful ALLOW fails closed with 0 dispatches.
        orch_no_act = TurnOrchestrator(
            mode=ExecutionMode.SMART_ASSIST,
            halt_probe=FakeHaltProbe(),
            hud=FakeHud(),
            policy_gate=FakePolicyGate(),
            journal=FakeJournal(),
            target_verifier=FakeTargetVerifier(),
            actuator=None,
        )
        no_act = orch_no_act.execute_turn(
            grant_id="grant-1",
            observation=_make_obs(),
            proposal=self._click_proposal(),
            operation_id="op-no-act",
            now_ms=100,
        )
        self.assertEqual(no_act.status, TurnStatus.HANDOFF)
        self.assertEqual(no_act.reason_code, "actuator_unavailable")

        orch_no_op, _, _, _, _, _, act_no_op = self._make_smart_assist()
        no_op = orch_no_op.execute_turn(
            grant_id="grant-1",
            observation=_make_obs(),
            proposal=self._click_proposal(),
            operation_id=None,
            now_ms=100,
        )
        self.assertEqual(no_op.status, TurnStatus.HANDOFF)
        self.assertEqual(no_op.reason_code, "missing_operation_id")
        self.assertEqual(len(act_no_op.dispatches), 0)

        # 4. TargetVerifier raising OSError after ack cancels receipt cleanly with 0 dispatches.
        def _vanished_window(
            proposal: ActionProposal, observation: ObservationBundle
        ) -> bool:
            del proposal, observation
            raise OSError("target HWND vanished")

        orch_err, _, _, _, j_err, _, act_err = self._make_smart_assist(
            target_verifier=FakeTargetVerifier(hook=_vanished_window)
        )
        err_out = orch_err.execute_turn(
            grant_id="grant-1",
            observation=_make_obs(),
            proposal=self._click_proposal(),
            operation_id="op-vanished",
            now_ms=100,
        )
        self.assertEqual(err_out.status, TurnStatus.GUARD_FAILED)
        self.assertEqual(err_out.reason_code, "target_verification_error")
        self.assertEqual(orch_err.state, RuntimeState.OBSERVING)
        self.assertEqual(len(act_err.dispatches), 0)
        self.assertEqual(j_err.receipts["op-vanished"].status, "cancelled")


class PerceptionPolicyAndLoopOrchestrationTests(unittest.TestCase):
    def test_uia_timeout_and_non_permitted_protection_fail_closed_before_policy(self) -> None:
        for case_name, obs, expected_status, expected_state, expected_reason in (
            (
                "restricted",
                _make_obs(protection="RESTRICTED"),
                TurnStatus.HALTED,
                RuntimeState.HALTED,
                "protected_surface",
            ),
            (
                "unknown",
                _make_obs(protection="UNKNOWN"),
                TurnStatus.HANDOFF,
                RuntimeState.AWAIT_HUMAN,
                "unknown_protection_state",
            ),
            (
                "uia_timeout",
                _make_obs(uia_timed_out=True),
                TurnStatus.HANDOFF,
                RuntimeState.AWAIT_HUMAN,
                "uia_timed_out",
            ),
        ):
            with self.subTest(case=case_name):
                gate = FakePolicyGate()
                actuator = FakeActuator()
                orch = TurnOrchestrator(
                    mode=ExecutionMode.SMART_ASSIST,
                    halt_probe=FakeHaltProbe(),
                    hud=FakeHud(),
                    policy_gate=gate,
                    journal=FakeJournal(),
                    target_verifier=FakeTargetVerifier(),
                    actuator=actuator,
                )
                out = orch.execute_turn(
                    grant_id="g1",
                    observation=obs,
                    proposal=ActionProposal(
                        verb="click",
                        target_ref="#1",
                        action_digest="d1",
                        effect_level=EffectLevel.IN_APP_REVERSIBLE,
                    ),
                    operation_id="op-1",
                    now_ms=100,
                )
                self.assertEqual(out.status, expected_status)
                self.assertEqual(orch.state, expected_state)
                self.assertEqual(out.reason_code, expected_reason)
                self.assertEqual(len(gate.calls), 0)
                self.assertEqual(len(actuator.dispatches), 0)

    def test_deny_renders_redacted_hud_and_digest_mismatch_fails_closed(self) -> None:
        hud = FakeHud()
        actuator = FakeActuator()
        orch = TurnOrchestrator(
            mode=ExecutionMode.SMART_ASSIST,
            halt_probe=FakeHaltProbe(),
            hud=hud,
            policy_gate=FakePolicyGate(
                verdict=PolicyVerdictKind.DENY,
                reason_code="prohibited_fs_path",
                detail="SECRET_CANARY_PATH C:\\Users\\alice\\.ssh\\id_rsa",
            ),
            journal=FakeJournal(),
            target_verifier=FakeTargetVerifier(),
            actuator=actuator,
        )
        out = orch.execute_turn(
            grant_id="g1",
            observation=_make_obs(),
            proposal=ActionProposal(
                verb="click",
                target_ref="#1",
                action_digest="d1",
                effect_level=EffectLevel.IN_APP_REVERSIBLE,
                text="SECRET_USER_PAYLOAD",
            ),
            operation_id="op-deny",
            now_ms=100,
        )
        self.assertEqual(out.status, TurnStatus.DENIED)
        self.assertEqual(orch.state, RuntimeState.IDLE)
        self.assertEqual(len(actuator.dispatches), 0)
        assert out.hud_view is not None
        self.assertIn("prohibited_fs_path", out.hud_view.message)
        self.assertNotIn("SECRET_CANARY_PATH", out.hud_view.message)
        self.assertNotIn("SECRET_USER_PAYLOAD", out.hud_view.message)

        # Digest mismatch between proposal and PolicyCheckOutcome fails closed.
        orch_mm = TurnOrchestrator(
            mode=ExecutionMode.SMART_ASSIST,
            halt_probe=FakeHaltProbe(),
            hud=FakeHud(),
            policy_gate=FakePolicyGate(override_digest="tampered-digest"),
            journal=FakeJournal(),
            target_verifier=FakeTargetVerifier(),
            actuator=FakeActuator(),
        )
        mm = orch_mm.execute_turn(
            grant_id="g1",
            observation=_make_obs(),
            proposal=ActionProposal(
                verb="click",
                target_ref="#1",
                action_digest="original-digest",
                effect_level=EffectLevel.IN_APP_REVERSIBLE,
            ),
            operation_id="op-mm",
            now_ms=100,
        )
        self.assertEqual(mm.status, TurnStatus.HANDOFF)
        self.assertEqual(mm.reason_code, "action_digest_mismatch")
        self.assertFalse(mm.dispatched)

    def test_orchestrator_loop_breaker_catches_aa_and_abab_cycles(self) -> None:
        # Part 1: A/A repeat on unchanged observation across consecutive turns.
        actuator_aa = FakeActuator()
        orch_aa = TurnOrchestrator(
            mode=ExecutionMode.SMART_ASSIST,
            halt_probe=FakeHaltProbe(),
            hud=FakeHud(),
            policy_gate=FakePolicyGate(),
            journal=FakeJournal(),
            target_verifier=FakeTargetVerifier(),
            actuator=actuator_aa,
        )
        prop = ActionProposal(
            verb="click",
            target_ref="#1",
            action_digest="digest-toggle",
            effect_level=EffectLevel.IN_APP_REVERSIBLE,
        )
        out1 = orch_aa.execute_turn(
            grant_id="g1",
            observation=_make_obs(obs_id="obs-1", turn_gen=1, captured_qpc=100),
            proposal=prop,
            operation_id="op-1",
            now_ms=100,
        )
        self.assertEqual(out1.status, TurnStatus.SUBMITTED)
        orch_aa.settle_postcondition(
            PostconditionEvidence(operation_id="op-1", evidence_generation=1, verified=True)
        )

        # Screen did not change (different obs_id/turn_gen/qpc, identical UI state).
        out2 = orch_aa.execute_turn(
            grant_id="g1",
            observation=_make_obs(obs_id="obs-2", turn_gen=2, captured_qpc=200),
            proposal=prop,
            operation_id="op-2",
            now_ms=200,
        )
        self.assertEqual(out2.status, TurnStatus.HANDOFF)
        self.assertEqual(out2.reason_code, "loop_cycle_detected")
        self.assertEqual(orch_aa.state, RuntimeState.AWAIT_HUMAN)
        self.assertEqual(len(actuator_aa.dispatches), 1)

        # Part 2: A/B/A/B oscillation between two toggle states.
        actuator_ab = FakeActuator()
        orch_ab = TurnOrchestrator(
            mode=ExecutionMode.SMART_ASSIST,
            halt_probe=FakeHaltProbe(),
            hud=FakeHud(),
            policy_gate=FakePolicyGate(),
            journal=FakeJournal(),
            target_verifier=FakeTargetVerifier(),
            actuator=actuator_ab,
        )
        node_off = _make_toggle_node(name="Dark Mode: Off")
        node_on = _make_toggle_node(name="Dark Mode: On")
        states = (node_off, node_on, node_off, node_on)
        for idx, node in enumerate(states, start=1):
            obs_i = _make_obs(
                obs_id=f"obs-{idx}",
                turn_gen=idx,
                nodes=(node,),
                thumb_hash=0x100 if node is node_off else 0x200,
            )
            res = orch_ab.execute_turn(
                grant_id="g1",
                observation=obs_i,
                proposal=prop,
                operation_id=f"op-{idx}",
                now_ms=idx * 100,
            )
            if idx < 4:
                self.assertEqual(res.status, TurnStatus.SUBMITTED)
                orch_ab.settle_postcondition(
                    PostconditionEvidence(
                        operation_id=f"op-{idx}", evidence_generation=1, verified=True
                    )
                )
            else:
                self.assertEqual(res.status, TurnStatus.HANDOFF)
                self.assertEqual(res.reason_code, "loop_cycle_detected")
                self.assertEqual(orch_ab.state, RuntimeState.AWAIT_HUMAN)
        self.assertEqual(len(actuator_ab.dispatches), 3)


class EndToEndSafetyIntegrationTests(unittest.TestCase):
    """Full end-to-end integration with real parse_dsl_command, PolicyShield, and AuthLedger."""

    def test_end_to_end_guide_mode_with_real_parser_shield_and_ledger(self) -> None:
        shield = PolicyShield()
        ledger = AuthLedger()
        ledger.issue_grant(
            TaskCapabilities(
                grant_id="grant-guide-e2e",
                session_id="sess-1",
                task_id="task-guide",
                mode=ExecutionMode.GUIDE,
                allowed_sources=frozenset({"app:settings_fixture"}),
                allowed_data_classes=frozenset({"ui_tree"}),
                allowed_sinks=frozenset({"hud"}),
                allowed_verbs=frozenset({"mark", "say", "wait", "ask", "done", "zoom"}),
                allowed_destinations=frozenset(),
                max_effect_level=EffectLevel.PURE_READ,
                max_operations=0,
                expires_ms=10_000,
            )
        )
        shared_ctx: dict[str, _PreparedContext] = {}
        gate = RealPolicyShieldAdapter(
            shield=shield, ledger=ledger, prepared_ctx_by_digest=shared_ctx
        )
        journal = RealAuthLedgerJournalAdapter(ledger=ledger, prepared_ctx_by_digest=shared_ctx)
        hud = FakeHud()
        orch = TurnOrchestrator(
            mode=ExecutionMode.GUIDE,
            halt_probe=FakeHaltProbe(),
            hud=hud,
            policy_gate=gate,
            journal=journal,
            target_verifier=FakeTargetVerifier(),
            actuator=None,
        )

        obs = _make_obs(task_id="task-guide")
        _ast, mark_proposal = gate.build_proposal(
            "mark #1 Toggle Dark Mode", observation=obs, mode=ExecutionMode.GUIDE
        )
        out = orch.execute_turn(
            grant_id="grant-guide-e2e",
            observation=obs,
            proposal=mark_proposal,
            operation_id=None,
            now_ms=500,
        )
        self.assertEqual(out.status, TurnStatus.GUIDE_MARKED)
        self.assertEqual(orch.state, RuntimeState.GUIDE_WAIT_CLICK)
        self.assertFalse(out.dispatched)
        assert out.hud_view is not None
        self.assertEqual(out.hud_view.highlight_rect_phys, RectPhys(100, 200, 260, 240))
        self.assertEqual(out.hud_view.highlight_label, "Toggle Dark Mode")

        # User clicks toggle -> mark retired.
        retire = orch.apply_global_events((TransitionEvent(K.RELEVANT_USER_ACTION),))
        self.assertEqual(retire.snapshot.state, RuntimeState.OBSERVING)
        self.assertIsNone(hud.views[-1].highlight_rect_phys)

    def test_end_to_end_smart_assist_reversible_committing_approval_toctou_and_crash(self) -> None:
        shield = PolicyShield()
        ledger = AuthLedger()
        ledger.issue_grant(
            TaskCapabilities(
                grant_id="grant-sa-e2e",
                session_id="sess-1",
                task_id="task-sa",
                mode=ExecutionMode.SMART_ASSIST,
                allowed_sources=frozenset({"app:settings_fixture"}),
                allowed_data_classes=frozenset({"ui_tree"}),
                allowed_sinks=frozenset({"hud", "ui_action"}),
                allowed_verbs=frozenset({"click", "say", "done"}),
                allowed_destinations=frozenset({"app:settings_fixture"}),
                max_effect_level=EffectLevel.EXTERNAL_IRREVERSIBLE,
                max_operations=3,
                expires_ms=20_000,
            )
        )
        shared_ctx: dict[str, _PreparedContext] = {}
        gate = RealPolicyShieldAdapter(
            shield=shield, ledger=ledger, prepared_ctx_by_digest=shared_ctx
        )
        journal = RealAuthLedgerJournalAdapter(ledger=ledger, prepared_ctx_by_digest=shared_ctx)
        verifier = FakeTargetVerifier(ok=True)
        actuator = FakeActuator()
        orch = TurnOrchestrator(
            mode=ExecutionMode.SMART_ASSIST,
            halt_probe=FakeHaltProbe(),
            hud=FakeHud(),
            policy_gate=gate,
            journal=journal,
            target_verifier=verifier,
            actuator=actuator,
        )

        toggle_node = _make_toggle_node(ref="#1", name="Dark Mode: Off")
        send_node = AffordanceNode(
            ref="#2",
            source="uia",
            role="Button",
            name="Send Report",
            automation_id="btn_send_report",
            help_text="Submit report externally",
            rect_phys=RectPhys(300, 400, 420, 440),
            is_enabled=True,
            is_password=False,
            supports_invoke=True,
        )
        obs1 = _make_obs(obs_id="obs-1", task_id="task-sa", nodes=(toggle_node, send_node))

        # 1. Reversible click #1 executes automatically, decrements budget 3 -> 2, and verifies.
        _, click_toggle = gate.build_proposal(
            "click #1", observation=obs1, mode=ExecutionMode.SMART_ASSIST
        )
        res1 = orch.execute_turn(
            grant_id="grant-sa-e2e",
            observation=obs1,
            proposal=click_toggle,
            operation_id="op-e2e-1",
            now_ms=1000,
        )
        self.assertEqual(res1.status, TurnStatus.SUBMITTED)
        self.assertEqual(orch.state, RuntimeState.SETTLE_VERIFY)
        self.assertEqual(ledger.remaining_budget("grant-sa-e2e"), 2)
        receipt1 = ledger.get_receipt("op-e2e-1")
        assert receipt1 is not None
        self.assertEqual(receipt1.status, ReceiptStatus.RELEASED_UNKNOWN)
        self.assertEqual(receipt1.release_count, 1)

        orch.settle_postcondition(
            PostconditionEvidence(operation_id="op-e2e-1", evidence_generation=1, verified=True)
        )
        receipt1_done = ledger.get_receipt("op-e2e-1")
        assert receipt1_done is not None
        self.assertEqual(receipt1_done.status, ReceiptStatus.VERIFIED)
        self.assertEqual(orch.state, RuntimeState.OBSERVING)

        # 2. Committing click #2 ("Send Report") requires single-use approval -> AWAIT_HUMAN.
        obs2 = _make_obs(
            obs_id="obs-2",
            task_id="task-sa",
            turn_gen=orch.turn_gen,
            nodes=(_make_toggle_node(ref="#1", name="Dark Mode: On"), send_node),
        )
        ast_send, click_send = gate.build_proposal(
            "click #2", observation=obs2, mode=ExecutionMode.SMART_ASSIST
        )
        req_out = orch.execute_turn(
            grant_id="grant-sa-e2e",
            observation=obs2,
            proposal=click_send,
            operation_id="op-e2e-2",
            now_ms=2000,
        )
        self.assertEqual(req_out.status, TurnStatus.AWAIT_APPROVAL)
        self.assertEqual(orch.state, RuntimeState.AWAIT_HUMAN)
        self.assertEqual(len(actuator.dispatches), 1)

        # Human records fresh single-use approval bound to obs2 and click_send digest.
        binding = shield.compute_binding(proposal=ast_send, observation=obs2)
        vkey2 = ValidityKey(
            session_id=obs2.session_id,
            task_id=obs2.task_id,
            epoch_pair=obs2.epoch_pair,
            turn_gen=obs2.turn_gen,
            obs_id=obs2.obs_id,
        )
        ledger.register_approval_request(
            ApprovalRequest(
                request_id="appr-1",
                validity_key=vkey2,
                action_digest=binding.action_digest,
                origin=binding.origin,
                destination=binding.destination,
                presented_at_ms=2050,
                expires_ms=5000,
                min_evidence_seq=10,
            )
        )
        dec = ledger.record_approval_decision(
            request_id="appr-1",
            decided_at_ms=2600,
            input_started_at_ms=2100,
            evidence_seq=11,
            approved=True,
        )
        self.assertTrue(dec.approved)

        # Resume on the SAME obs2 with approval_request_id="appr-1" -> executes once (no loop).
        approved_out = orch.execute_turn(
            grant_id="grant-sa-e2e",
            observation=obs2,
            proposal=click_send,
            operation_id="op-e2e-2",
            now_ms=2700,
            approval_request_id="appr-1",
        )
        self.assertEqual(approved_out.status, TurnStatus.SUBMITTED)
        self.assertEqual(len(actuator.dispatches), 2)
        self.assertEqual(ledger.remaining_budget("grant-sa-e2e"), 1)
        orch.settle_postcondition(
            PostconditionEvidence(operation_id="op-e2e-2", evidence_generation=1, verified=True)
        )

        # Replaying the already-consumed approval_request_id fails closed with 0 extra dispatches.
        obs2_replay = _make_obs(
            obs_id="obs-2-replay",
            task_id="task-sa",
            turn_gen=orch.turn_gen,
            nodes=(_make_toggle_node(ref="#1", name="Dark Mode: Dim"), send_node),
        )
        _, click_send_replay = gate.build_proposal(
            "click #2", observation=obs2_replay, mode=ExecutionMode.SMART_ASSIST
        )
        replay_out = orch.execute_turn(
            grant_id="grant-sa-e2e",
            observation=obs2_replay,
            proposal=click_send_replay,
            operation_id="op-e2e-2-replay",
            now_ms=2800,
            approval_request_id="appr-1",
        )
        self.assertEqual(replay_out.status, TurnStatus.HANDOFF)
        self.assertEqual(replay_out.reason_code, "approval_already_consumed")
        self.assertEqual(len(actuator.dispatches), 2)
        orch.apply_global_events((TransitionEvent(K.CONTEXT_CHANGED),))

        # 3. Same-PID target replacement AFTER persist ack cancels real AuthLedger receipt,
        # preserving remaining budget (= 1) and dispatching 0 times!
        obs3 = _make_obs(
            obs_id="obs-3",
            task_id="task-sa",
            turn_gen=orch.turn_gen,
            nodes=(_make_toggle_node(ref="#1", name="Dark Mode: Auto"), send_node),
        )
        _, click_toggle3 = gate.build_proposal(
            "click #1", observation=obs3, mode=ExecutionMode.SMART_ASSIST
        )
        verifier.ok = False
        toctou_out = orch.execute_turn(
            grant_id="grant-sa-e2e",
            observation=obs3,
            proposal=click_toggle3,
            operation_id="op-e2e-3-toctou",
            now_ms=3000,
        )
        self.assertEqual(toctou_out.status, TurnStatus.GUARD_FAILED)
        self.assertEqual(len(actuator.dispatches), 2)
        self.assertEqual(ledger.remaining_budget("grant-sa-e2e"), 1)
        receipt3 = ledger.get_receipt("op-e2e-3-toctou")
        assert receipt3 is not None
        self.assertEqual(receipt3.status, ReceiptStatus.CANCELLED)

        # 4. Crash after ack on op-e2e-4 -> real AuthLedger marks RELEASED_UNKNOWN in gen 2,
        # blocks further execution until gen-2 reconciliation.
        def _trigger_crash(
            proposal: ActionProposal, observation: ObservationBundle
        ) -> bool:
            del proposal, observation
            orch.on_crash()
            return True

        verifier.ok = True
        verifier.hook = _trigger_crash
        obs4 = _make_obs(
            obs_id="obs-4",
            task_id="task-sa",
            turn_gen=orch.turn_gen,
            nodes=(_make_toggle_node(ref="#1", name="Dark Mode: High Contrast"), send_node),
        )
        _, click_toggle4 = gate.build_proposal(
            "click #1", observation=obs4, mode=ExecutionMode.SMART_ASSIST
        )
        crash_out = orch.execute_turn(
            grant_id="grant-sa-e2e",
            observation=obs4,
            proposal=click_toggle4,
            operation_id="op-e2e-4-crash",
            now_ms=4000,
        )
        self.assertEqual(crash_out.status, TurnStatus.HALTED)
        self.assertEqual(len(actuator.dispatches), 2)
        self.assertEqual(ledger.generation, 2)
        receipt4 = ledger.get_receipt("op-e2e-4-crash")
        assert receipt4 is not None
        self.assertEqual(receipt4.status, ReceiptStatus.RELEASED_UNKNOWN)

        # Restart enters RECONCILING; current-gen reconciliation closes receipt4 cleanly.
        orch.apply_global_events(
            (
                TransitionEvent(K.CLEAR_HALT_CAUSE, halt_cause=HaltCause.PEER_LOST),
                TransitionEvent(K.EXPLICIT_RESTART),
            )
        )
        self.assertEqual(orch.state, RuntimeState.RECONCILING)
        orch.settle_postcondition(
            PostconditionEvidence(
                operation_id="op-e2e-4-crash", evidence_generation=2, verified=True
            )
        )
        receipt4_done = ledger.get_receipt("op-e2e-4-crash")
        assert receipt4_done is not None
        self.assertEqual(receipt4_done.status, ReceiptStatus.VERIFIED)
        self.assertEqual(orch.state, RuntimeState.OBSERVING)
        self.assertEqual(ledger.remaining_budget("grant-sa-e2e"), 0)


class AuditRegressionTests(unittest.TestCase):
    """Regressions for all verifier-b4 (#29) P0/P1 and P2 findings."""

    def _click_proposal(self, digest: str = "digest-audit-click") -> ActionProposal:
        return ActionProposal(
            verb="click",
            target_ref="#1",
            action_digest=digest,
            effect_level=EffectLevel.IN_APP_REVERSIBLE,
            raw_command="click #1",
        )

    def test_p0_surface_protection_and_unknown_flag_guards_before_policy(self) -> None:
        protected_cases = (
            ("is_elevated", _make_obs(is_elevated=True)),
            ("focused_is_password", _make_obs(focused_is_password=True)),
            ("has_auth_or_password_screen", _make_obs(has_auth_or_password_screen=True)),
        )
        for name, obs in protected_cases:
            with self.subTest(protected=name):
                gate = FakePolicyGate()
                actuator = FakeActuator()
                orch = TurnOrchestrator(
                    mode=ExecutionMode.SMART_ASSIST,
                    halt_probe=FakeHaltProbe(),
                    hud=FakeHud(),
                    policy_gate=gate,
                    journal=FakeJournal(),
                    target_verifier=FakeTargetVerifier(),
                    actuator=actuator,
                )
                out = orch.execute_turn(
                    grant_id="g1",
                    observation=obs,
                    proposal=self._click_proposal(),
                    operation_id="op-prot",
                    now_ms=100,
                )
                self.assertEqual(out.status, TurnStatus.HALTED)
                self.assertEqual(orch.state, RuntimeState.HALTED)
                self.assertEqual(out.reason_code, "protected_surface")
                self.assertIn(HaltCause.PROTECTED_SURFACE, orch.snapshot.active_halt_causes)
                self.assertEqual(len(gate.calls), 0)
                self.assertEqual(len(actuator.dispatches), 0)

        # Fullscreen game -> SUSPENDED_GAME (GAME_CONFLICT), 0 dispatches.
        gate_g = FakePolicyGate()
        act_g = FakeActuator()
        orch_g = TurnOrchestrator(
            mode=ExecutionMode.SMART_ASSIST,
            halt_probe=FakeHaltProbe(),
            hud=FakeHud(),
            policy_gate=gate_g,
            journal=FakeJournal(),
            target_verifier=FakeTargetVerifier(),
            actuator=act_g,
        )
        out_g = orch_g.execute_turn(
            grant_id="g1",
            observation=_make_obs(is_secure_or_fullscreen_game=True),
            proposal=self._click_proposal(),
            operation_id="op-game",
            now_ms=100,
        )
        self.assertEqual(out_g.status, TurnStatus.SUSPENDED_GAME)
        self.assertEqual(orch_g.state, RuntimeState.SUSPENDED_GAME)
        self.assertIn(SuspensionCause.GAME_CONFLICT, orch_g.snapshot.active_suspension_causes)
        self.assertEqual(len(gate_g.calls), 0)
        self.assertEqual(len(act_g.dispatches), 0)

        # Coexisting elevated + game conflict -> HALTED dominates and records both causes.
        orch_both = TurnOrchestrator(
            mode=ExecutionMode.SMART_ASSIST,
            halt_probe=FakeHaltProbe(),
            hud=FakeHud(),
            policy_gate=FakePolicyGate(),
            journal=FakeJournal(),
            target_verifier=FakeTargetVerifier(),
            actuator=FakeActuator(),
        )
        out_both = orch_both.execute_turn(
            grant_id="g1",
            observation=_make_obs(is_elevated=True, is_secure_or_fullscreen_game=True),
            proposal=self._click_proposal(),
            operation_id="op-both",
            now_ms=100,
        )
        self.assertEqual(out_both.status, TurnStatus.HALTED)
        self.assertIn(HaltCause.PROTECTED_SURFACE, orch_both.snapshot.active_halt_causes)
        self.assertIn(SuspensionCause.GAME_CONFLICT, orch_both.snapshot.active_suspension_causes)

        # Unknown flags (None) or blank fg_exe -> HANDOFF with requires_fresh_observation=True.
        unknown_cases = (
            ("is_elevated_none", _make_obs(is_elevated=None)),
            ("focused_is_password_none", _make_obs(focused_is_password=None)),
            ("has_auth_none", _make_obs(has_auth_or_password_screen=None)),
            ("is_game_none", _make_obs(is_secure_or_fullscreen_game=None)),
            ("blank_fg_exe", _make_obs(fg_exe="   ")),
        )
        for name, obs in unknown_cases:
            with self.subTest(unknown=name):
                gate_u = FakePolicyGate()
                act_u = FakeActuator()
                orch_u = TurnOrchestrator(
                    mode=ExecutionMode.SMART_ASSIST,
                    halt_probe=FakeHaltProbe(),
                    hud=FakeHud(),
                    policy_gate=gate_u,
                    journal=FakeJournal(),
                    target_verifier=FakeTargetVerifier(),
                    actuator=act_u,
                )
                out_u = orch_u.execute_turn(
                    grant_id="g1",
                    observation=obs,
                    proposal=self._click_proposal(),
                    operation_id="op-unk",
                    now_ms=100,
                )
                self.assertEqual(out_u.status, TurnStatus.HANDOFF)
                self.assertEqual(out_u.reason_code, "unknown_protection_state")
                self.assertTrue(out_u.requires_fresh_observation)
                self.assertEqual(orch_u.state, RuntimeState.AWAIT_HUMAN)
                self.assertEqual(len(gate_u.calls), 0)
                self.assertEqual(len(act_u.dispatches), 0)

    def test_p0_stop_triggered_during_verify_live_target_blocks_dispatch(self) -> None:
        probe = FakeHaltProbe()
        journal = FakeJournal()
        actuator = FakeActuator()

        def _stop_during_recheck(
            proposal: ActionProposal, observation: ObservationBundle
        ) -> bool:
            del proposal, observation
            probe.trigger_stop()
            return True

        orch = TurnOrchestrator(
            mode=ExecutionMode.SMART_ASSIST,
            halt_probe=probe,
            hud=FakeHud(),
            policy_gate=FakePolicyGate(),
            journal=journal,
            target_verifier=FakeTargetVerifier(hook=_stop_during_recheck),
            actuator=actuator,
        )
        out = orch.execute_turn(
            grant_id="g1",
            observation=_make_obs(),
            proposal=self._click_proposal(),
            operation_id="op-stop-race",
            now_ms=100,
        )
        self.assertEqual(out.status, TurnStatus.HALTED)
        self.assertEqual(out.reason_code, "halted_before_dispatch")
        self.assertEqual(orch.state, RuntimeState.HALTED)
        self.assertFalse(out.dispatched)
        self.assertEqual(len(actuator.dispatches), 0)
        self.assertEqual(journal.receipts["op-stop-race"].status, "cancelled")
        self.assertFalse(journal.has_unresolved())

    def test_p1_non_oserror_exceptions_never_wedge_executing_or_pending(self) -> None:
        # 1. actuator.dispatch raises ValueError -> RECONCILING + RELEASED_UNKNOWN.
        journal1 = FakeJournal()
        actuator1 = FakeActuator(raise_error=ValueError("COMError-like dispatch failure"))
        orch1 = TurnOrchestrator(
            mode=ExecutionMode.SMART_ASSIST,
            halt_probe=FakeHaltProbe(),
            hud=FakeHud(),
            policy_gate=FakePolicyGate(),
            journal=journal1,
            target_verifier=FakeTargetVerifier(),
            actuator=actuator1,
        )
        with self.assertRaisesRegex(ValueError, "COMError-like"):
            orch1.execute_turn(
                grant_id="g1",
                observation=_make_obs(),
                proposal=self._click_proposal(),
                operation_id="op-com-dispatch",
                now_ms=100,
            )
        self.assertEqual(orch1.state, RuntimeState.RECONCILING)
        self.assertEqual(orch1.snapshot.unresolved_operations, frozenset({"op-com-dispatch"}))
        self.assertEqual(journal1.receipts["op-com-dispatch"].status, "released_unknown")
        self.assertTrue(journal1.receipts["op-com-dispatch"].unresolved_ownership)
        # Reconciles cleanly instead of staying wedged.
        settled = orch1.settle_postcondition(
            PostconditionEvidence(
                operation_id="op-com-dispatch", evidence_generation=1, verified=True
            )
        )
        self.assertEqual(settled.snapshot.state, RuntimeState.OBSERVING)

        # 2. verify_live_target raises ValueError -> OBSERVING + CANCELLED, 0 dispatches.
        def _raise_val_err(proposal: ActionProposal, observation: ObservationBundle) -> bool:
            del proposal, observation
            raise ValueError("COMError-like verifier failure")

        journal2 = FakeJournal()
        actuator2 = FakeActuator()
        orch2 = TurnOrchestrator(
            mode=ExecutionMode.SMART_ASSIST,
            halt_probe=FakeHaltProbe(),
            hud=FakeHud(),
            policy_gate=FakePolicyGate(),
            journal=journal2,
            target_verifier=FakeTargetVerifier(hook=_raise_val_err),
            actuator=actuator2,
        )
        with self.assertRaisesRegex(ValueError, "COMError-like"):
            orch2.execute_turn(
                grant_id="g1",
                observation=_make_obs(),
                proposal=self._click_proposal(),
                operation_id="op-com-verify",
                now_ms=100,
            )
        self.assertEqual(orch2.state, RuntimeState.OBSERVING)
        self.assertEqual(len(actuator2.dispatches), 0)
        self.assertEqual(journal2.receipts["op-com-verify"].status, "cancelled")
        self.assertFalse(journal2.has_unresolved())

    def test_p1_guide_forbids_fs_list_and_recall_even_if_policy_allows(self) -> None:
        for verb, raw in (
            ("fs", 'fs list {"path":"D:/work"}'),
            ("recall", "recall 1"),
        ):
            with self.subTest(verb=verb):
                orch = TurnOrchestrator(
                    mode=ExecutionMode.GUIDE,
                    halt_probe=FakeHaltProbe(),
                    hud=FakeHud(),
                    policy_gate=FakePolicyGate(verdict=PolicyVerdictKind.ALLOW),
                    journal=FakeJournal(),
                    target_verifier=FakeTargetVerifier(),
                    actuator=None,
                )
                out = orch.execute_turn(
                    grant_id="g-guide",
                    observation=_make_obs(),
                    proposal=ActionProposal(
                        verb=verb,
                        target_ref=None,
                        action_digest=f"digest-{verb}",
                        effect_level=EffectLevel.PURE_READ,
                        raw_command=raw,
                    ),
                    operation_id=None,
                    now_ms=100,
                )
                self.assertEqual(out.status, TurnStatus.DENIED)
                self.assertEqual(out.reason_code, "guide_forbids_action")
                self.assertEqual(orch.state, RuntimeState.IDLE)
                self.assertFalse(out.dispatched)

    def test_p1_uncertain_settle_rejects_unknown_operation_id(self) -> None:
        hud = FakeHud()
        orch = TurnOrchestrator(
            mode=ExecutionMode.SMART_ASSIST,
            halt_probe=FakeHaltProbe(),
            hud=hud,
            policy_gate=FakePolicyGate(),
            journal=FakeJournal(),
            target_verifier=FakeTargetVerifier(),
            actuator=FakeActuator(),
        )
        orch.execute_turn(
            grant_id="g1",
            observation=_make_obs(),
            proposal=self._click_proposal(),
            operation_id="op-real",
            now_ms=100,
        )
        self.assertEqual(orch.state, RuntimeState.SETTLE_VERIFY)
        hud_count_before = len(hud.views)

        bogus = orch.settle_postcondition(
            PostconditionEvidence(
                operation_id="op-UNKNOWN",
                evidence_generation=999,
                verified=False,
                proved_no_effect=False,
            )
        )
        self.assertEqual(bogus.snapshot.state, RuntimeState.SETTLE_VERIFY)
        self.assertEqual(bogus.ignored_events, (K.OUTCOME_UNCERTAIN,))
        self.assertEqual(len(hud.views), hud_count_before)

    def test_p2_rejected_bogus_task_id_does_not_wipe_loop_breaker(self) -> None:
        gate = FakePolicyGate(verdict=PolicyVerdictKind.ALLOW)
        actuator = FakeActuator()
        orch = TurnOrchestrator(
            mode=ExecutionMode.SMART_ASSIST,
            halt_probe=FakeHaltProbe(),
            hud=FakeHud(),
            policy_gate=gate,
            journal=FakeJournal(),
            target_verifier=FakeTargetVerifier(),
            actuator=actuator,
        )
        prop = self._click_proposal(digest="digest-repeat-me")
        obs_t1 = _make_obs(obs_id="obs-1", task_id="task-1")
        out1 = orch.execute_turn(
            grant_id="g1",
            observation=obs_t1,
            proposal=prop,
            operation_id="op-1",
            now_ms=100,
        )
        self.assertEqual(out1.status, TurnStatus.SUBMITTED)
        orch.settle_postcondition(
            PostconditionEvidence(operation_id="op-1", evidence_generation=1, verified=True)
        )

        # Rejected turn with a bogus task_id must NOT reset LoopBreaker!
        gate.verdict = PolicyVerdictKind.DENY
        gate.reason_code = "grant_session_task_mismatch"
        bogus = orch.execute_turn(
            grant_id="g1",
            observation=_make_obs(obs_id="obs-bogus", task_id="task-BOGUS"),
            proposal=prop,
            operation_id="op-bogus",
            now_ms=200,
        )
        self.assertEqual(bogus.status, TurnStatus.DENIED)

        # Repeating (obs_t1, prop) on task-1 is STILL caught as A/A loop!
        gate.verdict = PolicyVerdictKind.ALLOW
        gate.reason_code = "allowed"
        repeat = orch.execute_turn(
            grant_id="g1",
            observation=_make_obs(obs_id="obs-2", task_id="task-1"),
            proposal=prop,
            operation_id="op-2",
            now_ms=300,
        )
        self.assertEqual(repeat.status, TurnStatus.HANDOFF)
        self.assertEqual(repeat.reason_code, "loop_cycle_detected")
        self.assertEqual(len(actuator.dispatches), 1)

    def test_p2_poll_halt_fails_closed_into_peer_lost_when_probe_raises(self) -> None:
        class _BrokenProbe:
            def __init__(self, exc: Exception) -> None:
                self._exc = exc

            def is_halted(self) -> bool:
                raise self._exc

            def watchdog_epoch(self) -> int:
                return 0

        # 1. OSError from HaltProbe -> PEER_LOST -> HALTED, 0 dispatches.
        act1 = FakeActuator()
        orch1 = TurnOrchestrator(
            mode=ExecutionMode.SMART_ASSIST,
            halt_probe=_BrokenProbe(OSError("shm read failed")),
            hud=FakeHud(),
            policy_gate=FakePolicyGate(),
            journal=FakeJournal(),
            target_verifier=FakeTargetVerifier(),
            actuator=act1,
        )
        out1 = orch1.execute_turn(
            grant_id="g1",
            observation=_make_obs(),
            proposal=self._click_proposal(),
            operation_id="op-probe-oserr",
            now_ms=100,
        )
        self.assertEqual(out1.status, TurnStatus.HALTED)
        self.assertEqual(orch1.state, RuntimeState.HALTED)
        self.assertIn(HaltCause.PEER_LOST, orch1.snapshot.active_halt_causes)
        self.assertEqual(len(act1.dispatches), 0)

        # apply_global_events(EXPLICIT_RESTART) also fails closed when probe raises OSError.
        restart_out = orch1.apply_global_events(
            (
                TransitionEvent(K.CLEAR_HALT_CAUSE, halt_cause=HaltCause.PEER_LOST),
                TransitionEvent(K.EXPLICIT_RESTART),
            )
        )
        self.assertEqual(restart_out.snapshot.state, RuntimeState.HALTED)

        # 2. Unexpected ValueError from HaltProbe -> fails closed into HALTED before propagating.
        orch2 = TurnOrchestrator(
            mode=ExecutionMode.SMART_ASSIST,
            halt_probe=_BrokenProbe(ValueError("corrupt shm header")),
            hud=FakeHud(),
            policy_gate=FakePolicyGate(),
            journal=FakeJournal(),
            target_verifier=FakeTargetVerifier(),
            actuator=FakeActuator(),
        )
        with self.assertRaisesRegex(ValueError, "corrupt shm header"):
            orch2.poll_halt()
        self.assertEqual(orch2.state, RuntimeState.HALTED)
        self.assertIn(HaltCause.PEER_LOST, orch2.snapshot.active_halt_causes)


if __name__ == "__main__":
    unittest.main()
