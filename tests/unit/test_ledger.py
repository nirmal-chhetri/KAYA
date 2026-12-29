"""Synthetic offline unit tests for kaya.safety.ledger (AC-02, AC-05, AC-07, T3-T5, T9)."""

from __future__ import annotations

import unittest

from kaya.core.schemas import EffectLevel, ExecutionMode
from kaya.safety.ledger import (
    ApprovalRequest,
    AuthLedger,
    ReceiptStatus,
    TaskCapabilities,
    ValidityKey,
    compute_action_digest,
)


def _key(*, turn_gen: int = 1, obs_id: str = "obs-1") -> ValidityKey:
    return ValidityKey(
        session_id="sess-1",
        task_id="task-1",
        epoch_pair=(0, 1),
        turn_gen=turn_gen,
        obs_id=obs_id,
    )


def _smart_grant(*, max_operations: int = 2, expires_ms: int = 1000) -> TaskCapabilities:
    return TaskCapabilities(
        grant_id="grant-1",
        session_id="sess-1",
        task_id="task-1",
        mode=ExecutionMode.SMART_ASSIST,
        allowed_sources=frozenset({"settings.exe"}),
        allowed_data_classes=frozenset({"ui_text", "screenshot"}),
        allowed_sinks=frozenset({"hud", "local_inference"}),
        allowed_verbs=frozenset({"click", "set"}),
        allowed_destinations=frozenset({"settings.exe"}),
        max_effect_level=EffectLevel.IN_APP_REVERSIBLE,
        max_operations=max_operations,
        expires_ms=expires_ms,
    )


