"""Concrete runtime adapters bridging kaya.core.orchestrator Protocols to real Slice 1 modules.

Provides thin, fail-closed, stdlib-only adapters connecting TurnOrchestrator's
dependency-inverted Protocols to the real Slice 1 implementations without mocks:
- proposal_from_dsl: parses DSL via parse_dsl_command and computes canonical binding
  and EffectLevel via public PolicyShield / compute_proposal_binding APIs.
- PolicyShieldGate: PolicyGate wrapping real PolicyShield + AuthLedger + ActionAST map
  with mandatory ValidityKey binding, pre-evaluation digest/effect verification, and
  single-ledger enforcement.
- AuthLedgerJournal: ReceiptJournal wrapping real AuthLedger with generation- and
  timestamp-bound PreparedOperationContext handoff.
- ReplayActuatorBridge: EffectActuator bridging ActionProposal -> DispatchPermit ->
  FakeActuator with mandatory AuthLedger receipt, validity_key, and scope pre-checks.
- WatchdogShmHaltProbe: HaltProbe reading Cache Line 1 via read_watchdog_line (+ optional
  SignalSink), failing closed on any non-OK read, epoch regression, or malformed reader.
- OperatorHudSink: HudRenderer forwarding HudViewModel updates to any DeviceOperator.

Stdlib-only plus internal kaya.* modules; importable under `python -B -S` with zero
live OS input, capture, or model calls.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol

from kaya.brain.dsl_parser import ActionAST, ActionVerb, ParseContext, parse_dsl_command
from kaya.core.orchestrator import (
    ActionProposal,
    DispatchResult,
    PolicyCheckOutcome,
    PolicyVerdictKind,
)
from kaya.core.schemas import (
    DeviceOperator,
    EffectLevel,
    ExecutionMode,
    HudViewModel,
    ObservationBundle,
)
from kaya.perception.operator_replay import DispatchPermit, FakeActuator
from kaya.safety.ledger import AuthLedger, ReceiptStatus, ValidityKey
from kaya.safety.policy_shield import (
    PolicyDecisionKind,
    PolicyRules,
    PolicyShield,
    ProposalSource,
    compute_proposal_binding,
)
from kaya.safety.sanitizer import classify_browser_address
from kaya.watchdog.shm import (
    MAX_SEQLOCK_RETRIES,
    SESSION_ID_SIZE,
    HaltReason,
    ShmReadResult,
    ShmReadStatus,
    WatchdogLineSnapshot,
    read_watchdog_line,
)
from kaya.watchdog.win32_watchdog import SignalSink

_DECISION_TO_VERDICT: Mapping[PolicyDecisionKind, PolicyVerdictKind] = {
    PolicyDecisionKind.ALLOW: PolicyVerdictKind.ALLOW,
    PolicyDecisionKind.REQUIRE_APPROVAL: PolicyVerdictKind.REQUIRE_APPROVAL,
    PolicyDecisionKind.HANDOFF: PolicyVerdictKind.HANDOFF,
    PolicyDecisionKind.DENY: PolicyVerdictKind.DENY,
}


def _require_nonempty_str(value: object, name: str) -> str:
    if type(value) is not str:
        raise TypeError(f"{name} must be a str (got {type(value).__name__})")
    if not value.strip():
        raise ValueError(f"{name} must be a non-empty str")
    return value


def _require_sha256_hex(value: object, name: str) -> str:
    s = _require_nonempty_str(value, name)
    if len(s) != 64 or not all(ch in "0123456789abcdef" for ch in s):
        raise ValueError(f"{name} must be a 64-char lowercase hex SHA-256 digest")
    return s


def _require_nonneg_int(value: object, name: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} must be a non-negative int (got {value!r})")
    return value


def _require_pos_int(value: object, name: str) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} must be a positive int (got {value!r})")
    return value


def _require_session_id(session_id: object) -> bytes:
    if type(session_id) is not bytes or len(session_id) != SESSION_ID_SIZE:
        raise ValueError(f"expected_session_id must be exactly {SESSION_ID_SIZE} bytes")
    if session_id == b"\x00" * SESSION_ID_SIZE:
        raise ValueError("expected_session_id must not be all zeros")
    return session_id


def _require_bound_validity_key(value: object, name: str) -> ValidityKey:
    if not isinstance(value, ValidityKey):
        raise TypeError(f"{name} must be a ValidityKey (got {type(value).__name__})")
    if value.obs_id is None:
        raise ValueError(f"{name} must carry a non-None obs_id to prevent cross-turn replay")
    return value


def validity_key_from_observation(observation: ObservationBundle) -> ValidityKey:
    """Build a canonical ValidityKey bound to an ObservationBundle."""
    if not isinstance(observation, ObservationBundle):
        raise TypeError(
            f"observation must be an ObservationBundle (got {type(observation).__name__})"
        )
    return ValidityKey(
        session_id=observation.session_id,
        task_id=observation.task_id,
        epoch_pair=observation.epoch_pair,
        turn_gen=observation.turn_gen,
        obs_id=observation.obs_id,
    )


def _classify_via_shield(
    *,
    shield: PolicyShield,
    ast: ActionAST,
    observation: ObservationBundle,
    mode: ExecutionMode,
) -> EffectLevel:
    """Derive exact EffectLevel via public PolicyShield.evaluate on an isolated empty ledger."""
    probe_decision = shield.evaluate(
        proposal=ast,
        source=ProposalSource.SYSTEM1,
        observation=observation,
        ledger=AuthLedger(),
        grant_id="__proposal_classify__",
        now_ms=0,
        mode=mode,
        validity_key=validity_key_from_observation(observation),
    )
    return probe_decision.effect_level


def proposal_from_dsl(
    raw_command: str,
    *,
    observation: ObservationBundle,
    mode: ExecutionMode,
    rules: PolicyRules,
    platform: str = "windows",
    vision_enabled: bool = False,
    fs_enabled: bool = False,
    allow_zoom: bool = False,
    recall_steps: frozenset[int] = frozenset(),
    allow_thinking_block: bool = False,
) -> tuple[ActionAST, ActionProposal]:
    """Parse one DSL command and build an ActionProposal with canonical binding and EffectLevel.

    Uses only public APIs from dsl_parser and policy_shield (parse_dsl_command,
    compute_proposal_binding, and PolicyShield.evaluate on an isolated throwaway ledger)
    so effect-level classification can never drift from PolicyShield.
    """
    if not isinstance(rules, PolicyRules):
        raise TypeError(f"rules must be a PolicyRules (got {type(rules).__name__})")

    ctx = ParseContext.from_observation(
        observation,
        mode=mode,
        platform=platform,
        vision_enabled=vision_enabled,
        fs_enabled=fs_enabled,
        recall_steps=recall_steps,
        allow_zoom=allow_zoom,
    )
    ast = parse_dsl_command(raw_command, ctx=ctx, allow_thinking_block=allow_thinking_block)
    binding = compute_proposal_binding(ast, observation, rules=rules)
    effect_level = _classify_via_shield(
        shield=PolicyShield(rules),
        ast=ast,
        observation=observation,
        mode=mode,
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


@dataclass(frozen=True, slots=True)
class PreparedOperationContext:
    """Validated metadata recorded on ALLOW for AuthLedger.prepare_operation."""

    grant_id: str
    validity_key: ValidityKey
    action_digest: str
    source: str
    verb: str
    effect_level: EffectLevel
    ledger_generation: int
    evaluated_at_ms: int
    destination: str | None = None

    def __post_init__(self) -> None:
        _require_nonempty_str(self.grant_id, "grant_id")
        _require_bound_validity_key(self.validity_key, "validity_key")
        _require_sha256_hex(self.action_digest, "action_digest")
        _require_nonempty_str(self.source, "source")
        _require_nonempty_str(self.verb, "verb")
        if not isinstance(self.effect_level, EffectLevel):
            raise TypeError("effect_level must be an EffectLevel")
        _require_pos_int(self.ledger_generation, "ledger_generation")
        _require_nonneg_int(self.evaluated_at_ms, "evaluated_at_ms")
        if self.destination is not None:
            _require_nonempty_str(self.destination, "destination")


class AuthLedgerJournal:
    """ReceiptJournal adapter delegating directly to a real AuthLedger."""

    def __init__(self, ledger: AuthLedger) -> None:
        if not isinstance(ledger, AuthLedger):
            raise TypeError(f"ledger must be an AuthLedger (got {type(ledger).__name__})")
        self._ledger = ledger
        self._pending_context: PreparedOperationContext | None = None

    @property
    def ledger(self) -> AuthLedger:
        return self._ledger

    @property
    def pending_context(self) -> PreparedOperationContext | None:
        return self._pending_context

    def set_pending_context(self, context: PreparedOperationContext) -> None:
        """Record active PolicyShield-authorized context for the upcoming prepare()."""
        if not isinstance(context, PreparedOperationContext):
            raise TypeError(
                f"context must be a PreparedOperationContext (got {type(context).__name__})"
            )
        if context.ledger_generation != self._ledger.generation:
            raise ValueError(
                f"context ledger_generation {context.ledger_generation} does not match "
                f"current ledger generation {self._ledger.generation}"
            )
        self._pending_context = context

    def clear_pending_context(self) -> None:
        """Clear any unconsumed prepared operation context."""
        self._pending_context = None

    def has_unresolved(self) -> bool:
        return bool(self._ledger.active_operations)

    def prepare(
        self,
        *,
        operation_id: str,
        grant_id: str,
        action_digest: str,
        now_ms: int,
    ) -> None:
        checked_digest = _require_sha256_hex(action_digest, "action_digest")
        checked_now = _require_nonneg_int(now_ms, "now_ms")
        ctx = self._pending_context
        self._pending_context = None
        if ctx is None:
            raise ValueError(
                f"missing prepared operation context for operation {operation_id!r}"
            )
        if ctx.ledger_generation != self._ledger.generation:
            raise ValueError(
                f"stale prepared operation context generation {ctx.ledger_generation} != "
                f"current ledger generation {self._ledger.generation}"
            )
        if ctx.evaluated_at_ms != checked_now:
            raise ValueError(
                f"prepared operation context timestamp {ctx.evaluated_at_ms} != "
                f"prepare now_ms {checked_now}"
            )
        if ctx.grant_id != grant_id or ctx.action_digest != checked_digest:
            raise ValueError(
                "prepared operation context does not match grant_id/action_digest"
            )
        self._ledger.prepare_operation(
            operation_id=operation_id,
            grant_id=grant_id,
            validity_key=ctx.validity_key,
            action_digest=checked_digest,
            now_ms=checked_now,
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
        self._pending_context = None
        return self._ledger.on_crash()

    def reconcile_verified(
        self, operation_id: str, *, evidence_generation: int
    ) -> None:
        self._ledger.reconcile_verified(
            operation_id,
            evidence_generation=evidence_generation,
            postcondition_observed=True,
        )

    def record_no_effect(
        self, operation_id: str, *, evidence_generation: int
    ) -> None:
        self._ledger.record_known_failure_no_effect(
            operation_id,
            evidence_generation=evidence_generation,
        )


class PolicyShieldGate:
    """PolicyGate adapter wrapping real PolicyShield, AuthLedger, and bound ActionAST lookup."""

    def __init__(
        self,
        *,
        shield: PolicyShield,
        ledger: AuthLedger,
        source: ProposalSource = ProposalSource.SYSTEM1,
        ast_by_digest: Mapping[str, ActionAST] | None = None,
        validity_keys_by_digest: Mapping[str, ValidityKey] | None = None,
        journal: AuthLedgerJournal | None = None,
        validity_key_provider: Callable[[ObservationBundle], ValidityKey] | None = None,
    ) -> None:
        if not isinstance(shield, PolicyShield):
            raise TypeError(f"shield must be a PolicyShield (got {type(shield).__name__})")
        if not isinstance(ledger, AuthLedger):
            raise TypeError(f"ledger must be an AuthLedger (got {type(ledger).__name__})")
        if not isinstance(source, ProposalSource):
            raise TypeError(f"source must be a ProposalSource (got {type(source).__name__})")
        if journal is not None:
            if not isinstance(journal, AuthLedgerJournal):
                raise TypeError(
                    f"journal must be an AuthLedgerJournal or None (got {type(journal).__name__})"
                )
            if journal.ledger is not ledger:
                raise ValueError(
                    "journal must wrap the same AuthLedger instance as PolicyShieldGate"
                )
        if validity_key_provider is not None and not callable(validity_key_provider):
            raise TypeError("validity_key_provider must be callable or None")

        vkey_map: dict[str, ValidityKey] = {}
        if validity_keys_by_digest is not None:
            if not isinstance(validity_keys_by_digest, Mapping):
                raise TypeError(
                    "validity_keys_by_digest must be a Mapping[str, ValidityKey] or None"
                )
            for digest, vkey in validity_keys_by_digest.items():
                checked_digest = _require_sha256_hex(digest, "validity_keys_by_digest key")
                vkey_map[checked_digest] = _require_bound_validity_key(
                    vkey, f"validity_keys_by_digest[{checked_digest!r}]"
                )

        ast_map: dict[str, ActionAST] = {}
        if ast_by_digest is not None:
            if not isinstance(ast_by_digest, Mapping):
                raise TypeError("ast_by_digest must be a Mapping[str, ActionAST] or None")
            for digest, ast in ast_by_digest.items():
                checked_digest = _require_sha256_hex(digest, "ast_by_digest key")
                if not isinstance(ast, ActionAST):
                    raise TypeError(
                        f"ast_by_digest[{checked_digest!r}] must be an ActionAST "
                        f"(got {type(ast).__name__})"
                    )
                if checked_digest not in vkey_map:
                    raise ValueError(
                        f"ast_by_digest[{checked_digest!r}] requires a bound ValidityKey "
                        "in validity_keys_by_digest"
                    )
                ast_map[checked_digest] = ast

        self._shield = shield
        self._ledger = ledger
        self._source = source
        self._journal = journal
        self._validity_key_provider = validity_key_provider
        self._ast_by_digest: dict[str, ActionAST] = ast_map
        self._validity_key_by_digest: dict[str, ValidityKey] = vkey_map

    @property
    def shield(self) -> PolicyShield:
        return self._shield

    @property
    def ledger(self) -> AuthLedger:
        return self._ledger

    @property
    def source(self) -> ProposalSource:
        return self._source

    def register_ast(
        self,
        action_digest: str,
        ast: ActionAST,
        *,
        validity_key: ValidityKey,
    ) -> None:
        """Register an ActionAST pinned to its 64-hex action_digest and source ValidityKey."""
        digest = _require_sha256_hex(action_digest, "action_digest")
        if not isinstance(ast, ActionAST):
            raise TypeError(f"ast must be an ActionAST (got {type(ast).__name__})")
        checked_vkey = _require_bound_validity_key(validity_key, "validity_key")
        self._ast_by_digest[digest] = ast
        self._validity_key_by_digest[digest] = checked_vkey

    def register_proposal(
        self,
        ast: ActionAST,
        proposal: ActionProposal,
        *,
        observation: ObservationBundle,
    ) -> None:
        """Register an (ActionAST, ActionProposal) pair bound to its source ObservationBundle."""
        if not isinstance(proposal, ActionProposal):
            raise TypeError(
                f"proposal must be an ActionProposal (got {type(proposal).__name__})"
            )
        vkey = validity_key_from_observation(observation)
        self.register_ast(proposal.action_digest, ast, validity_key=vkey)

    def build_proposal(
        self,
        raw_command: str,
        *,
        observation: ObservationBundle,
        mode: ExecutionMode,
        platform: str = "windows",
        vision_enabled: bool = False,
        fs_enabled: bool = False,
        allow_zoom: bool = False,
        recall_steps: frozenset[int] = frozenset(),
        allow_thinking_block: bool = False,
    ) -> tuple[ActionAST, ActionProposal]:
        """Parse a DSL command with this shield's rules and register it for evaluation."""
        ast, proposal = proposal_from_dsl(
            raw_command,
            observation=observation,
            mode=mode,
            rules=self._shield.rules,
            platform=platform,
            vision_enabled=vision_enabled,
            fs_enabled=fs_enabled,
            allow_zoom=allow_zoom,
            recall_steps=recall_steps,
            allow_thinking_block=allow_thinking_block,
        )
        self.register_proposal(ast, proposal, observation=observation)
        return (ast, proposal)

    def _resolve_scope_destination(
        self,
        *,
        ast: ActionAST,
        effect_level: EffectLevel,
        binding_destination: str,
        grant_id: str,
    ) -> str | None:
        if effect_level is EffectLevel.EXTERNAL_IRREVERSIBLE:
            return binding_destination
        if (
            ast.verb is ActionVerb.OPEN
            and ast.open_target is not None
            and ast.open_target not in self._shield.rules.verified_app_aliases
        ):
            grant = self._ledger.get_grant(grant_id)
            if grant is not None:
                if binding_destination in grant.allowed_destinations:
                    return binding_destination
                matched = next(
                    (
                        entry
                        for entry in grant.allowed_destinations
                        if classify_browser_address(entry).verified_origin
                        == binding_destination
                    ),
                    binding_destination,
                )
                return matched
            return binding_destination
        return None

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
        if not isinstance(proposal, ActionProposal):
            raise TypeError(
                f"proposal must be an ActionProposal (got {type(proposal).__name__})"
            )
        if not isinstance(observation, ObservationBundle):
            raise TypeError(
                f"observation must be an ObservationBundle (got {type(observation).__name__})"
            )
        checked_now = _require_nonneg_int(now_ms, "now_ms")

        if self._journal is not None:
            self._journal.clear_pending_context()

        ast = self._ast_by_digest.get(proposal.action_digest)
        if ast is None:
            return PolicyCheckOutcome(
                decision=PolicyVerdictKind.HANDOFF,
                effect_level=proposal.effect_level,
                reason_code="unknown_proposal_ast",
                action_digest=proposal.action_digest,
                requires_fresh_observation=True,
                detail="proposal action_digest has no registered ActionAST",
            )

        bound_vkey = self._validity_key_by_digest.get(proposal.action_digest)
        if bound_vkey is None or bound_vkey.obs_id is None:
            return PolicyCheckOutcome(
                decision=PolicyVerdictKind.HANDOFF,
                effect_level=proposal.effect_level,
                reason_code="unbound_proposal_validity_key",
                action_digest=proposal.action_digest,
                requires_fresh_observation=True,
                detail="registered ActionAST lacks a bound source ValidityKey",
            )

        if (
            proposal.verb != ast.verb.value
            or proposal.target_ref != ast.target_ref
            or proposal.label != ast.label
            or proposal.coords_norm != ast.coords
            or proposal.rect_norm != ast.rect_norm
            or proposal.text != ast.text
            or proposal.raw_command != ast.raw_command
        ):
            return PolicyCheckOutcome(
                decision=PolicyVerdictKind.HANDOFF,
                effect_level=proposal.effect_level,
                reason_code="proposal_ast_mismatch",
                action_digest=proposal.action_digest,
                requires_fresh_observation=True,
                detail="proposal fields do not match registered ActionAST",
            )

        # Verify canonical binding and exact EffectLevel BEFORE touching the live AuthLedger
        # so tampered or drifted proposals can NEVER consume an approval or arm the journal.
        binding = self._shield.compute_binding(proposal=ast, observation=observation)
        if binding.action_digest != proposal.action_digest:
            return PolicyCheckOutcome(
                decision=PolicyVerdictKind.HANDOFF,
                effect_level=proposal.effect_level,
                reason_code="action_digest_mismatch",
                action_digest=binding.action_digest,
                requires_fresh_observation=True,
                detail="proposal action_digest does not match canonical binding for observation",
            )

        expected_effect = _classify_via_shield(
            shield=self._shield,
            ast=ast,
            observation=observation,
            mode=mode,
        )
        if proposal.effect_level is not expected_effect:
            return PolicyCheckOutcome(
                decision=PolicyVerdictKind.HANDOFF,
                effect_level=max(proposal.effect_level, expected_effect),
                reason_code="effect_level_mismatch",
                action_digest=binding.action_digest,
                requires_fresh_observation=True,
                detail=(
                    f"proposal effect_level {proposal.effect_level.name} does not match "
                    f"PolicyShield classification {expected_effect.name}"
                ),
            )

        obs_vkey = validity_key_from_observation(observation)
        if bound_vkey != obs_vkey:
            vkey = bound_vkey
        elif self._validity_key_provider is not None:
            vkey = self._validity_key_provider(observation)
        else:
            vkey = bound_vkey

        decision = self._shield.evaluate(
            proposal=ast,
            source=self._source,
            observation=observation,
            ledger=self._ledger,
            grant_id=grant_id,
            now_ms=checked_now,
            mode=mode,
            validity_key=vkey,
            approval_request_id=approval_request_id,
        )

        if decision.action_digest != proposal.action_digest:
            return PolicyCheckOutcome(
                decision=PolicyVerdictKind.HANDOFF,
                effect_level=max(proposal.effect_level, decision.effect_level),
                reason_code="action_digest_mismatch",
                action_digest=decision.action_digest,
                requires_fresh_observation=True,
                detail="PolicyShield digest diverged from proposal digest",
            )

        if decision.effect_level is not proposal.effect_level:
            return PolicyCheckOutcome(
                decision=PolicyVerdictKind.HANDOFF,
                effect_level=max(proposal.effect_level, decision.effect_level),
                reason_code="effect_level_mismatch",
                action_digest=decision.action_digest,
                requires_fresh_observation=True,
                detail="PolicyShield effect_level diverged from proposal effect_level",
            )

        if (
            self._journal is not None
            and decision.decision is PolicyDecisionKind.ALLOW
            and decision.effect_level > EffectLevel.PURE_READ
        ):
            scope_destination = self._resolve_scope_destination(
                ast=ast,
                effect_level=decision.effect_level,
                binding_destination=binding.destination,
                grant_id=grant_id,
            )
            self._journal.set_pending_context(
                PreparedOperationContext(
                    grant_id=grant_id,
                    validity_key=vkey,
                    action_digest=decision.action_digest,
                    source=observation.source_id,
                    verb=ast.verb.value,
                    effect_level=decision.effect_level,
                    ledger_generation=self._ledger.generation,
                    evaluated_at_ms=checked_now,
                    destination=scope_destination,
                )
            )

        return PolicyCheckOutcome(
            decision=_DECISION_TO_VERDICT[decision.decision],
            effect_level=decision.effect_level,
            reason_code=decision.reason_code,
            action_digest=decision.action_digest,
            requires_fresh_observation=decision.requires_fresh_observation,
            detail=decision.detail,
        )


