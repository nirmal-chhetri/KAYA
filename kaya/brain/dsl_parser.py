"""Canonical KAYA cross-platform Action DSL parser (System 1 & System 2 post-think).

Implements docs/06 §3 and docs/11 §4.2, §4.3.
Stdlib-only (plus kaya.core.schemas and kaya.safety.sanitizer); free of native, UI,
device, network, model, urllib, and dynamic import dependencies.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType

from kaya.core.schemas import (
    MAX_OCR_NODES,
    MAX_UIA_NODES,
    ExecutionMode,
    ObservationBundle,
)
from kaya.safety.sanitizer import (
    MAX_TEXT_BYTES,
    MAX_TEXT_CODEPOINTS,
    has_spoofing_chars,
    validate_guide_mark_label,
    validate_literal_text_payload,
)

SCHEMA_VERSION: int = 1
VALID_PLATFORMS: frozenset[str] = frozenset({"windows", "android"})
VALID_CLICK_BUTTONS: frozenset[str] = frozenset({"left", "right", "double"})
MIN_COORD: int = 0
MAX_COORD: int = 1000
MIN_SCROLL_STEPS: int = -10
MAX_SCROLL_STEPS: int = 10
MIN_RECALL_STEP: int = 1
MAX_RECALL_STEP: int = 30
MIN_WAIT_MS: int = 100
MAX_WAIT_MS: int = 2000
MAX_FS_JSON_BYTES: int = 16384
MAX_FS_CONTENT_BYTES: int = 16384
MAX_FS_JSON_DEPTH: int = 4

_CANONICAL_UINT_RE = re.compile(r"^(?:0|[1-9][0-9]*)$")
_CANONICAL_POS_INT_RE = re.compile(r"^[1-9][0-9]*$")
_CANONICAL_NONZERO_SIGNED_RE = re.compile(r"^-?[1-9][0-9]*$")
_THINK_OPEN_RE = re.compile(r"<think>", re.IGNORECASE)
_THINK_CLOSE_RE = re.compile(r"</think>", re.IGNORECASE)

_LINE_BREAK_CHARS: frozenset[str] = frozenset(
    {"\n", "\r", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"}
)
_BIDI_OVERRIDE_CODEPOINTS: frozenset[int] = frozenset(
    {
        *range(0x202A, 0x202F),
        *range(0x2066, 0x206A),
    }
)

WINDOWS_MODIFIER_ORDER: tuple[str, ...] = ("ctrl", "alt", "shift", "win")
_WINDOWS_MODIFIER_RANK: Mapping[str, int] = MappingProxyType(
    {name: idx for idx, name in enumerate(WINDOWS_MODIFIER_ORDER)}
)
WINDOWS_BASE_KEYS: frozenset[str] = frozenset(
    {
        *(chr(c) for c in range(ord("a"), ord("z") + 1)),
        *(str(d) for d in range(10)),
        *(f"f{n}" for n in range(1, 13)),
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
    }
)
# Denied reserved chords (both exact match and any modifier superset on the same base key).
WINDOWS_RESERVED_CHORDS: frozenset[tuple[str, ...]] = frozenset(
    {
        ("ctrl", "alt", "backspace"),
        ("ctrl", "shift", "space"),
        ("ctrl", "alt", "y"),
        ("ctrl", "shift", "delete"),
        ("shift", "delete"),
        ("ctrl", "alt", "delete"),
        ("win", "l"),
        ("alt", "f4"),
    }
)
_WINDOWS_RESERVED_SPECS: tuple[tuple[frozenset[str], str], ...] = tuple(
    (frozenset(chord[:-1]), chord[-1]) for chord in WINDOWS_RESERVED_CHORDS
)
ANDROID_ALLOWED_KEYS: frozenset[str] = frozenset({"back", "home", "recents"})

# Exact per-verb schemas from docs/06 §3: op -> (required_keys, optional_keys)
_FS_SCHEMAS: Mapping[str, tuple[frozenset[str], frozenset[str]]] = MappingProxyType(
    {
        "list": (frozenset({"path"}), frozenset({"pattern"})),
        "move": (frozenset({"src", "dst"}), frozenset()),
        "copy": (frozenset({"src", "dst"}), frozenset()),
        "rename": (frozenset({"src", "dst"}), frozenset()),
        "trash": (frozenset({"path"}), frozenset()),
        "write": (frozenset({"path", "content"}), frozenset()),
    }
)


class DslParseError(ValueError):
    """Raised when raw model output fails extraction, grammar, or context validation."""

    code: str

    def __init__(self, message: str, *, code: str) -> None:
        if type(code) is not str or not code.strip():
            raise ValueError("DslParseError code must be a non-empty str")
        super().__init__(message)
        self.code = code


class ActionVerb(StrEnum):
    """All 16 canonical KAYA cross-platform Action DSL verbs (docs/06 §3)."""

    CLICK = "click"
    HOVER = "hover"
    TYPE = "type"
    SET = "set"
    KEY = "key"
    SCROLL = "scroll"
    SWIPE = "swipe"
    OPEN = "open"
    MARK = "mark"
    ZOOM = "zoom"
    FS = "fs"
    RECALL = "recall"
    SAY = "say"
    WAIT = "wait"
    ASK = "ask"
    DONE = "done"


_VERB_BY_NAME: Mapping[str, ActionVerb] = MappingProxyType(
    {verb.value: verb for verb in ActionVerb}
)
GUIDE_ALLOWED_VERBS: frozenset[ActionVerb] = frozenset(
    {
        ActionVerb.MARK,
        ActionVerb.SAY,
        ActionVerb.WAIT,
        ActionVerb.ASK,
        ActionVerb.DONE,
        ActionVerb.ZOOM,
    }
)


def _has_surrogate(text: str) -> bool:
    return any(0xD800 <= ord(ch) <= 0xDFFF for ch in text)


def _validate_ref_string(ref: object, *, expected_namespace: str | None = None) -> tuple[str, str]:
    """Validate canonical '#1..#80' or '@1..@100' ref and return (namespace, ref)."""
    if type(ref) is not str or len(ref) < 2:
        raise ValueError(f"invalid target reference: {ref!r}")
    prefix = ref[0]
    digits = ref[1:]
    if prefix == "#":
        namespace = "uia"
        limit = MAX_UIA_NODES
    elif prefix == "@":
        namespace = "ocr"
        limit = MAX_OCR_NODES
    else:
        raise ValueError(f"target reference must start with '#' or '@' (got {ref!r})")
    if expected_namespace is not None and namespace != expected_namespace:
        raise ValueError(f"expected {expected_namespace!r} ref (got {ref!r})")
    if _CANONICAL_POS_INT_RE.match(digits) is None:
        raise ValueError(f"ref {ref!r} must use canonical positive ASCII digits")
    if len(digits) > len(str(limit)):
        raise ValueError(f"ref {ref!r} index out of range 1..{limit}")
    idx = int(digits)
    if not 1 <= idx <= limit:
        raise ValueError(f"ref {ref!r} index {idx} out of range 1..{limit}")
    return (namespace, ref)


def _require_bool_field(value: object, name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{name} must be a bool (got {type(value).__name__})")
    return value


def _require_int_field(value: object, name: str) -> int:
    if type(value) is not int:
        raise ValueError(f"{name} must be an int (got {type(value).__name__})")
    return value


def _require_ref_frozenset(value: object, name: str, *, namespace: str) -> frozenset[str]:
    if not isinstance(value, frozenset):
        raise TypeError(f"{name} must be a frozenset[str]")
    for item in value:
        _validate_ref_string(item, expected_namespace=namespace)
    return value


@dataclass(frozen=True, slots=True)
class ActionAST:
    """Immutable, hashable canonical AST produced by parse_dsl_command."""

    verb: ActionVerb
    target_ref: str | None = None
    coords: tuple[int, int] | None = None
    rect_norm: tuple[int, int, int, int] | None = None
    end_coords: tuple[int, int] | None = None
    button: str | None = None
    text: str | None = None
    label: str | None = None
    key_combo: tuple[str, ...] = ()
    scroll_steps: int | None = None
    open_target: str | None = None
    fs_op: str | None = None
    fs_args: tuple[tuple[str, str], ...] = ()
    recall_step: int | None = None
    wait_ms: int | None = None
    raw_command: str = ""
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != SCHEMA_VERSION:
            raise ValueError(f"unsupported schema_version: {self.schema_version!r}")
        if not isinstance(self.verb, ActionVerb):
            raise TypeError(f"verb must be an ActionVerb (got {type(self.verb).__name__})")
        if self.target_ref is not None:
            _validate_ref_string(self.target_ref)
        if self.coords is not None:
            if type(self.coords) is not tuple or len(self.coords) != 2:
                raise ValueError("coords must be a 2-tuple of ints")
            _require_int_field(self.coords[0], "coords[0]")
            _require_int_field(self.coords[1], "coords[1]")
        if self.rect_norm is not None:
            if type(self.rect_norm) is not tuple or len(self.rect_norm) != 4:
                raise ValueError("rect_norm must be a 4-tuple of ints")
            for idx, val in enumerate(self.rect_norm):
                _require_int_field(val, f"rect_norm[{idx}]")
        if self.end_coords is not None:
            if type(self.end_coords) is not tuple or len(self.end_coords) != 2:
                raise ValueError("end_coords must be a 2-tuple of ints")
            _require_int_field(self.end_coords[0], "end_coords[0]")
            _require_int_field(self.end_coords[1], "end_coords[1]")
        if self.button is not None and (
            type(self.button) is not str or self.button not in VALID_CLICK_BUTTONS
        ):
            raise ValueError(f"invalid button: {self.button!r}")
        if self.text is not None and type(self.text) is not str:
            raise ValueError("text must be a str or None")
        if self.label is not None and type(self.label) is not str:
            raise ValueError("label must be a str or None")
        if type(self.key_combo) is not tuple or any(type(k) is not str for k in self.key_combo):
            raise ValueError("key_combo must be a tuple[str, ...]")
        if self.scroll_steps is not None:
            _require_int_field(self.scroll_steps, "scroll_steps")
        if self.open_target is not None and type(self.open_target) is not str:
            raise ValueError("open_target must be a str or None")
        if self.fs_op is not None and type(self.fs_op) is not str:
            raise ValueError("fs_op must be a str or None")
        if type(self.fs_args) is not tuple:
            raise ValueError("fs_args must be a tuple[tuple[str, str], ...]")
        seen_keys: set[str] = set()
        for entry in self.fs_args:
            if (
                type(entry) is not tuple
                or len(entry) != 2
                or type(entry[0]) is not str
                or type(entry[1]) is not str
            ):
                raise ValueError("fs_args entries must be (str, str) pairs")
            if entry[0] in seen_keys:
                raise ValueError(f"duplicate fs_args key: {entry[0]!r}")
            seen_keys.add(entry[0])
        if self.recall_step is not None:
            _require_int_field(self.recall_step, "recall_step")
        if self.wait_ms is not None:
            _require_int_field(self.wait_ms, "wait_ms")
        if type(self.raw_command) is not str:
            raise ValueError("raw_command must be a str")

    @property
    def fs_args_map(self) -> Mapping[str, str]:
        """Read-only mapping view of fs_args."""
        return MappingProxyType(dict(self.fs_args))


@dataclass(frozen=True, slots=True)
class ParseContext:
    """Per-step capability and exact sparse target-ID context for DSL validation."""

    mode: ExecutionMode
    platform: str = "windows"
    vision_enabled: bool = False
    fs_enabled: bool = False
    recall_steps: frozenset[int] = frozenset()
    eligible_uia_refs: frozenset[str] = frozenset()
    eligible_ocr_refs: frozenset[str] = frozenset()
    editable_refs: frozenset[str] = frozenset()
    scrollable_refs: frozenset[str] = frozenset()
    allow_zoom: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.mode, ExecutionMode):
            raise TypeError(f"mode must be an ExecutionMode (got {type(self.mode).__name__})")
        if type(self.platform) is not str or self.platform not in VALID_PLATFORMS:
            raise ValueError(
                f"platform must be one of {sorted(VALID_PLATFORMS)} (got {self.platform!r})"
            )
        _require_bool_field(self.vision_enabled, "vision_enabled")
        _require_bool_field(self.fs_enabled, "fs_enabled")
        _require_bool_field(self.allow_zoom, "allow_zoom")
        if not isinstance(self.recall_steps, frozenset):
            raise TypeError("recall_steps must be a frozenset[int]")
        for step in self.recall_steps:
            if type(step) is not int or not MIN_RECALL_STEP <= step <= MAX_RECALL_STEP:
                raise ValueError(
                    f"recall_steps entries must be ints in "
                    f"{MIN_RECALL_STEP}..{MAX_RECALL_STEP} (got {step!r})"
                )
        _require_ref_frozenset(self.eligible_uia_refs, "eligible_uia_refs", namespace="uia")
        _require_ref_frozenset(self.eligible_ocr_refs, "eligible_ocr_refs", namespace="ocr")
        _require_ref_frozenset(self.editable_refs, "editable_refs", namespace="uia")
        _require_ref_frozenset(self.scrollable_refs, "scrollable_refs", namespace="uia")
        if not self.editable_refs <= self.eligible_uia_refs:
            extra = sorted(self.editable_refs - self.eligible_uia_refs)
            raise ValueError(f"editable_refs must be a subset of eligible_uia_refs: {extra}")
        if not self.scrollable_refs <= self.eligible_uia_refs:
            extra = sorted(self.scrollable_refs - self.eligible_uia_refs)
            raise ValueError(f"scrollable_refs must be a subset of eligible_uia_refs: {extra}")

    @classmethod
    def from_observation(
        cls,
        obs: ObservationBundle,
        *,
        mode: ExecutionMode,
        platform: str = "windows",
        vision_enabled: bool = False,
        fs_enabled: bool = False,
        recall_steps: frozenset[int] = frozenset(),
        allow_zoom: bool = False,
    ) -> ParseContext:
        """Build a ParseContext from an ObservationBundle with fail-closed node filtering.

        Extracts exact sparse '#' UIA refs, '@' OCR refs (only when vision_enabled=True),
        verified non-password enabled UIA refs supporting ValuePattern as editable_refs,
        and enabled scrollable UIA refs as scrollable_refs.
        """
        if not isinstance(obs, ObservationBundle):
            raise TypeError(f"obs must be an ObservationBundle (got {type(obs).__name__})")
        _require_bool_field(vision_enabled, "vision_enabled")

        uia_refs: set[str] = set()
        ocr_refs: set[str] = set()
        editable: set[str] = set()
        scrollable: set[str] = set()

        for node in obs.nodes:
            if node.source == "uia":
                uia_refs.add(node.ref)
                if (
                    node.supports_set_value
                    and node.is_password is False
                    and node.is_enabled is not False
                ):
                    editable.add(node.ref)
                if node.is_scrollable and node.is_enabled is not False:
                    scrollable.add(node.ref)
            elif node.source == "ocr" and vision_enabled:
                ocr_refs.add(node.ref)

        return cls(
            mode=mode,
            platform=platform,
            vision_enabled=vision_enabled,
            fs_enabled=fs_enabled,
            recall_steps=recall_steps,
            eligible_uia_refs=frozenset(uia_refs),
            eligible_ocr_refs=frozenset(ocr_refs),
            editable_refs=frozenset(editable),
            scrollable_refs=frozenset(scrollable),
            allow_zoom=allow_zoom,
        )


def extract_final_command(raw: str, *, allow_thinking_block: bool = False) -> str:
    """Extract one complete single-line DSL command from raw model output.

    Rejects empty, truncated, multi-line, or extra-command outputs. When
    allow_thinking_block=True (System 2), strips at most one leading well-formed
    <think>...</think> block and rejects unclosed, stray, nested, non-leading,
    or duplicate thinking blocks.
    """
    if type(raw) is not str:
        raise DslParseError(
            f"raw command must be a str (got {type(raw).__name__})",
            code="invalid_input",
        )
    if type(allow_thinking_block) is not bool:
        raise DslParseError("allow_thinking_block must be a bool", code="invalid_input")
    if "\x00" in raw:
        raise DslParseError("raw command contains NUL byte", code="invalid_text")
    if _has_surrogate(raw):
        raise DslParseError(
            "raw command contains lone surrogate codepoint",
            code="invalid_text",
        )

    open_matches = list(_THINK_OPEN_RE.finditer(raw))
    close_matches = list(_THINK_CLOSE_RE.finditer(raw))

    if not allow_thinking_block:
        if open_matches or close_matches:
            raise DslParseError(
                "thinking block tags are forbidden when allow_thinking_block=False",
                code="invalid_thinking_block",
            )
        remainder = raw
    else:
        if open_matches or close_matches:
            if len(open_matches) != 1 or len(close_matches) != 1:
                raise DslParseError(
                    "expected at most one well-formed <think>...</think> block",
                    code="invalid_thinking_block",
                )
            open_match = open_matches[0]
            close_match = close_matches[0]
            if close_match.start() < open_match.end():
                raise DslParseError(
                    "closing </think> precedes opening <think>",
                    code="invalid_thinking_block",
                )
            leading = raw[: open_match.start()]
            if leading.strip(" \t\r\n"):
                raise DslParseError(
                    "unexpected content before leading <think> block",
                    code="invalid_thinking_block",
                )
            remainder = raw[close_match.end() :].lstrip(" \t\r\n")
        else:
            remainder = raw

    if not remainder:
        raise DslParseError("empty DSL command", code="empty_command")

    # Strip at most one single canonical trailing newline (\r\n or \n).
    if remainder.endswith("\r\n"):
        line = remainder[:-2]
    elif remainder.endswith("\n"):
        line = remainder[:-1]
    else:
        line = remainder

    if not line:
        raise DslParseError("empty DSL command", code="empty_command")

    if any(ch in _LINE_BREAK_CHARS for ch in line):
        raise DslParseError(
            "expected a single-line DSL command without extra lines or breaks",
            code="multiline_command",
        )

    if not line.strip():
        raise DslParseError("empty DSL command", code="empty_command")

    return line


def _parse_ref(token: str, *, expected_namespace: str | None = None) -> tuple[str, str]:
    try:
        return _validate_ref_string(token, expected_namespace=expected_namespace)
    except ValueError as exc:
        raise DslParseError(str(exc), code="invalid_ref") from exc


def _parse_canonical_uint(
    token: str,
    min_val: int,
    max_val: int,
    *,
    code: str,
    field_name: str,
) -> int:
    if _CANONICAL_UINT_RE.match(token) is None:
        raise DslParseError(
            f"{field_name} must be a canonical non-negative ASCII integer (got {token!r})",
            code=code,
        )
    if len(token) > len(str(max_val)):
        raise DslParseError(
            f"{field_name} exceeds maximum allowed range [{min_val}, {max_val}]",
            code=code,
        )
    value = int(token)
    if not min_val <= value <= max_val:
        raise DslParseError(
            f"{field_name} {value} out of allowed range [{min_val}, {max_val}]",
            code=code,
        )
    return value


def _split_strict_tokens(text: str) -> list[str]:
    tokens = text.split(" ")
    if any(tok == "" for tok in tokens):
        raise DslParseError(
            "unexpected repeated, leading, or trailing space",
            code="invalid_syntax",
        )
    return tokens


def _parse_click(rest: str, command: str, ctx: ParseContext | None) -> ActionAST:
    tokens = _split_strict_tokens(rest)
    first = tokens[0]

    if first.startswith(("#", "@")):
        if len(tokens) not in (1, 2):
            raise DslParseError(
                "click target takes at most one optional button",
                code="invalid_syntax",
            )
        ns, ref = _parse_ref(first)
        button = tokens[1] if len(tokens) == 2 else "left"
        if button not in VALID_CLICK_BUTTONS:
            raise DslParseError(f"invalid click button {button!r}", code="invalid_button")
        if ctx is not None:
            if ns == "uia":
                if ref not in ctx.eligible_uia_refs:
                    raise DslParseError(
                        f"UIA ref {ref!r} is not in current eligible_uia_refs",
                        code="ineligible_ref",
                    )
            else:
                if not ctx.vision_enabled:
                    raise DslParseError(
                        "OCR click target requires vision_enabled=True",
                        code="capability_disabled",
                    )
                if ref not in ctx.eligible_ocr_refs:
                    raise DslParseError(
                        f"OCR ref {ref!r} is not in current eligible_ocr_refs",
                        code="ineligible_ref",
                    )
        return ActionAST(
            verb=ActionVerb.CLICK,
            target_ref=ref,
            button=button,
            raw_command=command,
        )

    if len(tokens) not in (2, 3):
        raise DslParseError(
            "click expects #<id>, @<id>, or <x> <y> with optional [left|right|double]",
            code="invalid_syntax",
        )
    x = _parse_canonical_uint(tokens[0], MIN_COORD, MAX_COORD, code="invalid_coord", field_name="x")
    y = _parse_canonical_uint(tokens[1], MIN_COORD, MAX_COORD, code="invalid_coord", field_name="y")
    button = tokens[2] if len(tokens) == 3 else "left"
    if button not in VALID_CLICK_BUTTONS:
        raise DslParseError(f"invalid click button {button!r}", code="invalid_button")
    if ctx is not None and not ctx.vision_enabled:
        raise DslParseError(
            "coordinate click requires vision_enabled=True",
            code="capability_disabled",
        )
    return ActionAST(
        verb=ActionVerb.CLICK,
        coords=(x, y),
        button=button,
        raw_command=command,
    )


def _parse_hover(rest: str, command: str, ctx: ParseContext | None) -> ActionAST:
    tokens = _split_strict_tokens(rest)
    if len(tokens) == 1:
        _ns, ref = _parse_ref(tokens[0], expected_namespace="uia")
        if ctx is not None and ref not in ctx.eligible_uia_refs:
            raise DslParseError(
                f"UIA ref {ref!r} is not in current eligible_uia_refs",
                code="ineligible_ref",
            )
        return ActionAST(verb=ActionVerb.HOVER, target_ref=ref, raw_command=command)
    if len(tokens) == 2:
        x = _parse_canonical_uint(
            tokens[0], MIN_COORD, MAX_COORD, code="invalid_coord", field_name="x"
        )
        y = _parse_canonical_uint(
            tokens[1], MIN_COORD, MAX_COORD, code="invalid_coord", field_name="y"
        )
        if ctx is not None and not ctx.vision_enabled:
            raise DslParseError(
                "coordinate hover requires vision_enabled=True",
                code="capability_disabled",
            )
        return ActionAST(verb=ActionVerb.HOVER, coords=(x, y), raw_command=command)
    raise DslParseError("hover expects #<id> or <x> <y>", code="invalid_syntax")


def _parse_type(rest: str, command: str) -> ActionAST:
    if _has_surrogate(rest):
        raise DslParseError("type text contains lone surrogate codepoint", code="invalid_text")
    try:
        validated = validate_literal_text_payload(rest)
    except (TypeError, ValueError) as exc:
        raise DslParseError(str(exc), code="invalid_text") from exc
    return ActionAST(verb=ActionVerb.TYPE, text=validated, raw_command=command)


def _parse_set(rest: str, command: str, ctx: ParseContext | None) -> ActionAST:
    ref_tok, sep, payload = rest.partition(" ")
    if not sep:
        raise DslParseError("set expects #<id> <text>", code="invalid_syntax")
    _ns, ref = _parse_ref(ref_tok, expected_namespace="uia")
    if _has_surrogate(payload):
        raise DslParseError("set text contains lone surrogate codepoint", code="invalid_text")
    try:
        validated = validate_literal_text_payload(payload)
    except (TypeError, ValueError) as exc:
        raise DslParseError(str(exc), code="invalid_text") from exc
    if ctx is not None and ref not in ctx.editable_refs:
        raise DslParseError(
            f"UIA ref {ref!r} is not in current editable_refs",
            code="ineligible_ref",
        )
    return ActionAST(verb=ActionVerb.SET, target_ref=ref, text=validated, raw_command=command)


def _parse_key(rest: str, command: str, ctx: ParseContext | None) -> ActionAST:
    if not rest or any(ch.isspace() for ch in rest):
        raise DslParseError(
            "key expects a single chord token without whitespace",
            code="invalid_syntax",
        )
    parts = rest.split("+")
    if any(part == "" for part in parts):
        raise DslParseError(f"malformed key chord {rest!r}", code="invalid_key")

    platform = "windows" if ctx is None else ctx.platform
    if platform == "android":
        if len(parts) != 1 or parts[0] not in ANDROID_ALLOWED_KEYS:
            raise DslParseError(
                f"key {rest!r} is not in Android allowlist {sorted(ANDROID_ALLOWED_KEYS)}",
                code="invalid_key",
            )
        return ActionAST(verb=ActionVerb.KEY, key_combo=(parts[0],), raw_command=command)

    if "del" in parts:
        raise DslParseError(
            "use full 'delete' spelling instead of abbreviated 'del'",
            code="invalid_key",
        )

    modifiers = parts[:-1]
    base_key = parts[-1]
    if base_key not in WINDOWS_BASE_KEYS:
        raise DslParseError(f"unsupported Windows base key {base_key!r}", code="invalid_key")

    seen_mods: set[str] = set()
    prev_rank = -1
    for mod in modifiers:
        if mod not in _WINDOWS_MODIFIER_RANK:
            raise DslParseError(f"unsupported Windows modifier {mod!r}", code="invalid_key")
        if mod in seen_mods:
            raise DslParseError(f"duplicate modifier {mod!r} in {rest!r}", code="invalid_key")
        rank = _WINDOWS_MODIFIER_RANK[mod]
        if rank < prev_rank:
            raise DslParseError(
                f"modifiers must follow canonical order ctrl+alt+shift+win (got {rest!r})",
                code="invalid_key",
            )
        seen_mods.add(mod)
        prev_rank = rank

    mod_set = frozenset(modifiers)
    for reserved_mods, reserved_base in _WINDOWS_RESERVED_SPECS:
        if base_key == reserved_base and reserved_mods <= mod_set:
            raise DslParseError(
                f"reserved Windows chord {rest!r} is forbidden",
                code="reserved_chord",
            )

    return ActionAST(verb=ActionVerb.KEY, key_combo=tuple(parts), raw_command=command)


def _parse_scroll(rest: str, command: str, ctx: ParseContext | None) -> ActionAST:
    tokens = _split_strict_tokens(rest)
    if len(tokens) != 2:
        raise DslParseError("scroll expects #<id> <steps>", code="invalid_syntax")
    _ns, ref = _parse_ref(tokens[0], expected_namespace="uia")
    step_tok = tokens[1]
    if _CANONICAL_NONZERO_SIGNED_RE.match(step_tok) is None:
        raise DslParseError(
            f"scroll steps must be a canonical non-zero signed int in "
            f"[{MIN_SCROLL_STEPS}, {MAX_SCROLL_STEPS}] (got {step_tok!r})",
            code="invalid_scroll",
        )
    digit_len = len(step_tok) - (1 if step_tok.startswith("-") else 0)
    max_abs_digits = len(str(max(abs(MIN_SCROLL_STEPS), abs(MAX_SCROLL_STEPS))))
    if digit_len > max_abs_digits:
        raise DslParseError(
            f"scroll steps out of allowed range "
            f"[{MIN_SCROLL_STEPS}, {MAX_SCROLL_STEPS}] \\ {{0}}",
            code="invalid_scroll",
        )
    steps = int(step_tok)
    if not (MIN_SCROLL_STEPS <= steps <= MAX_SCROLL_STEPS) or steps == 0:
        raise DslParseError(
            f"scroll steps {steps} out of allowed range "
            f"[{MIN_SCROLL_STEPS}, {MAX_SCROLL_STEPS}] \\ {{0}}",
            code="invalid_scroll",
        )
    if ctx is not None and ref not in ctx.scrollable_refs:
        raise DslParseError(
            f"UIA ref {ref!r} is not in current scrollable_refs",
            code="ineligible_ref",
        )
    return ActionAST(
        verb=ActionVerb.SCROLL,
        target_ref=ref,
        scroll_steps=steps,
        raw_command=command,
    )


def _parse_swipe(rest: str, command: str, ctx: ParseContext | None) -> ActionAST:
    if ctx is not None:
        if ctx.platform != "android":
            raise DslParseError("swipe is only supported on Android", code="platform_forbidden")
        if not ctx.vision_enabled:
            raise DslParseError("swipe requires vision_enabled=True", code="capability_disabled")
    tokens = _split_strict_tokens(rest)
    if len(tokens) != 4:
        raise DslParseError("swipe expects <x1> <y1> <x2> <y2>", code="invalid_syntax")
    x1 = _parse_canonical_uint(
        tokens[0], MIN_COORD, MAX_COORD, code="invalid_coord", field_name="x1"
    )
    y1 = _parse_canonical_uint(
        tokens[1], MIN_COORD, MAX_COORD, code="invalid_coord", field_name="y1"
    )
    x2 = _parse_canonical_uint(
        tokens[2], MIN_COORD, MAX_COORD, code="invalid_coord", field_name="x2"
    )
    y2 = _parse_canonical_uint(
        tokens[3], MIN_COORD, MAX_COORD, code="invalid_coord", field_name="y2"
    )
    return ActionAST(
        verb=ActionVerb.SWIPE,
        coords=(x1, y1),
        end_coords=(x2, y2),
        raw_command=command,
    )


def _parse_open(rest: str, command: str) -> ActionAST:
    if (
        not rest
        or _has_surrogate(rest)
        or any(ch.isspace() for ch in rest)
        or has_spoofing_chars(rest)
        or len(rest) > MAX_TEXT_CODEPOINTS
        or len(rest.encode("utf-8")) > MAX_TEXT_BYTES
    ):
        raise DslParseError(
            "open expects one non-empty token without whitespace, controls, or spoofing chars",
            code="invalid_open_target",
        )
    return ActionAST(verb=ActionVerb.OPEN, open_target=rest, raw_command=command)


def _parse_mark(rest: str, command: str, ctx: ParseContext | None) -> ActionAST:
    first, sep, after_first = rest.partition(" ")
    if not sep or not first:
        raise DslParseError("mark expects target and label", code="invalid_syntax")

    if first.startswith(("#", "@")):
        ns, ref = _parse_ref(first)
        if after_first.startswith(" "):
            raise DslParseError("unexpected extra space before mark label", code="invalid_syntax")
        if _has_surrogate(after_first):
            raise DslParseError(
                "mark label contains lone surrogate codepoint",
                code="invalid_label",
            )
        try:
            label = validate_guide_mark_label(after_first)
        except (TypeError, ValueError) as exc:
            raise DslParseError(str(exc), code="invalid_label") from exc
        if ctx is not None:
            if ns == "uia":
                if ref not in ctx.eligible_uia_refs:
                    raise DslParseError(
                        f"UIA ref {ref!r} is not in current eligible_uia_refs",
                        code="ineligible_ref",
                    )
            else:
                if not ctx.vision_enabled:
                    raise DslParseError(
                        "OCR mark target requires vision_enabled=True",
                        code="capability_disabled",
                    )
                if ref not in ctx.eligible_ocr_refs:
                    raise DslParseError(
                        f"OCR ref {ref!r} is not in current eligible_ocr_refs",
                        code="ineligible_ref",
                    )
        return ActionAST(
            verb=ActionVerb.MARK,
            target_ref=ref,
            label=label,
            raw_command=command,
        )

    parts = rest.split(" ", 4)
    if len(parts) != 5:
        raise DslParseError(
            "mark expects #<id> <label>, @<id> <label>, or <x1> <y1> <x2> <y2> <label>",
            code="invalid_syntax",
        )
    t_x1, t_y1, t_x2, t_y2, raw_label = parts
    x1 = _parse_canonical_uint(t_x1, MIN_COORD, MAX_COORD, code="invalid_coord", field_name="x1")
    y1 = _parse_canonical_uint(t_y1, MIN_COORD, MAX_COORD, code="invalid_coord", field_name="y1")
    x2 = _parse_canonical_uint(t_x2, MIN_COORD, MAX_COORD, code="invalid_coord", field_name="x2")
    y2 = _parse_canonical_uint(t_y2, MIN_COORD, MAX_COORD, code="invalid_coord", field_name="y2")
    if not (x1 < x2 and y1 < y2):
        raise DslParseError(
            f"mark rectangle must have positive area 0<=x1<x2<=1000, 0<=y1<y2<=1000 "
            f"(got {(x1, y1, x2, y2)})",
            code="invalid_rect",
        )
    if raw_label.startswith(" "):
        raise DslParseError("unexpected extra space before mark label", code="invalid_syntax")
    if _has_surrogate(raw_label):
        raise DslParseError("mark label contains lone surrogate codepoint", code="invalid_label")
    try:
        label = validate_guide_mark_label(raw_label)
    except (TypeError, ValueError) as exc:
        raise DslParseError(str(exc), code="invalid_label") from exc
    if ctx is not None and not ctx.vision_enabled:
        raise DslParseError(
            "rectangle mark requires vision_enabled=True",
            code="capability_disabled",
        )
    return ActionAST(
        verb=ActionVerb.MARK,
        rect_norm=(x1, y1, x2, y2),
        label=label,
        raw_command=command,
    )


def _parse_zoom(rest: str, command: str, ctx: ParseContext | None) -> ActionAST:
    if ctx is not None and not (ctx.vision_enabled and ctx.allow_zoom):
        raise DslParseError(
            "zoom requires both vision_enabled=True and allow_zoom=True",
            code="capability_disabled",
        )
    tokens = _split_strict_tokens(rest)
    if len(tokens) != 2:
        raise DslParseError("zoom expects <x> <y>", code="invalid_syntax")
    x = _parse_canonical_uint(tokens[0], MIN_COORD, MAX_COORD, code="invalid_coord", field_name="x")
    y = _parse_canonical_uint(tokens[1], MIN_COORD, MAX_COORD, code="invalid_coord", field_name="y")
    return ActionAST(verb=ActionVerb.ZOOM, coords=(x, y), raw_command=command)


def _no_duplicate_json_keys_hook(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise DslParseError(f"duplicate JSON key {key!r} in fs args", code="invalid_fs_json")
        result[key] = value
    return result


def _reject_json_constant(token: str) -> object:
    raise DslParseError(f"non-standard JSON constant {token!r} forbidden", code="invalid_fs_json")


def _check_json_nesting_depth(json_raw: str, *, max_depth: int = MAX_FS_JSON_DEPTH) -> None:
    depth = 0
    in_string = False
    escaped = False
    for ch in json_raw:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch in ("{", "["):
            depth += 1
            if depth > max_depth:
                raise DslParseError(
                    f"fs JSON nesting depth exceeds {max_depth}",
                    code="invalid_fs_json",
                )
        elif ch in ("}", "]"):
            depth = max(0, depth - 1)


def _validate_fs_string_field(key: str, value: str) -> str:
    if _has_surrogate(value):
        raise DslParseError(
            f"fs field {key!r} contains invalid UTF-8 / lone surrogate",
            code="invalid_fs_schema",
        )
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise DslParseError(
            f"fs field {key!r} contains invalid UTF-8 / lone surrogate",
            code="invalid_fs_schema",
        ) from exc

    if key == "content":
        if len(encoded) > MAX_FS_CONTENT_BYTES:
            raise DslParseError(
                f"fs write content exceeds {MAX_FS_CONTENT_BYTES} UTF-8 bytes",
                code="invalid_fs_schema",
            )
        for ch in value:
            if ch in ("\n", "\r", "\t"):
                continue
            if ch in ("\u2028", "\u2029") or has_spoofing_chars(ch):
                raise DslParseError(
                    f"fs field {key!r} contains unsafe control, line separator, or spoofing char",
                    code="invalid_fs_schema",
                )
        return value

    # path / src / dst / pattern must be non-empty single-line strings without spoofing/breaks.
    if not value.strip():
        raise DslParseError(f"fs field {key!r} must be non-empty", code="invalid_fs_schema")
    if len(value) > MAX_TEXT_CODEPOINTS or len(encoded) > MAX_TEXT_BYTES:
        raise DslParseError(
            f"fs field {key!r} exceeds size limit",
            code="invalid_fs_schema",
        )
    if has_spoofing_chars(value) or any(ch in _LINE_BREAK_CHARS for ch in value):
        raise DslParseError(
            f"fs field {key!r} contains unsafe control, line separator, or spoofing char",
            code="invalid_fs_schema",
        )
    return value


def _parse_fs(rest: str, command: str, ctx: ParseContext | None) -> ActionAST:
    if ctx is not None:
        if ctx.mode is not ExecutionMode.SCOPED_AUTO:
            raise DslParseError("fs is only allowed in SCOPED_AUTO mode", code="mode_forbidden")
        if ctx.platform != "windows":
            raise DslParseError("fs is only allowed on Windows", code="platform_forbidden")
        if not ctx.fs_enabled:
            raise DslParseError("fs capability is disabled", code="capability_disabled")

    op, sep, json_raw = rest.partition(" ")
    if not sep or not op or not json_raw:
        raise DslParseError("fs expects <op> <json_args>", code="invalid_syntax")
    if json_raw.startswith(" ") or json_raw != json_raw.strip():
        raise DslParseError("unexpected surrounding whitespace in fs json", code="invalid_fs_json")
    if op not in _FS_SCHEMAS:
        raise DslParseError(f"unsupported fs operation {op!r}", code="invalid_fs_op")
    if _has_surrogate(json_raw):
        raise DslParseError(
            "fs JSON payload contains lone surrogate codepoint",
            code="invalid_fs_json",
        )
    if len(json_raw.encode("utf-8")) > MAX_FS_JSON_BYTES:
        raise DslParseError(
            f"fs JSON payload exceeds {MAX_FS_JSON_BYTES} bytes",
            code="invalid_fs_json",
        )
    if any(
        ord(ch) <= 0x1F or 0x7F <= ord(ch) <= 0x9F or ord(ch) in _BIDI_OVERRIDE_CODEPOINTS
        for ch in json_raw
    ):
        raise DslParseError(
            "fs JSON payload contains unsafe raw control or bidi characters",
            code="invalid_fs_json",
        )
    _check_json_nesting_depth(json_raw)

    try:
        parsed = json.loads(
            json_raw,
            strict=True,
            object_pairs_hook=_no_duplicate_json_keys_hook,
            parse_constant=_reject_json_constant,
        )
    except DslParseError:
        raise
    except (json.JSONDecodeError, ValueError, RecursionError) as exc:
        raise DslParseError(f"invalid fs JSON: {exc}", code="invalid_fs_json") from exc

    if type(parsed) is not dict:
        raise DslParseError("fs arguments must be a JSON object", code="invalid_fs_json")

    required_keys, optional_keys = _FS_SCHEMAS[op]
    present_keys = set(parsed.keys())
    missing = required_keys - present_keys
    if missing:
        raise DslParseError(
            f"fs {op!r} missing required keys: {sorted(missing)}",
            code="invalid_fs_schema",
        )
    extra = present_keys - (required_keys | optional_keys)
    if extra:
        raise DslParseError(
            f"fs {op!r} has unexpected keys: {sorted(extra)}",
            code="invalid_fs_schema",
        )

    validated_pairs: list[tuple[str, str]] = []
    for key in sorted(present_keys):
        val = parsed[key]
        if type(val) is not str:
            raise DslParseError(
                f"fs {op!r} field {key!r} must be a string (got {type(val).__name__})",
                code="invalid_fs_schema",
            )
        validated_pairs.append((key, _validate_fs_string_field(key, val)))

    return ActionAST(
        verb=ActionVerb.FS,
        fs_op=op,
        fs_args=tuple(validated_pairs),
        raw_command=command,
    )


def _parse_recall(rest: str, command: str, ctx: ParseContext | None) -> ActionAST:
    tokens = _split_strict_tokens(rest)
    if len(tokens) != 1:
        raise DslParseError("recall expects a single step integer", code="invalid_syntax")
    step = _parse_canonical_uint(
        tokens[0],
        MIN_RECALL_STEP,
        MAX_RECALL_STEP,
        code="invalid_recall",
        field_name="recall_step",
    )
    if ctx is not None and step not in ctx.recall_steps:
        raise DslParseError(
            f"recall step {step} is not in retained recall_steps",
            code="invalid_recall",
        )
    return ActionAST(verb=ActionVerb.RECALL, recall_step=step, raw_command=command)


def _parse_wait(rest: str, command: str) -> ActionAST:
    tokens = _split_strict_tokens(rest)
    if len(tokens) != 1:
        raise DslParseError("wait expects a single millisecond integer", code="invalid_syntax")
    ms = _parse_canonical_uint(
        tokens[0],
        MIN_WAIT_MS,
        MAX_WAIT_MS,
        code="invalid_wait",
        field_name="wait_ms",
    )
    return ActionAST(verb=ActionVerb.WAIT, wait_ms=ms, raw_command=command)


def _parse_message_verb(verb: ActionVerb, rest: str, command: str) -> ActionAST:
    if _has_surrogate(rest):
        raise DslParseError(
            f"{verb.value} message contains lone surrogate codepoint",
            code="invalid_text",
        )
    try:
        validated = validate_literal_text_payload(rest)
    except (TypeError, ValueError) as exc:
        raise DslParseError(str(exc), code="invalid_text") from exc
    if not validated.strip():
        raise DslParseError(
            f"{verb.value} message must not be whitespace-only",
            code="invalid_text",
        )
    return ActionAST(verb=verb, text=validated, raw_command=command)


def parse_dsl_command(
    raw: str,
    *,
    ctx: ParseContext | None = None,
    allow_thinking_block: bool = False,
) -> ActionAST:
    """Parse and validate one complete KAYA Action DSL command into an immutable ActionAST."""
    if ctx is not None and not isinstance(ctx, ParseContext):
        raise DslParseError(
            f"ctx must be a ParseContext or None (got {type(ctx).__name__})",
            code="invalid_input",
        )

    command = extract_final_command(raw, allow_thinking_block=allow_thinking_block)
    if command[0].isspace():
        raise DslParseError("unexpected leading whitespace before verb", code="invalid_syntax")

    verb_raw, sep, rest = command.partition(" ")
    if verb_raw == "fill":
        raise DslParseError("verb 'fill' is explicitly disabled", code="unsupported_verb")

    verb = _VERB_BY_NAME.get(verb_raw)
    if verb is None:
        raise DslParseError(f"unknown DSL verb {verb_raw!r}", code="unknown_verb")

    if ctx is not None:
        if ctx.mode is ExecutionMode.GUIDE:
            if verb not in GUIDE_ALLOWED_VERBS:
                raise DslParseError(
                    f"verb {verb.value!r} is forbidden in GUIDE mode",
                    code="mode_forbidden",
                )
        elif verb is ActionVerb.MARK:
            raise DslParseError(
                "verb 'mark' is only allowed in GUIDE mode",
                code="mode_forbidden",
            )

    if not sep:
        raise DslParseError(f"verb {verb.value!r} requires arguments", code="invalid_syntax")

    match verb:
        case ActionVerb.CLICK:
            return _parse_click(rest, command, ctx)
        case ActionVerb.HOVER:
            return _parse_hover(rest, command, ctx)
        case ActionVerb.TYPE:
            return _parse_type(rest, command)
        case ActionVerb.SET:
            return _parse_set(rest, command, ctx)
        case ActionVerb.KEY:
            return _parse_key(rest, command, ctx)
        case ActionVerb.SCROLL:
            return _parse_scroll(rest, command, ctx)
        case ActionVerb.SWIPE:
            return _parse_swipe(rest, command, ctx)
        case ActionVerb.OPEN:
            return _parse_open(rest, command)
        case ActionVerb.MARK:
            return _parse_mark(rest, command, ctx)
        case ActionVerb.ZOOM:
            return _parse_zoom(rest, command, ctx)
        case ActionVerb.FS:
            return _parse_fs(rest, command, ctx)
        case ActionVerb.RECALL:
            return _parse_recall(rest, command, ctx)
        case ActionVerb.WAIT:
            return _parse_wait(rest, command)
        case ActionVerb.SAY | ActionVerb.ASK | ActionVerb.DONE:
            return _parse_message_verb(verb, rest, command)
