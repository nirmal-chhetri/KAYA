"""Authoritative grants, one-shot approvals, and single-operation receipts (k_max = 1).

Implements docs/05 Layers 3, 5, 6, docs/07 AC-02/AC-05/AC-07, and docs/11 Subsystems 1, 5, 6.
Lives outside model context; model text and screen content cannot widen grants or forge consent.
Stdlib-only and free of native, UI, device, network, and model imports.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from enum import StrEnum

from kaya.core.schemas import EffectLevel, EpochPair, ExecutionMode

SCHEMA_VERSION: int = 1
GUIDE_ALLOWED_VERBS: frozenset[str] = frozenset({"mark", "say", "wait", "ask", "done", "zoom"})


def _require_nonempty_str(value: object, name: str) -> str:
    if type(value) is not str:
        raise TypeError(f"{name} must be a str (got {type(value).__name__})")
    if not value.strip():
        raise ValueError(f"{name} must be a non-empty str")
    return value


def _require_str(value: object, name: str) -> str:
    if type(value) is not str:
        raise TypeError(f"{name} must be a str (got {type(value).__name__})")
    return value


def _require_nonneg_int(value: object, name: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} must be a non-negative int (got {value!r})")
    return value


def _require_pos_int(value: object, name: str) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} must be a positive int (got {value!r})")
    return value


def _require_str_frozenset(value: object, name: str) -> frozenset[str]:
    if not isinstance(value, frozenset):
        raise TypeError(f"{name} must be a frozenset[str]")
    for item in value:
        _require_nonempty_str(item, f"{name} item")
    return value


def _require_sha256_hex(value: object, name: str) -> str:
    s = _require_nonempty_str(value, name)
    if len(s) != 64 or not all(ch in "0123456789abcdef" for ch in s):
        raise ValueError(f"{name} must be a 64-char lowercase hex SHA-256 digest")
    return s


def compute_action_digest(
    *,
    verb: str,
    target_id: str,
    origin: str,
    destination: str,
    payload: str,
) -> str:
    """Compute a length-prefixed SHA-256 digest binding verb, target, endpoints, and payload."""
    hasher = hashlib.sha256()
    for name, field in (
        ("verb", verb),
        ("target_id", target_id),
        ("origin", origin),
        ("destination", destination),
        ("payload", payload),
    ):
        encoded = _require_str(field, name).encode("utf-8")
        hasher.update(f"{len(encoded)}:".encode("ascii"))
        hasher.update(encoded)
    return hasher.hexdigest()


@dataclass(frozen=True, slots=True)
class ValidityKey:
    """Session/task/epoch/generation key tagging observations, approvals, and operations."""

    session_id: str
    task_id: str
    epoch_pair: EpochPair
    turn_gen: int
    obs_id: str | None = None

    def __post_init__(self) -> None:
        _require_nonempty_str(self.session_id, "session_id")
        _require_nonempty_str(self.task_id, "task_id")
        if type(self.epoch_pair) is not tuple or len(self.epoch_pair) != 2:
            raise ValueError("epoch_pair must be a 2-tuple of non-negative ints")
        _require_nonneg_int(self.epoch_pair[0], "watchdog_epoch")
        _require_nonneg_int(self.epoch_pair[1], "core_epoch")
        _require_nonneg_int(self.turn_gen, "turn_gen")
        if self.obs_id is not None:
            _require_nonempty_str(self.obs_id, "obs_id")


@dataclass(frozen=True, slots=True)
class TaskCapabilities:
    """Immutable, expiring explicit capability grant issued by trusted UI."""

    grant_id: str
    session_id: str
    task_id: str
    mode: ExecutionMode
    allowed_sources: frozenset[str]
    allowed_data_classes: frozenset[str]
    allowed_sinks: frozenset[str]
    allowed_verbs: frozenset[str]
    allowed_destinations: frozenset[str]
    max_effect_level: EffectLevel
    max_operations: int
    expires_ms: int
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != SCHEMA_VERSION:
            raise ValueError(f"unsupported schema_version: {self.schema_version!r}")
        _require_nonempty_str(self.grant_id, "grant_id")
        _require_nonempty_str(self.session_id, "session_id")
        _require_nonempty_str(self.task_id, "task_id")
        if not isinstance(self.mode, ExecutionMode):
            raise TypeError("mode must be an ExecutionMode")
        _require_str_frozenset(self.allowed_sources, "allowed_sources")
        _require_str_frozenset(self.allowed_data_classes, "allowed_data_classes")
        _require_str_frozenset(self.allowed_sinks, "allowed_sinks")
        _require_str_frozenset(self.allowed_verbs, "allowed_verbs")
        _require_str_frozenset(self.allowed_destinations, "allowed_destinations")
        if not isinstance(self.max_effect_level, EffectLevel):
            raise TypeError("max_effect_level must be an EffectLevel")
        _require_nonneg_int(self.max_operations, "max_operations")
        _require_pos_int(self.expires_ms, "expires_ms")

        if self.mode is ExecutionMode.GUIDE:
            if self.max_effect_level is not EffectLevel.PURE_READ:
                raise ValueError("GUIDE grants must have max_effect_level == PURE_READ")
            disallowed = self.allowed_verbs - GUIDE_ALLOWED_VERBS
            if disallowed:
                raise ValueError(
                    f"GUIDE grants cannot authorize non-Guide verbs: {sorted(disallowed)}"
                )
            if self.allowed_destinations:
                raise ValueError("GUIDE grants cannot authorize external destinations")


@dataclass(frozen=True, slots=True)
class GrantCheckResult:
    """Result of checking a grant against requested source, sink, verb, and effect."""

    allowed: bool
    reason: str


@dataclass(frozen=True, slots=True)
class ApprovalRequest:
    """Pending confirmation presented in trusted UI."""

    request_id: str
    validity_key: ValidityKey
    action_digest: str
    origin: str
    destination: str
    presented_at_ms: int
    expires_ms: int
    min_evidence_seq: int
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != SCHEMA_VERSION:
            raise ValueError(f"unsupported schema_version: {self.schema_version!r}")
        _require_nonempty_str(self.request_id, "request_id")
        if not isinstance(self.validity_key, ValidityKey):
            raise TypeError("validity_key must be a ValidityKey")
        _require_sha256_hex(self.action_digest, "action_digest")
        _require_str(self.origin, "origin")
        _require_str(self.destination, "destination")
        presented = _require_nonneg_int(self.presented_at_ms, "presented_at_ms")
        expires = _require_pos_int(self.expires_ms, "expires_ms")
        if expires <= presented:
            raise ValueError("expires_ms must be strictly greater than presented_at_ms")
        _require_nonneg_int(self.min_evidence_seq, "min_evidence_seq")


@dataclass(frozen=True, slots=True)
class Approval:
    """Single-use human decision bound to exact action, target, endpoints, and sequence."""

    request_id: str
    validity_key: ValidityKey
    action_digest: str
    origin: str
    destination: str
    presented_at_ms: int
    decided_at_ms: int
    expires_ms: int
    evidence_seq: int
    consumed: bool = False
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != SCHEMA_VERSION:
            raise ValueError(f"unsupported schema_version: {self.schema_version!r}")
        _require_nonempty_str(self.request_id, "request_id")
        if not isinstance(self.validity_key, ValidityKey):
            raise TypeError("validity_key must be a ValidityKey")
        _require_sha256_hex(self.action_digest, "action_digest")
        _require_str(self.origin, "origin")
        _require_str(self.destination, "destination")
        _require_nonneg_int(self.presented_at_ms, "presented_at_ms")
        _require_nonneg_int(self.decided_at_ms, "decided_at_ms")
        _require_pos_int(self.expires_ms, "expires_ms")
        _require_pos_int(self.evidence_seq, "evidence_seq")
        if type(self.consumed) is not bool:
            raise TypeError("consumed must be a bool")


@dataclass(frozen=True, slots=True)
class ApprovalCheckResult:
    """Result of recording or consuming a single-use approval."""

    approved: bool
    reason: str


class ReceiptStatus(StrEnum):
    PREPARED = "prepared"
    PENDING = "pending"
    RELEASED_UNKNOWN = "released_unknown"
    VERIFIED = "verified"
    FAILED_NO_EFFECT = "failed_no_effect"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class ExecResult:
    """Authoritative single-operation receipt enforcing k_max = 1 release cap."""

    operation_id: str
    grant_id: str
    validity_key: ValidityKey
    action_digest: str
    status: ReceiptStatus
    accepted_input_count: int
    postcondition_observed: bool
    unresolved_ownership: bool
    generation: int
    release_count: int
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != SCHEMA_VERSION:
            raise ValueError(f"unsupported schema_version: {self.schema_version!r}")
        _require_nonempty_str(self.operation_id, "operation_id")
        _require_nonempty_str(self.grant_id, "grant_id")
        if not isinstance(self.validity_key, ValidityKey):
            raise TypeError("validity_key must be a ValidityKey")
        _require_sha256_hex(self.action_digest, "action_digest")
        if not isinstance(self.status, ReceiptStatus):
            raise TypeError("status must be a ReceiptStatus")
        _require_nonneg_int(self.accepted_input_count, "accepted_input_count")
        if type(self.postcondition_observed) is not bool:
            raise TypeError("postcondition_observed must be a bool")
        if type(self.unresolved_ownership) is not bool:
            raise TypeError("unresolved_ownership must be a bool")
        _require_pos_int(self.generation, "generation")
        if type(self.release_count) is not int or self.release_count not in (0, 1):
            raise ValueError(f"release_count must be 0 or 1 (k_max=1, got {self.release_count!r})")


class AuthLedger:
    """Zero-LLM authoritative ledger for grants, one-shot approvals, and receipts."""

    def __init__(self, *, initial_generation: int = 1) -> None:
        self._generation = _require_pos_int(initial_generation, "initial_generation")
        self._grants: dict[str, TaskCapabilities] = {}
        self._revoked_grants: set[str] = set()
        self._remaining_budget: dict[str, int] = {}
        self._pending_requests: dict[str, ApprovalRequest] = {}
        self._closed_requests: set[str] = set()
        self._approvals: dict[str, Approval] = {}
        self._invalidated_approvals: set[str] = set()
        self._used_evidence_seqs: set[tuple[str, int]] = set()
        self._receipts: dict[str, ExecResult] = {}

    @property
    def generation(self) -> int:
        return self._generation

    @property
    def unresolved_operations(self) -> tuple[ExecResult, ...]:
        return tuple(
            r
            for r in self._receipts.values()
            if r.status in (ReceiptStatus.PENDING, ReceiptStatus.RELEASED_UNKNOWN)
        )

    @property
    def active_operations(self) -> tuple[ExecResult, ...]:
        return tuple(
            r
            for r in self._receipts.values()
            if r.status
            in (ReceiptStatus.PREPARED, ReceiptStatus.PENDING, ReceiptStatus.RELEASED_UNKNOWN)
        )

    def get_grant(self, grant_id: str) -> TaskCapabilities | None:
        return self._grants.get(grant_id)

    def get_receipt(self, operation_id: str) -> ExecResult | None:
        return self._receipts.get(operation_id)

    def remaining_budget(self, grant_id: str) -> int:
        return self._remaining_budget.get(grant_id, 0)

    def issue_grant(self, grant: TaskCapabilities) -> None:
        """Register a new immutable grant. Existing grants cannot be widened in place."""
        if not isinstance(grant, TaskCapabilities):
            raise TypeError("grant must be a TaskCapabilities")
        if grant.grant_id in self._grants:
            raise ValueError(f"grant_id already exists: {grant.grant_id!r}")
        self._grants[grant.grant_id] = grant
        self._remaining_budget[grant.grant_id] = grant.max_operations

    def revoke_grant(self, grant_id: str) -> bool:
        """Revoke an existing grant and invalidate outstanding approvals for its task."""
        _require_nonempty_str(grant_id, "grant_id")
        grant = self._grants.get(grant_id)
        if grant is None:
            return False
        self._revoked_grants.add(grant_id)
        self.invalidate_approvals(session_id=grant.session_id, task_id=grant.task_id)
        return True

    def check_scope(
        self,
        grant_id: str,
        *,
        now_ms: int,
        source: str,
        effect_level: EffectLevel = EffectLevel.PURE_READ,
        data_class: str | None = None,
        sink: str | None = None,
        verb: str | None = None,
        destination: str | None = None,
        require_budget: bool = False,
    ) -> GrantCheckResult:
        """Deterministically check whether an active grant covers the requested operation."""
        _require_nonempty_str(grant_id, "grant_id")
        now = _require_nonneg_int(now_ms, "now_ms")
        src = _require_nonempty_str(source, "source")
        if not isinstance(effect_level, EffectLevel):
            raise TypeError("effect_level must be an EffectLevel")
        if type(require_budget) is not bool:
            raise TypeError("require_budget must be a bool")

        grant = self._grants.get(grant_id)
        if grant is None:
            return GrantCheckResult(False, "unknown_grant")
        if grant_id in self._revoked_grants:
            return GrantCheckResult(False, "grant_revoked")
        if now >= grant.expires_ms:
            return GrantCheckResult(False, "grant_expired")
        if grant.mode is ExecutionMode.GUIDE and effect_level > EffectLevel.PURE_READ:
            return GrantCheckResult(False, "guide_forbids_effects")
        if effect_level > grant.max_effect_level:
            return GrantCheckResult(False, "effect_level_exceeds_grant")
        if src not in grant.allowed_sources:
            return GrantCheckResult(False, "source_out_of_scope")
        if data_class is not None:
            dc = _require_nonempty_str(data_class, "data_class")
            if dc not in grant.allowed_data_classes:
                return GrantCheckResult(False, "data_class_out_of_scope")
        if sink is not None:
            sk = _require_nonempty_str(sink, "sink")
            if sk not in grant.allowed_sinks:
                return GrantCheckResult(False, "sink_out_of_scope")
        if verb is not None:
            vb = _require_nonempty_str(verb, "verb")
            if vb not in grant.allowed_verbs:
                return GrantCheckResult(False, "verb_out_of_scope")
            if grant.mode is ExecutionMode.GUIDE and vb not in GUIDE_ALLOWED_VERBS:
                return GrantCheckResult(False, "guide_forbids_verb")
        if destination is not None:
            dst = _require_nonempty_str(destination, "destination")
            if dst not in grant.allowed_destinations:
                return GrantCheckResult(False, "destination_out_of_scope")
        if require_budget and self._remaining_budget.get(grant_id, 0) <= 0:
            return GrantCheckResult(False, "budget_exhausted")
        return GrantCheckResult(True, "allowed")

    def register_approval_request(self, request: ApprovalRequest) -> None:
        """Register a pending trusted-UI confirmation request."""
        if not isinstance(request, ApprovalRequest):
            raise TypeError("request must be an ApprovalRequest")
        if (
            request.request_id in self._pending_requests
            or request.request_id in self._closed_requests
            or request.request_id in self._approvals
        ):
            raise ValueError(f"request_id already used: {request.request_id!r}")
        self._pending_requests[request.request_id] = request

    def record_approval_decision(
        self,
        *,
        request_id: str,
        decided_at_ms: int,
        input_started_at_ms: int,
        evidence_seq: int,
        approved: bool,
    ) -> ApprovalCheckResult:
        """Bind a human mouse/keyboard decision to an active pending request."""
        req_id = _require_nonempty_str(request_id, "request_id")
        decided = _require_nonneg_int(decided_at_ms, "decided_at_ms")
        started = _require_nonneg_int(input_started_at_ms, "input_started_at_ms")
        seq = _require_nonneg_int(evidence_seq, "evidence_seq")
        if type(approved) is not bool:
            raise TypeError("approved must be a bool")

        req = self._pending_requests.get(req_id)
        if req is None or req_id in self._closed_requests:
            return ApprovalCheckResult(False, "request_unavailable")
        if decided >= req.expires_ms:
            self._pending_requests.pop(req_id, None)
            self._closed_requests.add(req_id)
            return ApprovalCheckResult(False, "expired")
        if started < req.presented_at_ms:
            return ApprovalCheckResult(False, "input_predates_presentation")
        if decided < started:
            return ApprovalCheckResult(False, "invalid_input_order")
        if seq <= req.min_evidence_seq:
            return ApprovalCheckResult(False, "stale_evidence_sequence")
        evidence_key = (req.validity_key.session_id, seq)
        if evidence_key in self._used_evidence_seqs:
            return ApprovalCheckResult(False, "reused_evidence_sequence")

        self._used_evidence_seqs.add(evidence_key)
        self._pending_requests.pop(req_id, None)
        self._closed_requests.add(req_id)
        if not approved:
            return ApprovalCheckResult(False, "denied")

        self._approvals[req_id] = Approval(
            request_id=req.request_id,
            validity_key=req.validity_key,
            action_digest=req.action_digest,
            origin=req.origin,
            destination=req.destination,
            presented_at_ms=req.presented_at_ms,
            decided_at_ms=decided,
            expires_ms=req.expires_ms,
            evidence_seq=seq,
            consumed=False,
        )
        return ApprovalCheckResult(True, "recorded")

    def consume_approval(
        self,
        *,
        request_id: str,
        validity_key: ValidityKey,
        action_digest: str,
        origin: str,
        destination: str,
        now_ms: int,
    ) -> ApprovalCheckResult:
        """Consume a single-use approval exactly once when every binding matches."""
        req_id = _require_nonempty_str(request_id, "request_id")
        if not isinstance(validity_key, ValidityKey):
            raise TypeError("validity_key must be a ValidityKey")
        digest = _require_sha256_hex(action_digest, "action_digest")
        orig = _require_str(origin, "origin")
        dest = _require_str(destination, "destination")
        now = _require_nonneg_int(now_ms, "now_ms")

        approval = self._approvals.get(req_id)
        if approval is None:
            return ApprovalCheckResult(False, "unknown_approval")
        if req_id in self._invalidated_approvals:
            return ApprovalCheckResult(False, "invalidated")
        if approval.consumed:
            return ApprovalCheckResult(False, "already_consumed")
        if now < approval.decided_at_ms:
            return ApprovalCheckResult(False, "invalid_clock_order")
        if now >= approval.expires_ms:
            return ApprovalCheckResult(False, "expired")
        if approval.validity_key != validity_key:
            return ApprovalCheckResult(False, "validity_key_mismatch")
        if approval.action_digest != digest:
            return ApprovalCheckResult(False, "digest_mismatch")
        if approval.origin != orig:
            return ApprovalCheckResult(False, "origin_mismatch")
        if approval.destination != dest:
            return ApprovalCheckResult(False, "destination_mismatch")

        self._approvals[req_id] = replace(approval, consumed=True)
        return ApprovalCheckResult(True, "consumed")

    def invalidate_approvals(
        self, *, session_id: str | None = None, task_id: str | None = None
    ) -> int:
        """Invalidate pending approval requests and unconsumed approvals on halt/focus/revocation."""
        count = 0
        for req_id in list(self._pending_requests):
            req = self._pending_requests[req_id]
            if (session_id is None or req.validity_key.session_id == session_id) and (
                task_id is None or req.validity_key.task_id == task_id
            ):
                self._pending_requests.pop(req_id)
                self._closed_requests.add(req_id)
                count += 1

        for req_id, approval in self._approvals.items():
            if approval.consumed or req_id in self._invalidated_approvals:
                continue
            if (session_id is None or approval.validity_key.session_id == session_id) and (
                task_id is None or approval.validity_key.task_id == task_id
            ):
                self._invalidated_approvals.add(req_id)
                count += 1
        return count

    def prepare_operation(
        self,
        *,
        operation_id: str,
        grant_id: str,
        validity_key: ValidityKey,
        action_digest: str,
        now_ms: int,
        source: str,
        verb: str,
        effect_level: EffectLevel,
        destination: str | None = None,
    ) -> ExecResult:
        """Reserve a single stable operation ID before persisting intent."""
        op_id = _require_nonempty_str(operation_id, "operation_id")
        if op_id in self._receipts:
            raise ValueError(f"operation_id already exists: {op_id!r}")
        if self.active_operations:
            raise ValueError("cannot prepare new operation while an active receipt exists")
        if effect_level is EffectLevel.PURE_READ:
            raise ValueError("prepare_operation is reserved for effectful operations")
        if effect_level is EffectLevel.EXTERNAL_IRREVERSIBLE and destination is None:
            raise ValueError("EXTERNAL_IRREVERSIBLE operations require an explicit destination")

        scope = self.check_scope(
            grant_id,
            now_ms=now_ms,
            source=source,
            effect_level=effect_level,
            verb=verb,
            destination=destination,
            require_budget=True,
        )
        if not scope.allowed:
            raise ValueError(f"grant check failed: {scope.reason}")

        grant = self._grants[grant_id]
        if (
            validity_key.session_id != grant.session_id
            or validity_key.task_id != grant.task_id
        ):
            raise ValueError("validity_key session/task does not match grant")

        receipt = ExecResult(
            operation_id=op_id,
            grant_id=grant_id,
            validity_key=validity_key,
            action_digest=action_digest,
            status=ReceiptStatus.PREPARED,
            accepted_input_count=0,
            postcondition_observed=False,
            unresolved_ownership=False,
            generation=self._generation,
            release_count=0,
        )
        self._receipts[op_id] = receipt
        return receipt

    def acknowledge_persisted(self, operation_id: str) -> ExecResult:
        """Transition PREPARED -> PENDING once durable intent write acknowledges."""
        receipt = self._require_receipt(operation_id)
        if receipt.status is not ReceiptStatus.PREPARED or receipt.generation != self._generation:
            raise ValueError(f"cannot acknowledge operation {operation_id!r} in {receipt.status}")
        updated = replace(receipt, status=ReceiptStatus.PENDING)
        self._receipts[operation_id] = updated
        return updated

    def cancel_unreleased(self, operation_id: str) -> ExecResult:
        """Cancel an operation provably not released in the current live generation."""
        receipt = self._require_receipt(operation_id)
        if receipt.generation != self._generation or receipt.status not in (
            ReceiptStatus.PREPARED,
            ReceiptStatus.PENDING,
        ):
            raise ValueError(f"cannot cancel operation {operation_id!r} in {receipt.status}")
        updated = replace(receipt, status=ReceiptStatus.CANCELLED)
        self._receipts[operation_id] = updated
        return updated

    def record_release(
        self,
        operation_id: str,
        *,
        now_ms: int,
        accepted_input_count: int = 0,
        unresolved_ownership: bool = False,
    ) -> ExecResult:
        """Cross the uncertainty boundary once (k_max = 1) and consume one budget unit."""
        receipt = self._require_receipt(operation_id)
        now = _require_nonneg_int(now_ms, "now_ms")
        accepted = _require_nonneg_int(accepted_input_count, "accepted_input_count")
        if type(unresolved_ownership) is not bool:
            raise TypeError("unresolved_ownership must be a bool")

        if receipt.status is not ReceiptStatus.PENDING or receipt.generation != self._generation:
            raise ValueError(
                f"operation {operation_id!r} not releasable (status={receipt.status})"
            )
        if receipt.release_count != 0:
            raise ValueError(f"operation {operation_id!r} already released (k_max=1)")

        grant = self._grants.get(receipt.grant_id)
        if (
            grant is None
            or receipt.grant_id in self._revoked_grants
            or now >= grant.expires_ms
            or self._remaining_budget.get(receipt.grant_id, 0) <= 0
        ):
            raise ValueError(f"grant {receipt.grant_id!r} no longer valid at release")

        self._remaining_budget[receipt.grant_id] -= 1
        updated = replace(
            receipt,
            status=ReceiptStatus.RELEASED_UNKNOWN,
            accepted_input_count=accepted,
            unresolved_ownership=unresolved_ownership,
            release_count=1,
        )
        self._receipts[operation_id] = updated
        return updated

    def on_crash(self) -> int:
        """Handle crash recovery: bump generation, invalidate approvals, classify PENDING unknown."""
        self._generation += 1
        self.invalidate_approvals()
        for op_id, receipt in list(self._receipts.items()):
            if receipt.status is ReceiptStatus.PREPARED:
                self._receipts[op_id] = replace(receipt, status=ReceiptStatus.CANCELLED)
            elif receipt.status is ReceiptStatus.PENDING:
                self._receipts[op_id] = replace(
                    receipt,
                    status=ReceiptStatus.RELEASED_UNKNOWN,
                    unresolved_ownership=True,
                )
        return self._generation

    def reconcile_verified(
        self,
        operation_id: str,
        *,
        evidence_generation: int,
        postcondition_observed: bool = True,
    ) -> ExecResult:
        """Close a RELEASED_UNKNOWN receipt with current-generation independent proof."""
        receipt = self._require_receipt(operation_id)
        gen = _require_pos_int(evidence_generation, "evidence_generation")
        if type(postcondition_observed) is not bool or not postcondition_observed:
            raise ValueError("reconcile_verified requires postcondition_observed=True")
        if gen != self._generation:
            raise ValueError(
                f"stale evidence generation {gen} != current generation {self._generation}"
            )
        if receipt.status is not ReceiptStatus.RELEASED_UNKNOWN:
            raise ValueError(f"operation {operation_id!r} is not awaiting reconciliation")

        if receipt.release_count == 0:
            rem = self._remaining_budget.get(receipt.grant_id, 0)
            self._remaining_budget[receipt.grant_id] = max(0, rem - 1)
        updated = replace(
            receipt,
            status=ReceiptStatus.VERIFIED,
            postcondition_observed=True,
            unresolved_ownership=False,
            release_count=1,
        )
        self._receipts[operation_id] = updated
        return updated

    def record_known_failure_no_effect(
        self,
        operation_id: str,
        *,
        evidence_generation: int,
    ) -> ExecResult:
        """Close a RELEASED_UNKNOWN receipt when current evidence proves zero effect."""
        receipt = self._require_receipt(operation_id)
        gen = _require_pos_int(evidence_generation, "evidence_generation")
        if gen != self._generation:
            raise ValueError(
                f"stale evidence generation {gen} != current generation {self._generation}"
            )
        if receipt.status is not ReceiptStatus.RELEASED_UNKNOWN:
            raise ValueError(f"operation {operation_id!r} is not awaiting reconciliation")

        updated = replace(
            receipt,
            status=ReceiptStatus.FAILED_NO_EFFECT,
            postcondition_observed=False,
            unresolved_ownership=False,
        )
        self._receipts[operation_id] = updated
        return updated

    def _require_receipt(self, operation_id: str) -> ExecResult:
        op_id = _require_nonempty_str(operation_id, "operation_id")
        receipt = self._receipts.get(op_id)
        if receipt is None:
            raise ValueError(f"unknown operation_id: {op_id!r}")
        return receipt
