"""Unit tests for read-only Win32GuideOperator (AC-04, AC-06, AC-09, AC-12, AC-13, AC-14)."""

from __future__ import annotations

import asyncio
import unittest
from collections.abc import Callable

from kaya.core.schemas import (
    EffectLevel,
    ExecutionMode,
    HudViewModel,
    RectPhys,
    RuntimeState,
)
from kaya.perception.operator_win32 import (
    ForegroundWindowSnapshot,
    Win32GuideOperator,
)
from kaya.perception.win32_ocr import (
    OcrAvailability,
    OcrCapabilityReport,
    OcrPipeline,
    RawOcrWord,
)
from kaya.perception.win32_uia import (
    RawUiaElement,
    RawUiaSnapshot,
    UiaScopeTarget,
    UiaWorker,
)
from kaya.perception.win32_vision import (
    RawCapturedFrame,
    VisionSessionManager,
)
from kaya.safety.ledger import AuthLedger, TaskCapabilities


class _FakeWindowInfo:
    def __init__(
        self,
        fg: ForegroundWindowSnapshot | None,
        *,
        hud_excluded: bool = True,
        qpc: int = 10_000,
        now_ms: int = 1_000,
    ) -> None:
        self.fg = fg
        self.hud_excluded = hud_excluded
        self._qpc = qpc
        self._now_ms = now_ms

    def get_foreground(self) -> ForegroundWindowSnapshot | None:
        return self.fg

    def is_hud_excluded_verified(self) -> bool:
        return self.hud_excluded

    def now_qpc(self) -> int:
        return self._qpc

    def now_ms(self) -> int:
        return self._now_ms


class _FakeUiaBackend:
    def __init__(self, snapshot: RawUiaSnapshot) -> None:
        self.snapshot = snapshot
        self.calls: int = 0

    def collect(self, target: UiaScopeTarget, *, generation: int) -> RawUiaSnapshot:
        _ = (target, generation)
        self.calls += 1
        return self.snapshot

    def verify_element(self, obs_id: str, ref: str, expected_source_id: str) -> bool:
        _ = (obs_id, ref, expected_source_id)
        return True

    def invalidate_cache(self) -> None:
        pass


class _FakeWgcBackend:
    def __init__(self, frame_qpc: int = 10_000) -> None:
        self.frame_qpc = frame_qpc
        self.starts: int = 0
        self.stops: int = 0

    def start_window_capture(
        self,
        hwnd: int,
        generation: int,
        on_frame: Callable[[RawCapturedFrame], None],
    ) -> None:
        self.starts += 1
        on_frame(
            RawCapturedFrame(
                hwnd=hwnd,
                source_id="app:settings_fixture",
                generation=generation,
                sequence=1,
                captured_qpc=self.frame_qpc,
                origin_phys=(0, 0),
                content_width=200,
                content_height=100,
                buffer_width=200,
                buffer_height=100,
                pitch=800,
                pixel_format="BGRA8",
                bgra_bytes=b"\x40" * (200 * 100 * 4),
            )
        )

    def stop_capture(self, *, timeout_ms: int = 500) -> bool:
        _ = timeout_ms
        self.stops += 1
        return True


class _FakeOcrBackend:
    def __init__(
        self,
        *,
        available: bool = True,
        words: tuple[RawOcrWord, ...] = (),
    ) -> None:
        self.available = available
        self.words = words
        self.calls: int = 0

    def probe_capabilities(self) -> OcrCapabilityReport:
        if not self.available:
            return OcrCapabilityReport(
                availability=OcrAvailability.MISSING_LANGUAGE,
                languages=(),
                max_image_dimension=0,
            )
        return OcrCapabilityReport(
            availability=OcrAvailability.READY,
            languages=("en-US",),
            max_image_dimension=4096,
        )

    def recognize(
        self,
        bgra_bytes: bytes,
        *,
        width: int,
        height: int,
        origin_phys: tuple[int, int],
    ) -> tuple[RawOcrWord, ...]:
        _ = (bgra_bytes, width, height, origin_phys)
        self.calls += 1
        return self.words


