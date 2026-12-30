"""Unit tests for Win32WindowInfoProvider pure classifiers and fail-closed HWND probes."""

from __future__ import annotations

import unittest

from kaya.perception.operator_win32 import (
    Win32WindowInfoProvider,
    build_window_source_id,
    classify_browser_exe,
    classify_user_notification_state,
)


class Win32WindowInfoTests(unittest.TestCase):
    def test_classify_user_notification_state_detects_fullscreen_games_and_busy(self) -> None:
        # QUNS_ACCEPTS_NOTIFICATIONS (5) -> False (safe desktop)
        self.assertIs(classify_user_notification_state(5), False)
        # QUNS_NOT_PRESENT (1) lock/screensaver, QUNS_BUSY (2), QUNS_RUNNING_D3D_FULL_SCREEN (3),
        # QUNS_PRESENTATION_MODE (4) -> True (suspend/restrict!)
        for blocked in (1, 2, 3, 4):
            self.assertIs(classify_user_notification_state(blocked), True)
        # Unknown/failed values -> None (fail closed as UNKNOWN)
        self.assertIsNone(classify_user_notification_state(None))
        self.assertIsNone(classify_user_notification_state(99))
        self.assertIsNone(classify_user_notification_state(True))

    def test_classify_browser_exe_and_source_id(self) -> None:
        for exe in ("chrome.exe", "msedge.exe", "BRAVE.EXE", "firefox.exe"):
            self.assertTrue(classify_browser_exe(exe))
        for exe in ("notepad.exe", "python.exe", ""):
            self.assertFalse(classify_browser_exe(exe))

        self.assertEqual(
            build_window_source_id(exe="SettingsFixture.exe", pid=4242, hwnd=1001),
            "app:settingsfixture.exe:4242:1001",
        )

    def test_provider_respects_affinity_callback_and_monotonic_clocks(self) -> None:
        provider = Win32WindowInfoProvider(hud_excluded_checker=lambda: False)
        self.assertFalse(provider.is_hud_excluded_verified())
        t1 = provider.now_ms()
        t2 = provider.now_ms()
        self.assertGreaterEqual(t2, t1)
        q1 = provider.now_qpc()
        q2 = provider.now_qpc()
        self.assertGreaterEqual(q2, q1)
