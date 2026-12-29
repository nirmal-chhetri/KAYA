"""Synthetic offline unit tests for kaya.perception.operator_replay (AC-01, AC-02, AC-04, AC-09)."""

from __future__ import annotations

import ast
import asyncio
import inspect
import pathlib
import unittest
from dataclasses import FrozenInstanceError

from kaya.core.schemas import (
    AffordanceNode,
    DeicticAnchor,
    DeviceOperator,
    EffectLevel,
    ExecutionMode,
    HudViewModel,
    ObservationBundle,
    RectPhys,
    RuntimeState,
)
from kaya.perception.operator_replay import (
    DispatchOutcome,
    DispatchPermit,
    FakeActuator,
    OfflineReplayOperator,
    ReplayAnchorCall,
    ReplayExhaustedError,
    ReplayGrantError,
    ReplayObserveCall,
    ScriptedDispatch,
    ScriptedDispatchOutcome,
)
from kaya.safety.ledger import (
    AuthLedger,
    ReceiptStatus,
    TaskCapabilities,
    ValidityKey,
    compute_action_digest,
)

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
PERCEPTION_FILES = (
    REPO_ROOT / "kaya" / "perception" / "__init__.py",
    REPO_ROOT / "kaya" / "perception" / "operator_replay.py",
)

FORBIDDEN_ROOTS = frozenset(
    {
        "asyncio",
        "comtypes",
        "cryptography",
        "ctypes",
        "cv2",
        "http",
        "httpx",
        "importlib",
        "msgspec",
        "numpy",
        "pynvml",
        "PySide6",
        "send2trash",
        "sherpa_onnx",
        "socket",
        "sounddevice",
        "subprocess",
        "urllib",
        "windows_capture",
        "winrt",
    }
)

FORBIDDEN_PREFIXES = (
    "kaya.platform_win32",
    "kaya.supervisor",
    "kaya.watchdog",
    "kaya.execution",
    "kaya.ui",
    "kaya.voice",
)

FORBIDDEN_ACTUATION_NAMES = frozenset(
    {
        "actuate",
        "click",
        "dispatch",
        "execute",
        "fs",
        "hover",
        "inject",
        "invoke",
        "key",
        "open",
        "press",
        "scroll",
        "send_input",
        "set_value",
        "swipe",
        "type",
        "type_text",
    }
)


def _node(ref: str = "#1", *, name: str = "Wi-Fi Toggle") -> AffordanceNode:
    return AffordanceNode(
        ref=ref,
        source="uia" if ref.startswith("#") else "ocr",
        role="Button",
        name=name,
        automation_id="toggle-wifi" if ref.startswith("#") else "",
        help_text="",
        rect_phys=RectPhys(100, 120, 260, 160),
        is_enabled=True,
        is_password=False,
        supports_invoke=ref.startswith("#"),
    )


def _bundle(obs_id: str = "obs-1", *, turn_gen: int = 1) -> ObservationBundle:
    return ObservationBundle(
        obs_id=obs_id,
        session_id="sess-1",
        task_id="task-1",
        source_id="settings.exe",
        protection="PERMITTED",
        epoch_pair=(0, 1),
        turn_gen=turn_gen,
        captured_qpc=10_000 + turn_gen,
        capture_rect_phys=RectPhys(0, 0, 1920, 1020),
        fg_hwnd=4096,
        fg_pid=2048,
        fg_exe="settings.exe",
        fg_title="Settings",
        fg_verified_origin=None,
        fg_display_address=None,
        is_elevated=False,
        focused_is_password=False,
        has_auth_or_password_screen=False,
        is_secure_or_fullscreen_game=False,
        uia_timed_out=False,
        nodes=(_node("#1"),),
        frame_lease_id=None,
        thumb_160x90_hash=None,
    )


def _anchor(hovered_ref: str | None = "#1") -> DeicticAnchor:
    return DeicticAnchor(
        cursor_phys=(180, 140),
        cursor_norm_in_window=(94, 137),
        hovered_node_ref=hovered_ref,
        hovered_node_name="Wi-Fi Toggle" if hovered_ref else None,
        selected_text=None,
        fg_hwnd=4096,
        fg_exe="settings.exe",
        fg_title="Settings",
    )


