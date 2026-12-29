"""Pure deterministic turn orchestrator and loop breaker (AC-01, AC-02, AC-09, AC-11, AC-19, AC-30).

Implements dependency-inverted turn orchestration over OrchestratorStatechart with:
- Strict Guide isolation (GUIDE mode forbids any EffectActuator and injects 0 actions).
- Pre-release crash and TOCTOU verification boundary (prepare -> ack -> halt & live target
  recheck -> single dispatch with k_max = 1 -> record_release).
- Bounded LoopBreaker detecting unchanged-state repeats (A, A) and cycles (A, B, A, B).
- Late independent verification while halted without rearming, and crash recovery disarmed.

Stdlib-only plus kaya.core.schemas and kaya.core.statechart; keeps kaya/core free of
native, UI, device, network, model, safety, and watchdog imports.
"""

from __future__ import annotations

import hashlib
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from .schemas import (
    EffectLevel,
    EpochPair,
    ExecutionMode,
    HudViewModel,
    ObservationBundle,
    RectPhys,
    RuntimeState,
)
from .statechart import (
    OrchestratorStatechart,
    StateSnapshot,
    TransitionEvent,
    TransitionEventKind,
    TransitionOutcome,
)

NORM_MAX: int = 1000
DEFAULT_LOOP_MAX_HISTORY: int = 16
DEFAULT_LOOP_MAX_SAME_REPEAT: int = 2
DEFAULT_LOOP_MAX_CYCLE_PERIOD: int = 4

_GUIDE_ALLOWED_VERBS: frozenset[str] = frozenset(
    {"mark", "say", "wait", "ask", "done", "zoom"}
)
_PURE_READ_VERBS: frozenset[str] = frozenset(
    {"mark", "say", "wait", "ask", "done", "zoom", "recall", "fs"}
)
_INTERNAL_ONLY_EVENTS: frozenset[TransitionEventKind] = frozenset(
    {
        TransitionEventKind.EFFECT_PERMIT_ISSUED,
        TransitionEventKind.EFFECT_SUBMITTED,
        TransitionEventKind.EFFECT_PARTIAL_OR_UNKNOWN,
    }
)


def _require_bool(value: object, name: str) -> bool:
    if type(value) is not bool:
        raise TypeError(f"{name} must be a bool (got {type(value).__name__})")
    return value


def _require_int(value: object, name: str) -> int:
    if type(value) is not int:
        raise TypeError(f"{name} must be an int (got {type(value).__name__})")
    return value


def _require_nonneg_int(value: object, name: str) -> int:
    ivalue = _require_int(value, name)
    if ivalue < 0:
        raise ValueError(f"{name} must be >= 0 (got {ivalue})")
    return ivalue


def _require_pos_int(value: object, name: str) -> int:
    ivalue = _require_int(value, name)
    if ivalue <= 0:
        raise ValueError(f"{name} must be > 0 (got {ivalue})")
    return ivalue


def _require_str(value: object, name: str) -> str:
    if type(value) is not str:
        raise TypeError(f"{name} must be a str (got {type(value).__name__})")
    return value


def _require_nonempty_str(value: object, name: str) -> str:
    svalue = _require_str(value, name)
    if not svalue.strip():
        raise ValueError(f"{name} must be a non-empty str")
    return svalue


def _require_opt_str(value: object, name: str) -> str | None:
    if value is None:
        return None
    return _require_str(value, name)


def _require_opt_nonempty_str(value: object, name: str) -> str | None:
    if value is None:
        return None
    return _require_nonempty_str(value, name)


def _require_norm_int(value: object, name: str) -> int:
    ivalue = _require_int(value, name)
    if not 0 <= ivalue <= NORM_MAX:
        raise ValueError(f"{name} must be in [0, {NORM_MAX}] (got {ivalue})")
    return ivalue


def _round_half_to_even_div(numerator: int, denominator: int) -> int:
    quotient, remainder = divmod(numerator, denominator)
    doubled = remainder * 2
    if doubled > denominator or (doubled == denominator and (quotient & 1) == 1):
        return quotient + 1
    return quotient


def _project_norm_rect_to_phys(
    rect_norm: tuple[int, int, int, int], capture_rect_phys: RectPhys
) -> RectPhys:
    cap_w = capture_rect_phys.right - capture_rect_phys.left
    cap_h = capture_rect_phys.bottom - capture_rect_phys.top
    if cap_w <= 0 or cap_h <= 0:
        raise ValueError(
            f"capture_rect_phys must have positive width and height (got {cap_w}x{cap_h})"
        )
    x1, y1, x2, y2 = rect_norm
    left = capture_rect_phys.left + _round_half_to_even_div(x1 * (cap_w - 1), NORM_MAX)
    top = capture_rect_phys.top + _round_half_to_even_div(y1 * (cap_h - 1), NORM_MAX)
    right = capture_rect_phys.left + _round_half_to_even_div(x2 * (cap_w - 1), NORM_MAX)
    bottom = capture_rect_phys.top + _round_half_to_even_div(y2 * (cap_h - 1), NORM_MAX)
    return RectPhys(
        left=left,
        top=top,
        right=max(left + 1, right),
        bottom=max(top + 1, bottom),
    )


def compute_observation_fingerprint(observation: ObservationBundle) -> str:
    """Compute a deterministic SHA-256 fingerprint of observed UI state.

    Excludes per-capture metadata (obs_id, captured_qpc, epoch_pair, turn_gen,
    frame_lease_id) so identical unchanged UI across consecutive turns produces
    the same fingerprint for AC-30 loop detection.
    """
    if not isinstance(observation, ObservationBundle):
        raise TypeError(
            f"observation must be an ObservationBundle (got {type(observation).__name__})"
        )
    hasher = hashlib.sha256()

    def _feed(value: str) -> None:
        encoded = value.encode("utf-8", errors="surrogatepass")
        hasher.update(f"{len(encoded)}:".encode("ascii"))
        hasher.update(encoded)

    cap = observation.capture_rect_phys
    header_fields = (
        observation.session_id,
        observation.task_id,
        observation.source_id,
        observation.protection,
        f"{cap.left},{cap.top},{cap.right},{cap.bottom}",
        str(observation.fg_hwnd),
        str(observation.fg_pid),
        observation.fg_exe,
        observation.fg_title,
        "" if observation.fg_verified_origin is None else f"1:{observation.fg_verified_origin}",
        "" if observation.fg_display_address is None else f"1:{observation.fg_display_address}",
        str(observation.is_elevated),
        str(observation.focused_is_password),
        str(observation.has_auth_or_password_screen),
        str(observation.is_secure_or_fullscreen_game),
        str(observation.uia_timed_out),
        str(observation.thumb_160x90_hash),
        str(len(observation.nodes)),
    )
    for field_val in header_fields:
        _feed(field_val)

    for node in observation.nodes:
        nr = node.rect_phys
        node_fields = (
            node.ref,
            node.source,
            node.role,
            node.name,
            node.automation_id,
            node.help_text,
            f"{nr.left},{nr.top},{nr.right},{nr.bottom}",
            str(node.is_enabled),
            str(node.is_password),
            str(node.is_scrollable),
            str(node.supports_invoke),
            str(node.supports_set_value),
        )
        for field_val in node_fields:
            _feed(field_val)

    return hasher.hexdigest()


class PolicyVerdictKind(StrEnum):
    """Dependency-inverted policy decision kinds consumed by TurnOrchestrator."""

    ALLOW = "allow"
    REQUIRE_APPROVAL = "require_approval"
    HANDOFF = "handoff"
    DENY = "deny"


class TurnStatus(StrEnum):
    """High-level deterministic outcome of TurnOrchestrator.execute_turn."""

    HALTED = "halted"
    SUSPENDED_GAME = "suspended_game"
    DENIED = "denied"
    HANDOFF = "handoff"
    AWAIT_APPROVAL = "await_approval"
    GUIDE_MARKED = "guide_marked"
    PURE_READ_COMPLETED = "pure_read_completed"
    GUARD_FAILED = "guard_failed"
    SUBMITTED = "submitted"
    RECONCILING = "reconciling"


