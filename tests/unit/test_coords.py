"""Synthetic offline unit tests for kaya.core.coords."""

from __future__ import annotations

import math
import unittest

from kaya.core.coords import (
    WIN32_ABS_MAX,
    WIN32_ABS_SCALE,
    LetterboxTransform,
    MonitorGeometry,
    ZoomCrop,
    compute_zoom_crop,
    derive_content_rect_phys,
    phys_to_qt_logical,
    phys_to_vlm_norm,
    phys_to_win32_sendinput,
    qt_logical_to_phys,
    select_monitor_for_point,
    split_rect_across_monitors,
    unletterbox_to_content,
    unletterbox_to_phys,
    vlm_norm_to_phys,
    zoom_local_to_phys,
)
from kaya.core.schemas import RectPhys


class CoordsTests(unittest.TestCase):
    def test_vlm_norm_and_inverse_1920_negative_and_1px(self) -> None:
        rect = RectPhys(0, 0, 1920, 1020)
        self.assertEqual(vlm_norm_to_phys(0, 0, rect), (0, 0))
        self.assertEqual(vlm_norm_to_phys(1000, 1000, rect), (1919, 1019))
        # Exact midpoint tie: 500 * 1919 / 1000 = 959.5 -> round-half-to-even = 960
        # 500 * 1019 / 1000 = 509.5 -> round-half-to-even = 510
        self.assertEqual(vlm_norm_to_phys(500, 500, rect), (960, 510))
        # Matches docs/11 §3.1: 919 of 1,920 x positions are unreachable on the 1,001 grid.
        reachable_x = {vlm_norm_to_phys(xn, 0, rect)[0] for xn in range(1001)}
        self.assertEqual(1920 - len(reachable_x), 919)

        # Negative multi-monitor origin
        neg = RectPhys(-1920, -1080, 0, -60)
        self.assertEqual(vlm_norm_to_phys(0, 0, neg), (-1920, -1080))
        self.assertEqual(vlm_norm_to_phys(1000, 1000, neg), (-1, -61))
        self.assertEqual(phys_to_vlm_norm(-1920, -1080, neg), (0, 0))
        self.assertEqual(phys_to_vlm_norm(-1, -61, neg), (1000, 1000))

        # 1 px width and height
        one_px = RectPhys(-50, 75, -49, 76)
        for xn in (0, 1, 500, 1000):
            self.assertEqual(vlm_norm_to_phys(xn, xn, one_px), (-50, 75))
        self.assertEqual(phys_to_vlm_norm(-50, 75, one_px), (0, 0))

        # Reject out-of-range norm, half-open right/bottom edge, non-positive extents, bool/float
        for bad_norm in (-1, 1001, True, False, 500.0):
            with self.subTest(bad_norm=bad_norm):
                with self.assertRaises(ValueError):
                    vlm_norm_to_phys(bad_norm, 0, rect)  # type: ignore[arg-type]
                with self.assertRaises(ValueError):
                    vlm_norm_to_phys(0, bad_norm, rect)  # type: ignore[arg-type]
        for bad_rect in (RectPhys(0, 0, 0, 10), RectPhys(0, 0, 10, 0), RectPhys(10, 0, 5, 10)):
            with self.subTest(bad_rect=bad_rect), self.assertRaises(ValueError):
                vlm_norm_to_phys(0, 0, bad_rect)
        with self.assertRaises(ValueError):
            phys_to_vlm_norm(1920, 0, rect)
        with self.assertRaises(ValueError):
            phys_to_vlm_norm(0, 1020, rect)

    def test_win32_sendinput_floor_division_and_negative_desktop(self) -> None:
        desktop = RectPhys(-1920, 0, 1920, 1080)  # 3840x1080 spanning negative origin
        v_w = desktop.width
        v_h = desktop.height

        for x in range(-1920, 1920):
            xw, yw = phys_to_win32_sendinput(x, 0, desktop)
            self.assertTrue(0 <= xw <= WIN32_ABS_MAX)
            self.assertTrue(0 <= yw <= WIN32_ABS_MAX)
            self.assertEqual((xw * v_w) // WIN32_ABS_SCALE, x - desktop.left)
        for y in range(1080):
            xw, yw = phys_to_win32_sendinput(-1920, y, desktop)
            self.assertEqual(xw, (32768) // v_w)
            self.assertEqual((yw * v_h) // WIN32_ABS_SCALE, y - desktop.top)

        # 1 px virtual desktop -> centered 32768
        tiny = RectPhys(-10, -20, -9, -19)
        self.assertEqual(phys_to_win32_sendinput(-10, -20, tiny), (32768, 32768))

        # Half-open boundary & invalid inputs
        with self.assertRaises(ValueError):
            phys_to_win32_sendinput(1920, 0, desktop)
        with self.assertRaises(ValueError):
            phys_to_win32_sendinput(-1921, 0, desktop)
        with self.assertRaises(ValueError):
            phys_to_win32_sendinput(True, 0, desktop)
        with self.assertRaises(ValueError):
            phys_to_win32_sendinput(0, 0.0, desktop)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            phys_to_win32_sendinput(0, 0, RectPhys(0, 0, 0, 1080))

    def test_qt_dpi_transforms_and_monitor_selection(self) -> None:
        primary = MonitorGeometry(RectPhys(0, 0, 1920, 1080), 0, 0, 1.25)
        secondary = MonitorGeometry(RectPhys(-2560, 0, 0, 1440), -1280, 0, 2.0)

        self.assertEqual(phys_to_qt_logical(1920, 1080, primary), (1536.0, 864.0))
        self.assertEqual(qt_logical_to_phys(1536.0, 864.0, primary), (1920, 1080))
        self.assertEqual(phys_to_qt_logical(-1280, 720, secondary), (-640.0, 360.0))
        self.assertEqual(qt_logical_to_phys(-640.0, 360.0, secondary), (-1280, 720))

        for x in range(1920):
            xq, yq = phys_to_qt_logical(x, 540, primary)
            self.assertEqual(qt_logical_to_phys(xq, yq, primary), (x, 540))

        self.assertEqual(select_monitor_for_point(0, 0, (primary, secondary)), primary)
        self.assertEqual(select_monitor_for_point(-1, 0, (primary, secondary)), secondary)
        # Dead-space gap above primary / outside secondary
        with self.assertRaises(ValueError):
            select_monitor_for_point(1920, 0, (primary, secondary))
        with self.assertRaises(ValueError):
            select_monitor_for_point(-100, -10, (primary, secondary))
        with self.assertRaises(ValueError):
            select_monitor_for_point(0, 0, ())

        for bad_dpr in (0.0, -1.25, math.nan, math.inf, True):
            with self.subTest(bad_dpr=bad_dpr), self.assertRaises(ValueError):
                MonitorGeometry(RectPhys(0, 0, 100, 100), 0, 0, bad_dpr)
        with self.assertRaises(ValueError):
            phys_to_qt_logical(True, 0, primary)
        with self.assertRaises(ValueError):
            qt_logical_to_phys(math.nan, 0.0, primary)

    def test_zoom_crop_clamping_small_windows_and_inverse(self) -> None:
        cap = RectPhys(-1920, -1080, 0, -60)  # 1920x1020 on negative monitor
        # Centered crop
        center = compute_zoom_crop(-960, -570, cap, 1920, 1020)
        self.assertEqual(center.crop_rect_phys, RectPhys(-1152, -762, -768, -378))
        self.assertEqual(
            (center.local_left, center.local_top, center.local_right, center.local_bottom),
            (768, 318, 1152, 702),
        )
        self.assertEqual(zoom_local_to_phys(0, 0, center), (-1152, -762))
        self.assertEqual(zoom_local_to_phys(1000, 1000, center), (-769, -379))

        # Clamped to all four edges
        top_left = compute_zoom_crop(-1920, -1080, cap, 1920, 1020)
        self.assertEqual((top_left.local_left, top_left.local_top), (0, 0))
        self.assertEqual(top_left.crop_rect_phys, RectPhys(-1920, -1080, -1536, -696))

        bot_right = compute_zoom_crop(-1, -61, cap, 1920, 1020)
        self.assertEqual((bot_right.local_right, bot_right.local_bottom), (1920, 1020))
        self.assertEqual(bot_right.crop_rect_phys, RectPhys(-384, -444, 0, -60))

        # Buffer smaller than capture_rect_phys uses eff_w/eff_h
        clipped = compute_zoom_crop(-1800, -1000, cap, 500, 300)
        self.assertEqual(clipped.crop_rect_phys.width, 384)
        self.assertEqual(clipped.crop_rect_phys.height, 300)
        self.assertEqual((clipped.local_left, clipped.local_top), (0, 0))
        with self.assertRaises(ValueError):
            compute_zoom_crop(-1400, -1000, cap, 500, 300)

        # 1x1 window
        tiny = RectPhys(10, 20, 11, 21)
        tiny_crop = compute_zoom_crop(10, 20, tiny, 1, 1)
        self.assertEqual(tiny_crop.crop_rect_phys, tiny)
        self.assertEqual(
            (tiny_crop.local_left, tiny_crop.local_top, tiny_crop.local_right, tiny_crop.local_bottom),
            (0, 0, 1, 1),
        )
        self.assertEqual(zoom_local_to_phys(500, 500, tiny_crop), (10, 20))

        # Invalid arguments
        with self.assertRaises(ValueError):
            compute_zoom_crop(0, 0, cap, 1920, 1020)
        with self.assertRaises(ValueError):
            compute_zoom_crop(-1000, -500, cap, 0, 1020)
        with self.assertRaises(ValueError):
            compute_zoom_crop(-1000, -500, cap, 1920, 1020, crop_size=0)
        with self.assertRaises(ValueError):
            compute_zoom_crop(True, -500, cap, 1920, 1020)
        with self.assertRaises(ValueError):
            ZoomCrop(RectPhys(0, 0, 10, 10), -1, 0, 9, 10)
        with self.assertRaises(ValueError):
            zoom_local_to_phys(1001, 0, center)

    def test_qt_logical_to_phys_exact_fraction_ties_and_scales(self) -> None:
        # Float subtraction (100.4 - 100) * 1.25 suffers binary drift to 0.5000000000000071.
        # Exact Fraction rounding must tie-break 0.5 -> 0 (even) and 1.5 -> 2 (even).
        shifted = MonitorGeometry(RectPhys(0, 0, 1920, 1080), 100, 100, 1.25)
        self.assertEqual(qt_logical_to_phys(100.4, 101.2, shifted), (0, 2))
        self.assertEqual(qt_logical_to_phys(102.0, 99.6, shifted), (2, 0))
        self.assertEqual(qt_logical_to_phys(98.8, 98.0, shifted), (-2, -2))

        for dpr in (1.0, 1.25, 1.5, 1.75, 2.0, 2.25, 2.5, 3.0):
            mon = MonitorGeometry(RectPhys(-1920, -1080, 0, 0), -1280, -720, dpr)
            with self.subTest(dpr=dpr):
                for x in range(-1920, 0, 7):
                    xq, yq = phys_to_qt_logical(x, -540, mon)
                    self.assertEqual(qt_logical_to_phys(xq, yq, mon), (x, -540))

    def test_dwm_cross_check_unletterbox_and_monitor_overlay_split(self) -> None:
        dwm = RectPhys(-1920, 0, 0, 1020)
        self.assertEqual(
            derive_content_rect_phys(
                dwm_bounds_phys=dwm,
                frame_origin_phys=(-1920, 0),
                frame_w=1920,
                frame_h=1020,
            ),
            dwm,
        )
        # Bounded tolerance accepts a 6 px shadow inset, rejects a 9 px mismatch.
        inset = derive_content_rect_phys(
            dwm_bounds_phys=dwm,
            frame_origin_phys=(-1914, 0),
            frame_w=1908,
            frame_h=1014,
            max_edge_delta_px=8,
        )
        self.assertEqual(inset, RectPhys(-1914, 0, -6, 1014))
        with self.assertRaises(ValueError):
            derive_content_rect_phys(
                dwm_bounds_phys=dwm,
                frame_origin_phys=(-1911, 0),
                frame_w=1902,
                frame_h=1020,
                max_edge_delta_px=8,
            )
        with self.assertRaises(ValueError):
            derive_content_rect_phys(
                dwm_bounds_phys=dwm,
                frame_origin_phys=(-1920, 0),
                frame_w=0,
                frame_h=1020,
            )
        with self.assertRaises(ValueError):
            derive_content_rect_phys(
                dwm_bounds_phys=dwm,
                frame_origin_phys=(-1920, 0),
                frame_w=1920,
                frame_h=1020,
                max_edge_delta_px=-1,
            )

        # Unletterbox + rescale (1920x1080 -> 960x540 with 40 px horizontal, 20 px vertical pads)
        lb = LetterboxTransform(
            content_w=1920,
            content_h=1080,
            scaled_w=960,
            scaled_h=540,
            pad_left=40,
            pad_top=20,
            pad_right=40,
            pad_bottom=20,
        )
        self.assertEqual((lb.canvas_w, lb.canvas_h), (1040, 580))
        self.assertEqual(unletterbox_to_content(40, 20, lb), (0, 0))
        self.assertEqual(unletterbox_to_content(999, 559, lb), (1918, 1078))
        self.assertEqual(
            unletterbox_to_phys(40, 20, lb, RectPhys(-1920, -1080, 0, 0)),
            (-1920, -1080),
        )
        # Reject points in all 4 letterbox padding margins and mismatched capture extent
        for padded in ((39, 20), (1000, 20), (40, 19), (40, 560), (-1, 20), (1040, 20)):
            with self.subTest(padded=padded), self.assertRaises(ValueError):
                unletterbox_to_content(padded[0], padded[1], lb)
        with self.assertRaises(ValueError):
            unletterbox_to_phys(40, 20, lb, RectPhys(0, 0, 1280, 720))

        # 1 px edge cases for unletterbox
        one_content = LetterboxTransform(content_w=1, content_h=1, scaled_w=10, scaled_h=10)
        self.assertEqual(unletterbox_to_content(9, 9, one_content), (0, 0))
        one_scaled = LetterboxTransform(content_w=1920, content_h=1080, scaled_w=1, scaled_h=1)
        self.assertEqual(unletterbox_to_content(0, 0, one_scaled), (960, 540))

        # Multi-monitor mixed-DPI overlay split
        primary = MonitorGeometry(RectPhys(0, 0, 1920, 1080), 0, 0, 1.25)
        secondary = MonitorGeometry(RectPhys(-2560, 0, 0, 1440), -1280, 0, 2.0)
        slices = split_rect_across_monitors(RectPhys(-200, 100, 300, 500), (secondary, primary))
        self.assertEqual(len(slices), 2)
        self.assertEqual(slices[0].monitor, secondary)
        self.assertEqual(slices[0].rect_phys, RectPhys(-200, 100, 0, 500))
        self.assertEqual((slices[0].qt_x, slices[0].qt_y), (-100.0, 50.0))
        self.assertEqual((slices[0].qt_w, slices[0].qt_h), (100.0, 200.0))
        self.assertEqual(slices[1].monitor, primary)
        self.assertEqual(slices[1].rect_phys, RectPhys(0, 100, 300, 500))
        self.assertEqual((slices[1].qt_x, slices[1].qt_y), (0.0, 80.0))
        self.assertEqual((slices[1].qt_w, slices[1].qt_h), (240.0, 320.0))

        with self.assertRaises(ValueError):
            split_rect_across_monitors(RectPhys(2000, 0, 2100, 100), (secondary, primary))
