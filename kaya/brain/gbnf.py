"""Dynamic per-step GBNF grammar compiler and structural validator for KAYA.

Implements docs/06 §3 and docs/11 §4.3:
- Compiles exact sparse per-observation UIA/OCR/editable/scrollable IDs and
  mode/platform/capability gates into a llama.cpp-compatible GBNF grammar.
- Omits ineligible rules and their root alternatives together so every emitted
  grammar has zero dangling nonterminals and zero unreachable rules.
- Enforces Guide isolation, dedicated pipe-free mark labels, Windows key
  modifier ordering and structural reserved-chord exclusion, strict per-verb
  scoped filesystem JSON schemas, and bounded wait/recall ranges.

Stdlib-only plus kaya.core.schemas; free of native, UI, device, network, and
model imports.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from kaya.core.schemas import (
    MAX_OCR_NODES,
    MAX_UIA_NODES,
    ExecutionMode,
    ObservationBundle,
)

VALID_PLATFORMS: frozenset[str] = frozenset({"windows", "android"})
MIN_WAIT_MS: int = 100
MAX_WAIT_MS: int = 2000
MIN_RECALL_STEP: int = 1
MAX_RECALL_STEP: int = 30
MAX_TEXT_CODEPOINTS: int = 400
MAX_GROUP_DEPTH: int = 64
MAX_QUANTIFIER_DIGITS: int = 6

_SAFE_TEXT_RHS: str = (
    r"[^\x00-\x1f\x7f-\x9f\u2028-\u2029\u202a-\u202e\u2066-\u2069]{1,400}"
)
_SPOOFING_AND_LINE_EXCLUDED: str = (
    r"\u00ad\u061c\u200b\u200e\u200f\u2028-\u2029\u202a-\u202e\u2066-\u2069\ufeff"
)
_MARK_LABEL_EXCLUDED: str = rf"\x7c\x7f-\x9f{_SPOOFING_AND_LINE_EXCLUDED}"
_MARK_LABEL_RHS: str = (
    rf"[^\x00-\x20{_MARK_LABEL_EXCLUDED}] [^\x00-\x1f{_MARK_LABEL_EXCLUDED}]{{0,399}}"
)
_OPEN_TARGET_RHS: str = (
    rf"[^\x00-\x20\x5c\x7f-\x9f\u00a0{_SPOOFING_AND_LINE_EXCLUDED}]{{1,400}}"
)
_JSON_CHAR_EXCLUDED: str = rf'"\\\x00-\x1f\x7f-\x9f{_SPOOFING_AND_LINE_EXCLUDED}'
_COORD_RHS: str = '"1000" | [1-9] [0-9]? [0-9]? | "0"'
_COORD_LT_MAX_RHS: str = '"0" | [1-9] [0-9]? [0-9]?'
_COORD_GT_MIN_RHS: str = '"1000" | [1-9] [0-9]? [0-9]?'
_WAIT_MS_RHS: str = '"2000" | "1" [0-9] [0-9] [0-9] | [1-9] [0-9] [0-9]'
_SCROLL_STEPS_RHS: str = '"-"? ([1-9] | "10")'
_CLICK_BUTTON_RHS: str = '"left" | "right" | "double"'
_ANDROID_KEY_RHS: str = '"back" | "home" | "recents"'

# Windows key grammar:
# - Modifiers are strictly ordered: ctrl, alt, shift, win (no duplicates, no bare modifiers).
# - "delete" is spelled in full (never "del").
# - Structurally excludes all 8 reserved chords AND their modifier supersets:
#   ctrl+alt+backspace, ctrl+shift+space, ctrl+alt+y, ctrl+shift+delete,
#   shift+delete, ctrl+alt+delete, win+l, alt+f4.
_WIN_KEY_RULES: tuple[tuple[str, str], ...] = (
    ("key", '"key " win-key-combo'),
    (
        "win-key-combo",
        (
            '("ctrl+"? win-key-any)'
            ' | ("alt+" win-key-no-f4)'
            ' | ("shift+" win-key-no-del)'
            ' | ("ctrl+"? "win+" win-key-no-l)'
            ' | ("ctrl+alt+" win-key-ctrl-alt)'
            ' | ("ctrl+shift+" win-key-ctrl-shift)'
            ' | ("alt+shift+" win-key-alt-shift)'
            ' | ("alt+win+" win-key-alt-win)'
            ' | ("shift+win+" win-key-shift-win)'
            ' | ("ctrl+alt+shift+" (win-key-base | "l"))'
            ' | ("ctrl+alt+win+" (win-key-base | "space"))'
            ' | ("ctrl+shift+win+" (win-key-base | "backspace" | "y" | "f4"))'
            ' | ("alt+shift+win+" (win-key-base | "backspace" | "space" | "y"))'
            ' | ("ctrl+alt+shift+win+" win-key-base)'
        ),
    ),
    (
        "win-key-base",
        (
            '[a-km-xz0-9] | "f1" | "f2" | "f3" | "f5" | "f6" | "f7" | "f8" | "f9"'
            ' | "f10" | "f11" | "f12" | "enter" | "tab" | "escape" | "insert"'
            ' | "home" | "end" | "pageup" | "pagedown" | "up" | "down" | "left" | "right"'
        ),
    ),
    ("win-key-any", 'win-key-base | "backspace" | "space" | "delete" | "y" | "l" | "f4"'),
    ("win-key-no-f4", 'win-key-base | "backspace" | "space" | "delete" | "y" | "l"'),
    ("win-key-no-del", 'win-key-base | "backspace" | "space" | "y" | "l" | "f4"'),
    ("win-key-no-l", 'win-key-base | "backspace" | "space" | "delete" | "y" | "f4"'),
    ("win-key-ctrl-alt", 'win-key-base | "space" | "l"'),
    ("win-key-ctrl-shift", 'win-key-base | "backspace" | "y" | "l" | "f4"'),
    ("win-key-alt-shift", 'win-key-base | "backspace" | "space" | "y" | "l"'),
    ("win-key-alt-win", 'win-key-base | "backspace" | "space" | "delete" | "y"'),
    ("win-key-shift-win", 'win-key-base | "backspace" | "space" | "y" | "f4"'),
)

# Strict per-verb scoped filesystem JSON schemas (docs/06 §3).
# Compact canonical key order structurally prevents duplicate keys, extra keys,
# missing required fields, non-string values, and overwrite/shell flags.
_FS_RULES: tuple[tuple[str, str], ...] = (
    ("fs", '"fs " (fs-list | fs-move | fs-copy | fs-rename | fs-trash | fs-write)'),
    (
        "fs-list",
        r'"list {\"path\":" json-path-string (",\"pattern\":" json-path-string)? "}"',
    ),
    (
        "fs-move",
        r'"move {\"src\":" json-path-string ",\"dst\":" json-path-string "}"',
    ),
    (
        "fs-copy",
        r'"copy {\"src\":" json-path-string ",\"dst\":" json-path-string "}"',
    ),
    (
        "fs-rename",
        r'"rename {\"src\":" json-path-string ",\"dst\":" json-path-string "}"',
    ),
    ("fs-trash", r'"trash {\"path\":" json-path-string "}"'),
    (
        "fs-write",
        r'"write {\"path\":" json-path-string ",\"content\":" json-content-string "}"',
    ),
    ("json-path-string", r'"\"" json-path-char{1,400} "\""'),
    ("json-path-char", rf'[^{_JSON_CHAR_EXCLUDED}] | "\\\\"'),
    ("json-content-string", r'"\"" json-content-char{0,400} "\""'),
    ("json-content-char", rf'[^{_JSON_CHAR_EXCLUDED}] | "\\" ["\\/nrt]'),
)

_HEX_DIGITS: frozenset[str] = frozenset("0123456789abcdefABCDEF")
_SIMPLE_STRING_ESCAPES: frozenset[str] = frozenset({'n', 'r', 't', '"', '\\'})
_SIMPLE_CLASS_ESCAPES: frozenset[str] = frozenset({'n', 'r', 't', '"', '\\', '[', ']', '-'})


class GbnfValidationError(ValueError):
    """Raised when a GBNF grammar fails structural or syntactic validation."""


def _require_bool(value: object, name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{name} must be a bool (got {type(value).__name__})")
    return value


def _validate_canonical_ref(ref: object, *, prefix: str, limit: int, field_name: str) -> int:
    if type(ref) is not str:
        raise ValueError(f"{field_name} entries must be str (got {type(ref).__name__})")
    if not ref.startswith(prefix):
        raise ValueError(f"{field_name} entry {ref!r} must start with {prefix!r}")
    digits = ref[1:]
    if not digits or not digits.isascii() or not digits.isdigit() or digits.startswith("0"):
        raise ValueError(
            f"{field_name} entry {ref!r} must have a canonical positive ASCII integer index"
        )
    index = int(digits)
    if not 1 <= index <= limit:
        raise ValueError(
            f"{field_name} entry {ref!r} index {index} out of range 1..{limit}"
        )
    return index


def _validate_ref_set(
    refs: object, *, prefix: str, limit: int, field_name: str
) -> frozenset[str]:
    if type(refs) is not frozenset:
        raise ValueError(f"{field_name} must be a frozenset[str] (got {type(refs).__name__})")
    for item in refs:
        _validate_canonical_ref(item, prefix=prefix, limit=limit, field_name=field_name)
    return refs


def _validate_recall_steps(steps: object) -> frozenset[int]:
    if type(steps) is not frozenset:
        raise ValueError(f"recall_steps must be a frozenset[int] (got {type(steps).__name__})")
    for step in steps:
        if type(step) is not int:
            raise ValueError(
                f"recall_steps entries must be int (got {type(step).__name__})"
            )
        if not MIN_RECALL_STEP <= step <= MAX_RECALL_STEP:
            raise ValueError(
                f"recall_steps entry {step} out of range {MIN_RECALL_STEP}..{MAX_RECALL_STEP}"
            )
    return steps


def _sort_refs(refs: frozenset[str]) -> list[str]:
    return sorted(refs, key=lambda ref: int(ref[1:]))


def _quote_alternation(items: Sequence[str]) -> str:
    return " | ".join(f'"{item}"' for item in items)


@dataclass(frozen=True, slots=True)
class GbnfSpec:
    """Validated per-step capability and target specification for GBNF compilation."""

    mode: ExecutionMode
    platform: str = "windows"
    vision_enabled: bool = False
    fs_enabled: bool = False
    allow_zoom: bool = False
    allow_open: bool = False
    allow_type: bool = False
    allow_key: bool = False
    uia_refs: frozenset[str] = frozenset()
    ocr_refs: frozenset[str] = frozenset()
    editable_refs: frozenset[str] = frozenset()
    scrollable_refs: frozenset[str] = frozenset()
    recall_steps: frozenset[int] = frozenset()

    def __post_init__(self) -> None:
        if not isinstance(self.mode, ExecutionMode):
            raise TypeError(f"mode must be an ExecutionMode (got {self.mode!r})")
        if type(self.platform) is not str or self.platform not in VALID_PLATFORMS:
            raise ValueError(
                f"platform must be one of {sorted(VALID_PLATFORMS)} (got {self.platform!r})"
            )
        _require_bool(self.vision_enabled, "vision_enabled")
        _require_bool(self.fs_enabled, "fs_enabled")
        _require_bool(self.allow_zoom, "allow_zoom")
        _require_bool(self.allow_open, "allow_open")
        _require_bool(self.allow_type, "allow_type")
        _require_bool(self.allow_key, "allow_key")

        uia = _validate_ref_set(
            self.uia_refs, prefix="#", limit=MAX_UIA_NODES, field_name="uia_refs"
        )
        _validate_ref_set(
            self.ocr_refs, prefix="@", limit=MAX_OCR_NODES, field_name="ocr_refs"
        )
        editable = _validate_ref_set(
            self.editable_refs, prefix="#", limit=MAX_UIA_NODES, field_name="editable_refs"
        )
        scrollable = _validate_ref_set(
            self.scrollable_refs,
            prefix="#",
            limit=MAX_UIA_NODES,
            field_name="scrollable_refs",
        )
        if not editable.issubset(uia):
            missing = sorted(editable - uia, key=lambda ref: int(ref[1:]))
            raise ValueError(f"editable_refs must be a subset of uia_refs (missing: {missing})")
        if not scrollable.issubset(uia):
            missing = sorted(scrollable - uia, key=lambda ref: int(ref[1:]))
            raise ValueError(
                f"scrollable_refs must be a subset of uia_refs (missing: {missing})"
            )
        _validate_recall_steps(self.recall_steps)

    @classmethod
    def from_observation(
        cls,
        obs: ObservationBundle,
        *,
        mode: ExecutionMode,
        platform: str = "windows",
        vision_enabled: bool = False,
        fs_enabled: bool = False,
        allow_zoom: bool = False,
        allow_open: bool = False,
        allow_type: bool = False,
        allow_key: bool = False,
        recall_steps: frozenset[int] = frozenset(),
    ) -> GbnfSpec:
        """Derive a GbnfSpec from a validated ObservationBundle.

        - Extracts exact sparse UIA refs (`#1..#80`).
        - Extracts OCR refs (`@1..@100`) only when `vision_enabled=True`.
        - Extracts `editable_refs` fail-closed from UIA nodes with
          `supports_set_value=True`, `is_password is False`, and
          `is_enabled is not False`.
        - Extracts `scrollable_refs` from UIA nodes with `is_scrollable=True`
          and `is_enabled is not False`.
        """
        if not isinstance(obs, ObservationBundle):
            raise TypeError(f"obs must be an ObservationBundle (got {type(obs).__name__})")
        _require_bool(vision_enabled, "vision_enabled")

        uia_refs: set[str] = set()
        ocr_refs: set[str] = set()
        editable_refs: set[str] = set()
        scrollable_refs: set[str] = set()

        for node in obs.nodes:
            if node.source == "uia":
                uia_refs.add(node.ref)
                if (
                    node.supports_set_value
                    and node.is_password is False
                    and node.is_enabled is not False
                ):
                    editable_refs.add(node.ref)
                if node.is_scrollable and node.is_enabled is not False:
                    scrollable_refs.add(node.ref)
            elif node.source == "ocr" and vision_enabled:
                ocr_refs.add(node.ref)

        return cls(
            mode=mode,
            platform=platform,
            vision_enabled=vision_enabled,
            fs_enabled=fs_enabled,
            allow_zoom=allow_zoom,
            allow_open=allow_open,
            allow_type=allow_type,
            allow_key=allow_key,
            uia_refs=frozenset(uia_refs),
            ocr_refs=frozenset(ocr_refs),
            editable_refs=frozenset(editable_refs),
            scrollable_refs=frozenset(scrollable_refs),
            recall_steps=recall_steps,
        )


def compile_gbnf(spec: GbnfSpec) -> str:
    """Compile a dynamic per-step GBNF grammar from a validated GbnfSpec."""
    if not isinstance(spec, GbnfSpec):
        raise TypeError(f"spec must be a GbnfSpec (got {type(spec).__name__})")

    root_alts: list[str] = []
    rules: list[tuple[str, str]] = []
    need_uia_ref = False
    need_ocr_ref = False
    need_coord_pair = False
    need_mark_rect = False

    if spec.mode is ExecutionMode.GUIDE:
        # Guide mode is strictly observer-only: mark, zoom (if vision+allow_zoom),
        # say, wait, ask, done. Zero actuator, fs, or recall rules are ever emitted.
        mark_targets: list[str] = []
        if spec.uia_refs:
            mark_targets.append("uia-ref")
            need_uia_ref = True
        if spec.vision_enabled and spec.ocr_refs:
            mark_targets.append("ocr-ref")
            need_ocr_ref = True
        if spec.vision_enabled:
            mark_targets.append("mark-rect")
            need_mark_rect = True

        if mark_targets:
            root_alts.append("mark")
            if len(mark_targets) == 1:
                rules.append(("mark", f'"mark " {mark_targets[0]} " " mark-label'))
            else:
                rules.append(("mark", '"mark " mark-target " " mark-label'))
                rules.append(("mark-target", " | ".join(mark_targets)))
            rules.append(("mark-label", _MARK_LABEL_RHS))

        if spec.vision_enabled and spec.allow_zoom:
            root_alts.append("zoom")
            rules.append(("zoom", '"zoom " coord-pair'))
            need_coord_pair = True
    else:
        # Non-Guide modes (SMART_ASSIST, SCOPED_AUTO): never emit mark or fill.
        click_targets: list[str] = []
        if spec.uia_refs:
            click_targets.append("uia-ref")
            need_uia_ref = True
        if spec.vision_enabled and spec.ocr_refs:
            click_targets.append("ocr-ref")
            need_ocr_ref = True
        if spec.vision_enabled:
            click_targets.append("coord-pair")
            need_coord_pair = True

        if click_targets:
            root_alts.append("click")
            if len(click_targets) == 1:
                rules.append(("click", f'"click " {click_targets[0]} (" " click-button)?'))
            else:
                rules.append(("click", '"click " click-target (" " click-button)?'))
                rules.append(("click-target", " | ".join(click_targets)))
            rules.append(("click-button", _CLICK_BUTTON_RHS))

        hover_targets: list[str] = []
        if spec.uia_refs:
            hover_targets.append("uia-ref")
            need_uia_ref = True
        if spec.vision_enabled:
            hover_targets.append("coord-pair")
            need_coord_pair = True

        if hover_targets:
            root_alts.append("hover")
            if len(hover_targets) == 1:
                rules.append(("hover", f'"hover " {hover_targets[0]}'))
            else:
                rules.append(("hover", '"hover " (uia-ref | coord-pair)'))

        if spec.editable_refs:
            root_alts.append("set")
            rules.append(("set", '"set " editable " " safe-text'))
            rules.append(("editable", _quote_alternation(_sort_refs(spec.editable_refs))))

        if spec.allow_type:
            root_alts.append("type")
            rules.append(("type", '"type " safe-text'))

        if spec.scrollable_refs:
            root_alts.append("scroll")
            rules.append(("scroll", '"scroll " scrollable " " scroll-steps'))
            rules.append(("scrollable", _quote_alternation(_sort_refs(spec.scrollable_refs))))
            rules.append(("scroll-steps", _SCROLL_STEPS_RHS))

        if spec.platform == "android" and spec.vision_enabled:
            root_alts.append("swipe")
            rules.append(("swipe", '"swipe " coord-pair " " coord-pair'))
            need_coord_pair = True

        if spec.allow_key:
            root_alts.append("key")
            if spec.platform == "windows":
                rules.extend(_WIN_KEY_RULES)
            else:
                rules.append(("key", '"key " android-key'))
                rules.append(("android-key", _ANDROID_KEY_RHS))

        if spec.allow_open:
            root_alts.append("open")
            rules.append(("open", '"open " open-target'))
            rules.append(("open-target", _OPEN_TARGET_RHS))

        if spec.vision_enabled and spec.allow_zoom:
            root_alts.append("zoom")
            rules.append(("zoom", '"zoom " coord-pair'))
            need_coord_pair = True

        if (
            spec.fs_enabled
            and spec.platform == "windows"
            and spec.mode is ExecutionMode.SCOPED_AUTO
        ):
            root_alts.append("fs")
            rules.extend(_FS_RULES)

        if spec.recall_steps:
            root_alts.append("recall")
            rules.append(("recall", '"recall " recall-step'))
            sorted_steps = [str(step) for step in sorted(spec.recall_steps)]
            rules.append(("recall-step", _quote_alternation(sorted_steps)))

    # Non-effectful replies are always available across all modes.
    root_alts.extend(("say", "wait", "ask", "done"))
    rules.append(("say", '"say " safe-text'))
    rules.append(("wait", '"wait " wait-ms'))
    rules.append(("ask", '"ask " safe-text'))
    rules.append(("done", '"done " safe-text'))

    # Emit shared helper rules ONLY when referenced by an emitted command rule.
    if need_uia_ref:
        rules.append(("uia-ref", _quote_alternation(_sort_refs(spec.uia_refs))))
    if need_ocr_ref:
        rules.append(("ocr-ref", _quote_alternation(_sort_refs(spec.ocr_refs))))
    if need_mark_rect:
        rules.append(
            ("mark-rect", 'coord-lt-max " " coord-lt-max " " coord-gt-min " " coord-gt-min')
        )
        rules.append(("coord-lt-max", _COORD_LT_MAX_RHS))
        rules.append(("coord-gt-min", _COORD_GT_MIN_RHS))
    if need_coord_pair:
        rules.append(("coord-pair", 'coord " " coord'))
        rules.append(("coord", _COORD_RHS))

    rules.append(("wait-ms", _WAIT_MS_RHS))
    rules.append(("safe-text", _SAFE_TEXT_RHS))

    root_rhs = f'({" | ".join(root_alts)}) "\\n"'
    lines = [f"root ::= {root_rhs}"]
    lines.extend(f"{name} ::= {rhs}" for name, rhs in rules)
    return "\n".join(lines) + "\n"


def compile_gbnf_from_observation(
    obs: ObservationBundle,
    *,
    mode: ExecutionMode,
    platform: str = "windows",
    vision_enabled: bool = False,
    fs_enabled: bool = False,
    allow_zoom: bool = False,
    allow_open: bool = False,
    allow_type: bool = False,
    allow_key: bool = False,
    recall_steps: frozenset[int] = frozenset(),
) -> str:
    """Convenience wrapper compiling a GBNF grammar directly from an ObservationBundle."""
    spec = GbnfSpec.from_observation(
        obs,
        mode=mode,
        platform=platform,
        vision_enabled=vision_enabled,
        fs_enabled=fs_enabled,
        allow_zoom=allow_zoom,
        allow_open=allow_open,
        allow_type=allow_type,
        allow_key=allow_key,
        recall_steps=recall_steps,
    )
    return compile_gbnf(spec)


@dataclass(frozen=True, slots=True)
class _ExprNode:
    """Minimal RHS expression node for exact productivity analysis."""

    kind: str  # "term" | "ref" | "seq" | "alt"
    name: str = ""
    children: tuple[_ExprNode, ...] = ()


_TERM_NODE = _ExprNode(kind="term")


def _is_expr_productive(node: _ExprNode, productive: set[str]) -> bool:
    if node.kind == "term":
        return True
    if node.kind == "ref":
        return node.name in productive
    if node.kind == "seq":
        return all(_is_expr_productive(child, productive) for child in node.children)
    return any(_is_expr_productive(child, productive) for child in node.children)


class _RhsParser:
    """Recursive-descent GBNF RHS parser collecting referenced nonterminals."""

    __slots__ = ("_depth", "_n", "_pos", "_rule_name", "_src", "refs")

    def __init__(self, src: str, rule_name: str) -> None:
        self._src = src
        self._n = len(src)
        self._pos = 0
        self._depth = 0
        self._rule_name = rule_name
        self.refs: set[str] = set()

    def _error(self, message: str) -> GbnfValidationError:
        return GbnfValidationError(
            f"Rule {self._rule_name!r} at col {self._pos + 1}: {message}"
        )

    def _skip_ws(self) -> None:
        while self._pos < self._n and self._src[self._pos] in (" ", "\t"):
            self._pos += 1

    def _at_end_or_comment(self) -> bool:
        return self._pos >= self._n or self._src[self._pos] == "#"

    def parse(self) -> _ExprNode:
        """Parse the full RHS and return its expression tree."""
        expr = self._parse_expr(stop_at_rparen=False)
        self._skip_ws()
        if not self._at_end_or_comment():
            raise self._error(f"unexpected character {self._src[self._pos]!r}")
        return expr

    def _parse_expr(self, *, stop_at_rparen: bool) -> _ExprNode:
        alts: list[_ExprNode] = [self._parse_seq(stop_at_rparen=stop_at_rparen)]
        while True:
            self._skip_ws()
            if self._pos < self._n and self._src[self._pos] == "|":
                self._pos += 1
                alts.append(self._parse_seq(stop_at_rparen=stop_at_rparen))
            else:
                break
        if len(alts) == 1:
            return alts[0]
        return _ExprNode(kind="alt", children=tuple(alts))

    def _parse_seq(self, *, stop_at_rparen: bool) -> _ExprNode:
        self._skip_ws()
        if self._at_end_or_comment() or self._src[self._pos] == "|":
            raise self._error("empty alternative")
        if stop_at_rparen and self._src[self._pos] == ")":
            raise self._error("empty alternative before ')'")

        items: list[_ExprNode] = []
        while True:
            self._skip_ws()
            if self._at_end_or_comment() or self._src[self._pos] == "|":
                break
            if self._src[self._pos] == ")":
                if stop_at_rparen:
                    break
                raise self._error("unmatched ')'")
            items.append(self._parse_item())
        if not items:
            raise self._error("empty sequence")
        if len(items) == 1:
            return items[0]
        return _ExprNode(kind="seq", children=tuple(items))

    def _parse_item(self) -> _ExprNode:
        node = self._parse_atom()
        optional = self._parse_optional_quantifier()
        # An optional or zero-minimum quantified item (e.g. `?`, `*`, `{0,n}`)
        # does not block productivity of its enclosing sequence.
        return _TERM_NODE if optional else node

    def _parse_atom(self) -> _ExprNode:
        ch = self._src[self._pos]
        if ch == '"':
            self._parse_string_literal()
            return _TERM_NODE
        if ch == "[":
            self._parse_char_class()
            return _TERM_NODE
        if ch == "(":
            self._depth += 1
            if self._depth > MAX_GROUP_DEPTH:
                raise self._error(f"grouping depth exceeds maximum ({MAX_GROUP_DEPTH})")
            self._pos += 1
            inner = self._parse_expr(stop_at_rparen=True)
            self._skip_ws()
            if self._pos >= self._n or self._src[self._pos] != ")":
                raise self._error("unclosed '('")
            self._pos += 1
            self._depth -= 1
            return inner
        if ch.isascii() and ch.isalpha():
            name = self._parse_identifier()
            self.refs.add(name)
            return _ExprNode(kind="ref", name=name)
        raise self._error(f"unexpected token starting with {ch!r}")

    def _parse_identifier(self) -> str:
        start = self._pos
        while self._pos < self._n:
            ch = self._src[self._pos]
            if ch.isascii() and (ch.isalnum() or ch == "-"):
                self._pos += 1
            else:
                break
        return self._src[start : self._pos]

    def _parse_escape(self, *, allowed_simple: frozenset[str]) -> int:
        # Assumes self._src[self._pos] == '\\'
        self._pos += 1
        if self._pos >= self._n:
            raise self._error("unterminated escape sequence")
        esc = self._src[self._pos]
        self._pos += 1
        if esc in allowed_simple:
            if esc == "n":
                return 0x0A
            if esc == "r":
                return 0x0D
            if esc == "t":
                return 0x09
            return ord(esc)
        hex_len = {"x": 2, "u": 4, "U": 8}.get(esc)
        if hex_len is None:
            raise self._error(f"unsupported GBNF escape '\\{esc}'")
        end = self._pos + hex_len
        if end > self._n:
            raise self._error(f"truncated '\\{esc}' escape")
        digits = self._src[self._pos : end]
        if not all(c in _HEX_DIGITS for c in digits):
            raise self._error(f"invalid hex digits {digits!r} in '\\{esc}' escape")
        self._pos = end
        codepoint = int(digits, 16)
        if 0xD800 <= codepoint <= 0xDFFF:
            raise self._error(f"surrogate codepoint is forbidden: 0x{digits}")
        if codepoint > 0x10FFFF:
            raise self._error(f"Unicode codepoint out of range: 0x{digits}")
        return codepoint

    def _parse_string_literal(self) -> None:
        # Assumes self._src[self._pos] == '"'
        self._pos += 1
        char_count = 0
        while self._pos < self._n:
            ch = self._src[self._pos]
            if ch == '"':
                self._pos += 1
                if char_count == 0:
                    raise self._error("empty string literal '\"\"' is forbidden")
                return
            if ch in ("\n", "\r"):
                raise self._error("unterminated string literal before newline")
            if ch == "\\":
                self._parse_escape(allowed_simple=_SIMPLE_STRING_ESCAPES)
            else:
                self._pos += 1
            char_count += 1
        raise self._error("unterminated string literal")

    def _parse_char_class(self) -> None:
        # Assumes self._src[self._pos] == '['
        self._pos += 1
        if self._pos < self._n and self._src[self._pos] == "^":
            self._pos += 1
        item_count = 0
        while self._pos < self._n:
            ch = self._src[self._pos]
            if ch == "]":
                self._pos += 1
                if item_count == 0:
                    raise self._error("empty character class")
                return
            if ch in ("\n", "\r"):
                raise self._error("unterminated character class before newline")
            start_cp = self._parse_class_char()
            item_count += 1
            if (
                self._pos + 1 < self._n
                and self._src[self._pos] == "-"
                and self._src[self._pos + 1] != "]"
            ):
                self._pos += 1
                end_cp = self._parse_class_char()
                if start_cp > end_cp:
                    raise self._error(
                        f"inverted character range 0x{start_cp:x}-0x{end_cp:x}"
                    )
        raise self._error("unterminated character class")

    def _parse_class_char(self) -> int:
        ch = self._src[self._pos]
        if ch == "\\":
            return self._parse_escape(allowed_simple=_SIMPLE_CLASS_ESCAPES)
        self._pos += 1
        return ord(ch)

    def _parse_optional_quantifier(self) -> bool:
        """Parse an optional quantifier; return True if minimum repetition is 0."""
        if self._pos >= self._n:
            return False
        ch = self._src[self._pos]
        if ch in ("*", "?"):
            self._pos += 1
            self._forbid_chained_quantifier()
            return True
        if ch == "+":
            self._pos += 1
            self._forbid_chained_quantifier()
            return False
        if ch == "{":
            self._pos += 1
            low = self._parse_uint("quantifier minimum")
            high: int | None = low
            if self._pos < self._n and self._src[self._pos] == ",":
                self._pos += 1
                if self._pos < self._n and self._src[self._pos] == "}":
                    high = None
                else:
                    high = self._parse_uint("quantifier maximum")
                    if high < low:
                        raise self._error(f"invalid quantifier bounds {{{low},{high}}}")
            if self._pos >= self._n or self._src[self._pos] != "}":
                raise self._error("unclosed '{' quantifier")
            self._pos += 1
            if high == 0:
                raise self._error("zero-max quantifier '{0}' is forbidden")
            self._forbid_chained_quantifier()
            return low == 0
        return False

    def _forbid_chained_quantifier(self) -> None:
        if self._pos < self._n and self._src[self._pos] in ("*", "+", "?", "{"):
            raise self._error(f"chained quantifier {self._src[self._pos]!r}")

    def _parse_uint(self, label: str) -> int:
        start = self._pos
        while (
            self._pos < self._n
            and self._src[self._pos].isascii()
            and self._src[self._pos].isdigit()
        ):
            self._pos += 1
        if self._pos == start:
            raise self._error(f"expected non-negative integer for {label}")
        if self._pos - start > MAX_QUANTIFIER_DIGITS:
            raise self._error(
                f"{label} exceeds maximum digit length ({MAX_QUANTIFIER_DIGITS})"
            )
        return int(self._src[start : self._pos])


def _is_valid_rule_name(name: str) -> bool:
    if not name or not name[0].isascii() or not name[0].isalpha():
        return False
    return all(ch.isascii() and (ch.isalnum() or ch == "-") for ch in name)


def validate_gbnf_grammar(grammar: str) -> None:
    """Validate GBNF syntax and graph invariants.

    Checks:
    - Every non-empty, non-comment line is a well-formed `name ::= rhs` rule.
    - `root` exists.
    - No duplicate rule definitions.
    - No empty alternatives, empty groups, empty literals, or malformed tokens.
    - No undefined nonterminal references.
    - No unreachable rules from `root`.
    - No non-productive infinite-cycle rules.
    """
    if type(grammar) is not str:
        raise GbnfValidationError(f"grammar must be a str (got {type(grammar).__name__})")
    if not grammar.strip():
        raise GbnfValidationError("grammar must not be empty")
    if any(0xD800 <= ord(ch) <= 0xDFFF for ch in grammar):
        raise GbnfValidationError("grammar must not contain surrogate codepoints")

    rules: dict[str, str] = {}
    for lineno, raw_line in enumerate(grammar.splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if "::=" not in raw_line:
            raise GbnfValidationError(
                f"Line {lineno}: expected 'name ::= rhs' rule definition"
            )
        lhs_raw, rhs = raw_line.split("::=", 1)
        name = lhs_raw.strip()
        if not _is_valid_rule_name(name):
            raise GbnfValidationError(f"Line {lineno}: invalid rule name {name!r}")
        if name in rules:
            raise GbnfValidationError(f"Line {lineno}: duplicate rule definition {name!r}")
        if not rhs.strip():
            raise GbnfValidationError(f"Line {lineno}: empty rule body for {name!r}")
        rules[name] = rhs

    if "root" not in rules:
        raise GbnfValidationError("grammar must define a 'root' rule")

    refs_by_rule: dict[str, set[str]] = {}
    expr_by_rule: dict[str, _ExprNode] = {}
    for name, rhs in rules.items():
        parser = _RhsParser(rhs, name)
        expr_by_rule[name] = parser.parse()
        refs_by_rule[name] = parser.refs

    # Verify every referenced nonterminal is defined.
    for name, refs in refs_by_rule.items():
        undefined = sorted(ref for ref in refs if ref not in rules)
        if undefined:
            raise GbnfValidationError(
                f"Rule {name!r} references undefined nonterminal(s): {undefined}"
            )

    # Verify every defined rule is reachable from root.
    reachable: set[str] = {"root"}
    stack: list[str] = ["root"]
    while stack:
        current = stack.pop()
        for target in refs_by_rule[current]:
            if target not in reachable:
                reachable.add(target)
                stack.append(target)

    unreachable = sorted(set(rules) - reachable)
    if unreachable:
        raise GbnfValidationError(f"Unreachable rule(s) from 'root': {unreachable}")

    # Verify every rule is productive (can derive at least one finite terminal string).
    productive: set[str] = set()
    changed = True
    while changed:
        changed = False
        for name, expr in expr_by_rule.items():
            if name in productive:
                continue
            if _is_expr_productive(expr, productive):
                productive.add(name)
                changed = True

    non_productive = sorted(set(rules) - productive)
    if non_productive:
        raise GbnfValidationError(
            f"Non-productive cycle in rule(s): {non_productive}"
        )
