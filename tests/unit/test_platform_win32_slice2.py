"""Unit tests for Slice 2 Win32 DPI-v2, power, DWM, display affinity, and signed hit-test helpers."""

from __future__ import annotations

import unittest

from kaya.platform_win32 import (
    DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2,
    DWMWA_EXTENDED_FRAME_BOUNDS,
    WDA_EXCLUDEFROMCAPTURE,
    WDA_NONE,
    DpiAwarenessResult,
    PowerSource,
    classify_power_status,
    decode_wm_nchittest_lparam,
    query_window_display_affinity,
    query_window_dwm_bounds,
    set_and_verify_display_affinity,
)


class PlatformWin32Slice2Tests(unittest.TestCase):
    def test_constants_match_windows_sdk_values(self) -> None:
        self.assertEqual(WDA_NONE, 0x00000000)
        self.assertEqual(WDA_EXCLUDEFROMCAPTURE, 0x00000011)
        self.assertEqual(DWMWA_EXTENDED_FRAME_BOUNDS, 9)
        self.assertEqual(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2, -4)

    def test_decode_wm_nchittest_signed_negative_coordinates(self) -> None:
        # Secondary monitor negative coords: x = -100 (0xFF9C), y = -25 (0xFFE7)
        lparam = ((0xFFE7 & 0xFFFF) << 16) | (0xFF9C & 0xFFFF)
        self.assertEqual(decode_wm_nchittest_lparam(lparam), (-100, -25))
        # Boundary signed int16 values: x = -32768, y = 32767
        edge_lparam = ((0x7FFF & 0xFFFF) << 16) | (0x8000 & 0xFFFF)
        self.assertEqual(decode_wm_nchittest_lparam(edge_lparam), (-32768, 32767))
        # Positive primary monitor coords
        self.assertEqual(decode_wm_nchittest_lparam((500 << 16) | 1920), (1920, 500))
        with self.assertRaises(TypeError):
            decode_wm_nchittest_lparam(True)

    def test_classify_power_status_conservative_unknown(self) -> None:
        self.assertIs(classify_power_status(1), PowerSource.AC)
        self.assertIs(classify_power_status(0), PowerSource.BATTERY)
        self.assertIs(classify_power_status(255), PowerSource.UNKNOWN)
        self.assertIs(classify_power_status(None), PowerSource.UNKNOWN)
        self.assertIs(classify_power_status(42), PowerSource.UNKNOWN)
        self.assertIs(classify_power_status(True), PowerSource.UNKNOWN)

    def test_invalid_hwnd_fails_closed_without_os_side_effects(self) -> None:
        self.assertIsNone(query_window_dwm_bounds(0))
        self.assertIsNone(query_window_dwm_bounds(-1))
        self.assertIsNone(query_window_display_affinity(0))
        self.assertIsNone(query_window_display_affinity(-5))
        self.assertFalse(set_and_verify_display_affinity(0, WDA_EXCLUDEFROMCAPTURE))
        self.assertFalse(set_and_verify_display_affinity(-1, WDA_EXCLUDEFROMCAPTURE))

    def test_dpi_result_invariants(self) -> None:
        res = DpiAwarenessResult(ok=True, per_monitor_v2=True, reason="ok")
        self.assertTrue(res.ok and res.per_monitor_v2)
        with self.assertRaises(ValueError):
            DpiAwarenessResult(ok=True, per_monitor_v2=False, reason="ok")
        with self.assertRaises(ValueError):
            DpiAwarenessResult(ok=False, per_monitor_v2=False, reason="   ")