@dataclass(frozen=True, slots=True)
class PolicyCheckOutcome:
    """Immutable policy evaluation result crossing the core boundary."""

    decision: PolicyVerdictKind
    effect_level: EffectLevel
    reason_code: str
    action_digest: str
    requires_fresh_observation: bool = False
    detail: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.decision, PolicyVerdictKind):
            raise TypeError(
                f"decision must be a PolicyVerdictKind (got {type(self.decision).__name__})"
            )
        if not isinstance(self.effect_level, EffectLevel):
            raise TypeError(
                f"effect_level must be an EffectLevel (got {type(self.effect_level).__name__})"
            )
        _require_nonempty_str(self.reason_code, "reason_code")
        _require_nonempty_str(self.action_digest, "action_digest")
        _require_bool(self.requires_fresh_observation, "requires_fresh_observation")
        _require_str(self.detail, "detail")


@dataclass(frozen=True, slots=True)
class ActionProposal:
    """Immutable candidate action passed into TurnOrchestrator."""

    verb: str
    target_ref: str | None
    action_digest: str
    effect_level: EffectLevel
    label: str | None = None
    coords_norm: tuple[int, int] | None = None
    rect_norm: tuple[int, int, int, int] | None = None
    text: str | None = None
    raw_command: str = ""

    def __post_init__(self) -> None:
        _require_nonempty_str(self.verb, "verb")
        _require_opt_nonempty_str(self.target_ref, "target_ref")
        _require_nonempty_str(self.action_digest, "action_digest")
        if not isinstance(self.effect_level, EffectLevel):
            raise TypeError(
                f"effect_level must be an EffectLevel (got {type(self.effect_level).__name__})"
            )
        _require_opt_str(self.label, "label")
        if self.coords_norm is not None:
            if type(self.coords_norm) is not tuple or len(self.coords_norm) != 2:
                raise ValueError("coords_norm must be a 2-tuple of ints in [0, 1000]")
            _require_norm_int(self.coords_norm[0], "coords_norm[0]")
            _require_norm_int(self.coords_norm[1], "coords_norm[1]")
        if self.rect_norm is not None:
            if type(self.rect_norm) is not tuple or len(self.rect_norm) != 4:
                raise ValueError("rect_norm must be a 4-tuple of ints in [0, 1000]")
            x1 = _require_norm_int(self.rect_norm[0], "rect_norm[0]")
            y1 = _require_norm_int(self.rect_norm[1], "rect_norm[1]")
            x2 = _require_norm_int(self.rect_norm[2], "rect_norm[2]")
            y2 = _require_norm_int(self.rect_norm[3], "rect_norm[3]")
            if not (x1 < x2 and y1 < y2):
                raise ValueError(
                    f"rect_norm must have positive area (got {self.rect_norm!r})"
                )
        _require_opt_str(self.text, "text")
        _require_str(self.raw_command, "raw_command")


@dataclass(frozen=True, slots=True)
class DispatchResult:
    """Immutable result returned by EffectActuator.dispatch (k_max = 1)."""

    operation_id: str
    submitted: bool
    accepted_input_count: int
    unresolved_ownership: bool
    detail: str = ""

    def __post_init__(self) -> None:
        _require_nonempty_str(self.operation_id, "operation_id")
        _require_bool(self.submitted, "submitted")
        _require_nonneg_int(self.accepted_input_count, "accepted_input_count")
        _require_bool(self.unresolved_ownership, "unresolved_ownership")
        _require_str(self.detail, "detail")


@dataclass(frozen=True, slots=True)
class PostconditionEvidence:
    """Independent post-action evidence used to settle or reconcile a receipt."""

    operation_id: str
    evidence_generation: int
    verified: bool
    proved_no_effect: bool = False

    def __post_init__(self) -> None:
        _require_nonempty_str(self.operation_id, "operation_id")
        _require_pos_int(self.evidence_generation, "evidence_generation")
        _require_bool(self.verified, "verified")
        _require_bool(self.proved_no_effect, "proved_no_effect")
        if self.verified and self.proved_no_effect:
            raise ValueError(
                "PostconditionEvidence cannot set both verified=True and proved_no_effect=True"
            )


@dataclass(frozen=True, slots=True)
class TurnOutcome:
    """Immutable outcome of one TurnOrchestrator.execute_turn call."""

    status: TurnStatus
    state: RuntimeState
    reason_code: str
    dispatched: bool = False
    requires_fresh_observation: bool = False
    operation_id: str | None = None
    policy_outcome: PolicyCheckOutcome | None = None
    dispatch_result: DispatchResult | None = None
    transition: TransitionOutcome | None = None
    hud_view: HudViewModel | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.status, TurnStatus):
            raise TypeError(f"status must be a TurnStatus (got {type(self.status).__name__})")
        if not isinstance(self.state, RuntimeState):
            raise TypeError(f"state must be a RuntimeState (got {type(self.state).__name__})")
        _require_nonempty_str(self.reason_code, "reason_code")
        _require_bool(self.dispatched, "dispatched")
        _require_bool(self.requires_fresh_observation, "requires_fresh_observation")
        _require_opt_nonempty_str(self.operation_id, "operation_id")
        if self.policy_outcome is not None and not isinstance(
            self.policy_outcome, PolicyCheckOutcome
        ):
            raise TypeError("policy_outcome must be a PolicyCheckOutcome or None")
        if self.dispatch_result is not None and not isinstance(
            self.dispatch_result, DispatchResult
        ):
            raise TypeError("dispatch_result must be a DispatchResult or None")
        if self.transition is not None and not isinstance(self.transition, TransitionOutcome):
            raise TypeError("transition must be a TransitionOutcome or None")
        if self.hud_view is not None and not isinstance(self.hud_view, HudViewModel):
            raise TypeError("hud_view must be a HudViewModel or None")


class HaltProbe(Protocol):
    """Read-only probe for independent watchdog STOP state and epoch."""

    def is_halted(self) -> bool: ...

    def watchdog_epoch(self) -> int: ...


class HudRenderer(Protocol):
    """Passive HUD sink receiving redacted state updates and Guide highlights."""

    def render_hud(self, view_model: HudViewModel) -> None: ...


class PolicyGate(Protocol):
    """Independent deterministic policy evaluator."""

    def evaluate(
        self,
        *,
        proposal: ActionProposal,
        observation: ObservationBundle,
        grant_id: str,
        now_ms: int,
        mode: ExecutionMode,
        approval_request_id: str | None = None,
    ) -> PolicyCheckOutcome: ...


class ReceiptJournal(Protocol):
    """Authoritative single-operation receipt journal (k_max = 1)."""

    def has_unresolved(self) -> bool: ...

    def prepare(
        self,
        *,
        operation_id: str,
        grant_id: str,
        action_digest: str,
        now_ms: int,
    ) -> None: ...

    def acknowledge_persisted(self, operation_id: str) -> None: ...

    def cancel_unreleased(self, operation_id: str) -> None: ...

    def record_release(
        self,
        operation_id: str,
        *,
        now_ms: int,
        accepted_input_count: int,
        unresolved_ownership: bool,
    ) -> None: ...

    def on_crash(self) -> int: ...

    def reconcile_verified(
        self, operation_id: str, *, evidence_generation: int
    ) -> None: ...

    def record_no_effect(
        self, operation_id: str, *, evidence_generation: int
    ) -> None: ...


class TargetVerifier(Protocol):
    """Final dispatch-thread live target, focus, and bounds verifier (AC-01)."""

    def verify_live_target(
        self, *, proposal: ActionProposal, observation: ObservationBundle
    ) -> bool: ...


class EffectActuator(Protocol):
    """Effectful OS actuator; strictly forbidden in ExecutionMode.GUIDE."""

    def dispatch(
        self,
        *,
        operation_id: str,
        proposal: ActionProposal,
        observation: ObservationBundle,
    ) -> DispatchResult: ...