def _validity_key(*, turn_gen: int = 1, obs_id: str = "obs-1") -> ValidityKey:
    return ValidityKey(
        session_id="sess-1",
        task_id="task-1",
        epoch_pair=(0, 1),
        turn_gen=turn_gen,
        obs_id=obs_id,
    )


def _permit(
    operation_id: str = "op-1",
    *,
    grant_id: str = "grant-1",
    verb: str = "click",
    target_ref: str | None = "#1",
    payload: str = "",
) -> DispatchPermit:
    digest = compute_action_digest(
        verb=verb,
        target_id=target_ref or "",
        origin="settings.exe",
        destination="settings.exe",
        payload=payload,
    )
    return DispatchPermit(
        operation_id=operation_id,
        grant_id=grant_id,
        validity_key=_validity_key(),
        action_digest=digest,
        verb=verb,
        target_ref=target_ref,
        payload=payload,
    )


class OfflineReplayOperatorTests(unittest.TestCase):
    def test_structural_conformance_and_zero_actuation_methods(self) -> None:
        operator: DeviceOperator = OfflineReplayOperator()
        self.assertIsInstance(operator, OfflineReplayOperator)

        protocol_callables = {
            name
            for name, value in DeviceOperator.__dict__.items()
            if not name.startswith("_") and callable(value)
        }
        replay_callables = {
            name
            for name, value in OfflineReplayOperator.__dict__.items()
            if not name.startswith("_") and callable(value)
        }
        self.assertEqual(protocol_callables, {"observe", "capture_deictic_anchor", "render_hud"})
        self.assertEqual(replay_callables, protocol_callables)

        for method_name in protocol_callables:
            self.assertEqual(
                inspect.signature(getattr(OfflineReplayOperator, method_name)),
                inspect.signature(getattr(DeviceOperator, method_name)),
            )
            self.assertEqual(
                inspect.iscoroutinefunction(getattr(OfflineReplayOperator, method_name)),
                inspect.iscoroutinefunction(getattr(DeviceOperator, method_name)),
            )

        public_attrs = {name for name in dir(operator) if not name.startswith("_")}
        self.assertEqual(public_attrs & FORBIDDEN_ACTUATION_NAMES, set())

        # FakeActuator is strictly separate from DeviceOperator.
        actuator = FakeActuator()
        for read_name in protocol_callables:
            self.assertFalse(hasattr(actuator, read_name))

    def test_scripted_observe_anchor_hud_recording_and_exhaustion(self) -> None:
        b1 = _bundle("obs-1", turn_gen=1)
        b2 = _bundle("obs-2", turn_gen=2)
        a1 = _anchor("#1")
        obs_input: list[ObservationBundle | Exception] = [b1, b2]
        anchor_input: list[DeicticAnchor | Exception] = [a1]

        op = OfflineReplayOperator(observations=obs_input, anchors=anchor_input)
        # Mutating caller lists after construction must not affect replay queues.
        obs_input.clear()
        anchor_input.clear()

        self.assertEqual(op.remaining_observations, 2)
        self.assertEqual(op.remaining_anchors, 1)

        got1 = asyncio.run(op.observe(grant_id="grant-guide", need_image=False, force_ocr=False))
        got2 = asyncio.run(op.observe(grant_id="grant-guide", need_image=True, force_ocr=True))
        got_anchor = asyncio.run(op.capture_deictic_anchor(grant_id="grant-guide"))

        hud_view = HudViewModel(
            mode=ExecutionMode.GUIDE,
            state=RuntimeState.GUIDE_WAIT_CLICK,
            message="Click Wi-Fi Toggle",
            highlight_rect_phys=RectPhys(100, 120, 260, 160),
            highlight_label="Wi-Fi Toggle",
            target_ref="#1",
        )
        op.render_hud(hud_view)

        self.assertEqual(got1, b1)
        self.assertEqual(got2, b2)
        self.assertEqual(got_anchor, a1)
        self.assertEqual(op.remaining_observations, 0)
        self.assertEqual(op.remaining_anchors, 0)
        self.assertEqual(
            op.observe_calls,
            (
                ReplayObserveCall(
                    grant_id="grant-guide", need_image=False, force_ocr=False, obs_id="obs-1"
                ),
                ReplayObserveCall(
                    grant_id="grant-guide", need_image=True, force_ocr=True, obs_id="obs-2"
                ),
            ),
        )
        self.assertEqual(op.anchor_calls, (ReplayAnchorCall(grant_id="grant-guide"),))
        self.assertEqual(op.rendered_hud_views, (hud_view,))

        # Audit records are frozen immutable dataclasses.
        with self.assertRaises(FrozenInstanceError):
            op.observe_calls[0].obs_id = "tampered"  # type: ignore[misc]
        with self.assertRaises(FrozenInstanceError):
            op.anchor_calls[0].grant_id = "tampered"  # type: ignore[misc]

        # Exhausted queues raise ReplayExhaustedError.
        with self.assertRaises(ReplayExhaustedError):
            asyncio.run(op.observe(grant_id="grant-guide"))
        with self.assertRaises(ReplayExhaustedError):
            asyncio.run(op.capture_deictic_anchor(grant_id="grant-guide"))

    def test_grant_rejection_fails_closed_without_consuming_script(self) -> None:
        active_grants = {"grant-ok"}
        b1 = _bundle("obs-1")
        a1 = _anchor("#1")
        op = OfflineReplayOperator(
            observations=[b1],
            anchors=[a1],
            grant_checker=lambda gid: gid in active_grants,
        )

        # Ungranted reads raise ReplayGrantError and leave queues untouched.
        for bad_grant in ("grant-revoked", "", "   "):
            with self.subTest(bad_grant=bad_grant):
                with self.assertRaises(ReplayGrantError):
                    asyncio.run(op.observe(grant_id=bad_grant))
                with self.assertRaises(ReplayGrantError):
                    asyncio.run(op.capture_deictic_anchor(grant_id=bad_grant))

        self.assertEqual(op.remaining_observations, 1)
        self.assertEqual(op.remaining_anchors, 1)
        self.assertEqual(op.observe_calls, ())
        self.assertEqual(op.anchor_calls, ())

        # Once a valid grant is presented, the untouched entries are still available.
        self.assertEqual(asyncio.run(op.observe(grant_id="grant-ok")), b1)
        self.assertEqual(asyncio.run(op.capture_deictic_anchor(grant_id="grant-ok")), a1)

        # A broken or non-bool grant_checker fails closed with ReplayGrantError.
        def _truthy_non_bool(_gid: str) -> bool:
            return "allowed"  # type: ignore[return-value]

        def _raising_checker(_gid: str) -> bool:
            raise RuntimeError("ledger unavailable")

        for checker in (_truthy_non_bool, _raising_checker):
            bad_op = OfflineReplayOperator(observations=[b1], grant_checker=checker)
            with self.assertRaises(ReplayGrantError):
                asyncio.run(bad_op.observe(grant_id="grant-ok"))
            self.assertEqual(bad_op.remaining_observations, 1)

    def test_scripted_exception_and_on_observe_fault_injection(self) -> None:
        b1 = _bundle("obs-1", turn_gen=1)
        b2 = _bundle("obs-2", turn_gen=2)
        a1 = _anchor("#1")
        op = OfflineReplayOperator(
            observations=[b1, TimeoutError("UIA transaction timeout"), b2],
            anchors=[RuntimeError("anchor provider lost"), a1],
        )

        self.assertEqual(asyncio.run(op.observe(grant_id="g1")), b1)
        with self.assertRaisesRegex(TimeoutError, "UIA transaction timeout"):
            asyncio.run(op.observe(grant_id="g1"))
        self.assertEqual(op.remaining_observations, 1)
        self.assertEqual(asyncio.run(op.observe(grant_id="g1")), b2)
        self.assertEqual(len(op.observe_calls), 2)

        with self.assertRaisesRegex(RuntimeError, "anchor provider lost"):
            asyncio.run(op.capture_deictic_anchor(grant_id="g1"))
        self.assertEqual(asyncio.run(op.capture_deictic_anchor(grant_id="g1")), a1)
        self.assertEqual(len(op.anchor_calls), 1)

        # Predicate-based on_observe_fault fires before consuming the queued observation.
        seen_attempts: list[tuple[int, str, bool, bool]] = []

        def _fault_on_ocr(
            call_idx: int, grant_id: str, need_image: bool, force_ocr: bool
        ) -> Exception | None:
            seen_attempts.append((call_idx, grant_id, need_image, force_ocr))
            if force_ocr:
                return TimeoutError("WinRT OCR deadline expired")
            return None

        op2 = OfflineReplayOperator(observations=[b1], on_observe_fault=_fault_on_ocr)
        with self.assertRaisesRegex(TimeoutError, "WinRT OCR deadline expired"):
            asyncio.run(op2.observe(grant_id="g2", need_image=True, force_ocr=True))
        # Scripted bundle was NOT lost on the predicate fault.
        self.assertEqual(op2.remaining_observations, 1)
        self.assertEqual(op2.observe_calls, ())

        # Retrying without force_ocr succeeds on attempt index 1.
        self.assertEqual(
            asyncio.run(op2.observe(grant_id="g2", need_image=False, force_ocr=False)),
            b1,
        )
        self.assertEqual(
            seen_attempts,
            [(0, "g2", True, True), (1, "g2", False, False)],
        )

        # on_observe_fault raising directly propagates without consuming the queue.
        def _direct_raise(
            _call_idx: int, _grant_id: str, _need_image: bool, _force_ocr: bool
        ) -> Exception | None:
            raise OSError("capture session closed")

        op3 = OfflineReplayOperator(observations=[b1], on_observe_fault=_direct_raise)
        with self.assertRaisesRegex(OSError, "capture session closed"):
            asyncio.run(op3.observe(grant_id="g3"))
        self.assertEqual(op3.remaining_observations, 1)

        # on_observe_fault returning a non-Exception fails with TypeError.
        def _bad_fault(
            _call_idx: int, _grant_id: str, _need_image: bool, _force_ocr: bool
        ) -> Exception | None:
            return "not-an-exception"  # type: ignore[return-value]

        op4 = OfflineReplayOperator(observations=[b1], on_observe_fault=_bad_fault)
        with self.assertRaises(TypeError):
            asyncio.run(op4.observe(grant_id="g4"))
        self.assertEqual(op4.remaining_observations, 1)

    def test_operator_input_validation(self) -> None:
        with self.assertRaises(TypeError):
            OfflineReplayOperator(observations="not-a-bundle-seq")  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            OfflineReplayOperator(anchors="not-an-anchor-seq")  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            OfflineReplayOperator(observations=[123])  # type: ignore[list-item]
        with self.assertRaises(TypeError):
            OfflineReplayOperator(anchors=[123])  # type: ignore[list-item]
        with self.assertRaises(TypeError):
            OfflineReplayOperator(grant_checker="not-callable")  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            OfflineReplayOperator(on_observe_fault="not-callable")  # type: ignore[arg-type]

        op = OfflineReplayOperator(observations=[_bundle()])
        with self.assertRaises(TypeError):
            asyncio.run(op.observe(grant_id=123))  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            asyncio.run(op.observe(grant_id="g1", need_image=1))  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            asyncio.run(op.observe(grant_id="g1", force_ocr=0))  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            op.render_hud("not-a-view-model")  # type: ignore[arg-type]

        with self.assertRaises(ValueError):
            ReplayObserveCall(grant_id="", need_image=False, force_ocr=False, obs_id="obs-1")
        with self.assertRaises(TypeError):
            ReplayObserveCall(
                grant_id="g1",
                need_image=1,  # type: ignore[arg-type]
                force_ocr=False,
                obs_id="obs-1",
            )
        with self.assertRaises(ValueError):
            ReplayAnchorCall(grant_id="   ")