class ReplayActuatorBridge:
    """EffectActuator adapter bridging TurnOrchestrator to FakeActuator.dispatch."""

    def __init__(
        self,
        actuator: FakeActuator,
        *,
        ledger: AuthLedger,
        clock_ms: Callable[[], int] | None = None,
    ) -> None:
        if not isinstance(actuator, FakeActuator):
            raise TypeError(
                f"actuator must be a FakeActuator (got {type(actuator).__name__})"
            )
        if not isinstance(ledger, AuthLedger):
            raise TypeError(
                f"ledger must be an AuthLedger (got {type(ledger).__name__})"
            )
        if clock_ms is not None and not callable(clock_ms):
            raise TypeError("clock_ms must be callable or None")
        self._actuator = actuator
        self._ledger = ledger
        self._clock_ms = clock_ms

    @property
    def actuator(self) -> FakeActuator:
        return self._actuator

    def dispatch(
        self,
        *,
        operation_id: str,
        proposal: ActionProposal,
        observation: ObservationBundle,
    ) -> DispatchResult:
        op_id = _require_nonempty_str(operation_id, "operation_id")
        if not isinstance(proposal, ActionProposal):
            raise TypeError(
                f"proposal must be an ActionProposal (got {type(proposal).__name__})"
            )
        if not isinstance(observation, ObservationBundle):
            raise TypeError(
                f"observation must be an ObservationBundle (got {type(observation).__name__})"
            )
        if proposal.effect_level <= EffectLevel.PURE_READ:
            raise ValueError(
                f"ReplayActuatorBridge forbids PURE_READ dispatch for operation {op_id!r}"
            )

        receipt = self._ledger.get_receipt(op_id)
        if receipt is None:
            raise ValueError(
                f"missing authoritative AuthLedger receipt for operation {op_id!r}"
            )
        if receipt.action_digest != proposal.action_digest:
            raise ValueError(
                f"receipt action_digest mismatch for operation {op_id!r}"
            )
        if (
            receipt.status is not ReceiptStatus.PENDING
            or receipt.release_count != 0
            or receipt.generation != self._ledger.generation
        ):
            raise ValueError(
                f"receipt for operation {op_id!r} must be PENDING in current generation "
                f"(got status={receipt.status.value!r}, release_count={receipt.release_count})"
            )

        obs_vkey = validity_key_from_observation(observation)
        if receipt.validity_key != obs_vkey:
            raise ValueError(
                f"receipt validity_key does not match observation for operation {op_id!r}"
            )

        now_ms = (
            0
            if self._clock_ms is None
            else _require_nonneg_int(self._clock_ms(), "clock_ms()")
        )
        scope = self._ledger.check_scope(
            receipt.grant_id,
            now_ms=now_ms,
            source=observation.source_id,
            effect_level=proposal.effect_level,
            verb=proposal.verb,
            require_budget=True,
        )
        if not scope.allowed:
            raise ValueError(
                f"grant scope check failed before dispatch for operation {op_id!r}: "
                f"{scope.reason}"
            )

        permit = DispatchPermit(
            operation_id=op_id,
            grant_id=receipt.grant_id,
            validity_key=receipt.validity_key,
            action_digest=proposal.action_digest,
            verb=proposal.verb,
            target_ref=proposal.target_ref,
            payload=proposal.raw_command or proposal.text or "",
        )
        outcome = self._actuator.dispatch(permit)
        return DispatchResult(
            operation_id=outcome.operation_id,
            submitted=outcome.submitted,
            accepted_input_count=outcome.accepted_input_count,
            unresolved_ownership=outcome.unresolved_ownership,
            detail=outcome.detail,
        )


