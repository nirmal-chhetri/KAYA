"""Unit tests for passive mixed-DPI Guide overlay and ambient tray-first control pill."""

from __future__ import annotations

import unittest

from kaya.core.coords import MonitorGeometry
from kaya.core.schemas import ExecutionMode, HudViewModel, RectPhys, RuntimeState
from kaya.safety.ledger import ApprovalRequest, ValidityKey
from kaya.ui.control_pill import (
    ControlPillController,
    PillVisibility,
)
from kaya.ui.overlay_canvas import (
    OverlayController,
    OverlayStyle,
)


class _FakeAffinityVerifier:
    def __init__(self, *, ok: bool = True) -> None:
        self.ok = ok
        self.checked: list[int] = []

    def verify_hwnd_excluded(self, hwnd: int) -> bool:
        self.checked.append(hwnd)
        return self.ok


def _mixed_dpi_monitors() -> tuple[MonitorGeometry, MonitorGeometry]:
    # Secondary monitor on left [-1920, 0) @ 100%, primary on right [0, 1920) @ 125%
    left = MonitorGeometry(
        rect_phys=RectPhys(-1920, 0, 0, 1080),
        qt_origin_x=-1920,
        qt_origin_y=0,
        dpr=1.0,
    )
    right = MonitorGeometry(
        rect_phys=RectPhys(0, 0, 1920, 1080),
        qt_origin_x=0,
        qt_origin_y=0,
        dpr=1.25,
    )
    return (left, right)


def _approval_req(
    *,
    request_id: str = "req-1",
    digest: str = "a" * 64,
    expires_at_ms: int = 10_000,
) -> ApprovalRequest:
    return ApprovalRequest(
        request_id=request_id,
        validity_key=ValidityKey(
            session_id="sess-1",
            task_id="task-1",
            epoch_pair=(0, 0),
            turn_gen=1,
            obs_id="obs-1",
        ),
        action_digest=digest,
        origin="app:mail",
        destination="https://mail.example.org",
        presented_at_ms=1000,
        expires_ms=expires_at_ms,
        min_evidence_seq=0,
    )


class GuideOverlayTests(unittest.TestCase):
    def test_ambient_idle_zero_pixels_and_mixed_dpi_cross_monitor_split(self) -> None:
        monitors = _mixed_dpi_monitors()
        verifier = _FakeAffinityVerifier(ok=True)
        ctrl = OverlayController(affinity_verifier=verifier, style=OverlayStyle(border_px=2))

        # IDLE, HALTED, SUSPENDED_GAME render 0 pixels
        for st in (RuntimeState.IDLE, RuntimeState.HALTED, RuntimeState.SUSPENDED_GAME):
            out = ctrl.apply_hud_view(
                HudViewModel(mode=ExecutionMode.GUIDE, state=st, message=""),
                monitors=monitors,
            )
            self.assertFalse(out.visible)
            self.assertEqual(out.slices, ())

        # Cross-monitor Guide highlight: [-100, 200) spans left @ 1.0 and right @ 1.25
        mark_view = HudViewModel(
            mode=ExecutionMode.GUIDE,
            state=RuntimeState.GUIDE_WAIT_CLICK,
            message="Dark Mode",
            highlight_rect_phys=RectPhys(-100, 100, 200, 240),
            highlight_label="Dark Mode",
            target_ref="#1",
        )
        rendered = ctrl.apply_hud_view(mark_view, monitors=monitors)
        self.assertTrue(rendered.visible)
        self.assertEqual(rendered.style.border_px, 2)
        self.assertEqual(len(rendered.slices), 2)
        self.assertAlmostEqual(rendered.slices[0].qt_x, -100.0)
        self.assertAlmostEqual(rendered.slices[0].qt_w, 100.0)
        self.assertAlmostEqual(rendered.slices[1].qt_x, 0.0)
        self.assertAlmostEqual(rendered.slices[1].qt_w, 160.0)  # 200 / 1.25
        self.assertAlmostEqual(rendered.slices[1].qt_h, 112.0)  # 140 / 1.25

        # Immediate retirement on user click
        retired = ctrl.on_user_click()
        self.assertFalse(retired.visible)
        self.assertEqual(retired.slices, ())

        # Signed WM_NCHITTEST decoding on negative monitor
        neg_lparam = ((0xFFE7 & 0xFFFF) << 16) | (0xFF9C & 0xFFFF)
        self.assertEqual(ctrl.decode_hit_test(neg_lparam), (-100, -25))

        # Minor 2: Invalid highlight_label (contains '|') fails closed (visible=False)
        bad_label_view = HudViewModel(
            mode=ExecutionMode.GUIDE,
            state=RuntimeState.GUIDE_WAIT_CLICK,
            message="Bad",
            highlight_rect_phys=RectPhys(10, 10, 100, 50),
            highlight_label="Dark Mode | evil",
            target_ref="#1",
        )
        rejected = ctrl.apply_hud_view(bad_label_view, monitors=monitors)
        self.assertFalse(rejected.visible)
        self.assertEqual(rejected.slices, ())

        # Task B: Multi-monitor slice target geometry helper maps all slices deterministically
        from kaya.ui.overlay_canvas import compute_overlay_slice_geometries

        two_slice_view = HudViewModel(
            mode=ExecutionMode.GUIDE,
            state=RuntimeState.GUIDE_WAIT_CLICK,
            message="Split",
            highlight_rect_phys=RectPhys(-100, 100, 200, 240),
            highlight_label="Split Mark",
            target_ref="#1",
        )
        ctrl.apply_hud_view(two_slice_view, monitors=monitors)
        geoms = compute_overlay_slice_geometries(ctrl.state)
        self.assertEqual(geoms, ((-100, 100, 100, 140), (0, 80, 160, 112)))

    def test_display_affinity_verification_and_dpi_change_invalidation(self) -> None:
        bad_verifier = _FakeAffinityVerifier(ok=False)
        ctrl = OverlayController(affinity_verifier=bad_verifier)
        self.assertFalse(ctrl.verify_capture_exclusion((101, 102)))
        self.assertFalse(ctrl.state.affinity_verified)

        ok_verifier = _FakeAffinityVerifier(ok=True)
        ctrl2 = OverlayController(affinity_verifier=ok_verifier)
        self.assertTrue(ctrl2.verify_capture_exclusion((101, 102)))
        self.assertTrue(ctrl2.state.affinity_verified)
        ctrl2.invalidate_on_display_change()
        self.assertFalse(ctrl2.state.visible)
        self.assertFalse(ctrl2.state.affinity_verified)


