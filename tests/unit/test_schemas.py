"""Synthetic offline unit tests for kaya.core.schemas."""

from __future__ import annotations

import inspect
import unittest
from collections.abc import MutableMapping
from dataclasses import FrozenInstanceError, replace
from types import MappingProxyType
from typing import cast

from kaya.core.schemas import (
    MAX_OCR_NODES,
    MAX_UIA_NODES,
    PROVENANCE_MAGIC,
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


def _node(ref: str, source: str = "uia", *, name: str = "Toggle") -> AffordanceNode:
    return AffordanceNode(
        ref=ref,
        source=source,
        role="Button" if source == "uia" else "Text",
        name=name,
        automation_id="btn-1" if source == "uia" else "",
        help_text="",
        rect_phys=RectPhys(10, 20, 110, 60),
    )


def _bundle(
    nodes: tuple[AffordanceNode, ...] = (),
    *,
    protection: str = "PERMITTED",
    fg_verified_origin: str | None = "https://example.test",
    fg_display_address: str | None = "example.test/settings",
) -> ObservationBundle:
    return ObservationBundle(
        obs_id="obs-1",
        session_id="sess-1",
        task_id="task-1",
        source_id="src-1",
        protection=protection,
        epoch_pair=(1, 2),
        turn_gen=3,
        captured_qpc=4000,
        capture_rect_phys=RectPhys(0, 0, 1920, 1020),
        fg_hwnd=1234,
        fg_pid=5678,
        fg_exe="settings.exe",
        fg_title="Settings",
        fg_verified_origin=fg_verified_origin,
        fg_display_address=fg_display_address,
        is_elevated=False,
        focused_is_password=False,
        has_auth_or_password_screen=False,
        is_secure_or_fullscreen_game=False,
        uia_timed_out=False,
        nodes=nodes,
        frame_lease_id=None,
        thumb_160x90_hash=None,
    )


class _DummyReadOnlyOperator:
    async def observe(
        self, *, grant_id: str, need_image: bool = False, force_ocr: bool = False
    ) -> ObservationBundle:
        _ = (grant_id, need_image, force_ocr)
        return _bundle()

    async def capture_deictic_anchor(self, *, grant_id: str) -> DeicticAnchor:
        _ = grant_id
        return DeicticAnchor(
            cursor_phys=(100, 200),
            cursor_norm_in_window=(50, 100),
            hovered_node_ref="#1",
            hovered_node_name="Toggle",
            selected_text=None,
            fg_hwnd=1234,
            fg_exe="settings.exe",
            fg_title="Settings",
            fg_verified_origin=None,
            fg_display_address="example.test/login",
        )

    def render_hud(self, view_model: HudViewModel) -> None:
        _ = view_model


class SchemaTests(unittest.TestCase):
    def test_constants_and_enums(self) -> None:
        self.assertEqual(PROVENANCE_MAGIC, 0x0A070C72)
        self.assertEqual(MAX_UIA_NODES, 80)
        self.assertEqual(MAX_OCR_NODES, 100)
        self.assertEqual(
            [m.value for m in ExecutionMode],
            ["GUIDE", "SMART_ASSIST", "SCOPED_AUTO"],
        )
        self.assertEqual(
            [(e.name, int(e)) for e in EffectLevel],
            [
                ("PURE_READ", 0),
                ("LOCAL_EPHEMERAL", 1),
                ("IN_APP_REVERSIBLE", 2),
                ("FS_REVERSIBLE", 3),
                ("EXTERNAL_IRREVERSIBLE", 4),
            ],
        )
        self.assertEqual(
            {s.value for s in RuntimeState},
            {
                "IDLE",
                "LISTENING",
                "OBSERVING",
                "FAST_JIT",
                "SYS1_INFER",
                "POLICY_CHECK",
                "GUIDE_WAIT_CLICK",
                "AWAIT_HUMAN",
                "EXECUTING",
                "SETTLE_VERIFY",
                "SYS2_RECOVER",
                "HALTED",
                "SUSPENDED_GAME",
                "RECONCILING",
            },
        )
        self.assertEqual(len(RuntimeState), 14)

    def test_rect_phys_properties_negative_origins_and_validation(self) -> None:
        rect = RectPhys(-1920, -1080, 0, -80)
        self.assertEqual(rect.width, 1920)
        self.assertEqual(rect.height, 1000)
        self.assertEqual(rect.center, (-960, -580))

        inverted = RectPhys(10, 20, 5, 20)
        self.assertEqual(inverted.width, 0)
        self.assertEqual(inverted.height, 0)

        with self.assertRaises(FrozenInstanceError):
            rect.left = 0  # type: ignore[misc]

        for bad in (True, False, 1.0, "10", None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                RectPhys(bad, 0, 10, 10)  # type: ignore[arg-type]

    def test_affordance_node_ref_validation(self) -> None:
        self.assertEqual(_node("#1", "uia").ref, "#1")
        self.assertEqual(_node("#80", "uia").ref, "#80")
        self.assertEqual(_node("@1", "ocr").ref, "@1")
        self.assertEqual(_node("@100", "ocr").ref, "@100")

        bad_refs = [
            ("#0", "uia"),
            ("#81", "uia"),
            ("#01", "uia"),
            ("@1", "uia"),
            ("#1 ", "uia"),
            ("@0", "ocr"),
            ("@101", "ocr"),
            ("@01", "ocr"),
            ("#1", "ocr"),
            ("@1\n", "ocr"),
            ("#١", "uia"),
            ("#1", "dom"),
        ]
        for ref, source in bad_refs:
            with self.subTest(ref=ref, source=source), self.assertRaises(ValueError):
                _node(ref, source)

        with self.assertRaises(ValueError):
            AffordanceNode(
                ref="#1",
                source="uia",
                role="Button",
                name="X",
                automation_id="",
                help_text="",
                rect_phys=RectPhys(0, 0, 10, 10),
                is_enabled=1,  # type: ignore[arg-type]
            )

    def test_deictic_anchor_origin_and_bounds(self) -> None:
        anchor = DeicticAnchor(
            cursor_phys=(-100, 50),
            cursor_norm_in_window=(0, 1000),
            hovered_node_ref=None,
            hovered_node_name=None,
            selected_text=None,
            fg_hwnd=0,
            fg_exe="chrome.exe",
            fg_title="Tab",
            fg_verified_origin=None,
            fg_display_address="localhost:3000/login",
        )
        self.assertIsNone(anchor.fg_verified_origin)
        self.assertEqual(anchor.fg_display_address, "localhost:3000/login")

        for bad_norm in ((-1, 0), (0, 1001), (True, 0)):
            with self.subTest(bad_norm=bad_norm), self.assertRaises(ValueError):
                DeicticAnchor(
                    cursor_phys=(0, 0),
                    cursor_norm_in_window=bad_norm,
                    hovered_node_ref=None,
                    hovered_node_name=None,
                    selected_text=None,
                    fg_hwnd=1,
                    fg_exe="a.exe",
                    fg_title="A",
                )

    def test_observation_bundle_duplicate_rejection_and_immutable_node_map(self) -> None:
        n1 = _node("#1", "uia", name="Save")
        o1 = _node("@1", "ocr", name="File")
        o17 = _node("@17", "ocr", name="Documentation")
        bundle = _bundle((n1, o1, o17))

        self.assertIsInstance(bundle.node_map, MappingProxyType)
        self.assertEqual(bundle.node_map["@1"].name, "File")
        self.assertEqual(bundle.node_map["@17"].name, "Documentation")
        self.assertEqual(bundle.fg_verified_origin, "https://example.test")
        self.assertEqual(bundle.fg_display_address, "example.test/settings")
        self.assertIsInstance(hash(bundle), int)

        mutable_view = cast(MutableMapping[str, AffordanceNode], bundle.node_map)
        with self.assertRaises(TypeError):
            mutable_view["#2"] = _node("#2", "uia")
        with self.assertRaises(TypeError):
            del mutable_view["#1"]

        with self.assertRaises(ValueError):
            _bundle((_node("#1", "uia"), _node("#1", "uia")))
        with self.assertRaises(ValueError):
            replace(bundle, nodes=(o1, _node("@1", "ocr", name="Other")))
        with self.assertRaises(ValueError):
            _bundle([n1])  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            _bundle((), protection="TRUSTED")
        with self.assertRaises(FrozenInstanceError):
            bundle.protection = "UNKNOWN"  # type: ignore[misc]

    def test_device_operator_is_read_only_protocol(self) -> None:
        protocol_members = {
            name
            for name, value in DeviceOperator.__dict__.items()
            if not name.startswith("_") and callable(value)
        }
        self.assertEqual(
            protocol_members,
            {"observe", "capture_deictic_anchor", "render_hud"},
        )
        self.assertTrue(inspect.iscoroutinefunction(DeviceOperator.observe))
        self.assertTrue(inspect.iscoroutinefunction(DeviceOperator.capture_deictic_anchor))
        self.assertFalse(inspect.iscoroutinefunction(DeviceOperator.render_hud))

        operator: DeviceOperator = _DummyReadOnlyOperator()
        operator.render_hud(HudViewModel(ExecutionMode.GUIDE, RuntimeState.IDLE))