class WatchdogShmReader(Protocol):
    """Structural read-only subset of WatchdogShm for Cache Line 1 polling."""

    @property
    def session_id(self) -> bytes: ...

    @property
    def is_closed(self) -> bool: ...

    def read_watchdog(
        self, *, max_retries: int = MAX_SEQLOCK_RETRIES
    ) -> ShmReadResult[WatchdogLineSnapshot]: ...


class WatchdogShmHaltProbe:
    """Fail-closed HaltProbe reading Cache Line 1 from WatchdogShm or a raw SHM buffer."""

    def __init__(
        self,
        shm: WatchdogShmReader | bytes | bytearray | memoryview,
        *,
        expected_session_id: bytes | None = None,
        signal_sink: SignalSink | None = None,
        max_retries: int = MAX_SEQLOCK_RETRIES,
        use_fence: bool = False,
    ) -> None:
        if type(max_retries) is not int or not (1 <= max_retries <= MAX_SEQLOCK_RETRIES):
            raise ValueError(
                f"max_retries must be an int in [1, {MAX_SEQLOCK_RETRIES}] (got {max_retries!r})"
            )
        if type(use_fence) is not bool:
            raise TypeError(f"use_fence must be a bool (got {type(use_fence).__name__})")
        if signal_sink is not None and (
            not hasattr(signal_sink, "is_halt_signaled")
            or not callable(signal_sink.is_halt_signaled)
        ):
            raise TypeError("signal_sink must implement SignalSink.is_halt_signaled()")

        self._buf: bytes | bytearray | memoryview | None = None
        self._shm_reader: WatchdogShmReader | None = None
        if isinstance(shm, (bytes, bytearray, memoryview)):
            self._buf = shm
            self._expected_session_id = _require_session_id(expected_session_id)
        elif (
            hasattr(shm, "read_watchdog")
            and callable(shm.read_watchdog)
            and hasattr(shm, "session_id")
            and hasattr(shm, "is_closed")
        ):
            self._shm_reader = shm
            self._expected_session_id = (
                _require_session_id(expected_session_id)
                if expected_session_id is not None
                else _require_session_id(shm.session_id)
            )
        else:
            raise TypeError(
                "shm must be a WatchdogShm reader or a bytes/bytearray/memoryview buffer"
            )

        self._signal_sink = signal_sink
        self._max_retries = max_retries
        self._use_fence = use_fence
        self._last_known_epoch: int = 0
        self._epoch_regressed: bool = False
        self._last_read_status: ShmReadStatus | None = None

    @property
    def last_read_status(self) -> ShmReadStatus | None:
        return self._last_read_status

    @property
    def epoch_regressed(self) -> bool:
        return self._epoch_regressed

    def read_snapshot(self) -> ShmReadResult[WatchdogLineSnapshot] | None:
        """Attempt one bounded seqlock read of Cache Line 1; return None on reader errors."""
        try:
            if self._buf is not None:
                res: object = read_watchdog_line(
                    self._buf,
                    expected_session_id=self._expected_session_id,
                    max_retries=self._max_retries,
                    use_fence=self._use_fence,
                )
            else:
                assert self._shm_reader is not None
                if self._shm_reader.is_closed is not False:
                    self._last_read_status = None
                    return None
                if self._shm_reader.session_id != self._expected_session_id:
                    res = ShmReadResult(
                        status=ShmReadStatus.SESSION_MISMATCH,
                        snapshot=None,
                        attempts=0,
                    )
                else:
                    res = self._shm_reader.read_watchdog(max_retries=self._max_retries)
        except Exception:  # noqa: BLE001 — fail closed on any SHM reader failure
            self._last_read_status = None
            return None

        if not isinstance(res, ShmReadResult):
            self._last_read_status = None
            return None

        status = res.status
        if not isinstance(status, ShmReadStatus):
            self._last_read_status = None
            return None

        if status is ShmReadStatus.OK:
            snap = res.snapshot
            if not isinstance(snap, WatchdogLineSnapshot):
                self._last_read_status = ShmReadStatus.INVALID_FIELD
                return None
            if type(snap.watchdog_epoch) is not int or snap.watchdog_epoch < 0:
                self._last_read_status = ShmReadStatus.INVALID_FIELD
                return None
            if snap.watchdog_epoch < self._last_known_epoch:
                self._epoch_regressed = True
                self._last_read_status = ShmReadStatus.INVALID_FIELD
                return None
            self._last_known_epoch = snap.watchdog_epoch
            self._last_read_status = status
            return ShmReadResult(status=status, snapshot=snap, attempts=res.attempts)

        self._last_read_status = status
        return ShmReadResult(status=status, snapshot=None, attempts=res.attempts)

    def is_halted(self) -> bool:
        """Return True on HaltEvent signal, non-NONE halt_reason, regression, or non-OK read."""
        sink_halted = False
        if self._signal_sink is not None:
            try:
                if self._signal_sink.is_halt_signaled() is not False:
                    sink_halted = True
            except Exception:  # noqa: BLE001 — fail closed on any SignalSink error
                sink_halted = True

        res = self.read_snapshot()
        if sink_halted or self._epoch_regressed:
            return True
        if res is None or res.status is not ShmReadStatus.OK or res.snapshot is None:
            return True
        return res.snapshot.halt_reason is not HaltReason.NONE

    def watchdog_epoch(self) -> int:
        """Return the latest observed monotonic watchdog_epoch (never decreases on SHM errors)."""
        self.read_snapshot()
        return self._last_known_epoch


class OperatorHudSink:
    """HudRenderer adapter forwarding passive HUD updates to a DeviceOperator."""

    def __init__(self, operator: DeviceOperator) -> None:
        if not hasattr(operator, "render_hud") or not callable(operator.render_hud):
            raise TypeError("operator must implement DeviceOperator.render_hud")
        self._operator = operator
        self._render_count: int = 0
        self._last_view: HudViewModel | None = None

    @property
    def operator(self) -> DeviceOperator:
        return self._operator

    @property
    def render_count(self) -> int:
        return self._render_count

    @property
    def last_view(self) -> HudViewModel | None:
        return self._last_view

    def render_hud(self, view_model: HudViewModel) -> None:
        if not isinstance(view_model, HudViewModel):
            raise TypeError(
                f"view_model must be a HudViewModel (got {type(view_model).__name__})"
            )
        self._operator.render_hud(view_model)
        self._render_count += 1
        self._last_view = view_model