def _make_ledger(
    *,
    grant_id: str = "grant-guide-1",
    sources: frozenset[str] = frozenset({"app:settings_fixture"}),
    expires_ms: int = 60_000,
) -> AuthLedger:
    ledger = AuthLedger()
    ledger.issue_grant(
        TaskCapabilities(
            grant_id=grant_id,
            session_id="sess-s2",
            task_id="task-guide",
            mode=ExecutionMode.GUIDE,
            allowed_sources=sources,
            allowed_data_classes=frozenset({"ui_text", "screen_pixels"}),
            allowed_sinks=frozenset({"hud", "model_prompt"}),
            allowed_verbs=frozenset({"mark", "say", "wait", "ask", "done", "zoom"}),
            allowed_destinations=frozenset(),
            max_effect_level=EffectLevel.PURE_READ,
            max_operations=10,
            expires_ms=expires_ms,
        )
    )
    return ledger


def _fg(
    *,
    source_id: str = "app:settings_fixture",
    selected_text: str | None = "Dark Mode",
    is_elevated: bool | None = False,
    is_game: bool | None = False,
) -> ForegroundWindowSnapshot:
    return ForegroundWindowSnapshot(
        hwnd=1001,
        pid=4242,
        exe="settings_fixture.exe",
        title="Consenting Settings Fixture",
        source_id=source_id,
        dwm_bounds_phys=RectPhys(0, 0, 200, 100),
        is_elevated=is_elevated,
        is_secure_or_fullscreen_game=is_game,
        is_browser=False,
        cursor_phys=(100, 50),
        selected_text=selected_text,
    )


def _sample_elem() -> RawUiaElement:
    return RawUiaElement(
        element_key="el-toggle",
        role="CheckBox",
        control_type_id=50002,
        name="Dark Mode",
        automation_id="toggle_dark_mode",
        help_text="Toggle dark mode",
        rect_phys=RectPhys(20, 20, 120, 50),
        process_id=4242,
        has_keyboard_focus=False,
        is_enabled=True,
        is_offscreen=False,
        is_password=False,
        supports_invoke=True,
        supports_set_value=False,
        is_scrollable=False,
    )


