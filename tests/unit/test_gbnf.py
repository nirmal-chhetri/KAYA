"""Exhaustive offline unit tests for kaya.brain.gbnf."""

from __future__ import annotations

import ast
import itertools
import json
import pathlib
import re
import unittest
from dataclasses import FrozenInstanceError

from kaya.brain.gbnf import (
    MAX_GROUP_DEPTH,
    GbnfSpec,
    GbnfValidationError,
    compile_gbnf,
    compile_gbnf_from_observation,
    validate_gbnf_grammar,
)
from kaya.core.schemas import (
    MAX_OCR_NODES,
    MAX_UIA_NODES,
    AffordanceNode,
    ExecutionMode,
    ObservationBundle,
    RectPhys,
)

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
GBNF_SOURCE_PATH = REPO_ROOT / "kaya" / "brain" / "gbnf.py"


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
        automation_id="id-1" if source == "uia" else "",
        help_text="",
        rect_phys=RectPhys(0, 0, 100, 40),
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
        fg_exe="app.exe",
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


def _extract_rules(grammar: str) -> dict[str, str]:
    rules: dict[str, str] = {}
    for line in grammar.splitlines():
        if "::=" in line:
            name, rhs = line.split("::=", 1)
            rules[name.strip()] = rhs.strip()
    return rules


def _decode_gbnf_escape(src: str, pos: int) -> tuple[str, int]:
    """Decode one escape starting after '\\' and return (char, new_pos)."""
    esc = src[pos]
    pos += 1
    if esc == "n":
        return ("\n", pos)
    if esc == "r":
        return ("\r", pos)
    if esc == "t":
        return ("\t", pos)
    if esc in ('"', "\\", "[", "]", "-"):
        return (esc, pos)
    hex_len = {"x": 2, "u": 4, "U": 8}[esc]
    code = int(src[pos : pos + hex_len], 16)
    return (chr(code), pos + hex_len)


def _escape_for_py_class(ch: str) -> str:
    if ch in ("\\", "[", "]", "-", "^"):
        return "\\" + ch
    return ch


def _gbnf_to_regex(grammar: str) -> re.Pattern[str]:
    """Compile an acyclic GBNF grammar into an exact anchored Python regex for membership tests."""
    validate_gbnf_grammar(grammar)
    raw_rules = _extract_rules(grammar)
    cache: dict[str, str] = {}

    def compile_rhs(rhs: str) -> str:
        pos = 0
        n = len(rhs)

        def skip_ws() -> None:
            nonlocal pos
            while pos < n and rhs[pos] in (" ", "\t"):
                pos += 1

        def parse_expr() -> str:
            nonlocal pos
            parts = [parse_seq()]
            while True:
                skip_ws()
                if pos < n and rhs[pos] == "|":
                    pos += 1
                    parts.append(parse_seq())
                else:
                    break
            return parts[0] if len(parts) == 1 else "(?:" + "|".join(parts) + ")"

        def parse_seq() -> str:
            items: list[str] = []
            while True:
                skip_ws()
                if pos >= n or rhs[pos] in ("|", ")", "#"):
                    break
                items.append(parse_item())
            return "".join(items)

        def parse_item() -> str:
            atom = parse_atom()
            quant = parse_quantifier()
            if quant:
                return f"(?:{atom}){quant}"
            return atom

        def parse_atom() -> str:
            nonlocal pos
            ch = rhs[pos]
            if ch == '"':
                pos += 1
                chars: list[str] = []
                while rhs[pos] != '"':
                    if rhs[pos] == "\\":
                        decoded, pos = _decode_gbnf_escape(rhs, pos + 1)
                        chars.append(decoded)
                    else:
                        chars.append(rhs[pos])
                        pos += 1
                pos += 1
                return re.escape("".join(chars))
            if ch == "[":
                pos += 1
                neg = ""
                if rhs[pos] == "^":
                    neg = "^"
                    pos += 1
                body: list[str] = []
                while rhs[pos] != "]":
                    if rhs[pos] == "\\":
                        start_ch, pos = _decode_gbnf_escape(rhs, pos + 1)
                    else:
                        start_ch = rhs[pos]
                        pos += 1
                    if pos + 1 < n and rhs[pos] == "-" and rhs[pos + 1] != "]":
                        pos += 1
                        if rhs[pos] == "\\":
                            end_ch, pos = _decode_gbnf_escape(rhs, pos + 1)
                        else:
                            end_ch = rhs[pos]
                            pos += 1
                        body.append(
                            f"{_escape_for_py_class(start_ch)}-{_escape_for_py_class(end_ch)}"
                        )
                    else:
                        body.append(_escape_for_py_class(start_ch))
                pos += 1
                return f"[{neg}{''.join(body)}]"
            if ch == "(":
                pos += 1
                inner = parse_expr()
                skip_ws()
                assert rhs[pos] == ")"
                pos += 1
                return f"(?:{inner})"
            start = pos
            while pos < n and rhs[pos].isascii() and (rhs[pos].isalnum() or rhs[pos] == "-"):
                pos += 1
            ident = rhs[start:pos]
            return f"(?:{compile_rule(ident)})"

        def parse_quantifier() -> str:
            nonlocal pos
            if pos >= n:
                return ""
            ch = rhs[pos]
            if ch in ("*", "+", "?"):
                pos += 1
                return ch
            if ch == "{":
                end = rhs.index("}", pos)
                token = rhs[pos : end + 1]
                pos = end + 1
                return token
            return ""

        return parse_expr()

    def compile_rule(name: str) -> str:
        if name not in cache:
            cache[name] = compile_rhs(raw_rules[name])
        return cache[name]

    root_regex = compile_rule("root")
    return re.compile(rf"\A{root_regex}\Z")


