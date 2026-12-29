"""Synthetic offline unit tests for kaya.brain.dsl_parser and spec/dsl_test_vectors.json."""

from __future__ import annotations

import ast
import json
import pathlib
import unittest
from collections.abc import MutableMapping
from dataclasses import FrozenInstanceError
from types import MappingProxyType
from typing import Any, cast

from kaya.brain.dsl_parser import (
    ActionAST,
    ActionVerb,
    DslParseError,
    ParseContext,
    extract_final_command,
    parse_dsl_command,
)
from kaya.core.schemas import AffordanceNode, ExecutionMode, ObservationBundle, RectPhys

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
VECTORS_PATH = REPO_ROOT / "spec" / "dsl_test_vectors.json"
PARSER_PATH = REPO_ROOT / "kaya" / "brain" / "dsl_parser.py"
BRAIN_INIT_PATH = REPO_ROOT / "kaya" / "brain" / "__init__.py"

FORBIDDEN_IMPORT_ROOTS = frozenset(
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
PLATFORM_IMPORT_PREFIXES = (
    "kaya.platform_win32",
    "kaya.supervisor",
    "kaya.watchdog",
)


def _node(
    ref: str,
    source: str = "uia",
    *,
    role: str = "Button",
    name: str = "Item",
    is_enabled: bool | None = True,
    is_password: bool | None = False,
    is_scrollable: bool = False,
    supports_invoke: bool = False,
    supports_set_value: bool = False,
) -> AffordanceNode:
    return AffordanceNode(
        ref=ref,
        source=source,
        role=role,
        name=name,
        automation_id=f"aid-{ref[1:]}" if source == "uia" else "",
        help_text="",
        rect_phys=RectPhys(10, 20, 110, 60),
        is_enabled=is_enabled,
        is_password=is_password,
        is_scrollable=is_scrollable,
        supports_invoke=supports_invoke,
        supports_set_value=supports_set_value,
    )


def _bundle(nodes: tuple[AffordanceNode, ...]) -> ObservationBundle:
    return ObservationBundle(
        obs_id="obs-1",
        session_id="sess-1",
        task_id="task-1",
        source_id="src-1",
        protection="PERMITTED",
        epoch_pair=(1, 1),
        turn_gen=1,
        captured_qpc=1000,
        capture_rect_phys=RectPhys(0, 0, 1920, 1020),
        fg_hwnd=100,
        fg_pid=200,
        fg_exe="demo.exe",
        fg_title="Demo",
        fg_verified_origin=None,
        fg_display_address=None,
        is_elevated=False,
        focused_is_password=False,
        has_auth_or_password_screen=False,
        is_secure_or_fullscreen_game=False,
        uia_timed_out=False,
        nodes=nodes,
        frame_lease_id=None,
        thumb_160x90_hash=None,
    )


def _build_context(raw_ctx: dict[str, Any] | None) -> ParseContext | None:
    if raw_ctx is None:
        return None
    return ParseContext(
        mode=ExecutionMode(raw_ctx["mode"]),
        platform=raw_ctx["platform"],
        vision_enabled=raw_ctx["vision_enabled"],
        fs_enabled=raw_ctx["fs_enabled"],
        recall_steps=frozenset(raw_ctx["recall_steps"]),
        eligible_uia_refs=frozenset(raw_ctx["eligible_uia_refs"]),
        eligible_ocr_refs=frozenset(raw_ctx["eligible_ocr_refs"]),
        editable_refs=frozenset(raw_ctx["editable_refs"]),
        scrollable_refs=frozenset(raw_ctx["scrollable_refs"]),
        allow_zoom=raw_ctx["allow_zoom"],
    )


def _ast_to_canonical_dict(parsed: ActionAST) -> dict[str, Any]:
    return {
        "schema_version": parsed.schema_version,
        "verb": parsed.verb.value,
        "target_ref": parsed.target_ref,
        "coords": None if parsed.coords is None else list(parsed.coords),
        "rect_norm": None if parsed.rect_norm is None else list(parsed.rect_norm),
        "end_coords": None if parsed.end_coords is None else list(parsed.end_coords),
        "button": parsed.button,
        "text": parsed.text,
        "label": parsed.label,
        "key_combo": list(parsed.key_combo),
        "scroll_steps": parsed.scroll_steps,
        "open_target": parsed.open_target,
        "fs_op": parsed.fs_op,
        "fs_args": dict(parsed.fs_args_map),
        "recall_step": parsed.recall_step,
        "wait_ms": parsed.wait_ms,
        "raw_command": parsed.raw_command,
    }


class DslParserVectorTests(unittest.TestCase):
    def test_canonical_shared_test_vectors(self) -> None:
        raw_doc = json.loads(VECTORS_PATH.read_text(encoding="utf-8"))
        self.assertEqual(raw_doc["schema_version"], 1)
        vectors: list[dict[str, Any]] = raw_doc["vectors"]
        self.assertGreaterEqual(len(vectors), 65)
        self.assertEqual(raw_doc["vector_count"], len(vectors))

        seen_ids: set[str] = set()
        seen_valid_verbs: set[str] = set()

        for vec in vectors:
            vid = vec["id"]
            self.assertNotIn(vid, seen_ids, f"Duplicate vector ID {vid!r}")
            seen_ids.add(vid)
            ctx = _build_context(vec["context"])
            allow_think = bool(vec["allow_thinking_block"])

            with self.subTest(vector_id=vid, raw=vec["raw"]):
                if vec["expect_valid"]:
                    parsed = parse_dsl_command(
                        vec["raw"],
                        ctx=ctx,
                        allow_thinking_block=allow_think,
                    )
                    self.assertEqual(_ast_to_canonical_dict(parsed), vec["expected_ast"])
                    self.assertIsInstance(hash(parsed), int)
                    seen_valid_verbs.add(parsed.verb.value)
                else:
                    with self.assertRaises(DslParseError) as cm:
                        parse_dsl_command(
                            vec["raw"],
                            ctx=ctx,
                            allow_thinking_block=allow_think,
                        )
                    self.assertEqual(cm.exception.code, vec["expected_error_code"])

        # Confirm every single one of the 16 canonical DSL verbs is covered by valid vectors.
        self.assertEqual(seen_valid_verbs, {verb.value for verb in ActionVerb})


class DslParserUnitTests(unittest.TestCase):
    def test_action_verb_enum_has_all_16_verbs(self) -> None:
        self.assertEqual(len(ActionVerb), 16)
        self.assertEqual(
            {v.value for v in ActionVerb},
            {
                "click",
                "hover",
                "type",
                "set",
                "key",
                "scroll",
                "swipe",
                "open",
                "mark",
                "zoom",
                "fs",
                "recall",
                "say",
                "wait",
                "ask",
                "done",
            },
        )

    def test_from_observation_sparse_ids_password_and_disabled_filtering(self) -> None:
        obs = _bundle(
            (
                _node("#1", "uia", role="Button", name="Save", supports_invoke=True),
                _node(
                    "#2",
                    "uia",
                    role="Edit",
                    name="Title",
                    is_enabled=True,
                    is_password=False,
                    supports_set_value=True,
                ),
                _node(
                    "#3",
                    "uia",
                    role="Pane",
                    name="List",
                    is_enabled=True,
                    is_scrollable=True,
                ),
                _node(
                    "#7",
                    "uia",
                    role="Edit",
                    name="Password",
                    is_enabled=True,
                    is_password=True,
                    supports_set_value=True,
                ),
                _node(
                    "#9",
                    "uia",
                    role="Edit",
                    name="UnknownPasswordFlag",
                    is_enabled=True,
                    is_password=None,
                    supports_set_value=True,
                ),
                _node(
                    "#11",
                    "uia",
                    role="Edit",
                    name="DisabledEdit",
                    is_enabled=False,
                    is_password=False,
                    supports_set_value=True,
                    is_scrollable=True,
                ),
                _node("@1", "ocr", role="Text", name="File", is_enabled=None, is_password=None),
                _node(
                    "@17",
                    "ocr",
                    role="Text",
                    name="Documentation",
                    is_enabled=None,
                    is_password=None,
                ),
            )
        )

        ctx_vis = ParseContext.from_observation(
            obs,
            mode=ExecutionMode.SMART_ASSIST,
            vision_enabled=True,
            allow_zoom=True,
            recall_steps=frozenset({2}),
        )
        self.assertEqual(
            ctx_vis.eligible_uia_refs,
            frozenset({"#1", "#2", "#3", "#7", "#9", "#11"}),
        )
        self.assertEqual(ctx_vis.eligible_ocr_refs, frozenset({"@1", "@17"}))
        # Password (#7), unknown is_password (#9), and disabled (#11) are excluded fail-closed.
        self.assertEqual(ctx_vis.editable_refs, frozenset({"#2"}))
        # Disabled scrollable (#11) is excluded fail-closed.
        self.assertEqual(ctx_vis.scrollable_refs, frozenset({"#3"}))

        self.assertEqual(parse_dsl_command("set #2 Report", ctx=ctx_vis).target_ref, "#2")
        self.assertEqual(parse_dsl_command("scroll #3 -1", ctx=ctx_vis).scroll_steps, -1)
        self.assertEqual(parse_dsl_command("click @17", ctx=ctx_vis).target_ref, "@17")

        for forbidden_set in ("set #1 x", "set #7 secret", "set #9 secret", "set #11 x"):
            with self.subTest(cmd=forbidden_set), self.assertRaises(DslParseError) as cm:
                parse_dsl_command(forbidden_set, ctx=ctx_vis)
            self.assertEqual(cm.exception.code, "ineligible_ref")

        # Without vision, OCR refs are excluded from eligible_ocr_refs and rejected.
        ctx_no_vis = ParseContext.from_observation(
            obs,
            mode=ExecutionMode.SMART_ASSIST,
            vision_enabled=False,
        )
        self.assertEqual(ctx_no_vis.eligible_ocr_refs, frozenset())
        with self.assertRaises(DslParseError) as cm_ocr:
            parse_dsl_command("click @1", ctx=ctx_no_vis)
        self.assertEqual(cm_ocr.exception.code, "capability_disabled")

    def test_ast_and_context_immutability_hashability_and_fs_args_map(self) -> None:
        ctx = ParseContext(
            mode=ExecutionMode.SCOPED_AUTO,
            platform="windows",
            fs_enabled=True,
            eligible_uia_refs=frozenset({"#2"}),
            editable_refs=frozenset({"#2"}),
        )
        self.assertIsInstance(hash(ctx), int)
        with self.assertRaises(FrozenInstanceError):
            ctx.fs_enabled = False  # type: ignore[misc]

        parsed = parse_dsl_command(
            'fs move {"dst":"C:/work/b.txt","src":"C:/work/a.txt"}',
            ctx=ctx,
        )
        self.assertEqual(parsed.schema_version, 1)
        self.assertEqual(parsed.fs_op, "move")
        # fs_args is canonicalized in sorted key order and hashable.
        self.assertEqual(parsed.fs_args, (("dst", "C:/work/b.txt"), ("src", "C:/work/a.txt")))
        self.assertIsInstance(hash(parsed), int)
        self.assertEqual(len({parsed, parsed}), 1)

        # fs_args_map returns an immutable MappingProxyType.
        args_map = parsed.fs_args_map
        self.assertIsInstance(args_map, MappingProxyType)
        self.assertEqual(args_map["src"], "C:/work/a.txt")
        self.assertEqual(args_map["dst"], "C:/work/b.txt")
        mutable_view = cast(MutableMapping[str, str], args_map)
        with self.assertRaises(TypeError):
            mutable_view["src"] = "C:/evil.txt"

        with self.assertRaises(FrozenInstanceError):
            parsed.verb = ActionVerb.WAIT  # type: ignore[misc]

    def test_parse_context_and_extractor_input_validation(self) -> None:
        with self.assertRaises(TypeError):
            ParseContext(mode="GUIDE")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            ParseContext(mode=ExecutionMode.GUIDE, platform="linux")
        with self.assertRaises(ValueError):
            ParseContext(mode=ExecutionMode.GUIDE, vision_enabled=1)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            ParseContext(mode=ExecutionMode.GUIDE, recall_steps=frozenset({True}))
        with self.assertRaises(ValueError):
            ParseContext(mode=ExecutionMode.GUIDE, recall_steps=frozenset({31}))
        with self.assertRaises(ValueError):
            ParseContext(mode=ExecutionMode.GUIDE, eligible_uia_refs=frozenset({"#0"}))
        with self.assertRaises(ValueError):
            ParseContext(mode=ExecutionMode.GUIDE, eligible_ocr_refs=frozenset({"@101"}))
        # editable_refs / scrollable_refs must be subsets of eligible_uia_refs.
        with self.assertRaises(ValueError):
            ParseContext(mode=ExecutionMode.SMART_ASSIST, editable_refs=frozenset({"#2"}))
        with self.assertRaises(ValueError):
            ParseContext(mode=ExecutionMode.SMART_ASSIST, scrollable_refs=frozenset({"#3"}))

        with self.assertRaises(DslParseError) as cm_raw:
            extract_final_command(123)  # type: ignore[arg-type]
        self.assertEqual(cm_raw.exception.code, "invalid_input")

        with self.assertRaises(DslParseError) as cm_ctx:
            parse_dsl_command("wait 500", ctx="bad")  # type: ignore[arg-type]
        self.assertEqual(cm_ctx.exception.code, "invalid_input")

        # Direct extract_final_command & ActionAST invariant checks
        self.assertEqual(
            extract_final_command("<think>step 1</think>\nclick #1\n", allow_thinking_block=True),
            "click #1",
        )
        with self.assertRaises(ValueError):
            ActionAST(verb=ActionVerb.WAIT, schema_version=2)
        with self.assertRaises(ValueError):
            ActionAST(verb=ActionVerb.FS, fs_args=(("path", "a"), ("path", "b")))

        # Boundary checks on fs write content, NaN constant, and mark spacing
        fs_ctx = ParseContext(mode=ExecutionMode.SCOPED_AUTO, fs_enabled=True)
        empty_write = parse_dsl_command(
            'fs write {"path":"C:/work/empty.txt","content":""}',
            ctx=fs_ctx,
        )
        self.assertEqual(empty_write.fs_args_map["content"], "")
        with self.assertRaises(DslParseError) as cm_nan:
            parse_dsl_command('fs write {"path":"C:/work/a.txt","content":NaN}', ctx=fs_ctx)
        self.assertEqual(cm_nan.exception.code, "invalid_fs_json")
        with self.assertRaises(DslParseError) as cm_empty_path:
            parse_dsl_command('fs list {"path":"   "}', ctx=fs_ctx)
        self.assertEqual(cm_empty_path.exception.code, "invalid_fs_schema")

        guide_ctx = ParseContext(mode=ExecutionMode.GUIDE, eligible_uia_refs=frozenset({"#1"}))
        with self.assertRaises(DslParseError) as cm_dbl:
            parse_dsl_command("mark #1  Export", ctx=guide_ctx)
        self.assertEqual(cm_dbl.exception.code, "invalid_syntax")

    def test_adversarial_surrogates_huge_ints_deep_json_and_fs_escapes(self) -> None:
        fs_ctx = ParseContext(mode=ExecutionMode.SCOPED_AUTO, fs_enabled=True)
        vis_ctx = ParseContext(
            mode=ExecutionMode.SMART_ASSIST,
            vision_enabled=True,
            allow_zoom=True,
            eligible_uia_refs=frozenset({"#1", "#2", "#3"}),
            editable_refs=frozenset({"#2"}),
            scrollable_refs=frozenset({"#3"}),
            recall_steps=frozenset({1}),
        )
        guide_ctx = ParseContext(
            mode=ExecutionMode.GUIDE,
            vision_enabled=True,
            eligible_uia_refs=frozenset({"#1"}),
        )

        # Lone surrogates must raise DslParseError, never raw UnicodeEncodeError.
        surrogate_cases: list[tuple[str, ParseContext | None, bool]] = [
            ("open \ud800", vis_ctx, False),
            ('fs list {"path":"\ud800"}', fs_ctx, False),
            ("type \ud800", vis_ctx, False),
            ("set #2 \udfff", vis_ctx, False),
            ("say \ud800", guide_ctx, False),
            ("mark #1 \ud800", guide_ctx, False),
            ("<think>\ud800</think>\nclick #1", vis_ctx, True),
        ]
        for raw, ctx, allow_think in surrogate_cases:
            with self.subTest(raw=repr(raw)), self.assertRaises(DslParseError) as cm:
                parse_dsl_command(raw, ctx=ctx, allow_thinking_block=allow_think)
            self.assertEqual(cm.exception.code, "invalid_text")

        # >4300-digit integer tokens must raise DslParseError, never raw int_max_str_digits.
        huge = "1" + ("0" * 5000)
        huge_int_cases: list[tuple[str, ParseContext | None, str]] = [
            (f"wait {huge}", guide_ctx, "invalid_wait"),
            (f"click {huge} 0", vis_ctx, "invalid_coord"),
            (f"hover {huge} 0", vis_ctx, "invalid_coord"),
            (f"zoom {huge} 0", vis_ctx, "invalid_coord"),
            (f"scroll #3 {huge}", vis_ctx, "invalid_scroll"),
            (f"scroll #3 -{huge}", vis_ctx, "invalid_scroll"),
            (f"recall {huge}", vis_ctx, "invalid_recall"),
            (f"click #{huge}", vis_ctx, "invalid_ref"),
            (f"click @{huge}", vis_ctx, "invalid_ref"),
            (f"mark 0 0 {huge} 10 Box", guide_ctx, "invalid_coord"),
            (
                f"swipe 0 0 {huge} 10",
                ParseContext(
                    mode=ExecutionMode.SMART_ASSIST,
                    platform="android",
                    vision_enabled=True,
                ),
                "invalid_coord",
            ),
        ]
        for raw, ctx, expected_code in huge_int_cases:
            with self.subTest(cmd=raw[:24]), self.assertRaises(DslParseError) as cm_int:
                parse_dsl_command(raw, ctx=ctx)
            self.assertEqual(cm_int.exception.code, expected_code)

        # Direct ParseContext ref validation also guards >4300-digit refs without ValueError crash.
        with self.assertRaises(ValueError) as cm_ref:
            ParseContext(mode=ExecutionMode.GUIDE, eligible_uia_refs=frozenset({f"#{huge}"}))
        self.assertIn("out of range", str(cm_ref.exception))

        # fs JSON huge integer (>4300 digits) and deep bracket nesting must raise DslParseError.
        with self.assertRaises(DslParseError) as cm_json_int:
            parse_dsl_command('fs list {"path":' + ("9" * 5000) + "}", ctx=fs_ctx)
        self.assertEqual(cm_json_int.exception.code, "invalid_fs_json")

        with self.assertRaises(DslParseError) as cm_json_depth:
            parse_dsl_command("fs list " + ("[" * 8000) + ("]" * 8000), ctx=fs_ctx)
        self.assertEqual(cm_json_depth.exception.code, "invalid_fs_json")

        with self.assertRaises(DslParseError) as cm_json_obj_depth:
            parse_dsl_command('fs list ' + ('{"a":' * 1000) + "1" + ("}" * 1000), ctx=fs_ctx)
        self.assertEqual(cm_json_obj_depth.exception.code, "invalid_fs_json")

        # Brackets inside quoted JSON strings do not trip nesting depth limit.
        brackets_in_str = parse_dsl_command(
            r'fs write {"path":"C:/work/data.txt","content":"[[[[[[{{{{}}}}]]]]]]"}',
            ctx=fs_ctx,
        )
        self.assertEqual(brackets_in_str.fs_args_map["content"], "[[[[[[{{{{}}}}]]]]]]")

        # JSON-escaped line separators (\u2028/\u2029) and spoofing chars (\u200b) rejected in fs.
        for bad_fs in (
            r'fs trash {"path":"D:/work/foo\u2028bar.txt"}',
            r'fs trash {"path":"D:/work/foo\u2029bar.txt"}',
            r'fs trash {"path":"D:/work/foo\u200bbar.txt"}',
            r'fs list {"path":"D:/work","pattern":"*\u200b.txt"}',
            r'fs write {"path":"D:/work/a.txt","content":"a\u2028b"}',
            r'fs write {"path":"D:/work/a.txt","content":"a\u2029b"}',
            r'fs write {"path":"D:/work/a.txt","content":"a\u200bb"}',
        ):
            with self.subTest(bad_fs=bad_fs), self.assertRaises(DslParseError) as cm_fs:
                parse_dsl_command(bad_fs, ctx=fs_ctx)
            self.assertEqual(cm_fs.exception.code, "invalid_fs_schema")

    def test_brain_dsl_parser_respects_import_boundaries(self) -> None:
        violations: list[str] = []
        for path in (BRAIN_INIT_PATH, PARSER_PATH):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        root = alias.name.split(".", 1)[0]
                        if root in FORBIDDEN_IMPORT_ROOTS or any(
                            alias.name == p or alias.name.startswith(f"{p}.")
                            for p in PLATFORM_IMPORT_PREFIXES
                        ):
                            violations.append(f"{path.name}:{node.lineno}: import {alias.name}")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    root = node.module.split(".", 1)[0]
                    if root in FORBIDDEN_IMPORT_ROOTS or any(
                        node.module == p or node.module.startswith(f"{p}.")
                        for p in PLATFORM_IMPORT_PREFIXES
                    ):
                        violations.append(f"{path.name}:{node.lineno}: from {node.module}")
                elif (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "__import__"
                ):
                    violations.append(f"{path.name}:{node.lineno}: __import__(...)")
        self.assertEqual(violations, [])