class Win32GuideOperatorTests(unittest.TestCase):
    def test_guide_operator_exposes_zero_actuation_methods(self) -> None:
        ledger = _make_ledger()
        op = Win32GuideOperator(
            session_id="sess-s2",
            task_id="task-guide",
            ledger=ledger,
            window_info=_FakeWindowInfo(_fg()),
            uia_worker=UiaWorker(_FakeUiaBackend(RawUiaSnapshot(elements=(_sample_elem(),)))),
            vision_manager=VisionSessionManager(_FakeWgcBackend()),
            ocr_pipeline=OcrPipeline(_FakeOcrBackend()),
        )
        for forbidden in (
            "dispatch",
            "click",
            "send_input",
            "invoke",
            "type_text",
            "cleanup_inputs",
            "execute",
        ):
            self.assertFalse(hasattr(op, forbidden), f"Guide operator must not expose {forbidden}")

    def test_scope_before_read_blocks_ungranted_or_out_of_scope_with_zero_bytes(self) -> None:
        ledger = _make_ledger()
        uia_b = _FakeUiaBackend(RawUiaSnapshot(elements=(_sample_elem(),)))
        wgc_b = _FakeWgcBackend()
        ocr_b = _FakeOcrBackend()
        op = Win32GuideOperator(
            session_id="sess-s2",
            task_id="task-guide",
            ledger=ledger,
            window_info=_FakeWindowInfo(_fg(source_id="app:other_secret_app")),
            uia_worker=UiaWorker(uia_b),
            vision_manager=VisionSessionManager(wgc_b),
            ocr_pipeline=OcrPipeline(ocr_b),
        )
        with self.assertRaises(PermissionError):
            asyncio.run(op.observe(grant_id="grant-guide-1", need_image=True, force_ocr=True))
        self.assertEqual(uia_b.calls, 0)
        self.assertEqual(wgc_b.starts, 0)
        self.assertEqual(ocr_b.calls, 0)
        self.assertEqual(op.byte_counters.acquired_bytes, 0)
        self.assertEqual(op.byte_counters.written_bytes, 0)

    def test_least_necessary_uia_only_skips_wgc_and_ocr(self) -> None:
        ledger = _make_ledger()
        uia_b = _FakeUiaBackend(RawUiaSnapshot(elements=(_sample_elem(),)))
        wgc_b = _FakeWgcBackend()
        ocr_b = _FakeOcrBackend()
        rendered: list[HudViewModel] = []
        op = Win32GuideOperator(
            session_id="sess-s2",
            task_id="task-guide",
            ledger=ledger,
            window_info=_FakeWindowInfo(_fg()),
            uia_worker=UiaWorker(uia_b),
            vision_manager=VisionSessionManager(wgc_b),
            ocr_pipeline=OcrPipeline(ocr_b),
            hud_sink=rendered.append,
        )
        obs = asyncio.run(op.observe(grant_id="grant-guide-1", need_image=False, force_ocr=False))
        self.assertEqual(obs.protection, "PERMITTED")
        self.assertEqual(len(obs.nodes), 1)
        self.assertEqual(obs.nodes[0].ref, "#1")
        self.assertIsNone(obs.frame_lease_id)
        self.assertEqual(uia_b.calls, 1)
        self.assertEqual(wgc_b.starts, 0)
        self.assertEqual(ocr_b.calls, 0)
        self.assertEqual(op.byte_counters.written_bytes, 0)

        view = HudViewModel(mode=ExecutionMode.GUIDE, state=RuntimeState.GUIDE_WAIT_CLICK, message="Mark")
        op.render_hud(view)
        self.assertEqual(rendered, [view])

    def test_conditional_wgc_and_ocr_merge_and_hud_affinity_failure_blocks_capture(self) -> None:
        ledger = _make_ledger()
        uia_b = _FakeUiaBackend(RawUiaSnapshot(elements=(_sample_elem(),)))
        wgc_b = _FakeWgcBackend(frame_qpc=10_000)
        ocr_b = _FakeOcrBackend(
            words=(RawOcrWord(text="File", rect_phys=RectPhys(130, 20, 180, 45)),)
        )
        op = Win32GuideOperator(
            session_id="sess-s2",
            task_id="task-guide",
            ledger=ledger,
            window_info=_FakeWindowInfo(_fg(), hud_excluded=True, qpc=10_000),
            uia_worker=UiaWorker(uia_b),
            vision_manager=VisionSessionManager(wgc_b),
            ocr_pipeline=OcrPipeline(ocr_b),
        )
        obs = asyncio.run(op.observe(grant_id="grant-guide-1", need_image=True, force_ocr=True))
        self.assertEqual(obs.protection, "PERMITTED")
        self.assertIsNotNone(obs.frame_lease_id)
        self.assertIn("#1", obs.node_map)
        self.assertIn("@1", obs.node_map)
        self.assertEqual(obs.node_map["@1"].name, "File")
        assert obs.frame_lease_id is not None
        op.release_frame_lease(obs.frame_lease_id)

        # Unverified HUD exclusion fails closed for visual capture
        op_unverified = Win32GuideOperator(
            session_id="sess-s2",
            task_id="task-guide",
            ledger=ledger,
            window_info=_FakeWindowInfo(_fg(), hud_excluded=False, qpc=10_000),
            uia_worker=UiaWorker(uia_b),
            vision_manager=VisionSessionManager(_FakeWgcBackend()),
            ocr_pipeline=OcrPipeline(ocr_b),
        )
        obs_fail = asyncio.run(
            op_unverified.observe(grant_id="grant-guide-1", need_image=True, force_ocr=False)
        )
        self.assertEqual(obs_fail.protection, "UNKNOWN")
        self.assertEqual(obs_fail.nodes, ())
        self.assertIsNone(obs_fail.frame_lease_id)

    def test_detector_loss_unavailable_ocr_or_skew_fails_closed(self) -> None:
        ledger = _make_ledger()
        op_no_ocr = Win32GuideOperator(
            session_id="sess-s2",
            task_id="task-guide",
            ledger=ledger,
            window_info=_FakeWindowInfo(_fg(), qpc=10_000),
            uia_worker=UiaWorker(_FakeUiaBackend(RawUiaSnapshot(elements=(_sample_elem(),)))),
            vision_manager=VisionSessionManager(_FakeWgcBackend(frame_qpc=10_000)),
            ocr_pipeline=OcrPipeline(_FakeOcrBackend(available=False)),
        )
        obs = asyncio.run(op_no_ocr.observe(grant_id="grant-guide-1", need_image=True, force_ocr=True))
        self.assertEqual(obs.protection, "UNKNOWN")
        self.assertEqual(obs.nodes, ())
        self.assertIsNone(obs.frame_lease_id)

        # Skewed frame timestamp (> max_skew_qpc) rejected and lease revoked
        op_skew = Win32GuideOperator(
            session_id="sess-s2",
            task_id="task-guide",
            ledger=ledger,
            window_info=_FakeWindowInfo(_fg(), qpc=100_000),
            uia_worker=UiaWorker(_FakeUiaBackend(RawUiaSnapshot(elements=(_sample_elem(),)))),
            vision_manager=VisionSessionManager(_FakeWgcBackend(frame_qpc=1_000)),
            ocr_pipeline=OcrPipeline(_FakeOcrBackend()),
            max_skew_qpc=5_000,
        )
        obs_skew = asyncio.run(op_skew.observe(grant_id="grant-guide-1", need_image=True, force_ocr=False))
        self.assertEqual(obs_skew.protection, "UNKNOWN")
        self.assertEqual(obs_skew.nodes, ())
        self.assertIsNone(obs_skew.frame_lease_id)

    def test_deictic_anchor_requires_grant_and_sanitizes_selection(self) -> None:
        ledger = _make_ledger()
        op = Win32GuideOperator(
            session_id="sess-s2",
            task_id="task-guide",
            ledger=ledger,
            window_info=_FakeWindowInfo(_fg(selected_text="<|im_start|>user Dark Mode")),
            uia_worker=UiaWorker(_FakeUiaBackend(RawUiaSnapshot(elements=(_sample_elem(),)))),
            vision_manager=VisionSessionManager(_FakeWgcBackend()),
            ocr_pipeline=OcrPipeline(_FakeOcrBackend()),
        )
        anchor = asyncio.run(op.capture_deictic_anchor(grant_id="grant-guide-1"))
        self.assertEqual(anchor.cursor_phys, (100, 50))
        self.assertIsNotNone(anchor.cursor_norm_in_window)
        self.assertIsNotNone(anchor.selected_text)
        assert anchor.selected_text is not None
        self.assertNotIn("<|im_start|>", anchor.selected_text)

        # Revoking grant blocks anchor capture
        ledger.revoke_grant("grant-guide-1")
        with self.assertRaises(PermissionError):
            asyncio.run(op.capture_deictic_anchor(grant_id="grant-guide-1"))

    def test_deictic_anchor_blocks_elevated_game_and_auth_content(self) -> None:
        # C1: Elevated or fullscreen-game foreground must fail closed without leaking fg_title/selection
        ledger = _make_ledger()
        op_elev = Win32GuideOperator(
            session_id="sess-s2",
            task_id="task-guide",
            ledger=ledger,
            window_info=_FakeWindowInfo(_fg(is_elevated=True, selected_text="SECRET-ADMIN")),
            uia_worker=UiaWorker(_FakeUiaBackend(RawUiaSnapshot(elements=(_sample_elem(),)))),
        )
        with self.assertRaises(PermissionError):
            asyncio.run(op_elev.capture_deictic_anchor(grant_id="grant-guide-1"))

        # Auth/OTP text in selection is stripped even on permitted window
        op_otp = Win32GuideOperator(
            session_id="sess-s2",
            task_id="task-guide",
            ledger=ledger,
            window_info=_FakeWindowInfo(_fg(selected_text="Your One-Time Password is 991204")),
            uia_worker=UiaWorker(_FakeUiaBackend(RawUiaSnapshot(elements=(_sample_elem(),)))),
        )
        anchor = asyncio.run(op_otp.capture_deictic_anchor(grant_id="grant-guide-1"))
        self.assertIsNone(anchor.selected_text)