class ControlPillTests(unittest.TestCase):
    def test_ambient_tray_first_auto_fade_and_game_silence(self) -> None:
        ctrl = ControlPillController(
            affinity_verifier=_FakeAffinityVerifier(ok=True),
            auto_fade_ms=3000,
        )
        self.assertIs(ctrl.visibility, PillVisibility.HIDDEN_TRAY)

        vis = ctrl.apply_hud_view(
            HudViewModel(mode=ExecutionMode.GUIDE, state=RuntimeState.GUIDE_WAIT_CLICK, message="Highlighted Dark Mode"),
            now_ms=1000,
        )
        self.assertIs(vis, PillVisibility.MICRO_SLIVER)

        # Auto-fades to invisible after fade window and saves unread item to tray
        self.assertIs(ctrl.tick_auto_fade(now_ms=2500), PillVisibility.MICRO_SLIVER)
        self.assertIs(ctrl.tick_auto_fade(now_ms=4500), PillVisibility.HIDDEN_TRAY)
        self.assertIn("Highlighted Dark Mode", ctrl.unread_tray_items)

        # Stays silent during fullscreen video / games
        vis_game = ctrl.apply_hud_view(
            HudViewModel(mode=ExecutionMode.GUIDE, state=RuntimeState.SUSPENDED_GAME, message="Suspended"),
            now_ms=5000,
        )
        self.assertIs(vis_game, PillVisibility.HIDDEN_TRAY)

    def test_stationary_approval_card_and_ac05_interaction_binding(self) -> None:
        primary = _mixed_dpi_monitors()[1]
        ctrl = ControlPillController(affinity_verifier=_FakeAffinityVerifier(ok=True))
        self.assertTrue(ctrl.verify_capture_exclusion(555))

        # Mouse held down BEFORE card is displayed must NOT approve after card appears!
        ctrl.on_mouse_down(now_ms=900, inside_approve_btn=True, inside_deny_btn=False)
        card = ctrl.show_approval_card(
            _approval_req(request_id="req-1", expires_at_ms=10_000),
            source="app:mail",
            effect_summary="Send email",
            payload_preview="Subject: Report",
            recipient="alice@example.org",
            scope_summary="One-time send",
            now_ms=1000,
            monitor=primary,
        )
        self.assertIs(ctrl.visibility, PillVisibility.APPROVAL_CARD)
        # Bottom-right stationary anchor inside logical 1536x864 screen
        self.assertAlmostEqual(card.anchor_rect_qt[2], 420.0)
        self.assertAlmostEqual(card.anchor_rect_qt[3], 160.0)
        self.assertGreater(card.anchor_rect_qt[0], 1000.0)
        self.assertGreater(card.anchor_rect_qt[1], 600.0)

        # Release from pre-display press is rejected
        self.assertIsNone(ctrl.on_mouse_up(now_ms=1100, inside_approve_btn=True, inside_deny_btn=False))

        # Guide click NEVER serves as approval
        ctrl.on_mouse_down(now_ms=1200, inside_approve_btn=True, inside_deny_btn=False, is_guide_click=True)
        self.assertIsNone(
            ctrl.on_mouse_up(now_ms=1300, inside_approve_btn=True, inside_deny_btn=False, is_guide_click=True)
        )

        # Release outside approve button is rejected
        ctrl.on_mouse_down(now_ms=1400, inside_approve_btn=True, inside_deny_btn=False)
        self.assertIsNone(ctrl.on_mouse_up(now_ms=1500, inside_approve_btn=False, inside_deny_btn=False))

        # C7: Focus loss invalidates and collapses the active approval card immediately
        ctrl.on_mouse_down(now_ms=1600, inside_approve_btn=True, inside_deny_btn=False)
        ctrl.on_focus_lost()
        self.assertIs(ctrl.visibility, PillVisibility.HIDDEN_TRAY)
        self.assertIsNone(ctrl.active_card)
        self.assertIsNone(ctrl.on_mouse_up(now_ms=1700, inside_approve_btn=True, inside_deny_btn=False))

        # Re-present a fresh card (req-1b) with min_evidence_seq=5; mouse evidence_seq must exceed 5
        ctrl.show_approval_card(
            ApprovalRequest(
                request_id="req-1b",
                validity_key=ValidityKey("sess-1", "task-1", (0, 0), 1, "obs-1"),
                action_digest="b" * 64,
                origin="app:mail",
                destination="https://mail.example.org",
                presented_at_ms=1750,
                expires_ms=10_000,
                min_evidence_seq=5,
            ),
            source="app:mail",
            effect_summary="Send email",
            payload_preview="Subject: Report",
            recipient="alice@example.org",
            scope_summary="One-time send",
            now_ms=1750,
            monitor=primary,
        )
        ctrl.on_mouse_down(now_ms=1800, inside_approve_btn=True, inside_deny_btn=False)
        ev = ctrl.on_mouse_up(now_ms=1900, inside_approve_btn=True, inside_deny_btn=False)
        self.assertIsNotNone(ev)
        assert ev is not None
        self.assertTrue(ev.approved)
        self.assertEqual(ev.request_id, "req-1b")
        self.assertGreater(ev.evidence_seq, 5)
        self.assertIs(ctrl.visibility, PillVisibility.HIDDEN_TRAY)

        # C7: Replayed chord_seq across subsequent requests is rejected
        ctrl.show_approval_card(
            _approval_req(request_id="req-kb-1", expires_at_ms=10_000),
            source="app:mail",
            effect_summary="Send email",
            payload_preview="Draft 1",
            recipient="bob@example.org",
            scope_summary="One-time send",
            now_ms=2000,
            monitor=primary,
        )
        kb1 = ctrl.on_keyboard_decision(now_ms=2100, approved=True, chord_seq=7)
        self.assertIsNotNone(kb1)
        ctrl.show_approval_card(
            _approval_req(request_id="req-kb-2", expires_at_ms=10_000),
            source="app:mail",
            effect_summary="Send email",
            payload_preview="Draft 2",
            recipient="bob@example.org",
            scope_summary="One-time send",
            now_ms=2200,
            monitor=primary,
        )
        self.assertIsNone(ctrl.on_keyboard_decision(now_ms=2300, approved=True, chord_seq=7))

        # Replayed release or keyboard decision after consumption returns None
        self.assertIsNone(ctrl.on_mouse_up(now_ms=1950, inside_approve_btn=True, inside_deny_btn=False))
        self.assertIsNone(ctrl.on_keyboard_decision(now_ms=2000, approved=True, chord_seq=1))

        # Expired request cannot be approved via keyboard
        ctrl.show_approval_card(
            _approval_req(request_id="req-2", expires_at_ms=5000),
            source="app:mail",
            effect_summary="Send email",
            payload_preview="Draft",
            recipient="bob@example.org",
            scope_summary="One-time send",
            now_ms=4000,
            monitor=primary,
        )
        self.assertIsNone(ctrl.on_keyboard_decision(now_ms=5000, approved=True, chord_seq=2))
        self.assertIs(ctrl.visibility, PillVisibility.HIDDEN_TRAY)
