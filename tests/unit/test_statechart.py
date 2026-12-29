"""Synthetic offline unit tests for kaya.core.statechart (AC-11, T1/T5)."""

from __future__ import annotations

import unittest
from itertools import permutations

from kaya.core.schemas import ExecutionMode, RuntimeState
from kaya.core.statechart import (
    HaltCause,
    OrchestratorStatechart,
    SuspensionCause,
    TransitionEvent,
    TransitionEventKind,
)

K = TransitionEventKind


def _drive_to_state(
    target: RuntimeState, *, mode: ExecutionMode = ExecutionMode.SMART_ASSIST
) -> OrchestratorStatechart:
    sc = OrchestratorStatechart(mode=mode)
    if target is RuntimeState.IDLE:
        return sc
    if target is RuntimeState.LISTENING:
        sc.step(TransitionEvent(K.PTT_START, ptt_permitted=True))
        return sc
    if target is RuntimeState.HALTED:
        sc.step(TransitionEvent(K.STOP))
        return sc
    if target is RuntimeState.SUSPENDED_GAME:
        sc.step(TransitionEvent(K.GAME_CONFLICT))
        return sc

    sc.step(TransitionEvent(K.SCOPED_TEXT_REQUEST))
    if target is RuntimeState.OBSERVING:
        return sc
    if target is RuntimeState.FAST_JIT:
        sc.step(TransitionEvent(K.FAST_JIT_AVAILABLE))
        return sc
    if target is RuntimeState.SYS1_INFER:
        sc.step(TransitionEvent(K.MODEL_NEEDED))
        return sc

    sc.step(TransitionEvent(K.DETERMINISTIC_CANDIDATE))
    if target is RuntimeState.POLICY_CHECK:
        return sc
    if target is RuntimeState.GUIDE_WAIT_CLICK:
        sc.step(TransitionEvent(K.GUIDE_MARK_READY))
        return sc
    if target is RuntimeState.AWAIT_HUMAN:
        sc.step(TransitionEvent(K.CONFIRM_OR_CLARIFY))
        return sc

    sc.step(TransitionEvent(K.EFFECT_PERMIT_ISSUED))
    if target is RuntimeState.EXECUTING:
        return sc
    if target is RuntimeState.RECONCILING:
        sc.step(TransitionEvent(K.EFFECT_PARTIAL_OR_UNKNOWN, operation_id="op-1"))
        return sc

    sc.step(TransitionEvent(K.EFFECT_SUBMITTED, operation_id="op-1"))
    if target is RuntimeState.SETTLE_VERIFY:
        return sc
    if target is RuntimeState.SYS2_RECOVER:
        sc.step(TransitionEvent(K.PROVED_NO_EFFECT, operation_id="op-1"))
        return sc
    raise AssertionError(f"Unhandled target state: {target}")


