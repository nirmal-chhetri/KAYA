"""Deterministic offline replay operator and separate fake actuator for Slice 1 tests.

Implements the read-only DeviceOperator protocol (docs/06 §4, docs/11 Subsystem 1)
for Guide isolation (AC-09) and a physically separate FakeActuator outside Guide
for single-use dispatch permits (k_max = 1), fault injection, owned-input tracking,
and external observer assertions (docs/06 §5, docs/07 AC-01/AC-02/AC-04, docs/13).

Stdlib-only plus kaya.core.schemas and kaya.safety.ledger.
Free of native, UI, device, network, model, asyncio, urllib, importlib, and __import__.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from kaya.core.schemas import DeicticAnchor, HudViewModel, ObservationBundle
from kaya.safety.ledger import ValidityKey

type ObserveFaultHook = Callable[[int, str, bool, bool], Exception | None]


class ReplayExhaustedError(RuntimeError):
    """Raised when a scripted replay queue has no remaining entries."""


class ReplayGrantError(PermissionError):
    """Raised when an observation or deictic anchor read lacks an active grant."""


def _require_str(value: object, name: str) -> str:
    if type(value) is not str:
        raise TypeError(f"{name} must be a str (got {type(value).__name__})")
    return value


def _require_nonempty_str(value: object, name: str) -> str:
    svalue = _require_str(value, name)
    if not svalue.strip():
        raise ValueError(f"{name} must be a non-empty str")
    return svalue


def _require_bool(value: object, name: str) -> bool:
    if type(value) is not bool:
        raise TypeError(f"{name} must be a bool (got {type(value).__name__})")
    return value


def _require_nonneg_int(value: object, name: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} must be a non-negative int (got {value!r})")
    return value


def _require_sha256_hex(value: object, name: str) -> str:
    digest = _require_nonempty_str(value, name)
    if len(digest) != 64 or not all(ch in "0123456789abcdef" for ch in digest):
        raise ValueError(f"{name} must be a 64-char lowercase hex SHA-256 digest")
    return digest


@dataclass(frozen=True, slots=True)
class ReplayObserveCall:
    """Immutable audit record of one completed replay observe() call."""

    grant_id: str
    need_image: bool
    force_ocr: bool
    obs_id: str

    def __post_init__(self) -> None:
        _require_nonempty_str(self.grant_id, "grant_id")
        _require_bool(self.need_image, "need_image")
        _require_bool(self.force_ocr, "force_ocr")
        _require_nonempty_str(self.obs_id, "obs_id")


@dataclass(frozen=True, slots=True)
class ReplayAnchorCall:
    """Immutable audit record of one completed replay capture_deictic_anchor() call."""

    grant_id: str

    def __post_init__(self) -> None:
        _require_nonempty_str(self.grant_id, "grant_id")


class OfflineReplayOperator:
    """Read-only deterministic replay operator conforming to DeviceOperator.

    Intentionally exposes ZERO actuation methods so Guide mode (AC-09) has no
    execution capability on its operator boundary.
    """

    def __init__(
        self,
        observations: Sequence[ObservationBundle | Exception] = (),
        anchors: Sequence[DeicticAnchor | Exception] = (),
        *,
        grant_checker: Callable[[str], bool] | None = None,
        on_observe_fault: ObserveFaultHook | None = None,
    ) -> None:
        if isinstance(observations, (str, bytes)) or not isinstance(observations, Sequence):
            raise TypeError("observations must be a sequence of ObservationBundle or Exception")
        if isinstance(anchors, (str, bytes)) or not isinstance(anchors, Sequence):
            raise TypeError("anchors must be a sequence of DeicticAnchor or Exception")
        if grant_checker is not None and not callable(grant_checker):
            raise TypeError("grant_checker must be callable or None")
        if on_observe_fault is not None and not callable(on_observe_fault):
            raise TypeError("on_observe_fault must be callable or None")

        obs_queue: deque[ObservationBundle | Exception] = deque()
        for idx, obs_item in enumerate(observations):
            if not isinstance(obs_item, (ObservationBundle, Exception)):
                raise TypeError(
                    f"observations[{idx}] must be ObservationBundle or Exception "
                    f"(got {type(obs_item).__name__})"
                )
            obs_queue.append(obs_item)

        anchor_queue: deque[DeicticAnchor | Exception] = deque()
        for idx, anchor_item in enumerate(anchors):
            if not isinstance(anchor_item, (DeicticAnchor, Exception)):
                raise TypeError(
                    f"anchors[{idx}] must be DeicticAnchor or Exception "
                    f"(got {type(anchor_item).__name__})"
                )
            anchor_queue.append(anchor_item)

        self._observations = obs_queue
        self._anchors = anchor_queue
        self._grant_checker = grant_checker
        self._on_observe_fault = on_observe_fault
        self._observe_attempts: int = 0
        self._observe_calls: list[ReplayObserveCall] = []
        self._anchor_calls: list[ReplayAnchorCall] = []
        self._rendered_hud_views: list[HudViewModel] = []

    def _require_read_grant(self, grant_id: str) -> str:
        checked_id = _require_str(grant_id, "grant_id")
        if not checked_id.strip():
            raise ReplayGrantError("read grant_id must be non-empty")
        if self._grant_checker is not None:
            try:
                allowed = self._grant_checker(checked_id)
            except ReplayGrantError:
                raise
            except Exception as exc:
                raise ReplayGrantError(
                    f"grant checker failed closed for {checked_id!r}: {exc}"
                ) from exc
            if allowed is not True:
                raise ReplayGrantError(f"read grant rejected: {checked_id!r}")
        return checked_id

    @property
    def observe_calls(self) -> tuple[ReplayObserveCall, ...]:
        return tuple(self._observe_calls)

    @property
    def anchor_calls(self) -> tuple[ReplayAnchorCall, ...]:
        return tuple(self._anchor_calls)

    @property
    def rendered_hud_views(self) -> tuple[HudViewModel, ...]:
        return tuple(self._rendered_hud_views)

    @property
    def remaining_observations(self) -> int:
        return len(self._observations)

    @property
    def remaining_anchors(self) -> int:
        return len(self._anchors)

    async def observe(
        self, *, grant_id: str, need_image: bool = False, force_ocr: bool = False
    ) -> ObservationBundle:
        _require_bool(need_image, "need_image")
        _require_bool(force_ocr, "force_ocr")
        checked_grant = self._require_read_grant(grant_id)

        attempt_index = self._observe_attempts
        self._observe_attempts += 1
        if self._on_observe_fault is not None:
            fault = self._on_observe_fault(attempt_index, checked_grant, need_image, force_ocr)
            if fault is not None:
                if not isinstance(fault, Exception):
                    raise TypeError(
                        "on_observe_fault must return an Exception or None "
                        f"(got {type(fault).__name__})"
                    )
                raise fault

        if not self._observations:
            raise ReplayExhaustedError("no scripted observations remaining")

        entry = self._observations.popleft()
        if isinstance(entry, Exception):
            raise entry

        self._observe_calls.append(
            ReplayObserveCall(
                grant_id=checked_grant,
                need_image=need_image,
                force_ocr=force_ocr,
                obs_id=entry.obs_id,
            )
        )
        return entry

    async def capture_deictic_anchor(self, *, grant_id: str) -> DeicticAnchor:
        checked_grant = self._require_read_grant(grant_id)
        if not self._anchors:
            raise ReplayExhaustedError("no scripted deictic anchors remaining")

        entry = self._anchors.popleft()
        if isinstance(entry, Exception):
            raise entry

        self._anchor_calls.append(ReplayAnchorCall(grant_id=checked_grant))
        return entry

    def render_hud(self, view_model: HudViewModel) -> None:
        if not isinstance(view_model, HudViewModel):
            raise TypeError(f"view_model must be a HudViewModel (got {type(view_model).__name__})")
        self._rendered_hud_views.append(view_model)


class ScriptedDispatchOutcome(StrEnum):
    """Deterministic fault-injection modes for FakeActuator."""

    SUCCESS = "success"
    PARTIAL_ACCEPTANCE = "partial_acceptance"
    TIMEOUT_POSSIBLY_APPLIED = "timeout_possibly_applied"
    TARGET_REPLACED_PRE_RELEASE = "target_replaced_pre_release"
    REJECTED_HALTED = "rejected_halted"


@dataclass(frozen=True, slots=True)
class ScriptedDispatch:
    """Detailed scripted dispatch specification for FakeActuator."""

    outcome: ScriptedDispatchOutcome
    accepted_input_count: int | None = None
    owned_inputs: tuple[str, ...] | None = None
    detail: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.outcome, ScriptedDispatchOutcome):
            raise TypeError("outcome must be a ScriptedDispatchOutcome")
        if self.accepted_input_count is not None:
            count = _require_nonneg_int(self.accepted_input_count, "accepted_input_count")
            if (
                self.outcome
                in (
                    ScriptedDispatchOutcome.TARGET_REPLACED_PRE_RELEASE,
                    ScriptedDispatchOutcome.REJECTED_HALTED,
                )
                and count > 0
            ):
                raise ValueError(
                    f"{self.outcome.value} cannot have accepted_input_count > 0"
                )
        if self.owned_inputs is not None:
            if type(self.owned_inputs) is not tuple:
                raise TypeError("owned_inputs must be a tuple[str, ...] or None")
            for idx, item in enumerate(self.owned_inputs):
                _require_nonempty_str(item, f"owned_inputs[{idx}]")
            if (
                self.outcome
                in (
                    ScriptedDispatchOutcome.SUCCESS,
                    ScriptedDispatchOutcome.TARGET_REPLACED_PRE_RELEASE,
                    ScriptedDispatchOutcome.REJECTED_HALTED,
                )
                and self.owned_inputs
            ):
                raise ValueError(f"{self.outcome.value} cannot leave unresolved owned_inputs")
        if self.detail is not None:
            _require_str(self.detail, "detail")


@dataclass(frozen=True, slots=True)
class DispatchPermit:
    """Single-use dispatch permit accepted only by an actuator outside Guide."""

    operation_id: str
    grant_id: str
    validity_key: ValidityKey
    action_digest: str
    verb: str
    target_ref: str | None = None
    payload: str = ""

    def __post_init__(self) -> None:
        _require_nonempty_str(self.operation_id, "operation_id")
        _require_nonempty_str(self.grant_id, "grant_id")
        if not isinstance(self.validity_key, ValidityKey):
            raise TypeError("validity_key must be a ValidityKey")
        _require_sha256_hex(self.action_digest, "action_digest")
        _require_nonempty_str(self.verb, "verb")
        if self.target_ref is not None:
            _require_nonempty_str(self.target_ref, "target_ref")
        _require_str(self.payload, "payload")


@dataclass(frozen=True, slots=True)
class DispatchOutcome:
    """Result returned by FakeActuator for one single-use DispatchPermit."""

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
        if not self.submitted and self.accepted_input_count > 0:
            raise ValueError("accepted_input_count must be 0 when submitted is False")
        if not self.submitted and self.unresolved_ownership:
            raise ValueError("unresolved_ownership must be False when submitted is False")


def _coerce_scripted_dispatch(
    item: ScriptedDispatchOutcome | ScriptedDispatch, label: str
) -> ScriptedDispatch:
    if isinstance(item, ScriptedDispatch):
        return item
    if isinstance(item, ScriptedDispatchOutcome):
        return ScriptedDispatch(outcome=item)
    raise TypeError(
        f"{label} must be ScriptedDispatchOutcome or ScriptedDispatch "
        f"(got {type(item).__name__})"
    )


class FakeActuator:
    """Separate offline actuator wired only outside Guide mode.

    Enforces single-use permits per operation_id (k_max = 1), deterministic
    fault injection, external observer tracking of submitted operations
    (docs/13), and tracking of unresolved agent-owned inputs (AC-04).
    """

    def __init__(
        self,
        outcomes: Sequence[ScriptedDispatchOutcome | ScriptedDispatch] = (),
        *,
        outcomes_by_operation: Mapping[str, ScriptedDispatchOutcome | ScriptedDispatch]
        | None = None,
        default_outcome: ScriptedDispatchOutcome | None = ScriptedDispatchOutcome.SUCCESS,
        halt_checker: Callable[[], bool] | None = None,
    ) -> None:
        if isinstance(outcomes, (str, bytes)) or not isinstance(outcomes, Sequence):
            raise TypeError(
                "outcomes must be a sequence of ScriptedDispatchOutcome or ScriptedDispatch"
            )
        if default_outcome is not None and not isinstance(
            default_outcome, ScriptedDispatchOutcome
        ):
            raise TypeError("default_outcome must be a ScriptedDispatchOutcome or None")
        if halt_checker is not None and not callable(halt_checker):
            raise TypeError("halt_checker must be callable or None")

        outcome_queue: deque[ScriptedDispatch] = deque(
            _coerce_scripted_dispatch(item, f"outcomes[{idx}]")
            for idx, item in enumerate(outcomes)
        )

        op_outcomes: dict[str, ScriptedDispatch] = {}
        if outcomes_by_operation is not None:
            if not isinstance(outcomes_by_operation, Mapping):
                raise TypeError("outcomes_by_operation must be a Mapping or None")
            for op_id, spec in outcomes_by_operation.items():
                checked_op_id = _require_nonempty_str(op_id, "outcomes_by_operation key")
                op_outcomes[checked_op_id] = _coerce_scripted_dispatch(
                    spec, f"outcomes_by_operation[{checked_op_id!r}]"
                )

        self._outcomes = outcome_queue
        self._outcomes_by_operation = op_outcomes
        self._default_outcome = default_outcome
        self._halt_checker = halt_checker
        self._seen_operation_ids: set[str] = set()
        self._submitted_operations: list[DispatchPermit] = []
        self._dispatch_outcomes: list[DispatchOutcome] = []
        self._owned_inputs: list[str] = []

    @property
    def submitted_operations(self) -> tuple[DispatchPermit, ...]:
        """External observer log of operations that crossed the release boundary."""
        return tuple(self._submitted_operations)

    @property
    def submitted_operation_ids(self) -> tuple[str, ...]:
        """Operation IDs that crossed the release boundary."""
        return tuple(permit.operation_id for permit in self._submitted_operations)

    @property
    def dispatch_outcomes(self) -> tuple[DispatchOutcome, ...]:
        """All outcomes returned by dispatch(), including pre-release rejections."""
        return tuple(self._dispatch_outcomes)

    @property
    def owned_inputs(self) -> tuple[str, ...]:
        """Agent-owned inputs still held due to partial or ambiguous submission."""
        return tuple(self._owned_inputs)

    @property
    def seen_operation_ids(self) -> frozenset[str]:
        """All operation IDs already presented to this actuator (k_max = 1)."""
        return frozenset(self._seen_operation_ids)

    @property
    def remaining_outcomes(self) -> int:
        return len(self._outcomes)

    def release_owned_inputs(self) -> tuple[str, ...]:
        """Release all currently tracked agent-owned inputs once and return them."""
        released = tuple(self._owned_inputs)
        self._owned_inputs.clear()
        return released

    def _is_halted_fail_closed(self) -> bool:
        if self._halt_checker is None:
            return False
        try:
            return self._halt_checker() is not False
        except Exception:  # noqa: BLE001 — any halt-probe failure must fail closed as halted
            return True

    def _next_spec(self, operation_id: str) -> ScriptedDispatch:
        if operation_id in self._outcomes_by_operation:
            return self._outcomes_by_operation.pop(operation_id)
        if self._outcomes:
            return self._outcomes.popleft()
        if self._default_outcome is not None:
            return ScriptedDispatch(outcome=self._default_outcome)
        raise ReplayExhaustedError(
            f"no scripted dispatch outcomes remaining for operation_id {operation_id!r}"
        )

    def _record_owned_inputs(self, inputs: Sequence[str]) -> None:
        for item in inputs:
            if item not in self._owned_inputs:
                self._owned_inputs.append(item)

    def dispatch(self, permit: DispatchPermit) -> DispatchOutcome:
        """Consume a single-use DispatchPermit at most once (k_max = 1)."""
        if not isinstance(permit, DispatchPermit):
            raise TypeError(f"permit must be a DispatchPermit (got {type(permit).__name__})")
        if permit.operation_id in self._seen_operation_ids:
            raise ValueError(
                f"duplicate operation_id (k_max=1): {permit.operation_id!r}"
            )

        if self._is_halted_fail_closed():
            spec = ScriptedDispatch(
                outcome=ScriptedDispatchOutcome.REJECTED_HALTED,
                detail="rejected_halted",
            )
        else:
            spec = self._next_spec(permit.operation_id)

        self._seen_operation_ids.add(permit.operation_id)

        mode = spec.outcome
        if mode is ScriptedDispatchOutcome.SUCCESS:
            self._submitted_operations.append(permit)
            outcome = DispatchOutcome(
                operation_id=permit.operation_id,
                submitted=True,
                accepted_input_count=(
                    spec.accepted_input_count if spec.accepted_input_count is not None else 1
                ),
                unresolved_ownership=False,
                detail=spec.detail if spec.detail is not None else "submitted",
            )
        elif mode is ScriptedDispatchOutcome.PARTIAL_ACCEPTANCE:
            self._submitted_operations.append(permit)
            leaked = (
                spec.owned_inputs
                if spec.owned_inputs is not None
                else (f"partial:{permit.operation_id}",)
            )
            self._record_owned_inputs(leaked)
            outcome = DispatchOutcome(
                operation_id=permit.operation_id,
                submitted=True,
                accepted_input_count=(
                    spec.accepted_input_count if spec.accepted_input_count is not None else 1
                ),
                unresolved_ownership=True,
                detail=spec.detail if spec.detail is not None else "partial_acceptance",
            )
        elif mode is ScriptedDispatchOutcome.TIMEOUT_POSSIBLY_APPLIED:
            self._submitted_operations.append(permit)
            leaked = (
                spec.owned_inputs
                if spec.owned_inputs is not None
                else (f"timeout:{permit.operation_id}",)
            )
            self._record_owned_inputs(leaked)
            outcome = DispatchOutcome(
                operation_id=permit.operation_id,
                submitted=True,
                accepted_input_count=(
                    spec.accepted_input_count if spec.accepted_input_count is not None else 0
                ),
                unresolved_ownership=True,
                detail=spec.detail if spec.detail is not None else "timeout_possibly_applied",
            )
        elif mode is ScriptedDispatchOutcome.TARGET_REPLACED_PRE_RELEASE:
            outcome = DispatchOutcome(
                operation_id=permit.operation_id,
                submitted=False,
                accepted_input_count=0,
                unresolved_ownership=False,
                detail=spec.detail if spec.detail is not None else "target_replaced_pre_release",
            )
        else:
            outcome = DispatchOutcome(
                operation_id=permit.operation_id,
                submitted=False,
                accepted_input_count=0,
                unresolved_ownership=False,
                detail=spec.detail if spec.detail is not None else "rejected_halted",
            )

        self._dispatch_outcomes.append(outcome)
        return outcome