class GbnfCompilerTests(unittest.TestCase):
    def test_boundary_imports_are_stdlib_plus_core_schemas_only(self) -> None:
        source = GBNF_SOURCE_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(GBNF_SOURCE_PATH))
        allowed_roots = {"__future__", "collections", "dataclasses", "kaya"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.fail(f"Unexpected bare import in gbnf.py: {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                assert node.module is not None
                root = node.module.split(".", 1)[0]
                self.assertIn(root, allowed_roots, f"Disallowed import root: {node.module}")
                if root == "kaya":
                    self.assertEqual(node.module, "kaya.core.schemas")
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "__import__"
            ):
                self.fail("Dynamic __import__ call is forbidden")

    def test_docs_11_worked_example_exact_sparse_ids(self) -> None:
        # docs/11 §4.3: #1 button, #2 editable field, #3 scrolling pane.
        # editable MUST be "#2" only and scrollable MUST be "#3" only — NEVER "#1"!
        obs = _bundle(
            (
                _node("#1", "uia", role="Button", name="Submit", supports_invoke=True),
                _node(
                    "#2",
                    "uia",
                    role="Edit",
                    name="Quarterly Report",
                    supports_set_value=True,
                    is_password=False,
                ),
                _node("#3", "uia", role="Pane", name="Document", is_scrollable=True),
            )
        )
        grammar = compile_gbnf_from_observation(obs, mode=ExecutionMode.SMART_ASSIST)
        validate_gbnf_grammar(grammar)
        rules = _extract_rules(grammar)

        self.assertEqual(rules["uia-ref"], '"#1" | "#2" | "#3"')
        self.assertEqual(rules["editable"], '"#2"')
        self.assertEqual(rules["scrollable"], '"#3"')
        self.assertNotIn("mark", rules)
        self.assertNotIn("fill", rules)
        self.assertNotIn("ocr-ref", rules)
        self.assertNotIn("coord", rules)

        matcher = _gbnf_to_regex(grammar)
        for valid in (
            "click #1\n",
            "click #2 left\n",
            "click #3 double\n",
            "hover #1\n",
            "set #2 quarterly | report\n",
            "scroll #3 1\n",
            "scroll #3 -1\n",
            "scroll #3 10\n",
            "scroll #3 -10\n",
            "say Ready\n",
            "wait 100\n",
            "wait 600\n",
            "wait 2000\n",
            "ask Proceed?\n",
            "done Complete\n",
        ):
            with self.subTest(valid=valid):
                self.assertIsNotNone(matcher.match(valid))

        for invalid in (
            "set #1 hello\n",
            "set #3 hello\n",
            "scroll #1 1\n",
            "scroll #2 -1\n",
            "scroll #3 0\n",
            "scroll #3 11\n",
            "scroll #3 -11\n",
            "click #4\n",
            "click @1\n",
            "click 100 200\n",
            "mark #1 Submit\n",
            "fill #2 hello\n",
            "wait 99\n",
            "wait 2001\n",
            "wait 0100\n",
            "click #1\nclick #2\n",
            "click #1",
        ):
            with self.subTest(invalid=invalid):
                self.assertIsNone(matcher.match(invalid))

    def test_sparse_and_max_ids_and_numeric_sorting(self) -> None:
        spec = GbnfSpec(
            mode=ExecutionMode.SCOPED_AUTO,
            vision_enabled=True,
            uia_refs=frozenset({"#80", "#2", "#10", "#1"}),
            ocr_refs=frozenset({"@100", "@17", "@1", "@2"}),
            editable_refs=frozenset({"#80", "#10"}),
            scrollable_refs=frozenset({"#80", "#2"}),
            recall_steps=frozenset({30, 3, 1, 12}),
        )
        grammar = compile_gbnf(spec)
        validate_gbnf_grammar(grammar)
        rules = _extract_rules(grammar)

        self.assertEqual(rules["uia-ref"], '"#1" | "#2" | "#10" | "#80"')
        self.assertEqual(rules["ocr-ref"], '"@1" | "@2" | "@17" | "@100"')
        self.assertEqual(rules["editable"], '"#10" | "#80"')
        self.assertEqual(rules["scrollable"], '"#2" | "#80"')
        self.assertEqual(rules["recall-step"], '"1" | "3" | "12" | "30"')

        matcher = _gbnf_to_regex(grammar)
        self.assertIsNotNone(matcher.match("click @1 left\n"))
        self.assertIsNotNone(matcher.match("click @17 right\n"))
        self.assertIsNotNone(matcher.match("click @100\n"))
        self.assertIsNone(matcher.match("click @3\n"))
        self.assertIsNone(matcher.match("click #3\n"))
        self.assertIsNotNone(matcher.match("recall 1\n"))
        self.assertIsNotNone(matcher.match("recall 30\n"))
        self.assertIsNone(matcher.match("recall 2\n"))
        self.assertIsNone(matcher.match("recall 01\n"))

    def test_empty_sets_omit_rules_and_root_alternatives_cleanly(self) -> None:
        spec = GbnfSpec(mode=ExecutionMode.SMART_ASSIST, vision_enabled=False)
        grammar = compile_gbnf(spec)
        validate_gbnf_grammar(grammar)
        rules = _extract_rules(grammar)

        self.assertEqual(rules["root"], '(say | wait | ask | done) "\\n"')
        for omitted in (
            "click",
            "hover",
            "set",
            "editable",
            "type",
            "scroll",
            "scrollable",
            "swipe",
            "key",
            "open",
            "zoom",
            "fs",
            "recall",
            "mark",
            "uia-ref",
            "ocr-ref",
            "coord",
            "coord-pair",
        ):
            self.assertNotIn(omitted, rules)

    def test_guide_isolation_and_mark_label_vs_safe_text(self) -> None:
        # Even if every non-Guide capability flag and ref set is enabled, GUIDE
        # MUST emit zero actuator, fs, or recall rules.
        spec = GbnfSpec(
            mode=ExecutionMode.GUIDE,
            platform="windows",
            vision_enabled=True,
            fs_enabled=True,
            allow_zoom=True,
            allow_open=True,
            allow_type=True,
            allow_key=True,
            uia_refs=frozenset({"#1", "#2", "#3"}),
            ocr_refs=frozenset({"@1", "@17"}),
            editable_refs=frozenset({"#2"}),
            scrollable_refs=frozenset({"#3"}),
            recall_steps=frozenset({1, 2, 3}),
        )
        grammar = compile_gbnf(spec)
        validate_gbnf_grammar(grammar)
        rules = _extract_rules(grammar)

        self.assertEqual(rules["root"], '(mark | zoom | say | wait | ask | done) "\\n"')
        for forbidden in (
            "click",
            "hover",
            "type",
            "set",
            "editable",
            "key",
            "scroll",
            "scrollable",
            "swipe",
            "open",
            "fs",
            "recall",
            "fill",
        ):
            self.assertNotIn(forbidden, rules)

        self.assertIn(r"\x7c", rules["mark-label"])
        self.assertNotIn(r"\x7c", rules["safe-text"])

        matcher = _gbnf_to_regex(grammar)
        for valid in (
            "mark #1 Click Export\n",
            "mark @17 Documentation\n",
            "mark 0 0 1000 1000 Full window\n",
            "mark 10 20 300 400 Save button\n",
            "mark #2 नमस्ते 😀\n",
            "mark #2 👩\u200d💻 Developer\n",
            "zoom 420 185\n",
            "say Highlighting | step 1\n",
            "wait 500\n",
            "ask Ready?\n",
            "done Guided user\n",
        ):
            with self.subTest(valid=valid):
                self.assertIsNotNone(matcher.match(valid))

        for invalid in (
            "mark #1 Export | click #2\n",
            "mark #1 Bad\tlabel\n",
            "mark #1 Line1\nLine2\n",
            "mark #1 Bad\rlabel\n",
            "mark #1 Bad\x85label\n",
            "mark #1 Bad\u2028label\n",
            "mark #1 Bad\u2029label\n",
            "mark #1 \u202eSpoofed\n",
            "mark #1 \u2066Isolate\n",
            "mark #1 \u200bZeroWidth\n",
            "mark #1 \u200eLRM\n",
            "mark #1 \ufeffBOM\n",
            "mark #1    \n",
            "mark 1000 0 1000 100 ZeroWidth\n",
            "mark 0 0 0 100 ZeroWidth\n",
            "mark 0 1000 100 1000 ZeroHeight\n",
            "mark 0 0 100 0 ZeroHeight\n",
            "click #1\n",
            "hover #1\n",
            "set #2 text\n",
            "type text\n",
            "key enter\n",
            "scroll #3 1\n",
            "open notepad\n",
            'fs list {"path":"."}\n',
            "recall 1\n",
            "fill #2 text\n",
        ):
            with self.subTest(invalid=invalid):
                self.assertIsNone(matcher.match(invalid))

        # Guide without uia_refs and without vision omits mark and zoom cleanly.
        guide_empty = compile_gbnf(
            GbnfSpec(
                mode=ExecutionMode.GUIDE,
                vision_enabled=False,
                allow_zoom=True,
                ocr_refs=frozenset({"@1"}),
            )
        )
        validate_gbnf_grammar(guide_empty)
        empty_rules = _extract_rules(guide_empty)
        self.assertEqual(empty_rules["root"], '(say | wait | ask | done) "\\n"')
        self.assertNotIn("mark", empty_rules)
        self.assertNotIn("zoom", empty_rules)
        self.assertNotIn("ocr-ref", empty_rules)

    def test_safe_text_allows_pipe_and_rejects_controls_and_bidi(self) -> None:
        spec = GbnfSpec(
            mode=ExecutionMode.SMART_ASSIST,
            allow_type=True,
            uia_refs=frozenset({"#2"}),
            editable_refs=frozenset({"#2"}),
        )
        grammar = compile_gbnf(spec)
        matcher = _gbnf_to_regex(grammar)

        self.assertIsNotNone(matcher.match("set #2 left | right\n"))
        self.assertIsNotNone(matcher.match("type a | b | c\n"))
        self.assertIsNotNone(matcher.match(f"type {'x' * 400}\n"))

        for bad_text in (
            "",
            "x" * 401,
            "a\x00b",
            "a\tb",
            "a\nb",
            "a\rb",
            "a\x7fb",
            "a\x85b",
            "a\u2028b",
            "a\u2029b",
            "a\u202ab",
            "a\u202eb",
            "a\u2066b",
            "a\u2069b",
        ):
            with self.subTest(bad_text=bad_text):
                self.assertIsNone(matcher.match(f"set #2 {bad_text}\n"))
                self.assertIsNone(matcher.match(f"type {bad_text}\n"))

    def test_windows_key_rules_ordering_delete_spelling_and_reserved_chords(self) -> None:
        spec = GbnfSpec(
            mode=ExecutionMode.SMART_ASSIST,
            platform="windows",
            allow_key=True,
        )
        grammar = compile_gbnf(spec)
        validate_gbnf_grammar(grammar)
        matcher = _gbnf_to_regex(grammar)

        valid_chords = (
            "enter",
            "tab",
            "escape",
            "space",
            "backspace",
            "delete",
            "insert",
            "home",
            "end",
            "pageup",
            "pagedown",
            "up",
            "down",
            "left",
            "right",
            "a",
            "l",
            "y",
            "z",
            "0",
            "9",
            "f1",
            "f4",
            "f12",
            "ctrl+s",
            "ctrl+c",
            "ctrl+v",
            "ctrl+y",
            "ctrl+l",
            "ctrl+f4",
            "ctrl+delete",
            "ctrl+backspace",
            "ctrl+space",
            "ctrl+shift+t",
            "ctrl+shift+l",
            "ctrl+shift+f4",
            "alt+tab",
            "alt+left",
            "alt+delete",
            "alt+backspace",
            "alt+shift+tab",
            "shift+tab",
            "shift+space",
            "shift+f4",
            "shift+win+s",
            "win+d",
            "win+e",
            "win+delete",
            "ctrl+win+right",
            "ctrl+alt+l",
            "ctrl+alt+space",
            "ctrl+alt+shift+l",
            "ctrl+alt+win+space",
            "ctrl+alt+shift+win+a",
        )
        for chord in valid_chords:
            with self.subTest(valid_chord=chord):
                self.assertIsNotNone(matcher.match(f"key {chord}\n"))

        reserved_chords = (
            "ctrl+alt+backspace",
            "ctrl+shift+space",
            "ctrl+alt+y",
            "ctrl+shift+delete",
            "shift+delete",
            "ctrl+alt+delete",
            "win+l",
            "alt+f4",
            # Modifier supersets of reserved chords are also structurally excluded.
            "ctrl+alt+shift+backspace",
            "ctrl+alt+win+backspace",
            "ctrl+alt+shift+space",
            "ctrl+shift+win+space",
            "ctrl+alt+shift+y",
            "ctrl+alt+win+y",
            "ctrl+alt+shift+delete",
            "alt+shift+delete",
            "shift+win+delete",
            "ctrl+win+l",
            "alt+win+l",
            "shift+win+l",
            "ctrl+alt+f4",
            "alt+shift+f4",
            "alt+win+f4",
            "ctrl+alt+shift+win+delete",
        )
        for chord in reserved_chords:
            with self.subTest(reserved_chord=chord):
                self.assertIsNone(matcher.match(f"key {chord}\n"))

        malformed_chords = (
            "del",
            "ctrl+del",
            "shift+del",
            "esc",
            "ctrl",
            "ctrl+alt",
            "ctrl+ctrl+a",
            "alt+alt+tab",
            "alt+ctrl+s",
            "shift+ctrl+t",
            "shift+alt+tab",
            "win+shift+s",
            "win+ctrl+d",
            "CTRL+S",
            "back",
            "recents",
        )
        for chord in malformed_chords:
            with self.subTest(malformed_chord=chord):
                self.assertIsNone(matcher.match(f"key {chord}\n"))

    def test_android_keys_swipe_and_fs_exclusion(self) -> None:
        spec = GbnfSpec(
            mode=ExecutionMode.SCOPED_AUTO,
            platform="android",
            vision_enabled=True,
            fs_enabled=True,
            allow_key=True,
            allow_zoom=True,
        )
        grammar = compile_gbnf(spec)
        validate_gbnf_grammar(grammar)
        rules = _extract_rules(grammar)

        self.assertIn("swipe", rules)
        self.assertIn("key", rules)
        self.assertIn("android-key", rules)
        self.assertNotIn("fs", rules)
        self.assertNotIn("win-key-combo", rules)

        matcher = _gbnf_to_regex(grammar)
        for valid in (
            "key back\n",
            "key home\n",
            "key recents\n",
            "swipe 800 500 200 500\n",
            "swipe 0 1000 1000 0\n",
            "zoom 500 500\n",
        ):
            with self.subTest(valid=valid):
                self.assertIsNotNone(matcher.match(valid))

        for invalid in (
            "key ctrl+s\n",
            "key enter\n",
            "swipe 1001 500 200 500\n",
            "swipe 01 500 200 500\n",
            'fs list {"path":"."}\n',
        ):
            with self.subTest(invalid=invalid):
                self.assertIsNone(matcher.match(invalid))

        # Android without vision omits swipe and zoom.
        no_vision = compile_gbnf(
            GbnfSpec(
                mode=ExecutionMode.SCOPED_AUTO,
                platform="android",
                vision_enabled=False,
                allow_zoom=True,
            )
        )
        validate_gbnf_grammar(no_vision)
        no_vision_rules = _extract_rules(no_vision)
        self.assertNotIn("swipe", no_vision_rules)
        self.assertNotIn("zoom", no_vision_rules)

    def test_fs_strict_json_schemas_and_mode_gating(self) -> None:
        spec = GbnfSpec(
            mode=ExecutionMode.SCOPED_AUTO,
            platform="windows",
            fs_enabled=True,
        )
        grammar = compile_gbnf(spec)
        validate_gbnf_grammar(grammar)
        matcher = _gbnf_to_regex(grammar)

        valid_fs = (
            'fs list {"path":"C:\\\\Users\\\\demo"}\n',
            'fs list {"path":"docs/reports","pattern":"*.md"}\n',
            'fs move {"src":"a.txt","dst":"b.txt"}\n',
            'fs copy {"src":"a.txt","dst":"b.txt"}\n',
            'fs rename {"src":"old.txt","dst":"new.txt"}\n',
            'fs trash {"path":"temp.log"}\n',
            'fs write {"path":"notes.txt","content":""}\n',
            'fs write {"path":"notes.txt","content":"line 1\\nline 2 | \\"ok\\""}\n',
        )
        for cmd in valid_fs:
            with self.subTest(valid_fs=cmd):
                self.assertIsNotNone(matcher.match(cmd))
                _, _, payload = cmd.strip().split(" ", 2)
                parsed = json.loads(payload)
                self.assertIsInstance(parsed, dict)
                self.assertTrue(all(isinstance(v, str) for v in parsed.values()))

        invalid_fs = (
            'fs list {}\n',
            'fs list {"path":""}\n',
            'fs list {"path":"a","path":"b"}\n',
            'fs list {"path":"a","extra":"x"}\n',
            'fs list {"pattern":"*.txt","path":"a"}\n',
            'fs move {"src":"a"}\n',
            'fs move {"src":"a","dst":"b","overwrite":"true"}\n',
            'fs copy {"src":"a","dst":123}\n',
            'fs trash {"path":"C:\\Users\\a"}\n',
            'fs write {"path":"a.txt"}\n',
            'fs delete {"path":"a.txt"}\n',
            'fs shell {"cmd":"dir"}\n',
            'fs trash {"path":"D:/work/foo\u2028bar.txt"}\n',
            'fs trash {"path":"D:/work/foo\u2029bar.txt"}\n',
            'fs trash {"path":"D:/work/foo\u200bbar.txt"}\n',
            'fs write {"path":"a.txt","content":"line\u2028break"}\n',
            'fs write {"path":"a.txt","content":"zero\u200bwidth"}\n',
        )
        for cmd in invalid_fs:
            with self.subTest(invalid_fs=cmd):
                self.assertIsNone(matcher.match(cmd))

        # fs MUST be omitted in SMART_ASSIST and GUIDE even when fs_enabled=True.
        for non_scoped_mode in (ExecutionMode.GUIDE, ExecutionMode.SMART_ASSIST):
            g = compile_gbnf(
                GbnfSpec(mode=non_scoped_mode, platform="windows", fs_enabled=True)
            )
            validate_gbnf_grammar(g)
            self.assertNotIn("fs", _extract_rules(g))

    def test_open_rule_gating_and_token_constraints(self) -> None:
        grammar = compile_gbnf(
            GbnfSpec(mode=ExecutionMode.SMART_ASSIST, allow_open=True)
        )
        validate_gbnf_grammar(grammar)
        matcher = _gbnf_to_regex(grammar)

        self.assertIsNotNone(matcher.match("open notepad\n"))
        self.assertIsNotNone(matcher.match("open https://example.com:8443/docs?a=1#top\n"))
        self.assertIsNone(matcher.match("open notepad extra_arg\n"))
        self.assertIsNone(matcher.match("open C:\\Windows\\cmd.exe\n"))
        self.assertIsNone(matcher.match("open \n"))
        for bad_target in (
            "note\u2028pad",
            "note\u2029pad",
            "note\u200bpad",
            "note\u00a0pad",
            "note\ufeffpad",
        ):
            with self.subTest(bad_target=bad_target):
                self.assertIsNone(matcher.match(f"open {bad_target}\n"))

    def test_full_presence_combination_sweep_all_valid(self) -> None:
        # Sweeps mode (3) x platform (2) x vision (2) x 5 valid uia/edit/scroll
        # patterns x ocr (2) x fs (2) x recall (2) x zoom (2) = 960 combinations,
        # plus open/type/key toggles. Every grammar MUST pass validate_gbnf_grammar.
        uia_patterns: tuple[
            tuple[frozenset[str], frozenset[str], frozenset[str]], ...
        ] = (
            (frozenset(), frozenset(), frozenset()),
            (frozenset({"#1"}), frozenset(), frozenset()),
            (frozenset({"#1", "#2"}), frozenset({"#2"}), frozenset()),
            (frozenset({"#1", "#3"}), frozenset(), frozenset({"#3"})),
            (frozenset({"#1", "#2", "#3"}), frozenset({"#2"}), frozenset({"#3"})),
        )
        ocr_options: tuple[frozenset[str], ...] = (frozenset(), frozenset({"@1", "@17"}))
        recall_options: tuple[frozenset[int], ...] = (frozenset(), frozenset({1, 5}))

        checked = 0
        max_bytes = 0
        for (
            mode,
            platform,
            vision_enabled,
            (uia_refs, editable_refs, scrollable_refs),
            ocr_refs,
            fs_enabled,
            recall_steps,
            allow_zoom,
        ) in itertools.product(
            ExecutionMode,
            ("windows", "android"),
            (False, True),
            uia_patterns,
            ocr_options,
            (False, True),
            recall_options,
            (False, True),
        ):
            spec = GbnfSpec(
                mode=mode,
                platform=platform,
                vision_enabled=vision_enabled,
                fs_enabled=fs_enabled,
                allow_zoom=allow_zoom,
                allow_open=fs_enabled,
                allow_type=bool(editable_refs),
                allow_key=bool(recall_steps),
                uia_refs=uia_refs,
                ocr_refs=ocr_refs,
                editable_refs=editable_refs,
                scrollable_refs=scrollable_refs,
                recall_steps=recall_steps,
            )
            grammar = compile_gbnf(spec)
            validate_gbnf_grammar(grammar)
            checked += 1
            max_bytes = max(max_bytes, len(grammar.encode("utf-8")))

            rules = _extract_rules(grammar)
            if mode is ExecutionMode.GUIDE:
                for forbidden in (
                    "click",
                    "hover",
                    "type",
                    "set",
                    "key",
                    "scroll",
                    "swipe",
                    "open",
                    "fs",
                    "recall",
                    "fill",
                ):
                    self.assertNotIn(forbidden, rules)
            else:
                self.assertNotIn("mark", rules)
                self.assertNotIn("fill", rules)

        self.assertEqual(checked, 960)
        self.assertGreater(max_bytes, 0)

        # Populated max-capacity sweep: all 80 UIA + 100 OCR + 80 editable +
        # 80 scrollable + 30 recall steps + all capabilities enabled.
        max_uia = frozenset(f"#{i}" for i in range(1, MAX_UIA_NODES + 1))
        max_ocr = frozenset(f"@{i}" for i in range(1, MAX_OCR_NODES + 1))
        max_recall = frozenset(range(1, 31))
        max_spec = GbnfSpec(
            mode=ExecutionMode.SCOPED_AUTO,
            platform="windows",
            vision_enabled=True,
            fs_enabled=True,
            allow_zoom=True,
            allow_open=True,
            allow_type=True,
            allow_key=True,
            uia_refs=max_uia,
            ocr_refs=max_ocr,
            editable_refs=max_uia,
            scrollable_refs=max_uia,
            recall_steps=max_recall,
        )
        max_grammar = compile_gbnf(max_spec)
        validate_gbnf_grammar(max_grammar)
        self.assertLessEqual(len(max_grammar.encode("utf-8")), 8192)

    def test_from_observation_fail_closed_and_filtering(self) -> None:
        obs = _bundle(
            (
                _node("#1", "uia", role="Button", supports_invoke=True),
                _node(
                    "#2",
                    "uia",
                    role="Edit",
                    supports_set_value=True,
                    is_password=False,
                    is_enabled=True,
                ),
                # Password field MUST be excluded from editable_refs.
                _node(
                    "#3",
                    "uia",
                    role="Edit",
                    supports_set_value=True,
                    is_password=True,
                    is_enabled=True,
                ),
                # Unknown is_password=None MUST fail closed (excluded from editable_refs).
                _node(
                    "#4",
                    "uia",
                    role="Edit",
                    supports_set_value=True,
                    is_password=None,
                    is_enabled=True,
                ),
                # Disabled edit/scroll controls MUST be excluded.
                _node(
                    "#5",
                    "uia",
                    role="Edit",
                    supports_set_value=True,
                    is_password=False,
                    is_enabled=False,
                    is_scrollable=True,
                ),
                # Scrollable enabled (and is_enabled=None) UIA nodes included.
                _node("#6", "uia", role="Pane", is_scrollable=True, is_enabled=None),
                # OCR nodes never become editable/scrollable, and require vision_enabled.
                _node(
                    "@1",
                    "ocr",
                    role="Text",
                    is_password=False,
                    supports_set_value=True,
                    is_scrollable=True,
                ),
                _node("@17", "ocr", role="Text"),
            )
        )

        spec_no_vision = GbnfSpec.from_observation(
            obs, mode=ExecutionMode.SMART_ASSIST, vision_enabled=False
        )
        self.assertEqual(spec_no_vision.uia_refs, frozenset({"#1", "#2", "#3", "#4", "#5", "#6"}))
        self.assertEqual(spec_no_vision.ocr_refs, frozenset())
        self.assertEqual(spec_no_vision.editable_refs, frozenset({"#2"}))
        self.assertEqual(spec_no_vision.scrollable_refs, frozenset({"#6"}))

        spec_vision = GbnfSpec.from_observation(
            obs, mode=ExecutionMode.SMART_ASSIST, vision_enabled=True
        )
        self.assertEqual(spec_vision.ocr_refs, frozenset({"@1", "@17"}))
        self.assertEqual(spec_vision.editable_refs, frozenset({"#2"}))
        self.assertEqual(spec_vision.scrollable_refs, frozenset({"#6"}))

    def test_invalid_gbnf_spec_inputs_rejected(self) -> None:
        spec = GbnfSpec(mode=ExecutionMode.GUIDE)
        with self.assertRaises(FrozenInstanceError):
            spec.platform = "android"  # type: ignore[misc]

        with self.assertRaises(TypeError):
            GbnfSpec(mode="GUIDE")  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            GbnfSpec(mode="UNKNOWN")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            GbnfSpec(mode=ExecutionMode.GUIDE, platform="linux")
        with self.assertRaises(ValueError):
            GbnfSpec(mode=ExecutionMode.GUIDE, platform="Windows")
        with self.assertRaises(ValueError):
            GbnfSpec(mode=ExecutionMode.GUIDE, vision_enabled=1)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            GbnfSpec(mode=ExecutionMode.GUIDE, fs_enabled=0)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            GbnfSpec(mode=ExecutionMode.GUIDE, allow_zoom="yes")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            GbnfSpec(mode=ExecutionMode.GUIDE, allow_open=1)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            GbnfSpec(mode=ExecutionMode.GUIDE, allow_type=1)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            GbnfSpec(mode=ExecutionMode.GUIDE, allow_key=1)  # type: ignore[arg-type]

        for bad_uia in ("#0", "#81", "#01", "@1", "#1 ", "#1\n", "#١", "1", ""):
            with self.subTest(bad_uia=bad_uia), self.assertRaises(ValueError):
                GbnfSpec(mode=ExecutionMode.GUIDE, uia_refs=frozenset({bad_uia}))

        for bad_ocr in ("@0", "@101", "@01", "#1", "@1 ", "@١", ""):
            with self.subTest(bad_ocr=bad_ocr), self.assertRaises(ValueError):
                GbnfSpec(mode=ExecutionMode.GUIDE, ocr_refs=frozenset({bad_ocr}))

        # editable_refs and scrollable_refs must be subsets of uia_refs.
        with self.assertRaises(ValueError):
            GbnfSpec(
                mode=ExecutionMode.SMART_ASSIST,
                uia_refs=frozenset({"#1"}),
                editable_refs=frozenset({"#2"}),
            )
        with self.assertRaises(ValueError):
            GbnfSpec(
                mode=ExecutionMode.SMART_ASSIST,
                uia_refs=frozenset({"#1"}),
                scrollable_refs=frozenset({"#3"}),
            )
        # Non-frozenset containers rejected.
        with self.assertRaises(ValueError):
            GbnfSpec(mode=ExecutionMode.GUIDE, uia_refs={"#1"})  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            GbnfSpec(mode=ExecutionMode.GUIDE, recall_steps=[1])  # type: ignore[arg-type]

        # Invalid recall steps (including bools, out of 1..30).
        for bad_step in (0, -1, 31, True, False, "1"):
            with self.subTest(bad_step=bad_step), self.assertRaises(ValueError):
                GbnfSpec(
                    mode=ExecutionMode.SMART_ASSIST,
                    recall_steps=frozenset({bad_step}),  # type: ignore[arg-type]
                )

        # Invalid non-ObservationBundle / non-GbnfSpec arguments.
        with self.assertRaises(TypeError):
            GbnfSpec.from_observation("not-obs", mode=ExecutionMode.GUIDE)  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            compile_gbnf("not-spec")  # type: ignore[arg-type]

    def test_validate_gbnf_grammar_rejects_malformed_grammars(self) -> None:
        invalid_grammars = (
            "",
            "   \n# comment only\n",
            'a ::= "x"\n',  # missing root
            'root ::= "x"\nroot ::= "y"\n',  # duplicate rule
            'root ::= missing-rule\n',  # undefined nonterminal
            'root ::= "x"\norphan ::= "y"\n',  # unreachable rule
            'root ::= "x" |\n',  # trailing empty alternative
            'root ::= | "x"\n',  # leading empty alternative
            'root ::= "x" | | "y"\n',  # middle empty alternative
            'root ::= ()\n',  # empty group
            'root ::= ("x" | )\n',  # empty alt in group
            'root ::= ("x"\n',  # unclosed paren
            'root ::= "x")\n',  # unmatched rparen
            'root ::= ""\n',  # empty literal
            'root ::= "unterminated\n',  # unterminated string
            r'root ::= "\z"' + "\n",  # invalid escape
            'root ::= []\n',  # empty char class
            'root ::= [^]\n',  # empty negated char class
            'root ::= [z-a]\n',  # inverted range
            'root ::= [a-z\n',  # unterminated char class
            'root ::= "a"{5,2}\n',  # invalid quantifier bounds
            'root ::= "a"{0}\n',  # zero max quantifier
            'root ::= "a"**\n',  # chained quantifier
            'not a valid rule line\n',  # missing ::=
            '123 ::= "a"\n',  # invalid rule name
            'root ::= \n',  # empty body
            'root ::= loop\nloop ::= loop\n',  # non-productive cycle
            'root ::= (dead | ok)\ndead ::= dead\nok ::= "x"\n',  # dead branch rule
            'root ::= a ::= "x"\n',  # duplicate ::= on one line
            # P1 #7: excessive quantifier digit length & deep nesting must raise
            # GbnfValidationError, never raw ValueError or RecursionError.
            'root ::= "a"{' + "1" + "0" * 5000 + "}\n",
            'root ::= "a"{1,' + "1" + "0" * 5000 + "}\n",
            "root ::= " + "(" * 2000 + '"a"' + ")" * 2000 + "\n",
            "root ::= " + "(" * (MAX_GROUP_DEPTH + 1) + '"a"' + ")" * (MAX_GROUP_DEPTH + 1) + "\n",
            # P2 #1: surrogate escapes and raw lone surrogates rejected.
            r'root ::= "\ud800"' + "\n",
            r'root ::= "\udfff"' + "\n",
            r'root ::= "\U0000d800"' + "\n",
            r"root ::= [\ud800-\udfff]" + "\n",
            'root ::= "\ud800"\n',
        )
        for bad in invalid_grammars:
            with self.subTest(bad=bad[:60]), self.assertRaises(GbnfValidationError):
                validate_gbnf_grammar(bad)

        with self.assertRaises(GbnfValidationError):
            validate_gbnf_grammar(123)  # type: ignore[arg-type]

        # Grouping right at MAX_GROUP_DEPTH is accepted.
        validate_gbnf_grammar(
            "root ::= " + "(" * MAX_GROUP_DEPTH + '"a"' + ")" * MAX_GROUP_DEPTH + "\n"
        )

        # Valid recursive grammars and comments are accepted.
        validate_gbnf_grammar(
            '# header comment\nroot ::= items # trailing\nitems ::= "a" | "a" "," items\n'
        )


if __name__ == "__main__":
    unittest.main()
