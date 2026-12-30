"""Unit tests for consenting Guide fixture model (stdlib-only under -S)."""

from __future__ import annotations

import sys
import unittest

from kaya.core.schemas import RectPhys
from kaya.ui.guide_fixture import (
    POSITIVE_CONTROL_MARKER_HEX,
    ConsentingFixtureModel,
)


class GuideFixtureTests(unittest.TestCase):
    def test_fixture_model_controls_popup_and_zero_injected_events(self) -> None:
        self.assertNotIn("PySide6", sys.modules)
        self.assertEqual(POSITIVE_CONTROL_MARKER_HEX, "#FF00FF")

        model = ConsentingFixtureModel(window_origin_phys=(100, 200), pid=4242)
        self.assertFalse(model.dark_mode_enabled)
        self.assertFalse(model.popup_open)
        self.assertEqual(model.injected_event_count, 0)

        snap = model.to_raw_uia_snapshot()
        self.assertFalse(snap.popup_detected)
        names = [e.name for e in snap.elements]
        self.assertIn("Dark Mode: Off", names)
        self.assertIn("File", names)
        self.assertIn("Documentation", names)

        # Ground-truth physical rect is offset by window_origin_phys
        toggle_rect = model.ground_truth_rect("toggle_dark_mode")
        self.assertEqual(toggle_rect, RectPhys(124, 224, 344, 264))

        # Opening same-process modal popup replaces active tree with modal dialog
        model.open_same_process_popup()
        self.assertTrue(model.popup_open)
        snap_popup = model.to_raw_uia_snapshot()
        self.assertTrue(snap_popup.popup_detected)
        self.assertTrue(any(e.is_popup for e in snap_popup.elements))
        self.assertNotIn("Dark Mode: Off", [e.name for e in snap_popup.elements])

        # Closing popup and explicit human toggle updates state without injected input
        model.close_same_process_popup()
        model.on_human_toggle_dark_mode()
        self.assertTrue(model.dark_mode_enabled)
        self.assertEqual(model.injected_event_count, 0)