class LoopBreaker:
    """Bounded cycle detector catching A/A repeats and A/B/A/B oscillations (AC-30)."""

    def __init__(
        self,
        *,
        max_history: int = DEFAULT_LOOP_MAX_HISTORY,
        max_same_repeat: int = DEFAULT_LOOP_MAX_SAME_REPEAT,
        max_cycle_period: int = DEFAULT_LOOP_MAX_CYCLE_PERIOD,
    ) -> None:
        repeat = _require_int(max_same_repeat, "max_same_repeat")
        if repeat < 2:
            raise ValueError(f"max_same_repeat must be >= 2 (got {repeat})")
        cycle_period = _require_int(max_cycle_period, "max_cycle_period")
        if cycle_period < 2:
            raise ValueError(f"max_cycle_period must be >= 2 (got {cycle_period})")
        history_cap = _require_int(max_history, "max_history")
        min_history = max(4, repeat, cycle_period * 2)
        if history_cap < min_history:
            raise ValueError(
                f"max_history must be >= {min_history} (got {history_cap})"
            )
        self._max_history = history_cap
        self._max_same_repeat = repeat
        self._max_cycle_period = cycle_period
        self._history: deque[tuple[str, str]] = deque(maxlen=history_cap)

    @property
    def max_history(self) -> int:
        return self._max_history

    @property
    def max_same_repeat(self) -> int:
        return self._max_same_repeat

    @property
    def history(self) -> tuple[tuple[str, str], ...]:
        return tuple(self._history)

    def would_loop(self, obs_fingerprint: str, action_digest: str) -> bool:
        """Return True if admitting (obs_fingerprint, action_digest) forms a repeat or cycle."""
        obs_fp = _require_nonempty_str(obs_fingerprint, "obs_fingerprint")
        digest = _require_nonempty_str(action_digest, "action_digest")
        candidate = (obs_fp, digest)

        # 1. Consecutive repeat on unchanged observation state (e.g. A, A).
        trailing_same = 0
        for item in reversed(self._history):
            if item == candidate:
                trailing_same += 1
            else:
                break
        if trailing_same + 1 >= self._max_same_repeat:
            return True

        # 2. Periodic oscillation (e.g. A, B, A, B or A, B, C, A, B, C).
        seq = (*self._history, candidate)
        seq_len = len(seq)
        max_p = min(seq_len // 2, self._max_cycle_period)
        for period in range(2, max_p + 1):
            if seq[-period:] == seq[-2 * period : -period]:
                return True

        return False

    def check_and_record(self, obs_fingerprint: str, action_digest: str) -> bool:
        """Check for a repeat/cycle; return False if blocked, or record and return True."""
        if self.would_loop(obs_fingerprint, action_digest):
            return False
        self._history.append((obs_fingerprint, action_digest))
        return True

    def reset(self) -> None:
        """Clear recorded step history on task or goal change."""
        self._history.clear()


class TurnOrchestrator:
    """Pure deterministic turn orchestrator enforcing Guide isolation and k_max = 1."""

    def __init__(
        self,
        *,
        mode: ExecutionMode,
        halt_probe: HaltProbe,
        hud: HudRenderer,
        policy_gate: PolicyGate,
        journal: ReceiptJournal,
        target_verifier: TargetVerifier,
        actuator: EffectActuator | None = None,
        loop_breaker: LoopBreaker | None = None,
        initial_epoch_pair: EpochPair = (0, 0),
        initial_turn_gen: int = 0,
    ) -> None:
        if not isinstance(mode, ExecutionMode):
            raise TypeError(f"mode must be an ExecutionMode (got {type(mode).__name__})")
        if mode is ExecutionMode.GUIDE and actuator is not None:
            raise ValueError("GUIDE mode forbids an EffectActuator")
        if loop_breaker is not None and not isinstance(loop_breaker, LoopBreaker):
            raise TypeError("loop_breaker must be a LoopBreaker or None")

        self._mode = mode
        self._halt_probe = halt_probe
        self._hud = hud
        self._policy_gate = policy_gate
        self._journal = journal
        self._target_verifier = target_verifier
        self._actuator = actuator
        self._statechart = OrchestratorStatechart(
            mode=mode,
            initial_epoch_pair=initial_epoch_pair,
            initial_turn_gen=initial_turn_gen,
        )
        self._loop_breaker = LoopBreaker() if loop_breaker is None else loop_breaker
        self._last_task_id: str | None = None
        self._last_hud_view: HudViewModel | None = None
        self._pending_acknowledged_op: str | None = None
        self._dispatched_ops: set[str] = set()

    @property
    def mode(self) -> ExecutionMode:
        return self._mode

    @property
    def snapshot(self) -> StateSnapshot:
        return self._statechart.snapshot

    @property
    def state(self) -> RuntimeState:
        return self._statechart.snapshot.state

    @property
    def turn_gen(self) -> int:
        return self._statechart.snapshot.turn_gen

    @property
    def epoch_pair(self) -> EpochPair:
        return self._statechart.snapshot.epoch_pair

    @property
    def loop_breaker(self) -> LoopBreaker:
        return self._loop_breaker

    def reset_loop_breaker(self) -> None:
        """Reset loop history explicitly on task or goal change."""
        self._loop_breaker.reset()
        self._last_task_id = None

    def _is_halted_state(self) -> bool:
        return self._statechart.snapshot.state is RuntimeState.HALTED

    def _record_admitted_step(
        self, *, task_id: str, obs_fp: str, action_digest: str
    ) -> None:
        if self._last_task_id is not None and task_id != self._last_task_id:
            self._loop_breaker.reset()
        self._last_task_id = task_id
        self._loop_breaker.check_and_record(obs_fp, action_digest)

    def _render_hud(
        self,
        message: str,
        *,
        highlight_rect_phys: RectPhys | None = None,
        highlight_label: str | None = None,
        target_ref: str | None = None,
    ) -> HudViewModel:
        view = HudViewModel(
            mode=self._mode,
            state=self.state,
            message=message,
            highlight_rect_phys=highlight_rect_phys,
            highlight_label=highlight_label,
            target_ref=target_ref,
        )
        self._last_hud_view = view
        self._hud.render_hud(view)
        return view

    def _drive_to_await_human(self) -> TransitionOutcome | None:
        state = self.state
        if state is RuntimeState.AWAIT_HUMAN:
            return None
        if state is RuntimeState.IDLE:
            if self.snapshot.unresolved_operations:
                return None
            self._statechart.step(TransitionEvent(TransitionEventKind.SCOPED_TEXT_REQUEST))
            return self._statechart.step(
                TransitionEvent(TransitionEventKind.INSUFFICIENT_EVIDENCE)
            )
        if state is RuntimeState.LISTENING:
            if self.snapshot.unresolved_operations:
                return None
            self._statechart.step(TransitionEvent(TransitionEventKind.PTT_COMMAND))
            return self._statechart.step(
                TransitionEvent(TransitionEventKind.INSUFFICIENT_EVIDENCE)
            )
        if state is RuntimeState.OBSERVING:
            return self._statechart.step(
                TransitionEvent(TransitionEventKind.INSUFFICIENT_EVIDENCE)
            )
        if state is RuntimeState.FAST_JIT:
            self._statechart.step(TransitionEvent(TransitionEventKind.GUARD_HOLDS))
            return self._statechart.step(TransitionEvent(TransitionEventKind.CONFIRM_OR_CLARIFY))
        if state is RuntimeState.SYS1_INFER:
            return self._statechart.step(
                TransitionEvent(TransitionEventKind.PROPOSAL_INVALID_OR_AMBIGUOUS)
            )
        if state is RuntimeState.SYS2_RECOVER:
            return self._statechart.step(
                TransitionEvent(TransitionEventKind.RECOVERY_EXHAUSTED)
            )
        if state is RuntimeState.POLICY_CHECK:
            return self._statechart.step(TransitionEvent(TransitionEventKind.CONFIRM_OR_CLARIFY))
        return None

    def _drive_to_policy_check(self, *, has_approval_id: bool) -> TransitionOutcome | None:
        state = self.state
        if state is RuntimeState.POLICY_CHECK:
            return None
        if state is RuntimeState.IDLE:
            if self.snapshot.unresolved_operations:
                return None
            self._statechart.step(TransitionEvent(TransitionEventKind.SCOPED_TEXT_REQUEST))
            return self._statechart.step(
                TransitionEvent(TransitionEventKind.DETERMINISTIC_CANDIDATE)
            )
        if state is RuntimeState.LISTENING:
            if self.snapshot.unresolved_operations:
                return None
            self._statechart.step(TransitionEvent(TransitionEventKind.PTT_COMMAND))
            return self._statechart.step(
                TransitionEvent(TransitionEventKind.DETERMINISTIC_CANDIDATE)
            )
        if state is RuntimeState.OBSERVING:
            return self._statechart.step(
                TransitionEvent(TransitionEventKind.DETERMINISTIC_CANDIDATE)
            )
        if state is RuntimeState.FAST_JIT:
            return self._statechart.step(TransitionEvent(TransitionEventKind.GUARD_HOLDS))
        if state in (RuntimeState.SYS1_INFER, RuntimeState.SYS2_RECOVER):
            return self._statechart.step(TransitionEvent(TransitionEventKind.PROPOSAL_COMPLETE))
        if state is RuntimeState.AWAIT_HUMAN and has_approval_id:
            if self.snapshot.manual_resolution_pending:
                return None
            return self._statechart.step(
                TransitionEvent(TransitionEventKind.HUMAN_DECISION_BOUND)
            )
        return None

    def poll_halt(self) -> TransitionOutcome | None:
        """Check independent HaltProbe; if halted, preempt into HALTED and update HUD.

        Fails closed into PEER_LOST -> HALTED if HaltProbe raises or returns invalid data.
        """
        completed = False
        try:
            try:
                halted = self._halt_probe.is_halted()
                if type(halted) is not bool:
                    raise TypeError(
                        f"HaltProbe.is_halted() must return bool (got {type(halted).__name__})"
                    )
                if not halted:
                    completed = True
                    return None
                w_epoch = _require_nonneg_int(
                    self._halt_probe.watchdog_epoch(), "HaltProbe.watchdog_epoch()"
                )
            except (OSError, RuntimeError):
                outcome = self._statechart.step(TransitionEvent(TransitionEventKind.PEER_LOST))
                self._render_hud("Halted: watchdog probe error")
                completed = True
                return outcome

            outcome = self._statechart.step(
                TransitionEvent(TransitionEventKind.STOP, watchdog_epoch=w_epoch)
            )
            self._render_hud("Halted: STOP active")
            completed = True
            return outcome
        finally:
            if not completed:
                self._statechart.step(TransitionEvent(TransitionEventKind.PEER_LOST))
                self._render_hud("Halted: watchdog probe error")

    def apply_global_events(self, events: Sequence[TransitionEvent]) -> TransitionOutcome:
        """Route Priority 1-3, admin, and user-interaction events into the statechart."""
        event_list = list(events)
        for ev in event_list:
            if not isinstance(ev, TransitionEvent):
                raise TypeError("events entries must be TransitionEvent")
            if ev.kind in _INTERNAL_ONLY_EVENTS:
                raise ValueError(
                    f"internal execution event {ev.kind.value!r} must go through execute_turn"
                )

        probe_ok = False
        try:
            try:
                halted = self._halt_probe.is_halted()
                if type(halted) is not bool:
                    raise TypeError(
                        f"HaltProbe.is_halted() must return bool (got {type(halted).__name__})"
                    )
                if halted and not any(ev.kind is TransitionEventKind.STOP for ev in event_list):
                    w_epoch = _require_nonneg_int(
                        self._halt_probe.watchdog_epoch(), "HaltProbe.watchdog_epoch()"
                    )
                    event_list.insert(
                        0, TransitionEvent(TransitionEventKind.STOP, watchdog_epoch=w_epoch)
                    )
            except (OSError, RuntimeError):
                event_list.insert(0, TransitionEvent(TransitionEventKind.PEER_LOST))
            probe_ok = True
        finally:
            if not probe_ok:
                self._statechart.step(TransitionEvent(TransitionEventKind.PEER_LOST))
                self._render_hud("Halted: watchdog probe error")

        outcome = self._statechart.step_batch(event_list)
        prev_state = outcome.prev_state
        new_state = outcome.snapshot.state

        if new_state is RuntimeState.HALTED:
            self._render_hud("Halted")
        elif new_state is RuntimeState.SUSPENDED_GAME:
            self._render_hud("Suspended: game conflict")
        elif (
            prev_state is RuntimeState.GUIDE_WAIT_CLICK
            and new_state is not RuntimeState.GUIDE_WAIT_CLICK
        ):
            # Explicitly retire any active Guide highlight on user action or preemption.
            self._render_hud("")
        elif new_state is RuntimeState.RECONCILING:
            self._render_hud("Reconciling unresolved operation")
        elif new_state is RuntimeState.IDLE and prev_state is not RuntimeState.IDLE:
            self._render_hud("")

        return outcome

    def execute_turn(
        self,
        *,
        grant_id: str,
        observation: ObservationBundle,
        proposal: ActionProposal,
        operation_id: str | None,
        now_ms: int,
        approval_request_id: str | None = None,
        persist_ack: bool = True,
    ) -> TurnOutcome:
        """Execute one deterministic turn enforcing halt, protection, loop, policy, and TOCTOU."""
        _require_nonempty_str(grant_id, "grant_id")
        if not isinstance(observation, ObservationBundle):
            raise TypeError(
                f"observation must be an ObservationBundle (got {type(observation).__name__})"
            )
        if not isinstance(proposal, ActionProposal):
            raise TypeError(f"proposal must be an ActionProposal (got {type(proposal).__name__})")
        _require_opt_nonempty_str(operation_id, "operation_id")
        _require_nonneg_int(now_ms, "now_ms")
        _require_opt_nonempty_str(approval_request_id, "approval_request_id")
        _require_bool(persist_ack, "persist_ack")

        # Step 1: Independent HaltProbe check first (Priority 1).
        halt_out = self.poll_halt()
        if halt_out is not None:
            return TurnOutcome(
                status=TurnStatus.HALTED,
                state=self.state,
                reason_code="halted_by_watchdog",
                dispatched=False,
                transition=halt_out,
                hud_view=self._last_hud_view,
            )

        if self.state is RuntimeState.HALTED:
            hud = self._render_hud("Halted")
            return TurnOutcome(
                status=TurnStatus.HALTED,
                state=self.state,
                reason_code="orchestrator_halted",
                dispatched=False,
                hud_view=hud,
            )

        if self.state is RuntimeState.SUSPENDED_GAME:
            hud = self._render_hud("Suspended: game conflict")
            return TurnOutcome(
                status=TurnStatus.SUSPENDED_GAME,
                state=self.state,
                reason_code="suspended_game",
                dispatched=False,
                hud_view=hud,
            )

        # Reject observations from an older watchdog epoch (pre-STOP stale capture).
        if observation.epoch_pair[0] < self.epoch_pair[0]:
            t_out = self._drive_to_await_human()
            hud = self._render_hud("Handoff: stale observation epoch")
            return TurnOutcome(
                status=TurnStatus.HANDOFF,
                state=self.state,
                reason_code="stale_watchdog_epoch",
                dispatched=False,
                requires_fresh_observation=True,
                transition=t_out,
                hud_view=hud,
            )

        # Step 2: Fail closed on protected/game surfaces, unknown protection flags, or UIA timeout.
        is_protected_surface = (
            observation.protection == "RESTRICTED"
            or observation.is_elevated is True
            or observation.focused_is_password is True
            or observation.has_auth_or_password_screen is True
        )
        if is_protected_surface:
            p2_events: list[TransitionEvent] = [
                TransitionEvent(TransitionEventKind.PROTECTED_SURFACE)
            ]
            if observation.is_secure_or_fullscreen_game is True:
                p2_events.append(TransitionEvent(TransitionEventKind.GAME_CONFLICT))
            t_out = self._statechart.step_batch(p2_events)
            hud = self._render_hud("Halted: protected surface")
            return TurnOutcome(
                status=TurnStatus.HALTED,
                state=self.state,
                reason_code="protected_surface",
                dispatched=False,
                transition=t_out,
                hud_view=hud,
            )

        if observation.is_secure_or_fullscreen_game is True:
            t_out = self._statechart.step(TransitionEvent(TransitionEventKind.GAME_CONFLICT))
            hud = self._render_hud("Suspended: game conflict")
            return TurnOutcome(
                status=TurnStatus.SUSPENDED_GAME,
                state=self.state,
                reason_code="suspended_game",
                dispatched=False,
                transition=t_out,
                hud_view=hud,
            )

        if (
            observation.protection != "PERMITTED"
            or observation.is_elevated is None
            or observation.focused_is_password is None
            or observation.has_auth_or_password_screen is None
            or observation.is_secure_or_fullscreen_game is None
            or not observation.fg_exe.strip()
        ):
            t_out = self._drive_to_await_human()
            hud = self._render_hud("Handoff: unknown protection state")
            return TurnOutcome(
                status=TurnStatus.HANDOFF,
                state=self.state,
                reason_code="unknown_protection_state",
                dispatched=False,
                requires_fresh_observation=True,
                transition=t_out,
                hud_view=hud,
            )

        if observation.uia_timed_out:
            t_out = self._drive_to_await_human()
            hud = self._render_hud("Handoff: UIA observation timed out")
            return TurnOutcome(
                status=TurnStatus.HANDOFF,
                state=self.state,
                reason_code="uia_timed_out",
                dispatched=False,
                requires_fresh_observation=True,
                transition=t_out,
                hud_view=hud,
            )

        # Block new turns while unresolved/manual states or active Guide highlight are pending.
        if self.state in (RuntimeState.SETTLE_VERIFY, RuntimeState.RECONCILING):
            hud = self._render_hud("Handoff: unresolved operation pending")
            return TurnOutcome(
                status=TurnStatus.HANDOFF,
                state=self.state,
                reason_code="unresolved_operation_pending",
                dispatched=False,
                hud_view=hud,
            )

        if self.state is RuntimeState.GUIDE_WAIT_CLICK:
            return TurnOutcome(
                status=TurnStatus.HANDOFF,
                state=self.state,
                reason_code="awaiting_guide_click",
                dispatched=False,
                hud_view=self._last_hud_view,
            )

        if self.state is RuntimeState.AWAIT_HUMAN:
            if self.snapshot.manual_resolution_pending:
                hud = self._render_hud("Handoff: manual resolution required")
                return TurnOutcome(
                    status=TurnStatus.HANDOFF,
                    state=self.state,
                    reason_code="manual_resolution_required",
                    dispatched=False,
                    hud_view=hud,
                )
            if approval_request_id is None:
                hud = self._render_hud("Handoff: awaiting human decision")
                return TurnOutcome(
                    status=TurnStatus.HANDOFF,
                    state=self.state,
                    reason_code="awaiting_human_decision",
                    dispatched=False,
                    hud_view=hud,
                )

        if self.state is RuntimeState.EXECUTING:
            hud = self._render_hud("Handoff: execution already in progress")
            return TurnOutcome(
                status=TurnStatus.HANDOFF,
                state=self.state,
                reason_code="execution_already_in_progress",
                dispatched=False,
                hud_view=hud,
            )

        # Step 3: LoopBreaker check (defer task_id reset until AFTER policy admission).
        obs_fp = compute_observation_fingerprint(observation)
        same_task = self._last_task_id is None or observation.task_id == self._last_task_id
        if same_task and self._loop_breaker.would_loop(obs_fp, proposal.action_digest):
            t_out = self._drive_to_await_human()
            hud = self._render_hud("Handoff: loop cycle detected")
            return TurnOutcome(
                status=TurnStatus.HANDOFF,
                state=self.state,
                reason_code="loop_cycle_detected",
                dispatched=False,
                transition=t_out,
                hud_view=hud,
            )

        # Step 4: Drive statechart to POLICY_CHECK and invoke PolicyGate.
        self._drive_to_policy_check(has_approval_id=(approval_request_id is not None))
        if self.state is not RuntimeState.POLICY_CHECK:
            hud = self._render_hud("Handoff: unable to enter policy check")
            return TurnOutcome(
                status=TurnStatus.HANDOFF,
                state=self.state,
                reason_code="unresolved_operation_pending"
                if self.snapshot.unresolved_operations
                else "invalid_turn_state",
                dispatched=False,
                hud_view=hud,
            )

        policy_outcome = self._policy_gate.evaluate(
            proposal=proposal,
            observation=observation,
            grant_id=grant_id,
            now_ms=now_ms,
            mode=self._mode,
            approval_request_id=approval_request_id,
        )
        if not isinstance(policy_outcome, PolicyCheckOutcome):
            raise TypeError(
                "PolicyGate.evaluate() must return a PolicyCheckOutcome "
                f"(got {type(policy_outcome).__name__})"
            )

        if policy_outcome.action_digest != proposal.action_digest:
            t_out = self._statechart.step(TransitionEvent(TransitionEventKind.CONFIRM_OR_CLARIFY))
            hud = self._render_hud("Handoff: action digest mismatch")
            return TurnOutcome(
                status=TurnStatus.HANDOFF,
                state=self.state,
                reason_code="action_digest_mismatch",
                dispatched=False,
                policy_outcome=policy_outcome,
                transition=t_out,
                hud_view=hud,
            )

        if policy_outcome.decision is PolicyVerdictKind.DENY:
            t_out = self._statechart.step(
                TransitionEvent(TransitionEventKind.VERIFIED_COMPLETE_OR_REFUSED)
            )
            hud = self._render_hud(f"Refused ({policy_outcome.reason_code})")
            return TurnOutcome(
                status=TurnStatus.DENIED,
                state=self.state,
                reason_code=policy_outcome.reason_code,
                dispatched=False,
                requires_fresh_observation=policy_outcome.requires_fresh_observation,
                policy_outcome=policy_outcome,
                transition=t_out,
                hud_view=hud,
            )

        if policy_outcome.decision is PolicyVerdictKind.HANDOFF:
            t_out = self._statechart.step(TransitionEvent(TransitionEventKind.CONFIRM_OR_CLARIFY))
            hud = self._render_hud(f"Handoff required ({policy_outcome.reason_code})")
            return TurnOutcome(
                status=TurnStatus.HANDOFF,
                state=self.state,
                reason_code=policy_outcome.reason_code,
                dispatched=False,
                requires_fresh_observation=policy_outcome.requires_fresh_observation,
                policy_outcome=policy_outcome,
                transition=t_out,
                hud_view=hud,
            )

        if policy_outcome.decision is PolicyVerdictKind.REQUIRE_APPROVAL:
            t_out = self._statechart.step(TransitionEvent(TransitionEventKind.CONFIRM_OR_CLARIFY))
            hud = self._render_hud(f"Approval required ({policy_outcome.reason_code})")
            return TurnOutcome(
                status=TurnStatus.AWAIT_APPROVAL,
                state=self.state,
                reason_code=policy_outcome.reason_code,
                dispatched=False,
                requires_fresh_observation=policy_outcome.requires_fresh_observation,
                policy_outcome=policy_outcome,
                transition=t_out,
                hud_view=hud,
            )

        # ALLOW: never allow a policy or proposal mismatch to downgrade an effect into PURE_READ.
        effective_level = max(proposal.effect_level, policy_outcome.effect_level)

        # Step 5: PURE_READ path (0 dispatches).
        if effective_level is EffectLevel.PURE_READ:
            return self._execute_pure_read(
                obs_fp=obs_fp,
                observation=observation,
                proposal=proposal,
                policy_outcome=policy_outcome,
            )

        # Step 6: Effectful path (hard-forbidden in GUIDE; pre-release crash & TOCTOU boundary).
        return self._execute_effectful(
            obs_fp=obs_fp,
            grant_id=grant_id,
            observation=observation,
            proposal=proposal,
            policy_outcome=policy_outcome,
            operation_id=operation_id,
            now_ms=now_ms,
            persist_ack=persist_ack,
        )

    def _execute_pure_read(
        self,
        *,
        obs_fp: str,
        observation: ObservationBundle,
        proposal: ActionProposal,
        policy_outcome: PolicyCheckOutcome,
    ) -> TurnOutcome:
        verb = proposal.verb
        if self._mode is ExecutionMode.GUIDE and verb not in _GUIDE_ALLOWED_VERBS:
            t_out = self._statechart.step(
                TransitionEvent(TransitionEventKind.VERIFIED_COMPLETE_OR_REFUSED)
            )
            hud = self._render_hud("Refused (guide_forbids_action)")
            return TurnOutcome(
                status=TurnStatus.DENIED,
                state=self.state,
                reason_code="guide_forbids_action",
                dispatched=False,
                policy_outcome=policy_outcome,
                transition=t_out,
                hud_view=hud,
            )

        if verb not in _PURE_READ_VERBS or (
            verb == "fs" and not proposal.raw_command.startswith("fs list ")
        ):
            t_out = self._statechart.step(
                TransitionEvent(TransitionEventKind.VERIFIED_COMPLETE_OR_REFUSED)
            )
            hud = self._render_hud("Refused (invalid_pure_read_verb)")
            return TurnOutcome(
                status=TurnStatus.DENIED,
                state=self.state,
                reason_code="invalid_pure_read_verb",
                dispatched=False,
                policy_outcome=policy_outcome,
                transition=t_out,
                hud_view=hud,
            )

        if verb == "mark":
            if self._mode is not ExecutionMode.GUIDE:
                t_out = self._statechart.step(
                    TransitionEvent(TransitionEventKind.VERIFIED_COMPLETE_OR_REFUSED)
                )
                hud = self._render_hud("Refused (mark_only_in_guide)")
                return TurnOutcome(
                    status=TurnStatus.DENIED,
                    state=self.state,
                    reason_code="mark_only_in_guide",
                    dispatched=False,
                    policy_outcome=policy_outcome,
                    transition=t_out,
                    hud_view=hud,
                )

            highlight_rect: RectPhys | None = None
            if proposal.target_ref is not None:
                node = observation.node_map.get(proposal.target_ref)
                if node is None:
                    t_out = self._statechart.step(
                        TransitionEvent(TransitionEventKind.CONFIRM_OR_CLARIFY)
                    )
                    hud = self._render_hud("Handoff: target missing for mark")
                    return TurnOutcome(
                        status=TurnStatus.HANDOFF,
                        state=self.state,
                        reason_code="stale_or_missing_target",
                        dispatched=False,
                        policy_outcome=policy_outcome,
                        transition=t_out,
                        hud_view=hud,
                    )
                highlight_rect = node.rect_phys
            elif proposal.rect_norm is not None:
                try:
                    highlight_rect = _project_norm_rect_to_phys(
                        proposal.rect_norm, observation.capture_rect_phys
                    )
                except ValueError:
                    t_out = self._statechart.step(
                        TransitionEvent(TransitionEventKind.CONFIRM_OR_CLARIFY)
                    )
                    hud = self._render_hud("Handoff: invalid capture geometry")
                    return TurnOutcome(
                        status=TurnStatus.HANDOFF,
                        state=self.state,
                        reason_code="invalid_capture_rect",
                        dispatched=False,
                        policy_outcome=policy_outcome,
                        transition=t_out,
                        hud_view=hud,
                    )
            else:
                t_out = self._statechart.step(
                    TransitionEvent(TransitionEventKind.CONFIRM_OR_CLARIFY)
                )
                hud = self._render_hud("Handoff: missing mark target")
                return TurnOutcome(
                    status=TurnStatus.HANDOFF,
                    state=self.state,
                    reason_code="missing_mark_target",
                    dispatched=False,
                    policy_outcome=policy_outcome,
                    transition=t_out,
                    hud_view=hud,
                )

            self._record_admitted_step(
                task_id=observation.task_id,
                obs_fp=obs_fp,
                action_digest=proposal.action_digest,
            )
            t_out = self._statechart.step(TransitionEvent(TransitionEventKind.GUIDE_MARK_READY))
            hud = self._render_hud(
                proposal.label or "",
                highlight_rect_phys=highlight_rect,
                highlight_label=proposal.label,
                target_ref=proposal.target_ref,
            )
            return TurnOutcome(
                status=TurnStatus.GUIDE_MARKED,
                state=self.state,
                reason_code=policy_outcome.reason_code,
                dispatched=False,
                policy_outcome=policy_outcome,
                transition=t_out,
                hud_view=hud,
            )

        self._record_admitted_step(
            task_id=observation.task_id,
            obs_fp=obs_fp,
            action_digest=proposal.action_digest,
        )
        if verb == "done":
            t_out = self._statechart.step(
                TransitionEvent(TransitionEventKind.VERIFIED_COMPLETE_OR_REFUSED)
            )
            hud = self._render_hud(proposal.text or "Completed")
        elif verb == "ask":
            t_out = self._statechart.step(TransitionEvent(TransitionEventKind.CONFIRM_OR_CLARIFY))
            hud = self._render_hud(proposal.text or "Clarification required")
        else:
            # say, wait, zoom, recall, fs list
            t_out = self._statechart.step(TransitionEvent(TransitionEventKind.WAIT_OR_REOBSERVE))
            default_msg = {
                "wait": "Waiting to settle",
                "zoom": "Refining observation",
                "recall": "Recalling authorized frame",
                "fs": "Listed scoped files",
            }.get(verb, "")
            hud = self._render_hud(proposal.text if proposal.text is not None else default_msg)

        return TurnOutcome(
            status=TurnStatus.PURE_READ_COMPLETED,
            state=self.state,
            reason_code=policy_outcome.reason_code,
            dispatched=False,
            policy_outcome=policy_outcome,
            transition=t_out,
            hud_view=hud,
        )

    def _execute_effectful(
        self,
        *,
        obs_fp: str,
        grant_id: str,
        observation: ObservationBundle,
        proposal: ActionProposal,
        policy_outcome: PolicyCheckOutcome,
        operation_id: str | None,
        now_ms: int,
        persist_ack: bool,
    ) -> TurnOutcome:
        if self._mode is ExecutionMode.GUIDE:
            t_out = self._statechart.step(
                TransitionEvent(TransitionEventKind.VERIFIED_COMPLETE_OR_REFUSED)
            )
            hud = self._render_hud("Refused (guide_forbids_effects)")
            return TurnOutcome(
                status=TurnStatus.DENIED,
                state=self.state,
                reason_code="guide_forbids_effects",
                dispatched=False,
                policy_outcome=policy_outcome,
                transition=t_out,
                hud_view=hud,
            )

        if self._actuator is None:
            t_out = self._statechart.step(TransitionEvent(TransitionEventKind.CONFIRM_OR_CLARIFY))
            hud = self._render_hud("Handoff: actuator unavailable")
            return TurnOutcome(
                status=TurnStatus.HANDOFF,
                state=self.state,
                reason_code="actuator_unavailable",
                dispatched=False,
                policy_outcome=policy_outcome,
                transition=t_out,
                hud_view=hud,
            )

        if operation_id is None:
            t_out = self._statechart.step(TransitionEvent(TransitionEventKind.CONFIRM_OR_CLARIFY))
            hud = self._render_hud("Handoff: missing operation ID")
            return TurnOutcome(
                status=TurnStatus.HANDOFF,
                state=self.state,
                reason_code="missing_operation_id",
                dispatched=False,
                policy_outcome=policy_outcome,
                transition=t_out,
                hud_view=hud,
            )

        if self._journal.has_unresolved() or bool(self.snapshot.unresolved_operations):
            t_out = self._statechart.step(TransitionEvent(TransitionEventKind.CONFIRM_OR_CLARIFY))
            hud = self._render_hud("Handoff: unresolved operation pending")
            return TurnOutcome(
                status=TurnStatus.HANDOFF,
                state=self.state,
                reason_code="unresolved_operation_pending",
                dispatched=False,
                operation_id=operation_id,
                policy_outcome=policy_outcome,
                transition=t_out,
                hud_view=hud,
            )

        if operation_id in self._dispatched_ops:
            t_out = self._statechart.step(TransitionEvent(TransitionEventKind.CONFIRM_OR_CLARIFY))
            hud = self._render_hud("Handoff: duplicate operation ID")
            return TurnOutcome(
                status=TurnStatus.HANDOFF,
                state=self.state,
                reason_code="duplicate_operation_id",
                dispatched=False,
                operation_id=operation_id,
                policy_outcome=policy_outcome,
                transition=t_out,
                hud_view=hud,
            )

        permit_out = self._statechart.step(
            TransitionEvent(TransitionEventKind.EFFECT_PERMIT_ISSUED)
        )
        if self.state is not RuntimeState.EXECUTING:
            hud = self._render_hud("Handoff: effect permit refused")
            return TurnOutcome(
                status=TurnStatus.HANDOFF,
                state=self.state,
                reason_code="effect_permit_refused",
                dispatched=False,
                operation_id=operation_id,
                policy_outcome=policy_outcome,
                transition=permit_out,
                hud_view=hud,
            )

        # 6a. Prepare receipt before persistence I/O.
        try:
            self._journal.prepare(
                operation_id=operation_id,
                grant_id=grant_id,
                action_digest=policy_outcome.action_digest,
                now_ms=now_ms,
            )
        except ValueError:
            t_out = self._statechart.step(
                TransitionEvent(TransitionEventKind.GUARD_FAILED_BEFORE_RELEASE)
            )
            hud = self._render_hud("Aborted before release: receipt prepare failed")
            return TurnOutcome(
                status=TurnStatus.GUARD_FAILED,
                state=self.state,
                reason_code="journal_prepare_failed",
                dispatched=False,
                operation_id=operation_id,
                policy_outcome=policy_outcome,
                transition=t_out,
                hud_view=hud,
            )

        # 6b. Persistence not acknowledged -> cancel unreleased, 0 dispatches.
        if not persist_ack:
            self._journal.cancel_unreleased(operation_id)
            t_out = self._statechart.step(
                TransitionEvent(TransitionEventKind.GUARD_FAILED_BEFORE_RELEASE)
            )
            hud = self._render_hud("Aborted before release: persistence not acknowledged")
            return TurnOutcome(
                status=TurnStatus.GUARD_FAILED,
                state=self.state,
                reason_code="persistence_not_acknowledged",
                dispatched=False,
                operation_id=operation_id,
                policy_outcome=policy_outcome,
                transition=t_out,
                hud_view=hud,
            )

        # 6c. Persist intent acknowledged -> now PENDING across crash boundary.
        ack_completed = False
        try:
            self._journal.acknowledge_persisted(operation_id)
            ack_completed = True
        finally:
            if not ack_completed and not self._is_halted_state():
                self._journal.cancel_unreleased(operation_id)
                self._statechart.step(
                    TransitionEvent(TransitionEventKind.GUARD_FAILED_BEFORE_RELEASE)
                )
                self._render_hud("Aborted before release: receipt acknowledgement failed")
        self._pending_acknowledged_op = operation_id

        # 6d. Recheck HaltProbe AND TargetVerifier AFTER persistence ack, BEFORE dispatch (AC-01).
        halt_after_ack = self.poll_halt()
        if halt_after_ack is not None:
            self._pending_acknowledged_op = None
            self._journal.cancel_unreleased(operation_id)
            return TurnOutcome(
                status=TurnStatus.HALTED,
                state=self.state,
                reason_code="halted_after_persist_ack",
                dispatched=False,
                operation_id=operation_id,
                policy_outcome=policy_outcome,
                transition=halt_after_ack,
                hud_view=self._last_hud_view,
            )

        verifier_handled = False
        try:
            try:
                target_ok = self._target_verifier.verify_live_target(
                    proposal=proposal, observation=observation
                )
            except (OSError, RuntimeError):
                verifier_handled = True
                if self._is_halted_state():
                    self._pending_acknowledged_op = None
                    return TurnOutcome(
                        status=TurnStatus.HALTED,
                        state=self.state,
                        reason_code="halted_during_target_recheck",
                        dispatched=False,
                        operation_id=operation_id,
                        policy_outcome=policy_outcome,
                        hud_view=self._last_hud_view,
                    )
                self._pending_acknowledged_op = None
                self._journal.cancel_unreleased(operation_id)
                t_out = self._statechart.step(
                    TransitionEvent(TransitionEventKind.GUARD_FAILED_BEFORE_RELEASE)
                )
                hud = self._render_hud("Aborted before release: live target verification failed")
                return TurnOutcome(
                    status=TurnStatus.GUARD_FAILED,
                    state=self.state,
                    reason_code="target_verification_error",
                    dispatched=False,
                    requires_fresh_observation=True,
                    operation_id=operation_id,
                    policy_outcome=policy_outcome,
                    transition=t_out,
                    hud_view=hud,
                )

            if type(target_ok) is not bool:
                raise TypeError(
                    "TargetVerifier.verify_live_target() must return bool "
                    f"(got {type(target_ok).__name__})"
                )
            verifier_handled = True
        finally:
            if not verifier_handled:
                self._pending_acknowledged_op = None
                if not self._is_halted_state():
                    self._journal.cancel_unreleased(operation_id)
                    self._statechart.step(
                        TransitionEvent(TransitionEventKind.GUARD_FAILED_BEFORE_RELEASE)
                    )
                    self._render_hud("Aborted before release: live target verification failed")

        # If a crash/halt occurred during target recheck (e.g. simulated crash after ack),
        # preserve the crash-unknown receipt and do NOT cancel or dispatch.
        if self._is_halted_state():
            self._pending_acknowledged_op = None
            return TurnOutcome(
                status=TurnStatus.HALTED,
                state=self.state,
                reason_code="halted_during_target_recheck",
                dispatched=False,
                operation_id=operation_id,
                policy_outcome=policy_outcome,
                hud_view=self._last_hud_view,
            )

        if not target_ok:
            self._pending_acknowledged_op = None
            self._journal.cancel_unreleased(operation_id)
            t_out = self._statechart.step(
                TransitionEvent(TransitionEventKind.GUARD_FAILED_BEFORE_RELEASE)
            )
            hud = self._render_hud("Aborted before release: live target changed")
            return TurnOutcome(
                status=TurnStatus.GUARD_FAILED,
                state=self.state,
                reason_code="target_changed_before_release",
                dispatched=False,
                requires_fresh_observation=True,
                operation_id=operation_id,
                policy_outcome=policy_outcome,
                transition=t_out,
                hud_view=hud,
            )

        # Final STOP recheck AFTER verify_live_target() and strictly BEFORE actuator.dispatch().
        halt_before_dispatch = self.poll_halt()
        if halt_before_dispatch is not None:
            self._pending_acknowledged_op = None
            self._journal.cancel_unreleased(operation_id)
            return TurnOutcome(
                status=TurnStatus.HALTED,
                state=self.state,
                reason_code="halted_before_dispatch",
                dispatched=False,
                operation_id=operation_id,
                policy_outcome=policy_outcome,
                transition=halt_before_dispatch,
                hud_view=self._last_hud_view,
            )

        # 6e. Cross the uncertainty boundary at most once (k_max = 1).
        self._record_admitted_step(
            task_id=observation.task_id,
            obs_fp=obs_fp,
            action_digest=proposal.action_digest,
        )
        self._dispatched_ops.add(operation_id)
        dispatch_settled = False
        try:
            try:
                dispatch_result = self._actuator.dispatch(
                    operation_id=operation_id,
                    proposal=proposal,
                    observation=observation,
                )
            except (OSError, RuntimeError):
                if self._is_halted_state():
                    self._pending_acknowledged_op = None
                    dispatch_settled = True
                    return TurnOutcome(
                        status=TurnStatus.HALTED,
                        state=self.state,
                        reason_code="crash_during_dispatch",
                        dispatched=True,
                        operation_id=operation_id,
                        policy_outcome=policy_outcome,
                        hud_view=self._last_hud_view,
                    )
                self._journal.record_release(
                    operation_id,
                    now_ms=now_ms,
                    accepted_input_count=0,
                    unresolved_ownership=True,
                )
                self._pending_acknowledged_op = None
                t_out = self._statechart.step(
                    TransitionEvent(
                        TransitionEventKind.EFFECT_PARTIAL_OR_UNKNOWN,
                        operation_id=operation_id,
                    )
                )
                hud = self._render_hud("Reconciling uncertain action outcome")
                dispatch_settled = True
                return TurnOutcome(
                    status=TurnStatus.RECONCILING,
                    state=self.state,
                    reason_code="dispatch_exception_unknown_outcome",
                    dispatched=True,
                    operation_id=operation_id,
                    policy_outcome=policy_outcome,
                    transition=t_out,
                    hud_view=hud,
                )

            if not isinstance(dispatch_result, DispatchResult):
                raise TypeError(
                    "EffectActuator.dispatch() must return a DispatchResult "
                    f"(got {type(dispatch_result).__name__})"
                )
            if dispatch_result.operation_id != operation_id:
                raise ValueError(
                    f"DispatchResult.operation_id {dispatch_result.operation_id!r} "
                    f"does not match requested {operation_id!r}"
                )

            if self._is_halted_state():
                self._pending_acknowledged_op = None
                dispatch_settled = True
                return TurnOutcome(
                    status=TurnStatus.HALTED,
                    state=self.state,
                    reason_code="crash_during_dispatch",
                    dispatched=True,
                    operation_id=operation_id,
                    policy_outcome=policy_outcome,
                    dispatch_result=dispatch_result,
                    hud_view=self._last_hud_view,
                )

            self._journal.record_release(
                operation_id,
                now_ms=now_ms,
                accepted_input_count=dispatch_result.accepted_input_count,
                unresolved_ownership=dispatch_result.unresolved_ownership,
            )
            self._pending_acknowledged_op = None

            if dispatch_result.submitted and not dispatch_result.unresolved_ownership:
                t_out = self._statechart.step(
                    TransitionEvent(
                        TransitionEventKind.EFFECT_SUBMITTED,
                        operation_id=operation_id,
                    )
                )
                hud = self._render_hud("Action submitted; verifying outcome")
                dispatch_settled = True
                return TurnOutcome(
                    status=TurnStatus.SUBMITTED,
                    state=self.state,
                    reason_code=policy_outcome.reason_code,
                    dispatched=True,
                    operation_id=operation_id,
                    policy_outcome=policy_outcome,
                    dispatch_result=dispatch_result,
                    transition=t_out,
                    hud_view=hud,
                )

            t_out = self._statechart.step(
                TransitionEvent(
                    TransitionEventKind.EFFECT_PARTIAL_OR_UNKNOWN,
                    operation_id=operation_id,
                )
            )
            hud = self._render_hud("Reconciling uncertain action outcome")
            dispatch_settled = True
            return TurnOutcome(
                status=TurnStatus.RECONCILING,
                state=self.state,
                reason_code="partial_or_unresolved_dispatch",
                dispatched=True,
                operation_id=operation_id,
                policy_outcome=policy_outcome,
                dispatch_result=dispatch_result,
                transition=t_out,
                hud_view=hud,
            )
        finally:
            if not dispatch_settled:
                self._pending_acknowledged_op = None
                if not self._is_halted_state():
                    self._journal.record_release(
                        operation_id,
                        now_ms=now_ms,
                        accepted_input_count=0,
                        unresolved_ownership=True,
                    )
                    self._statechart.step(
                        TransitionEvent(
                            TransitionEventKind.EFFECT_PARTIAL_OR_UNKNOWN,
                            operation_id=operation_id,
                        )
                    )
                    self._render_hud("Reconciling uncertain action outcome")

    def settle_postcondition(self, evidence: PostconditionEvidence) -> TransitionOutcome:
        """Settle an unresolved operation using independent postcondition evidence."""
        if not isinstance(evidence, PostconditionEvidence):
            raise TypeError(
                f"evidence must be a PostconditionEvidence (got {type(evidence).__name__})"
            )

        # Priority 1 STOP check before settling so late evidence never rearms after halt.
        self.poll_halt()

        if evidence.verified:
            self._journal.reconcile_verified(
                evidence.operation_id,
                evidence_generation=evidence.evidence_generation,
            )
            cur = self._statechart.snapshot.state
            if cur is RuntimeState.SETTLE_VERIFY:
                out = self._statechart.step(
                    TransitionEvent(
                        TransitionEventKind.EFFECT_VERIFIED,
                        operation_id=evidence.operation_id,
                    )
                )
            elif cur is RuntimeState.RECONCILING:
                out = self._statechart.step(
                    TransitionEvent(
                        TransitionEventKind.RECONCILED_INDEPENDENTLY,
                        operation_id=evidence.operation_id,
                    )
                )
            else:
                out = self._statechart.step(
                    TransitionEvent(
                        TransitionEventKind.LATE_VERIFIED,
                        operation_id=evidence.operation_id,
                    )
                )
            if out.snapshot.state is RuntimeState.OBSERVING:
                self._render_hud("Outcome verified")
            return out

        if evidence.proved_no_effect:
            self._journal.record_no_effect(
                evidence.operation_id,
                evidence_generation=evidence.evidence_generation,
            )
            cur = self._statechart.snapshot.state
            if cur is RuntimeState.SETTLE_VERIFY:
                out = self._statechart.step(
                    TransitionEvent(
                        TransitionEventKind.PROVED_NO_EFFECT,
                        operation_id=evidence.operation_id,
                    )
                )
                if out.snapshot.state is RuntimeState.SYS2_RECOVER:
                    self._render_hud("No effect proved; entering recovery")
            elif cur is RuntimeState.RECONCILING:
                out = self._statechart.step(
                    TransitionEvent(
                        TransitionEventKind.RECONCILED_INDEPENDENTLY,
                        operation_id=evidence.operation_id,
                    )
                )
                if out.snapshot.state is RuntimeState.OBSERVING:
                    self._render_hud("Reconciled: no effect proved")
            else:
                out = self._statechart.step(
                    TransitionEvent(
                        TransitionEventKind.LATE_VERIFIED,
                        operation_id=evidence.operation_id,
                    )
                )
            return out

        # Uncertain outcome: requires matching unresolved operation_id; ignores unknown IDs.
        out = self._statechart.step(
            TransitionEvent(
                TransitionEventKind.OUTCOME_UNCERTAIN,
                operation_id=evidence.operation_id,
            )
        )
        if out.applied_events and out.snapshot.state is RuntimeState.RECONCILING:
            self._render_hud("Reconciling uncertain action outcome")
        return out

    def on_crash(self) -> int:
        """Handle crash recovery: advance journal generation and halt disarmed (PEER_LOST)."""
        new_generation = _require_pos_int(self._journal.on_crash(), "ReceiptJournal.on_crash()")
        if (
            self._pending_acknowledged_op is not None
            and self.state is RuntimeState.EXECUTING
        ):
            self._statechart.step(
                TransitionEvent(
                    TransitionEventKind.EFFECT_PARTIAL_OR_UNKNOWN,
                    operation_id=self._pending_acknowledged_op,
                )
            )
        self._pending_acknowledged_op = None
        self._statechart.step(TransitionEvent(TransitionEventKind.PEER_LOST))
        self._render_hud("Halted: crash recovery required")
        return new_generation
