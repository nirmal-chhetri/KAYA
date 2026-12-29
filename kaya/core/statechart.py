"""Deterministic 14-state orchestrator statechart with strict global preemption.

Implements docs/06 §2 state transitions and global priority rules (AC-11, T1/T5):
  Priority 1: STOP, peer loss, or liveness timeout -> HALTED
  Priority 2: Protected surface -> HALTED; game conflict -> SUSPENDED_GAME
  Priority 3: Revocation, resource pressure, or scoped PTT interrupt
  Priority 4: Local transitions and obsolete-generation callback filtering

Stdlib-only. Keeps kaya/core free of native, UI, device, network, and model imports.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from .schemas import EpochPair, ExecutionMode, RuntimeState


class HaltCause(StrEnum):
    STOP = "STOP"
    PEER_LOST = "PEER_LOST"
    LIVENESS_TIMEOUT = "LIVENESS_TIMEOUT"
    PROTECTED_SURFACE = "PROTECTED_SURFACE"


class SuspensionCause(StrEnum):
    GAME_CONFLICT = "GAME_CONFLICT"


class TransitionEventKind(StrEnum):
    # Priority 1 — Hard halt / peer failure
    STOP = "stop"
    PEER_LOST = "peer_lost"
    LIVENESS_TIMEOUT = "liveness_timeout"
    # Priority 2 — Protected context / game suspension
    PROTECTED_SURFACE = "protected_surface"
    GAME_CONFLICT = "game_conflict"
    # Priority 3 — Revocation, resource pressure, PTT interrupt
    REVOKED = "revoked"
    RESOURCE_PRESSURE = "resource_pressure"
    PTT_START = "ptt_start"
    # Explicit recovery / cause clearing (never callback-driven)
    CLEAR_HALT_CAUSE = "clear_halt_cause"
    CLEAR_SUSPENSION_CAUSE = "clear_suspension_cause"
    EXPLICIT_RESTART = "explicit_restart"
    MANUAL_RESOLVED = "manual_resolved"
    # Late reconciliation evidence (may resolve an old receipt without rearming)
    LATE_VERIFIED = "late_verified"
    # Priority 4 — Local orchestrator transitions (docs/06 §2)
    SCOPED_TEXT_REQUEST = "scoped_text_request"
    PTT_COMMAND = "ptt_command"
    PTT_CANCELLED = "ptt_cancelled"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    FAST_JIT_AVAILABLE = "fast_jit_available"
    DETERMINISTIC_CANDIDATE = "deterministic_candidate"
    MODEL_NEEDED = "model_needed"
    GUARD_HOLDS = "guard_holds"
    GUARD_FAILED_BEFORE_RELEASE = "guard_failed_before_release"
    PROPOSAL_COMPLETE = "proposal_complete"
    PROPOSAL_INVALID_OR_AMBIGUOUS = "proposal_invalid_or_ambiguous"
    GUIDE_MARK_READY = "guide_mark_ready"
    RELEVANT_USER_ACTION = "relevant_user_action"
    CONFIRM_OR_CLARIFY = "confirm_or_clarify"
    HUMAN_DECISION_BOUND = "human_decision_bound"
    CONTEXT_CHANGED = "context_changed"
    HUMAN_DENIED = "human_denied"
    VERIFIED_COMPLETE_OR_REFUSED = "verified_complete_or_refused"
    WAIT_OR_REOBSERVE = "wait_or_reobserve"
    EFFECT_PERMIT_ISSUED = "effect_permit_issued"
    EFFECT_SUBMITTED = "effect_submitted"
    EFFECT_PARTIAL_OR_UNKNOWN = "effect_partial_or_unknown"
    EFFECT_VERIFIED = "effect_verified"
    PROVED_NO_EFFECT = "proved_no_effect"
    OUTCOME_UNCERTAIN = "outcome_uncertain"
    RECOVERY_EXHAUSTED = "recovery_exhausted"
    RECONCILED_INDEPENDENTLY = "reconciled_independently"
    MANUAL_RESOLUTION_REQUIRED = "manual_resolution_required"


_PRIORITY_1 = frozenset(
    {
        TransitionEventKind.STOP,
        TransitionEventKind.PEER_LOST,
        TransitionEventKind.LIVENESS_TIMEOUT,
    }
)
_PRIORITY_2 = frozenset(
    {
        TransitionEventKind.PROTECTED_SURFACE,
        TransitionEventKind.GAME_CONFLICT,
    }
)
_PRIORITY_3 = frozenset(
    {
        TransitionEventKind.REVOKED,
        TransitionEventKind.RESOURCE_PRESSURE,
        TransitionEventKind.PTT_START,
    }
)
_ADMIN_EVENTS = frozenset(
    {
        TransitionEventKind.CLEAR_HALT_CAUSE,
        TransitionEventKind.CLEAR_SUSPENSION_CAUSE,
        TransitionEventKind.EXPLICIT_RESTART,
        TransitionEventKind.MANUAL_RESOLVED,
    }
)


def _require_nonneg_int(value: object, name: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} must be a non-negative int (got {value!r})")
    return value


def _require_epoch_pair(pair: object) -> EpochPair:
    if type(pair) is not tuple or len(pair) != 2:
        raise ValueError("epoch_pair must be a 2-tuple of non-negative ints")
    return (_require_nonneg_int(pair[0], "watchdog_epoch"), _require_nonneg_int(pair[1], "core_epoch"))


@dataclass(frozen=True, slots=True)
class TransitionEvent:
    """One input event delivered to the orchestrator statechart."""

    kind: TransitionEventKind
    epoch_pair: EpochPair | None = None
    turn_gen: int | None = None
    operation_id: str | None = None
    halt_cause: HaltCause | None = None
    suspension_cause: SuspensionCause | None = None
    ptt_permitted: bool = False
    watchdog_epoch: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.kind, TransitionEventKind):
            raise TypeError("kind must be a TransitionEventKind")
        if self.epoch_pair is not None:
            _require_epoch_pair(self.epoch_pair)
        if self.turn_gen is not None:
            _require_nonneg_int(self.turn_gen, "turn_gen")
        if self.operation_id is not None and (
            type(self.operation_id) is not str or not self.operation_id.strip()
        ):
            raise ValueError("operation_id must be a non-empty str when provided")
        if self.halt_cause is not None and not isinstance(self.halt_cause, HaltCause):
            raise TypeError("halt_cause must be a HaltCause or None")
        if self.suspension_cause is not None and not isinstance(
            self.suspension_cause, SuspensionCause
        ):
            raise TypeError("suspension_cause must be a SuspensionCause or None")
        if type(self.ptt_permitted) is not bool:
            raise TypeError("ptt_permitted must be a bool")
        if self.watchdog_epoch is not None:
            _require_nonneg_int(self.watchdog_epoch, "watchdog_epoch")


@dataclass(frozen=True, slots=True)
class TransitionEffects:
    """Side-effect directives emitted by the statechart for T1 to enforce."""

    revoke_permits: bool = False
    cancel_approvals: bool = False
    cancel_in_flight: bool = False
    stop_acquisition: bool = False
    disarm_profile: bool = False
    resolved_operations: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class StateSnapshot:
    """Immutable snapshot of orchestrator statechart state."""

    state: RuntimeState
    mode: ExecutionMode
    epoch_pair: EpochPair
    turn_gen: int
    active_halt_causes: frozenset[HaltCause]
    active_suspension_causes: frozenset[SuspensionCause]
    unresolved_operations: frozenset[str]
    manual_resolution_pending: bool


@dataclass(frozen=True, slots=True)
class TransitionOutcome:
    """Result of applying one event or a tied simultaneous batch."""

    prev_state: RuntimeState
    snapshot: StateSnapshot
    effects: TransitionEffects
    applied_events: tuple[TransitionEventKind, ...]
    ignored_events: tuple[TransitionEventKind, ...]


def _event_sort_key(event: TransitionEvent) -> int:
    if event.kind in _PRIORITY_1:
        return 0
    if event.kind is TransitionEventKind.PROTECTED_SURFACE:
        return 1
    if event.kind is TransitionEventKind.GAME_CONFLICT:
        return 2
    if event.kind is TransitionEventKind.REVOKED:
        return 3
    if event.kind is TransitionEventKind.RESOURCE_PRESSURE:
        return 4
    if event.kind is TransitionEventKind.PTT_START:
        return 5
    if event.kind is TransitionEventKind.LATE_VERIFIED:
        return 6
    if event.kind in (
        TransitionEventKind.CLEAR_HALT_CAUSE,
        TransitionEventKind.CLEAR_SUSPENSION_CAUSE,
        TransitionEventKind.MANUAL_RESOLVED,
    ):
        return 7
    if event.kind is TransitionEventKind.EXPLICIT_RESTART:
        return 8
    return 9


class OrchestratorStatechart:
    """Pure state machine enforcing docs/06 global preemption and turn validity."""

    def __init__(
        self,
        *,
        mode: ExecutionMode = ExecutionMode.GUIDE,
        initial_epoch_pair: EpochPair = (0, 0),
        initial_turn_gen: int = 0,
    ) -> None:
        if not isinstance(mode, ExecutionMode):
            raise TypeError("mode must be an ExecutionMode")
        w_epoch, c_epoch = _require_epoch_pair(initial_epoch_pair)
        t_gen = _require_nonneg_int(initial_turn_gen, "initial_turn_gen")
        self._mode = mode
        self._state: RuntimeState = RuntimeState.IDLE
        self._watchdog_epoch = w_epoch
        self._core_epoch = c_epoch
        self._turn_gen = t_gen
        self._halt_causes: set[HaltCause] = set()
        self._suspension_causes: set[SuspensionCause] = set()
        self._unresolved_ops: set[str] = set()
        self._seen_ops: set[str] = set()
        self._manual_resolution_pending = False

    @property
    def snapshot(self) -> StateSnapshot:
        return StateSnapshot(
            state=self._state,
            mode=self._mode,
            epoch_pair=(self._watchdog_epoch, self._core_epoch),
            turn_gen=self._turn_gen,
            active_halt_causes=frozenset(self._halt_causes),
            active_suspension_causes=frozenset(self._suspension_causes),
            unresolved_operations=frozenset(self._unresolved_ops),
            manual_resolution_pending=self._manual_resolution_pending,
        )

    def step(self, event: TransitionEvent) -> TransitionOutcome:
        """Apply a single event."""
        if not isinstance(event, TransitionEvent):
            raise TypeError("event must be a TransitionEvent")
        return self.step_batch((event,))

    def step_batch(self, events: Sequence[TransitionEvent]) -> TransitionOutcome:
        """Apply a simultaneous batch with strict global priority ordering.

        Higher-priority global events (P1 -> P2 -> P3) always preempt lower-priority
        and local transitions regardless of input arrival order.
        """
        for event in events:
            if not isinstance(event, TransitionEvent):
                raise TypeError("events entries must be TransitionEvent")

        prev_state = self._state
        ordered = sorted(events, key=_event_sort_key)

        revoke_permits = False
        cancel_approvals = False
        cancel_in_flight = False
        stop_acquisition = False
        disarm_profile = False
        resolved_ops: list[str] = []
        applied: list[TransitionEventKind] = []
        ignored: list[TransitionEventKind] = []

        preempted_by_p1_or_p2 = False
        preempted_by_p3_disarm = False

        for event in ordered:
            kind = event.kind

            # Priority 1: STOP / peer loss / liveness timeout -> HALTED
            if kind in _PRIORITY_1:
                cause = {
                    TransitionEventKind.STOP: HaltCause.STOP,
                    TransitionEventKind.PEER_LOST: HaltCause.PEER_LOST,
                    TransitionEventKind.LIVENESS_TIMEOUT: HaltCause.LIVENESS_TIMEOUT,
                }[kind]
                if event.watchdog_epoch is not None:
                    if event.watchdog_epoch < self._watchdog_epoch:
                        raise ValueError(
                            f"watchdog_epoch cannot decrease: "
                            f"{event.watchdog_epoch} < {self._watchdog_epoch}"
                        )
                    self._watchdog_epoch = max(self._watchdog_epoch, event.watchdog_epoch)
                elif kind is TransitionEventKind.STOP:
                    self._watchdog_epoch += 1
                self._halt_causes.add(cause)
                self._state = RuntimeState.HALTED
                self._turn_gen += 1
                revoke_permits = True
                cancel_approvals = True
                cancel_in_flight = True
                stop_acquisition = True
                preempted_by_p1_or_p2 = True
                applied.append(kind)
                continue

            # Priority 2: Protected surface -> HALTED; game conflict -> SUSPENDED_GAME
            if kind in _PRIORITY_2:
                if kind is TransitionEventKind.PROTECTED_SURFACE:
                    self._halt_causes.add(HaltCause.PROTECTED_SURFACE)
                    self._state = RuntimeState.HALTED
                else:
                    self._suspension_causes.add(SuspensionCause.GAME_CONFLICT)
                    if not self._halt_causes and self._state is not RuntimeState.HALTED:
                        self._state = RuntimeState.SUSPENDED_GAME
                self._turn_gen += 1
                revoke_permits = True
                cancel_approvals = True
                cancel_in_flight = True
                stop_acquisition = True
                preempted_by_p1_or_p2 = True
                applied.append(kind)
                continue

            # Priority 3: Revocation, resource pressure, PTT interrupt
            if kind in _PRIORITY_3:
                if (
                    preempted_by_p1_or_p2
                    or self._state in (RuntimeState.HALTED, RuntimeState.SUSPENDED_GAME)
                    or bool(self._halt_causes)
                    or bool(self._suspension_causes)
                ):
                    ignored.append(kind)
                    continue

                if kind in (TransitionEventKind.REVOKED, TransitionEventKind.RESOURCE_PRESSURE):
                    self._core_epoch += 1
                    self._turn_gen += 1
                    revoke_permits = True
                    cancel_approvals = True
                    cancel_in_flight = True
                    if kind is TransitionEventKind.RESOURCE_PRESSURE:
                        disarm_profile = True
                    self._state = (
                        RuntimeState.RECONCILING if self._unresolved_ops else RuntimeState.IDLE
                    )
                    preempted_by_p3_disarm = True
                    applied.append(kind)
                    continue

                # PTT_START: only if permitted, clear of higher priorities & unresolved effects
                if preempted_by_p3_disarm or not event.ptt_permitted:
                    ignored.append(kind)
                    continue
                if self._unresolved_ops:
                    self._state = RuntimeState.RECONCILING
                    ignored.append(kind)
                    continue
                self._core_epoch += 1
                self._turn_gen += 1
                cancel_approvals = True
                cancel_in_flight = True
                self._state = RuntimeState.LISTENING
                applied.append(kind)
                continue

            # Late independent verification may settle an original unresolved receipt
            # even from HALTED/SUSPENDED_GAME/RECONCILING, without ever rearming.
            if kind is TransitionEventKind.LATE_VERIFIED:
                op_id = event.operation_id
                future_epoch = event.epoch_pair is not None and (
                    event.epoch_pair[0] > self._watchdog_epoch
                    or event.epoch_pair[1] > self._core_epoch
                )
                if not future_epoch and op_id is not None and op_id in self._unresolved_ops:
                    self._unresolved_ops.remove(op_id)
                    if (
                        not self._unresolved_ops
                        and self._state is not RuntimeState.AWAIT_HUMAN
                    ):
                        self._manual_resolution_pending = False
                    resolved_ops.append(op_id)
                    applied.append(kind)
                else:
                    ignored.append(kind)
                continue

            # Explicit cause clearing, manual resolution, and explicit restart
            if kind in _ADMIN_EVENTS:
                if preempted_by_p1_or_p2 or preempted_by_p3_disarm:
                    ignored.append(kind)
                    continue
                if self._apply_admin_event(event, resolved_ops):
                    applied.append(kind)
                else:
                    ignored.append(kind)
                continue

            # Priority 4: Local statechart transitions
            if (
                preempted_by_p1_or_p2
                or preempted_by_p3_disarm
                or self._state in (RuntimeState.HALTED, RuntimeState.SUSPENDED_GAME)
            ):
                ignored.append(kind)
                continue

            if self._apply_local_event(event, resolved_ops):
                applied.append(kind)
            else:
                ignored.append(kind)

        return TransitionOutcome(
            prev_state=prev_state,
            snapshot=self.snapshot,
            effects=TransitionEffects(
                revoke_permits=revoke_permits,
                cancel_approvals=cancel_approvals,
                cancel_in_flight=cancel_in_flight,
                stop_acquisition=stop_acquisition,
                disarm_profile=disarm_profile,
                resolved_operations=tuple(resolved_ops),
            ),
            applied_events=tuple(applied),
            ignored_events=tuple(ignored),
        )

    def _apply_admin_event(
        self, event: TransitionEvent, resolved_ops: list[str]
    ) -> bool:
        kind = event.kind
        if kind is TransitionEventKind.CLEAR_HALT_CAUSE:
            if event.halt_cause is not None and event.halt_cause in self._halt_causes:
                self._halt_causes.remove(event.halt_cause)
                return True
            return False

        if kind is TransitionEventKind.CLEAR_SUSPENSION_CAUSE:
            if (
                event.suspension_cause is not None
                and event.suspension_cause in self._suspension_causes
            ):
                self._suspension_causes.remove(event.suspension_cause)
                return True
            return False

        if kind is TransitionEventKind.MANUAL_RESOLVED:
            op_id = event.operation_id
            if op_id is not None and op_id in self._unresolved_ops:
                self._unresolved_ops.remove(op_id)
                resolved_ops.append(op_id)
                if not self._unresolved_ops:
                    self._manual_resolution_pending = False
                    if self._state in (RuntimeState.AWAIT_HUMAN, RuntimeState.RECONCILING):
                        self._turn_gen += 1
                        self._state = RuntimeState.IDLE
                return True
            if (
                self._manual_resolution_pending
                and not self._unresolved_ops
                and self._state is RuntimeState.AWAIT_HUMAN
            ):
                self._manual_resolution_pending = False
                self._turn_gen += 1
                self._state = RuntimeState.IDLE
                return True
            return False

        if kind is TransitionEventKind.EXPLICIT_RESTART:
            if self._state not in (RuntimeState.HALTED, RuntimeState.SUSPENDED_GAME):
                return False
            if self._halt_causes or self._suspension_causes:
                return False
            self._core_epoch += 1
            self._turn_gen += 1
            if self._unresolved_ops:
                self._state = RuntimeState.RECONCILING
            else:
                self._state = RuntimeState.IDLE
            return True

        return False

    def _matches_current_turn(self, event: TransitionEvent) -> bool:
        expected_pair = (self._watchdog_epoch, self._core_epoch)
        if event.epoch_pair is not None and event.epoch_pair != expected_pair:
            return False
        return not (event.turn_gen is not None and event.turn_gen != self._turn_gen)

    def _apply_local_event(
        self, event: TransitionEvent, resolved_ops: list[str]
    ) -> bool:
        if not self._matches_current_turn(event):
            return False

        state = self._state
        kind = event.kind

        if state is RuntimeState.IDLE:
            if kind is TransitionEventKind.SCOPED_TEXT_REQUEST and not self._unresolved_ops:
                self._core_epoch += 1
                self._turn_gen += 1
                self._state = RuntimeState.OBSERVING
                return True
            return False

        if state is RuntimeState.LISTENING:
            if kind is TransitionEventKind.PTT_COMMAND and not self._unresolved_ops:
                self._turn_gen += 1
                self._state = RuntimeState.OBSERVING
                return True
            if kind is TransitionEventKind.PTT_CANCELLED:
                self._turn_gen += 1
                self._state = RuntimeState.IDLE
                return True
            return False

        if state is RuntimeState.OBSERVING:
            if kind is TransitionEventKind.INSUFFICIENT_EVIDENCE:
                self._state = RuntimeState.AWAIT_HUMAN
                return True
            if kind is TransitionEventKind.FAST_JIT_AVAILABLE:
                self._state = RuntimeState.FAST_JIT
                return True
            if kind is TransitionEventKind.DETERMINISTIC_CANDIDATE:
                self._state = RuntimeState.POLICY_CHECK
                return True
            if kind is TransitionEventKind.MODEL_NEEDED:
                self._state = RuntimeState.SYS1_INFER
                return True
            return False

        if state is RuntimeState.FAST_JIT:
            if kind is TransitionEventKind.GUARD_HOLDS:
                self._state = RuntimeState.POLICY_CHECK
                return True
            if kind is TransitionEventKind.GUARD_FAILED_BEFORE_RELEASE:
                self._turn_gen += 1
                self._state = RuntimeState.OBSERVING
                return True
            return False

        if state is RuntimeState.SYS1_INFER:
            if kind is TransitionEventKind.PROPOSAL_COMPLETE:
                self._state = RuntimeState.POLICY_CHECK
                return True
            if kind is TransitionEventKind.PROPOSAL_INVALID_OR_AMBIGUOUS:
                self._state = RuntimeState.AWAIT_HUMAN
                return True
            return False

        if state is RuntimeState.POLICY_CHECK:
            if kind is TransitionEventKind.GUIDE_MARK_READY:
                self._state = RuntimeState.GUIDE_WAIT_CLICK
                return True
            if kind is TransitionEventKind.CONFIRM_OR_CLARIFY:
                self._state = RuntimeState.AWAIT_HUMAN
                return True
            if kind is TransitionEventKind.VERIFIED_COMPLETE_OR_REFUSED:
                self._turn_gen += 1
                self._state = RuntimeState.IDLE
                return True
            if kind is TransitionEventKind.WAIT_OR_REOBSERVE:
                self._turn_gen += 1
                self._state = RuntimeState.OBSERVING
                return True
            if kind is TransitionEventKind.EFFECT_PERMIT_ISSUED:
                if (
                    self._mode is ExecutionMode.GUIDE
                    or self._manual_resolution_pending
                    or bool(self._unresolved_ops)
                ):
                    return False
                self._state = RuntimeState.EXECUTING
                return True
            return False

        if state is RuntimeState.GUIDE_WAIT_CLICK:
            if kind is TransitionEventKind.RELEVANT_USER_ACTION:
                self._turn_gen += 1
                self._state = RuntimeState.OBSERVING
                return True
            return False

        if state is RuntimeState.AWAIT_HUMAN:
            if kind is TransitionEventKind.HUMAN_DECISION_BOUND:
                if self._manual_resolution_pending:
                    return False
                self._state = RuntimeState.POLICY_CHECK
                return True
            if kind is TransitionEventKind.CONTEXT_CHANGED:
                if self._manual_resolution_pending:
                    return False
                self._turn_gen += 1
                self._state = RuntimeState.OBSERVING
                return True
            if kind is TransitionEventKind.HUMAN_DENIED:
                if self._manual_resolution_pending:
                    return False
                self._turn_gen += 1
                self._state = RuntimeState.IDLE
                return True
            return False

        if state is RuntimeState.EXECUTING:
            if kind is TransitionEventKind.GUARD_FAILED_BEFORE_RELEASE:
                self._turn_gen += 1
                self._state = RuntimeState.OBSERVING
                return True
            if kind is TransitionEventKind.EFFECT_SUBMITTED:
                if event.operation_id is None:
                    raise ValueError("EFFECT_SUBMITTED requires operation_id")
                if event.operation_id in self._seen_ops:
                    raise ValueError(f"duplicate operation_id: {event.operation_id!r}")
                self._seen_ops.add(event.operation_id)
                self._unresolved_ops.add(event.operation_id)
                self._state = RuntimeState.SETTLE_VERIFY
                return True
            if kind is TransitionEventKind.EFFECT_PARTIAL_OR_UNKNOWN:
                if event.operation_id is None:
                    raise ValueError("EFFECT_PARTIAL_OR_UNKNOWN requires operation_id")
                if event.operation_id in self._seen_ops:
                    raise ValueError(f"duplicate operation_id: {event.operation_id!r}")
                self._seen_ops.add(event.operation_id)
                self._unresolved_ops.add(event.operation_id)
                self._state = RuntimeState.RECONCILING
                return True
            return False

        if state is RuntimeState.SETTLE_VERIFY:
            if kind is TransitionEventKind.EFFECT_VERIFIED:
                op_id = event.operation_id
                if op_id is None or op_id not in self._unresolved_ops:
                    return False
                self._unresolved_ops.remove(op_id)
                resolved_ops.append(op_id)
                self._turn_gen += 1
                self._state = RuntimeState.OBSERVING
                return True
            if kind is TransitionEventKind.PROVED_NO_EFFECT:
                op_id = event.operation_id
                if op_id is None or op_id not in self._unresolved_ops:
                    return False
                self._unresolved_ops.remove(op_id)
                resolved_ops.append(op_id)
                self._state = RuntimeState.SYS2_RECOVER
                return True
            if kind is TransitionEventKind.OUTCOME_UNCERTAIN:
                op_id = event.operation_id
                if op_id is None or op_id not in self._unresolved_ops:
                    return False
                self._state = RuntimeState.RECONCILING
                return True
            return False

        if state is RuntimeState.SYS2_RECOVER:
            if kind is TransitionEventKind.PROPOSAL_COMPLETE:
                self._state = RuntimeState.POLICY_CHECK
                return True
            if kind is TransitionEventKind.RECOVERY_EXHAUSTED:
                self._state = RuntimeState.AWAIT_HUMAN
                return True
            return False

        if state is RuntimeState.RECONCILING:
            if kind is TransitionEventKind.RECONCILED_INDEPENDENTLY:
                op_id = event.operation_id
                if op_id is None or op_id not in self._unresolved_ops:
                    return False
                self._unresolved_ops.remove(op_id)
                resolved_ops.append(op_id)
                if not self._unresolved_ops:
                    self._manual_resolution_pending = False
                    self._turn_gen += 1
                    self._state = RuntimeState.OBSERVING
                return True
            if kind is TransitionEventKind.MANUAL_RESOLUTION_REQUIRED:
                self._manual_resolution_pending = True
                self._state = RuntimeState.AWAIT_HUMAN
                return True
            return False

        return False
