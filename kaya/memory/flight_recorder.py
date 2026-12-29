"""Bounded RAM-only redacted FlightRecorder for execution step metadata (AC-22, T12).

Implements docs/05 Layer 7 & T12, docs/07 AC-22, and docs/11 Subsystem 9 #2:
- Strictly metadata-only immutable `StepTrace` records rejecting raw UI content,
  file paths, URLs, control characters, and multi-line strings.
- Bounded in-memory ring buffer (`1..4096`, default `256`) with ZERO automatic
  disk flush on completion, error, halt, or crash (no filesystem imports).
- Explicit `export_redacted()` returning strictly whitelisted dicts with
  salted HMAC pseudonymization of identifying fields (`step_id`, `session_id`,
  `task_id`, `receipt_id`) so canary markers cannot leak on export.
- Explicit retention and deletion controls: `prune_before()`, `delete_session()`, `clear()`.

Stdlib-only plus `kaya.core.schemas`; safe under `python -B -S` and free of
native, UI, device, network, model, and filesystem imports.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from collections import deque
from dataclasses import dataclass

from kaya.core.schemas import EpochPair, ExecutionMode, RuntimeState

SCHEMA_VERSION: int = 1
DEFAULT_MAX_ENTRIES: int = 256
MIN_MAX_ENTRIES: int = 1
MAX_MAX_ENTRIES: int = 4096

EXPORTED_TRACE_KEYS: frozenset[str] = frozenset(
    {
        "schema_version",
        "step_id",
        "session_id",
        "task_id",
        "timestamp_ms",
        "epoch_pair",
        "turn_gen",
        "profile_version",
        "policy_version",
        "mode",
        "state",
        "verb",
        "classification",
        "reason_code",
        "receipt_id",
        "duration_ms",
        "obs_ms",
        "infer_ms",
        "policy_ms",
        "dispatch_ms",
    }
)

# Strict ASCII metadata-only grammars rejecting whitespace, multi-line strings,
# control/bidi chars, slashes/backslashes/paths, colons/URLs, template tokens,
# and freeform UI text or window titles.
_ID_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$", re.ASCII)
_VERSION_TOKEN_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9_-]*(?:\.[0-9][A-Za-z0-9_-]*)*$",
    re.ASCII,
)
_VERB_TOKEN_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$", re.ASCII)
_CLASSIFICATION_TOKEN_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,47}$", re.ASCII)
_REASON_CODE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$", re.ASCII)

_MAX_VERSION_LEN: int = 64
_EXPORT_DIGEST_HEX_LEN: int = 16


def _require_int(value: object, name: str) -> int:
    if type(value) is not int:
        raise TypeError(f"{name} must be an int (got {type(value).__name__})")
    return value


def _require_nonneg_int(value: object, name: str) -> int:
    ivalue = _require_int(value, name)
    if ivalue < 0:
        raise ValueError(f"{name} must be >= 0 (got {ivalue})")
    return ivalue


def _require_str(value: object, name: str) -> str:
    if type(value) is not str:
        raise TypeError(f"{name} must be a str (got {type(value).__name__})")
    return value


def _validate_token(value: object, name: str, pattern: re.Pattern[str], *, max_len: int) -> str:
    svalue = _require_str(value, name)
    if not svalue or len(svalue) > max_len or pattern.fullmatch(svalue) is None:
        raise ValueError(
            f"{name} must be a clean single-line metadata token without raw content, "
            f"paths, or URLs (got {svalue!r})"
        )
    return svalue


def _validate_epoch_pair(value: object) -> EpochPair:
    if type(value) is not tuple or len(value) != 2:
        raise TypeError("epoch_pair must be a 2-tuple of non-negative ints")
    w_epoch = _require_nonneg_int(value[0], "epoch_pair[0]")
    c_epoch = _require_nonneg_int(value[1], "epoch_pair[1]")
    return (w_epoch, c_epoch)


@dataclass(frozen=True, slots=True)
class StepTrace:
    """Immutable, versioned, metadata-only step execution record (AC-22, T12)."""

    step_id: str
    session_id: str
    task_id: str
    timestamp_ms: int
    epoch_pair: EpochPair
    turn_gen: int
    profile_version: str
    policy_version: str
    mode: ExecutionMode
    state: RuntimeState
    verb: str
    classification: str
    reason_code: str
    receipt_id: str | None
    duration_ms: int
    obs_ms: int = 0
    infer_ms: int = 0
    policy_ms: int = 0
    dispatch_ms: int = 0
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        version = _require_int(self.schema_version, "schema_version")
        if version != SCHEMA_VERSION:
            raise ValueError(
                f"unsupported StepTrace schema_version: {version!r} (expected {SCHEMA_VERSION})"
            )

        _validate_token(self.step_id, "step_id", _ID_TOKEN_RE, max_len=64)
        _validate_token(self.session_id, "session_id", _ID_TOKEN_RE, max_len=64)
        _validate_token(self.task_id, "task_id", _ID_TOKEN_RE, max_len=64)
        _require_nonneg_int(self.timestamp_ms, "timestamp_ms")
        _validate_epoch_pair(self.epoch_pair)
        _require_nonneg_int(self.turn_gen, "turn_gen")
        _validate_token(
            self.profile_version,
            "profile_version",
            _VERSION_TOKEN_RE,
            max_len=_MAX_VERSION_LEN,
        )
        _validate_token(
            self.policy_version,
            "policy_version",
            _VERSION_TOKEN_RE,
            max_len=_MAX_VERSION_LEN,
        )

        if not isinstance(self.mode, ExecutionMode):
            raise TypeError(f"mode must be an ExecutionMode (got {type(self.mode).__name__})")
        if not isinstance(self.state, RuntimeState):
            raise TypeError(f"state must be a RuntimeState (got {type(self.state).__name__})")

        _validate_token(self.verb, "verb", _VERB_TOKEN_RE, max_len=32)
        _validate_token(
            self.classification,
            "classification",
            _CLASSIFICATION_TOKEN_RE,
            max_len=48,
        )
        _validate_token(self.reason_code, "reason_code", _REASON_CODE_RE, max_len=64)

        if self.receipt_id is not None:
            _validate_token(self.receipt_id, "receipt_id", _ID_TOKEN_RE, max_len=64)

        _require_nonneg_int(self.duration_ms, "duration_ms")
        _require_nonneg_int(self.obs_ms, "obs_ms")
        _require_nonneg_int(self.infer_ms, "infer_ms")
        _require_nonneg_int(self.policy_ms, "policy_ms")
        _require_nonneg_int(self.dispatch_ms, "dispatch_ms")


class FlightRecorder:
    """Bounded RAM-only ring buffer for redacted StepTrace metadata.

    Never flushes to disk automatically on completion, error, halt, or crash.
    """

    __slots__ = ("_evicted_count", "_export_salt", "_max_entries", "_ring")

    def __init__(self, max_entries: int = DEFAULT_MAX_ENTRIES) -> None:
        bound = _require_int(max_entries, "max_entries")
        if not MIN_MAX_ENTRIES <= bound <= MAX_MAX_ENTRIES:
            raise ValueError(
                f"max_entries must be in {MIN_MAX_ENTRIES}..{MAX_MAX_ENTRIES} (got {bound})"
            )
        self._max_entries: int = bound
        self._ring: deque[StepTrace] = deque(maxlen=bound)
        self._export_salt: bytes = secrets.token_bytes(32)
        self._evicted_count: int = 0

    @property
    def max_entries(self) -> int:
        return self._max_entries

    @property
    def evicted_count(self) -> int:
        return self._evicted_count

    def __len__(self) -> int:
        return len(self._ring)

    def record(self, trace: StepTrace) -> None:
        """Append one validated StepTrace, evicting the oldest entry if the ring is full."""
        if type(trace) is not StepTrace:
            raise TypeError(
                f"trace must be an exact StepTrace instance (got {type(trace).__name__})"
            )
        if len(self._ring) == self._max_entries:
            self._evicted_count += 1
        self._ring.append(trace)

    def _redact_identifier(self, namespace: str, raw_value: str) -> str:
        digest = hmac.new(
            self._export_salt,
            f"{namespace}:{raw_value}".encode("ascii"),
            hashlib.sha256,
        ).hexdigest()[:_EXPORT_DIGEST_HEX_LEN]
        return f"redacted:{digest}"

    def export_redacted(self, *, since_ms: int | None = None) -> tuple[dict[str, object], ...]:
        """Explicitly export strictly whitelisted, redacted metadata dictionaries.

        Identifying fields (`step_id`, `session_id`, `task_id`, `receipt_id`) are
        pseudonymized with an ephemeral per-instance HMAC salt so raw IDs and
        canary markers never leak into exported records.
        """
        if since_ms is not None:
            _require_nonneg_int(since_ms, "since_ms")

        exported: list[dict[str, object]] = []
        for trace in self._ring:
            if since_ms is not None and trace.timestamp_ms < since_ms:
                continue
            exported.append(
                {
                    "schema_version": trace.schema_version,
                    "step_id": self._redact_identifier("step", trace.step_id),
                    "session_id": self._redact_identifier("session", trace.session_id),
                    "task_id": self._redact_identifier("task", trace.task_id),
                    "timestamp_ms": trace.timestamp_ms,
                    "epoch_pair": trace.epoch_pair,
                    "turn_gen": trace.turn_gen,
                    "profile_version": trace.profile_version,
                    "policy_version": trace.policy_version,
                    "mode": trace.mode.value,
                    "state": trace.state.value,
                    "verb": trace.verb,
                    "classification": trace.classification,
                    "reason_code": trace.reason_code,
                    "receipt_id": (
                        None
                        if trace.receipt_id is None
                        else self._redact_identifier("receipt", trace.receipt_id)
                    ),
                    "duration_ms": trace.duration_ms,
                    "obs_ms": trace.obs_ms,
                    "infer_ms": trace.infer_ms,
                    "policy_ms": trace.policy_ms,
                    "dispatch_ms": trace.dispatch_ms,
                }
            )
        return tuple(exported)

    def prune_before(self, cutoff_ms: int) -> int:
        """Delete all traces with `timestamp_ms < cutoff_ms` and return count removed."""
        cutoff = _require_nonneg_int(cutoff_ms, "cutoff_ms")
        before = len(self._ring)
        kept = [trace for trace in self._ring if trace.timestamp_ms >= cutoff]
        removed = before - len(kept)
        if removed:
            self._ring = deque(kept, maxlen=self._max_entries)
        return removed

    def delete_session(self, session_id: str) -> int:
        """Delete all traces matching `session_id` and return count removed."""
        target = _require_str(session_id, "session_id")
        if not target.strip():
            raise ValueError("session_id must be a non-empty str")
        before = len(self._ring)
        kept = [trace for trace in self._ring if trace.session_id != target]
        removed = before - len(kept)
        if removed:
            self._ring = deque(kept, maxlen=self._max_entries)
        return removed

    def clear(self) -> int:
        """Clear all retained traces, rotate export salt, and return count removed."""
        removed = len(self._ring)
        self._ring.clear()
        self._export_salt = secrets.token_bytes(32)
        return removed