class LedgerTests(unittest.TestCase):
    def test_guide_grant_forbids_effect_levels_and_actuation_verbs(self) -> None:
        guide = TaskCapabilities(
            grant_id="grant-guide",
            session_id="sess-1",
            task_id="task-1",
            mode=ExecutionMode.GUIDE,
            allowed_sources=frozenset({"settings.exe"}),
            allowed_data_classes=frozenset({"ui_text"}),
            allowed_sinks=frozenset({"hud"}),
            allowed_verbs=frozenset({"mark", "say", "wait", "ask", "done"}),
            allowed_destinations=frozenset(),
            max_effect_level=EffectLevel.PURE_READ,
            max_operations=0,
            expires_ms=500,
        )
        ledger = AuthLedger()
        ledger.issue_grant(guide)
        self.assertTrue(
            ledger.check_scope(
                "grant-guide",
                now_ms=100,
                source="settings.exe",
                data_class="ui_text",
                sink="hud",
                verb="mark",
            ).allowed
        )
        self.assertEqual(
            ledger.check_scope(
                "grant-guide",
                now_ms=100,
                source="settings.exe",
                effect_level=EffectLevel.IN_APP_REVERSIBLE,
            ).reason,
            "guide_forbids_effects",
        )

        # Constructing a Guide grant with effect level > PURE_READ or actuation verb fails.
        with self.assertRaises(ValueError):
            TaskCapabilities(
                grant_id="bad-guide-1",
                session_id="sess-1",
                task_id="task-1",
                mode=ExecutionMode.GUIDE,
                allowed_sources=frozenset({"settings.exe"}),
                allowed_data_classes=frozenset({"ui_text"}),
                allowed_sinks=frozenset({"hud"}),
                allowed_verbs=frozenset({"mark"}),
                allowed_destinations=frozenset(),
                max_effect_level=EffectLevel.LOCAL_EPHEMERAL,
                max_operations=1,
                expires_ms=500,
            )
        with self.assertRaises(ValueError):
            TaskCapabilities(
                grant_id="bad-guide-2",
                session_id="sess-1",
                task_id="task-1",
                mode=ExecutionMode.GUIDE,
                allowed_sources=frozenset({"settings.exe"}),
                allowed_data_classes=frozenset({"ui_text"}),
                allowed_sinks=frozenset({"hud"}),
                allowed_verbs=frozenset({"click"}),
                allowed_destinations=frozenset(),
                max_effect_level=EffectLevel.PURE_READ,
                max_operations=1,
                expires_ms=500,
            )
        with self.assertRaises(ValueError):
            TaskCapabilities(
                grant_id="bad-guide-3",
                session_id="sess-1",
                task_id="task-1",
                mode=ExecutionMode.GUIDE,
                allowed_sources=frozenset({"settings.exe"}),
                allowed_data_classes=frozenset({"ui_text"}),
                allowed_sinks=frozenset({"hud"}),
                allowed_verbs=frozenset({"mark"}),
                allowed_destinations=frozenset({"https://example.test"}),
                max_effect_level=EffectLevel.PURE_READ,
                max_operations=0,
                expires_ms=500,
            )

    def test_grant_scope_exclusive_expiry_revocation_and_no_widening(self) -> None:
        ledger = AuthLedger()
        grant = _smart_grant(expires_ms=500)
        ledger.issue_grant(grant)

        # Duplicate grant_id cannot overwrite/widen an existing grant.
        with self.assertRaises(ValueError):
            ledger.issue_grant(grant)

        # Boundary: 499 allowed, 500 expired (exclusive).
        self.assertTrue(
            ledger.check_scope(
                "grant-1",
                now_ms=499,
                source="settings.exe",
                verb="click",
                destination="settings.exe",
                effect_level=EffectLevel.IN_APP_REVERSIBLE,
                require_budget=True,
            ).allowed
        )
        self.assertEqual(
            ledger.check_scope("grant-1", now_ms=500, source="settings.exe").reason,
            "grant_expired",
        )
        self.assertEqual(
            ledger.check_scope("grant-1", now_ms=100, source="other.exe").reason,
            "source_out_of_scope",
        )
        self.assertEqual(
            ledger.check_scope(
                "grant-1", now_ms=100, source="settings.exe", destination="mail.exe"
            ).reason,
            "destination_out_of_scope",
        )
        self.assertEqual(
            ledger.check_scope(
                "grant-1",
                now_ms=100,
                source="settings.exe",
                effect_level=EffectLevel.EXTERNAL_IRREVERSIBLE,
            ).reason,
            "effect_level_exceeds_grant",
        )

        # Revocation permanently blocks grant.
        self.assertTrue(ledger.revoke_grant("grant-1"))
        self.assertEqual(
            ledger.check_scope("grant-1", now_ms=100, source="settings.exe").reason,
            "grant_revoked",
        )

    def test_one_shot_approval_binding_and_adversarial_rejection(self) -> None:
        ledger = AuthLedger()
        key = _key()
        digest = compute_action_digest(
            verb="click",
            target_id="#1",
            origin="https://app.test",
            destination="https://app.test",
            payload="send:alice",
        )
        changed_digest = compute_action_digest(
            verb="click",
            target_id="#1",
            origin="https://app.test",
            destination="https://app.test",
            payload="send:mallory",
        )
        # Digest is length-prefixed so shifted concatenation boundaries cannot collide.
        self.assertNotEqual(
            compute_action_digest(
                verb="a", target_id="bc", origin="", destination="", payload=""
            ),
            compute_action_digest(
                verb="ab", target_id="c", origin="", destination="", payload=""
            ),
        )

        req = ApprovalRequest(
            request_id="req-1",
            validity_key=key,
            action_digest=digest,
            origin="https://app.test",
            destination="https://app.test",
            presented_at_ms=100,
            expires_ms=600,
            min_evidence_seq=10,
        )
        ledger.register_approval_request(req)

        # Input started before prompt presentation (held click across replacement) rejected.
        self.assertEqual(
            ledger.record_approval_decision(
                request_id="req-1",
                decided_at_ms=200,
                input_started_at_ms=99,
                evidence_seq=11,
                approved=True,
            ).reason,
            "input_predates_presentation",
        )
        # Stale evidence sequence rejected.
        self.assertEqual(
            ledger.record_approval_decision(
                request_id="req-1",
                decided_at_ms=200,
                input_started_at_ms=150,
                evidence_seq=10,
                approved=True,
            ).reason,
            "stale_evidence_sequence",
        )
        # Valid decision recorded.
        self.assertTrue(
            ledger.record_approval_decision(
                request_id="req-1",
                decided_at_ms=200,
                input_started_at_ms=150,
                evidence_seq=11,
                approved=True,
            ).approved
        )

        # Mismatched payload digest, destination, validity key, or exclusive expiry fail closed.
        self.assertEqual(
            ledger.consume_approval(
                request_id="req-1",
                validity_key=key,
                action_digest=changed_digest,
                origin="https://app.test",
                destination="https://app.test",
                now_ms=250,
            ).reason,
            "digest_mismatch",
        )
        self.assertEqual(
            ledger.consume_approval(
                request_id="req-1",
                validity_key=key,
                action_digest=digest,
                origin="https://app.test",
                destination="https://evil.test",
                now_ms=250,
            ).reason,
            "destination_mismatch",
        )
        self.assertEqual(
            ledger.consume_approval(
                request_id="req-1",
                validity_key=_key(turn_gen=2),
                action_digest=digest,
                origin="https://app.test",
                destination="https://app.test",
                now_ms=250,
            ).reason,
            "validity_key_mismatch",
        )
        self.assertEqual(
            ledger.consume_approval(
                request_id="req-1",
                validity_key=key,
                action_digest=digest,
                origin="https://app.test",
                destination="https://app.test",
                now_ms=600,
            ).reason,
            "expired",
        )

        # Clock rollback (now_ms < decided_at_ms) fails closed.
        self.assertEqual(
            ledger.consume_approval(
                request_id="req-1",
                validity_key=key,
                action_digest=digest,
                origin="https://app.test",
                destination="https://app.test",
                now_ms=199,
            ).reason,
            "invalid_clock_order",
        )

        # Valid consumption succeeds once; double consumption fails closed.
        self.assertTrue(
            ledger.consume_approval(
                request_id="req-1",
                validity_key=key,
                action_digest=digest,
                origin="https://app.test",
                destination="https://app.test",
                now_ms=599,
            ).approved
        )
        self.assertEqual(
            ledger.consume_approval(
                request_id="req-1",
                validity_key=key,
                action_digest=digest,
                origin="https://app.test",
                destination="https://app.test",
                now_ms=599,
            ).reason,
            "already_consumed",
        )

        # Same physical evidence_seq cannot be reused to approve a second request (T5).
        req2 = ApprovalRequest(
            request_id="req-2",
            validity_key=key,
            action_digest=changed_digest,
            origin="https://app.test",
            destination="https://app.test",
            presented_at_ms=100,
            expires_ms=600,
            min_evidence_seq=10,
        )
        ledger.register_approval_request(req2)
        self.assertEqual(
            ledger.record_approval_decision(
                request_id="req-2",
                decided_at_ms=210,
                input_started_at_ms=155,
                evidence_seq=11,
                approved=True,
            ).reason,
            "reused_evidence_sequence",
        )

    def test_single_operation_k_max_1_crash_and_reconciliation(self) -> None:
        ledger = AuthLedger()
        ledger.issue_grant(_smart_grant(max_operations=1, expires_ms=1000))
        key = _key()
        digest = compute_action_digest(
            verb="click",
            target_id="#1",
            origin="settings.exe",
            destination="settings.exe",
            payload="",
        )

        prep = ledger.prepare_operation(
            operation_id="op-1",
            grant_id="grant-1",
            validity_key=key,
            action_digest=digest,
            now_ms=100,
            source="settings.exe",
            verb="click",
            effect_level=EffectLevel.IN_APP_REVERSIBLE,
            destination="settings.exe",
        )
        self.assertEqual(prep.status, ReceiptStatus.PREPARED)

        # Second concurrent PREPARED operation is serialized/blocked.
        with self.assertRaises(ValueError):
            ledger.prepare_operation(
                operation_id="op-concurrent",
                grant_id="grant-1",
                validity_key=key,
                action_digest=digest,
                now_ms=101,
                source="settings.exe",
                verb="click",
                effect_level=EffectLevel.IN_APP_REVERSIBLE,
                destination="settings.exe",
            )

        # Cannot release before persistence acknowledgement.
        with self.assertRaises(ValueError):
            ledger.record_release("op-1", now_ms=105)

        ack = ledger.acknowledge_persisted("op-1")
        self.assertEqual(ack.status, ReceiptStatus.PENDING)

        # Crash after ack before release converts PENDING -> RELEASED_UNKNOWN and bumps gen.
        gen2 = ledger.on_crash()
        self.assertEqual(gen2, 2)
        crashed = ledger.get_receipt("op-1")
        assert crashed is not None
        self.assertEqual(crashed.status, ReceiptStatus.RELEASED_UNKNOWN)
        self.assertTrue(crashed.unresolved_ownership)
        self.assertEqual(crashed.release_count, 0)

        # Cannot cancel or release or prepare another op while unresolved.
        with self.assertRaises(ValueError):
            ledger.cancel_unreleased("op-1")
        with self.assertRaises(ValueError):
            ledger.record_release("op-1", now_ms=110)
        with self.assertRaises(ValueError):
            ledger.prepare_operation(
                operation_id="op-2",
                grant_id="grant-1",
                validity_key=key,
                action_digest=digest,
                now_ms=115,
                source="settings.exe",
                verb="click",
                effect_level=EffectLevel.IN_APP_REVERSIBLE,
                destination="settings.exe",
            )

        # Old-generation evidence cannot reconcile after restart.
        with self.assertRaises(ValueError):
            ledger.reconcile_verified("op-1", evidence_generation=1)

        # Current-generation evidence proves no effect, unblocking fresh operation.
        failed_no_eff = ledger.record_known_failure_no_effect("op-1", evidence_generation=2)
        self.assertEqual(failed_no_eff.status, ReceiptStatus.FAILED_NO_EFFECT)
        self.assertEqual(ledger.unresolved_operations, ())

        # Fresh op-2 releases once (k_max = 1) and consumes the remaining budget of 1.
        ledger.prepare_operation(
            operation_id="op-2",
            grant_id="grant-1",
            validity_key=key,
            action_digest=digest,
            now_ms=120,
            source="settings.exe",
            verb="click",
            effect_level=EffectLevel.IN_APP_REVERSIBLE,
            destination="settings.exe",
        )
        ledger.acknowledge_persisted("op-2")
        rel = ledger.record_release("op-2", now_ms=125, accepted_input_count=1)
        self.assertEqual(rel.status, ReceiptStatus.RELEASED_UNKNOWN)
        self.assertEqual(rel.release_count, 1)
        self.assertEqual(ledger.remaining_budget("grant-1"), 0)

        # Second release on op-2 is forbidden (k_max = 1).
        with self.assertRaises(ValueError):
            ledger.record_release("op-2", now_ms=126)

        verified = ledger.reconcile_verified("op-2", evidence_generation=2)
        self.assertEqual(verified.status, ReceiptStatus.VERIFIED)
        self.assertTrue(verified.postcondition_observed)
        self.assertEqual(verified.release_count, 1)

        # Budget is now exhausted for any third operation.
        with self.assertRaises(ValueError):
            ledger.prepare_operation(
                operation_id="op-3",
                grant_id="grant-1",
                validity_key=key,
                action_digest=digest,
                now_ms=130,
                source="settings.exe",
                verb="click",
                effect_level=EffectLevel.IN_APP_REVERSIBLE,
                destination="settings.exe",
            )

        # Reconciling a crashed-while-PENDING op as VERIFIED must consume budget once.
        ledger2 = AuthLedger()
        ledger2.issue_grant(_smart_grant(max_operations=1, expires_ms=1000))
        ledger2.prepare_operation(
            operation_id="op-crash-hit",
            grant_id="grant-1",
            validity_key=key,
            action_digest=digest,
            now_ms=100,
            source="settings.exe",
            verb="click",
            effect_level=EffectLevel.IN_APP_REVERSIBLE,
            destination="settings.exe",
        )
        ledger2.acknowledge_persisted("op-crash-hit")
        gen_after = ledger2.on_crash()
        settled = ledger2.reconcile_verified("op-crash-hit", evidence_generation=gen_after)
        self.assertEqual(settled.release_count, 1)
        self.assertEqual(ledger2.remaining_budget("grant-1"), 0)