class StatechartTests(unittest.TestCase):
    def test_global_stop_preempts_every_state_and_all_24_tied_orders(self) -> None:
        for state in RuntimeState:
            with self.subTest(state=state):
                sc = _drive_to_state(state)
                self.assertEqual(sc.snapshot.state, state)
                out = sc.step(TransitionEvent(K.STOP))
                self.assertEqual(out.snapshot.state, RuntimeState.HALTED)
                self.assertTrue(out.effects.revoke_permits)
                self.assertTrue(out.effects.cancel_approvals)
                self.assertTrue(out.effects.stop_acquisition)
                self.assertIn(HaltCause.STOP, out.snapshot.active_halt_causes)

        # Tied simultaneous batch: P1 STOP dominates P2 GAME_CONFLICT, P3 PTT, and P4 local emit.
        tied = (
            TransitionEvent(K.EFFECT_PERMIT_ISSUED),
            TransitionEvent(K.PTT_START, ptt_permitted=True),
            TransitionEvent(K.GAME_CONFLICT),
            TransitionEvent(K.STOP),
        )
        for order in permutations(tied):
            sc = _drive_to_state(RuntimeState.POLICY_CHECK)
            out = sc.step_batch(order)
            self.assertEqual(out.snapshot.state, RuntimeState.HALTED)
            self.assertIn(HaltCause.STOP, out.snapshot.active_halt_causes)
            self.assertIn(SuspensionCause.GAME_CONFLICT, out.snapshot.active_suspension_causes)
            self.assertIn(K.EFFECT_PERMIT_ISSUED, out.ignored_events)
            self.assertIn(K.PTT_START, out.ignored_events)

    def test_guide_mode_cannot_enter_executing(self) -> None:
        sc = _drive_to_state(RuntimeState.POLICY_CHECK, mode=ExecutionMode.GUIDE)
        out = sc.step(TransitionEvent(K.EFFECT_PERMIT_ISSUED))
        self.assertEqual(out.snapshot.state, RuntimeState.POLICY_CHECK)
        self.assertEqual(out.ignored_events, (K.EFFECT_PERMIT_ISSUED,))

        mark = sc.step(TransitionEvent(K.GUIDE_MARK_READY))
        self.assertEqual(mark.snapshot.state, RuntimeState.GUIDE_WAIT_CLICK)
        turn_before = mark.snapshot.turn_gen
        adv = sc.step(TransitionEvent(K.RELEVANT_USER_ACTION))
        self.assertEqual(adv.snapshot.state, RuntimeState.OBSERVING)
        self.assertEqual(adv.snapshot.turn_gen, turn_before + 1)

    def test_stale_epoch_and_generation_callbacks_ignored_except_late_verified(self) -> None:
        sc = _drive_to_state(RuntimeState.EXECUTING)
        stale_epoch = sc.snapshot.epoch_pair
        stale_gen = sc.snapshot.turn_gen

        # Submit op-1, then STOP -> HALTED (bumps watchdog_epoch and turn_gen).
        sc.step(TransitionEvent(K.EFFECT_SUBMITTED, operation_id="op-1"))
        sc.step(TransitionEvent(K.STOP))
        self.assertEqual(sc.snapshot.state, RuntimeState.HALTED)
        self.assertEqual(sc.snapshot.unresolved_operations, frozenset({"op-1"}))

        # Stale local callback cannot leave HALTED or change state.
        stale = sc.step(
            TransitionEvent(
                K.EFFECT_VERIFIED,
                epoch_pair=stale_epoch,
                turn_gen=stale_gen,
                operation_id="op-1",
            )
        )
        self.assertEqual(stale.snapshot.state, RuntimeState.HALTED)
        self.assertEqual(stale.ignored_events, (K.EFFECT_VERIFIED,))

        # Late independent verification resolves op-1 without rearming or leaving HALTED.
        late = sc.step(
            TransitionEvent(
                K.LATE_VERIFIED,
                epoch_pair=stale_epoch,
                turn_gen=stale_gen,
                operation_id="op-1",
            )
        )
        self.assertEqual(late.snapshot.state, RuntimeState.HALTED)
        self.assertEqual(late.effects.resolved_operations, ("op-1",))
        self.assertEqual(late.snapshot.unresolved_operations, frozenset())

        # Also test stale turn_gen inside an active non-halted state.
        active = _drive_to_state(RuntimeState.OBSERVING)
        bad_turn = active.step(
            TransitionEvent(
                K.DETERMINISTIC_CANDIDATE,
                epoch_pair=active.snapshot.epoch_pair,
                turn_gen=active.snapshot.turn_gen - 1,
            )
        )
        self.assertEqual(bad_turn.snapshot.state, RuntimeState.OBSERVING)
        self.assertEqual(bad_turn.ignored_events, (K.DETERMINISTIC_CANDIDATE,))

    def test_coexisting_causes_require_explicit_clear_before_restart(self) -> None:
        sc = _drive_to_state(RuntimeState.OBSERVING)
        sc.step_batch(
            (
                TransitionEvent(K.STOP),
                TransitionEvent(K.PROTECTED_SURFACE),
                TransitionEvent(K.GAME_CONFLICT),
            )
        )
        self.assertEqual(sc.snapshot.state, RuntimeState.HALTED)

        # Restart fails while any halt or suspension cause remains.
        self.assertEqual(
            sc.step(TransitionEvent(K.EXPLICIT_RESTART)).snapshot.state,
            RuntimeState.HALTED,
        )
        sc.step(TransitionEvent(K.CLEAR_HALT_CAUSE, halt_cause=HaltCause.STOP))
        self.assertEqual(
            sc.step(TransitionEvent(K.EXPLICIT_RESTART)).snapshot.state,
            RuntimeState.HALTED,
        )
        sc.step(TransitionEvent(K.CLEAR_HALT_CAUSE, halt_cause=HaltCause.PROTECTED_SURFACE))
        # Suspension cause still active -> restart still refused.
        self.assertEqual(
            sc.step(TransitionEvent(K.EXPLICIT_RESTART)).snapshot.state,
            RuntimeState.HALTED,
        )
        sc.step(
            TransitionEvent(
                K.CLEAR_SUSPENSION_CAUSE,
                suspension_cause=SuspensionCause.GAME_CONFLICT,
            )
        )
        resumed = sc.step(TransitionEvent(K.EXPLICIT_RESTART))
        self.assertEqual(resumed.snapshot.state, RuntimeState.IDLE)

    def test_ptt_blocked_while_halted_suspended_or_reconciling(self) -> None:
        for state in (RuntimeState.HALTED, RuntimeState.SUSPENDED_GAME):
            with self.subTest(state=state):
                sc = _drive_to_state(state)
                out = sc.step(TransitionEvent(K.PTT_START, ptt_permitted=True))
                self.assertEqual(out.snapshot.state, state)
                self.assertEqual(out.ignored_events, (K.PTT_START,))

        # Pending unresolved effect blocks PTT and keeps state in RECONCILING.
        sc = _drive_to_state(RuntimeState.SETTLE_VERIFY)
        out = sc.step(TransitionEvent(K.PTT_START, ptt_permitted=True))
        self.assertEqual(out.snapshot.state, RuntimeState.RECONCILING)
        self.assertEqual(out.ignored_events, (K.PTT_START,))

        # Manual resolution cannot issue an execution permit until explicitly resolved.
        sc.step(TransitionEvent(K.MANUAL_RESOLUTION_REQUIRED))
        self.assertEqual(sc.snapshot.state, RuntimeState.AWAIT_HUMAN)
        self.assertTrue(sc.snapshot.manual_resolution_pending)
        blocked = sc.step(TransitionEvent(K.HUMAN_DECISION_BOUND))
        self.assertEqual(blocked.snapshot.state, RuntimeState.AWAIT_HUMAN)
        self.assertEqual(blocked.ignored_events, (K.HUMAN_DECISION_BOUND,))
        # HUMAN_DENIED also cannot bypass manual resolution of an unresolved effect.
        denied_blocked = sc.step(TransitionEvent(K.HUMAN_DENIED))
        self.assertEqual(denied_blocked.snapshot.state, RuntimeState.AWAIT_HUMAN)
        self.assertEqual(denied_blocked.ignored_events, (K.HUMAN_DENIED,))

        resolved = sc.step(TransitionEvent(K.MANUAL_RESOLVED, operation_id="op-1"))
        self.assertEqual(resolved.snapshot.state, RuntimeState.IDLE)
        self.assertFalse(resolved.snapshot.manual_resolution_pending)

    def test_revocation_and_pressure_dominate_ptt_and_preserve_unresolved(self) -> None:
        sc = _drive_to_state(RuntimeState.SETTLE_VERIFY)
        out = sc.step_batch(
            (
                TransitionEvent(K.PTT_START, ptt_permitted=True),
                TransitionEvent(K.RESOURCE_PRESSURE),
            )
        )
        self.assertEqual(out.snapshot.state, RuntimeState.RECONCILING)
        self.assertTrue(out.effects.disarm_profile)
        self.assertIn(K.PTT_START, out.ignored_events)

        # Decreasing watchdog_epoch is rejected.
        sc2 = OrchestratorStatechart(initial_epoch_pair=(5, 0))
        with self.assertRaises(ValueError):
            sc2.step(TransitionEvent(K.STOP, watchdog_epoch=4))

    def test_duplicate_op_id_future_late_verified_and_manual_await_lock(self) -> None:
        # Duplicate operation_id replay is rejected.
        sc = _drive_to_state(RuntimeState.SETTLE_VERIFY)
        sc.step(TransitionEvent(K.EFFECT_VERIFIED, operation_id="op-1"))
        sc.step(TransitionEvent(K.DETERMINISTIC_CANDIDATE))
        sc.step(TransitionEvent(K.EFFECT_PERMIT_ISSUED))
        with self.assertRaises(ValueError):
            sc.step(TransitionEvent(K.EFFECT_SUBMITTED, operation_id="op-1"))

        # Future-epoch LATE_VERIFIED is ignored; valid LATE_VERIFIED while in manual
        # AWAIT_HUMAN does NOT allow HUMAN_DECISION_BOUND to enter POLICY_CHECK.
        sc2 = _drive_to_state(RuntimeState.RECONCILING)
        sc2.step(TransitionEvent(K.MANUAL_RESOLUTION_REQUIRED))
        future = sc2.step(
            TransitionEvent(K.LATE_VERIFIED, epoch_pair=(99, 99), operation_id="op-1")
        )
        self.assertEqual(future.ignored_events, (K.LATE_VERIFIED,))
        self.assertEqual(sc2.snapshot.unresolved_operations, frozenset({"op-1"}))

        late = sc2.step(TransitionEvent(K.LATE_VERIFIED, operation_id="op-1"))
        self.assertEqual(late.effects.resolved_operations, ("op-1",))
        self.assertTrue(sc2.snapshot.manual_resolution_pending)
        self.assertEqual(
            sc2.step(TransitionEvent(K.HUMAN_DECISION_BOUND)).snapshot.state,
            RuntimeState.AWAIT_HUMAN,
        )
        self.assertEqual(
            sc2.step(TransitionEvent(K.MANUAL_RESOLVED)).snapshot.state,
            RuntimeState.IDLE,
        )

        # Same-batch CLEAR_HALT_CAUSE + EXPLICIT_RESTART is order-independent.
        for order in permutations(
            (
                TransitionEvent(K.CLEAR_HALT_CAUSE, halt_cause=HaltCause.STOP),
                TransitionEvent(K.EXPLICIT_RESTART),
            )
        ):
            sc3 = _drive_to_state(RuntimeState.HALTED)
            self.assertEqual(sc3.step_batch(order).snapshot.state, RuntimeState.IDLE)

    def test_outcome_uncertain_requires_matching_unresolved_operation_id(self) -> None:
        sc = _drive_to_state(RuntimeState.SETTLE_VERIFY)
        self.assertEqual(sc.snapshot.unresolved_operations, frozenset({"op-1"}))

        missing_id = sc.step(TransitionEvent(K.OUTCOME_UNCERTAIN))
        self.assertEqual(missing_id.snapshot.state, RuntimeState.SETTLE_VERIFY)
        self.assertEqual(missing_id.ignored_events, (K.OUTCOME_UNCERTAIN,))

        wrong_id = sc.step(TransitionEvent(K.OUTCOME_UNCERTAIN, operation_id="op-UNKNOWN"))
        self.assertEqual(wrong_id.snapshot.state, RuntimeState.SETTLE_VERIFY)
        self.assertEqual(wrong_id.ignored_events, (K.OUTCOME_UNCERTAIN,))

        matched = sc.step(TransitionEvent(K.OUTCOME_UNCERTAIN, operation_id="op-1"))
        self.assertEqual(matched.snapshot.state, RuntimeState.RECONCILING)
        self.assertEqual(matched.applied_events, (K.OUTCOME_UNCERTAIN,))