class FakeActuatorTests(unittest.TestCase):
    def test_single_use_k_max_1_enforced_across_all_outcome_modes(self) -> None:
        for mode in ScriptedDispatchOutcome:
            with self.subTest(mode=mode):
                actuator = FakeActuator(outcomes=[mode, ScriptedDispatchOutcome.SUCCESS])
                permit = _permit(f"op-{mode.value}")
                first = actuator.dispatch(permit)
                self.assertEqual(first.operation_id, permit.operation_id)

                # Reusing the same operation_id must ALWAYS raise ValueError (k_max = 1).
                with self.assertRaisesRegex(ValueError, "k_max=1"):
                    actuator.dispatch(permit)
                with self.assertRaisesRegex(ValueError, "k_max=1"):
                    actuator.dispatch(_permit(permit.operation_id, verb="set", payload="other"))

                expected_submitted = (
                    1
                    if mode
                    in (
                        ScriptedDispatchOutcome.SUCCESS,
                        ScriptedDispatchOutcome.PARTIAL_ACCEPTANCE,
                        ScriptedDispatchOutcome.TIMEOUT_POSSIBLY_APPLIED,
                    )
                    else 0
                )
                self.assertEqual(len(actuator.submitted_operations), expected_submitted)

    def test_scripted_fault_injection_modes_and_observer_tracking(self) -> None:
        actuator = FakeActuator(
            outcomes=[
                ScriptedDispatchOutcome.SUCCESS,
                ScriptedDispatch(
                    ScriptedDispatchOutcome.PARTIAL_ACCEPTANCE,
                    accepted_input_count=1,
                    owned_inputs=("VK_CONTROL",),
                    detail="1 of 2 SendInput events accepted",
                ),
                ScriptedDispatchOutcome.TIMEOUT_POSSIBLY_APPLIED,
                ScriptedDispatchOutcome.TARGET_REPLACED_PRE_RELEASE,
                ScriptedDispatchOutcome.REJECTED_HALTED,
            ],
            default_outcome=None,
        )

        p1 = _permit("op-success")
        o1 = actuator.dispatch(p1)
        self.assertEqual(
            o1,
            DispatchOutcome("op-success", True, 1, False, "submitted"),
        )
        self.assertEqual(actuator.submitted_operations, (p1,))
        self.assertEqual(actuator.owned_inputs, ())

        p2 = _permit("op-partial", verb="key", target_ref=None, payload="ctrl+s")
        o2 = actuator.dispatch(p2)
        self.assertEqual(
            o2,
            DispatchOutcome("op-partial", True, 1, True, "1 of 2 SendInput events accepted"),
        )
        self.assertEqual(actuator.submitted_operations, (p1, p2))
        self.assertEqual(actuator.owned_inputs, ("VK_CONTROL",))

        p3 = _permit("op-timeout")
        o3 = actuator.dispatch(p3)
        self.assertEqual(
            o3,
            DispatchOutcome("op-timeout", True, 0, True, "timeout_possibly_applied"),
        )
        self.assertEqual(actuator.submitted_operations, (p1, p2, p3))
        self.assertEqual(actuator.owned_inputs, ("VK_CONTROL", "timeout:op-timeout"))

        # Pre-release target replacement and halt record ZERO submitted operations.
        p4 = _permit("op-replaced")
        o4 = actuator.dispatch(p4)
        self.assertEqual(
            o4,
            DispatchOutcome("op-replaced", False, 0, False, "target_replaced_pre_release"),
        )

        p5 = _permit("op-halted")
        o5 = actuator.dispatch(p5)
        self.assertEqual(
            o5,
            DispatchOutcome("op-halted", False, 0, False, "rejected_halted"),
        )

        self.assertEqual(actuator.submitted_operations, (p1, p2, p3))
        self.assertEqual(
            actuator.submitted_operation_ids,
            ("op-success", "op-partial", "op-timeout"),
        )
        self.assertEqual(len(actuator.dispatch_outcomes), 5)

        # Cleanup releases owned inputs exactly once.
        self.assertEqual(actuator.release_owned_inputs(), ("VK_CONTROL", "timeout:op-timeout"))
        self.assertEqual(actuator.owned_inputs, ())
        self.assertEqual(actuator.release_owned_inputs(), ())

        # With default_outcome=None, exhausting the scripted queue raises ReplayExhaustedError.
        with self.assertRaises(ReplayExhaustedError):
            actuator.dispatch(_permit("op-exhausted"))

    def test_halt_checker_fails_closed_before_release(self) -> None:
        halted = True
        actuator = FakeActuator(
            outcomes=[ScriptedDispatchOutcome.SUCCESS],
            halt_checker=lambda: halted,
        )

        p1 = _permit("op-while-halted")
        out1 = actuator.dispatch(p1)
        self.assertEqual(
            out1,
            DispatchOutcome("op-while-halted", False, 0, False, "rejected_halted"),
        )
        self.assertEqual(actuator.submitted_operations, ())
        self.assertEqual(actuator.owned_inputs, ())
        self.assertEqual(actuator.remaining_outcomes, 1)

        # Even after halt clears, the rejected operation_id cannot be reused.
        halted = False
        with self.assertRaises(ValueError):
            actuator.dispatch(p1)

        # A fresh operation_id proceeds cleanly.
        p2 = _permit("op-after-resume")
        out2 = actuator.dispatch(p2)
        self.assertTrue(out2.submitted)
        self.assertEqual(actuator.submitted_operations, (p2,))

        # A raising or non-bool halt_checker fails closed as halted.
        def _broken_halt() -> bool:
            raise RuntimeError("watchdog pipe lost")

        def _non_bool_halt() -> bool:
            return None  # type: ignore[return-value]

        for checker in (_broken_halt, _non_bool_halt):
            broken_actuator = FakeActuator(halt_checker=checker)
            out3 = broken_actuator.dispatch(_permit("op-watchdog-lost"))
            self.assertFalse(out3.submitted)
            self.assertEqual(out3.detail, "rejected_halted")
            self.assertEqual(broken_actuator.submitted_operations, ())

    def test_outcomes_by_operation_and_ledger_reconciliation_flow(self) -> None:
        ledger = AuthLedger()
        ledger.issue_grant(
            TaskCapabilities(
                grant_id="grant-1",
                session_id="sess-1",
                task_id="task-1",
                mode=ExecutionMode.SMART_ASSIST,
                allowed_sources=frozenset({"settings.exe"}),
                allowed_data_classes=frozenset({"ui_text"}),
                allowed_sinks=frozenset({"hud"}),
                allowed_verbs=frozenset({"click"}),
                allowed_destinations=frozenset({"settings.exe"}),
                max_effect_level=EffectLevel.IN_APP_REVERSIBLE,
                max_operations=3,
                expires_ms=10_000,
            )
        )
        scripted_by_op: dict[str, ScriptedDispatchOutcome | ScriptedDispatch] = {
            "op-replaced": ScriptedDispatchOutcome.TARGET_REPLACED_PRE_RELEASE,
            "op-timeout": ScriptedDispatchOutcome.TIMEOUT_POSSIBLY_APPLIED,
        }
        actuator = FakeActuator(outcomes_by_operation=scripted_by_op)
        # Mutating caller dict after construction must not affect scripted outcomes.
        scripted_by_op.clear()

        # 1. Target replaced pre-release -> 0 submissions, ledger cancels cleanly.
        p_rep = _permit("op-replaced")
        ledger.prepare_operation(
            operation_id=p_rep.operation_id,
            grant_id=p_rep.grant_id,
            validity_key=p_rep.validity_key,
            action_digest=p_rep.action_digest,
            now_ms=100,
            source="settings.exe",
            verb="click",
            effect_level=EffectLevel.IN_APP_REVERSIBLE,
        )
        ledger.acknowledge_persisted(p_rep.operation_id)
        out_rep = actuator.dispatch(p_rep)
        self.assertFalse(out_rep.submitted)
        self.assertEqual(actuator.submitted_operations, ())
        cancelled = ledger.cancel_unreleased(p_rep.operation_id)
        self.assertEqual(cancelled.status, ReceiptStatus.CANCELLED)

        # 2. Crash after persistence ack BEFORE release -> 0 external submissions, receipt unknown.
        p_crash_pre = _permit("op-crash-pre-release")
        ledger.prepare_operation(
            operation_id=p_crash_pre.operation_id,
            grant_id=p_crash_pre.grant_id,
            validity_key=p_crash_pre.validity_key,
            action_digest=p_crash_pre.action_digest,
            now_ms=150,
            source="settings.exe",
            verb="click",
            effect_level=EffectLevel.IN_APP_REVERSIBLE,
        )
        ledger.acknowledge_persisted(p_crash_pre.operation_id)
        gen2 = ledger.on_crash()
        self.assertEqual(gen2, 2)
        self.assertEqual(actuator.submitted_operations, ())
        pre_receipt = ledger.get_receipt(p_crash_pre.operation_id)
        self.assertIsNotNone(pre_receipt)
        assert pre_receipt is not None
        self.assertEqual(pre_receipt.status, ReceiptStatus.RELEASED_UNKNOWN)
        ledger.record_known_failure_no_effect(
            p_crash_pre.operation_id, evidence_generation=gen2
        )

        # 3. Delayed commit / timeout + crash -> exactly 1 external submission, no duplicate retry.
        p_to = _permit("op-timeout")
        ledger.prepare_operation(
            operation_id=p_to.operation_id,
            grant_id=p_to.grant_id,
            validity_key=p_to.validity_key,
            action_digest=p_to.action_digest,
            now_ms=200,
            source="settings.exe",
            verb="click",
            effect_level=EffectLevel.IN_APP_REVERSIBLE,
        )
        ledger.acknowledge_persisted(p_to.operation_id)
        out_to = actuator.dispatch(p_to)
        self.assertTrue(out_to.submitted)
        self.assertTrue(out_to.unresolved_ownership)
        self.assertEqual(actuator.submitted_operations, (p_to,))

        released = ledger.record_release(
            p_to.operation_id,
            now_ms=210,
            accepted_input_count=out_to.accepted_input_count,
            unresolved_ownership=out_to.unresolved_ownership,
        )
        self.assertEqual(released.status, ReceiptStatus.RELEASED_UNKNOWN)
        self.assertEqual(released.release_count, 1)

        gen3 = ledger.on_crash()
        self.assertEqual(gen3, 3)

        # Retry with the same operation_id is blocked at FakeActuator (k_max = 1).
        with self.assertRaises(ValueError):
            actuator.dispatch(p_to)
        self.assertEqual(len(actuator.submitted_operations), 1)

        # Stale generation evidence cannot close receipt; current generation closes without retry.
        with self.assertRaises(ValueError):
            ledger.reconcile_verified(p_to.operation_id, evidence_generation=2)
        verified = ledger.reconcile_verified(p_to.operation_id, evidence_generation=gen3)
        self.assertEqual(verified.status, ReceiptStatus.VERIFIED)
        self.assertEqual(len(actuator.submitted_operations), 1)

    def test_permit_outcome_and_actuator_validation(self) -> None:
        permit = _permit("op-valid")
        with self.assertRaises(FrozenInstanceError):
            permit.verb = "open"  # type: ignore[misc]

        with self.assertRaises(ValueError):
            DispatchPermit(
                operation_id="op-bad-digest",
                grant_id="grant-1",
                validity_key=_validity_key(),
                action_digest="not-a-sha256",
                verb="click",
            )
        with self.assertRaises(ValueError):
            DispatchPermit(
                operation_id="op-blank-target",
                grant_id="grant-1",
                validity_key=_validity_key(),
                action_digest=permit.action_digest,
                verb="click",
                target_ref="   ",
            )
        with self.assertRaises(ValueError):
            DispatchOutcome("op-1", False, 1, False)
        with self.assertRaises(ValueError):
            DispatchOutcome("op-1", False, 0, True)
        with self.assertRaises(ValueError):
            DispatchOutcome("op-1", True, True, False)
        with self.assertRaises(ValueError):
            ScriptedDispatch(ScriptedDispatchOutcome.SUCCESS, owned_inputs=("VK_SHIFT",))
        with self.assertRaises(ValueError):
            ScriptedDispatch(
                ScriptedDispatchOutcome.TARGET_REPLACED_PRE_RELEASE,
                accepted_input_count=1,
            )

        with self.assertRaises(TypeError):
            FakeActuator(outcomes="not-a-sequence")  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            FakeActuator(outcomes=[123])  # type: ignore[list-item]
        with self.assertRaises(TypeError):
            FakeActuator(default_outcome="success")  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            FakeActuator(halt_checker="not-callable")  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            FakeActuator().dispatch("not-a-permit")  # type: ignore[arg-type]


class PerceptionBoundaryTests(unittest.TestCase):
    def test_perception_replay_has_zero_forbidden_imports(self) -> None:
        violations: list[str] = []
        for path in PERCEPTION_FILES:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        root = alias.name.split(".", 1)[0]
                        if root in FORBIDDEN_ROOTS or any(
                            alias.name == p or alias.name.startswith(f"{p}.")
                            for p in FORBIDDEN_PREFIXES
                        ):
                            violations.append(f"{path.name}:{node.lineno}: import {alias.name}")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    root = node.module.split(".", 1)[0]
                    if root in FORBIDDEN_ROOTS or any(
                        node.module == p or node.module.startswith(f"{p}.")
                        for p in FORBIDDEN_PREFIXES
                    ):
                        violations.append(
                            f"{path.name}:{node.lineno}: from {node.module} import ..."
                        )
                elif (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "__import__"
                ):
                    violations.append(f"{path.name}:{node.lineno}: dynamic __import__(...) call")
        self.assertEqual(violations, [], f"Forbidden imports in kaya/perception: {violations}")
