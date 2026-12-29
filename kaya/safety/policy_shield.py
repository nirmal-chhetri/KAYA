"""Deterministic Policy Shield enforcing consequence, scope, and fail-closed admission.

Implements docs/05 Layers 4-6, docs/07 AC-01/AC-05/AC-06/AC-07/AC-09/AC-19/AC-28,
and docs/11 Subsystem 5.

Stdlib-only plus kaya.core.schemas, kaya.brain.dsl_parser, kaya.safety.ledger,
and kaya.safety.sanitizer; free of native, UI, device, network, model, urllib,
and dynamic import dependencies.
"""

from __future__ import annotations

import json
import pathlib
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType

from kaya.brain.dsl_parser import (
    ANDROID_ALLOWED_KEYS,
    GUIDE_ALLOWED_VERBS,
    MAX_COORD,
    MAX_FS_CONTENT_BYTES,
    MAX_RECALL_STEP,
    MAX_SCROLL_STEPS,
    MAX_WAIT_MS,
    MIN_COORD,
    MIN_RECALL_STEP,
    MIN_SCROLL_STEPS,
    MIN_WAIT_MS,
    WINDOWS_BASE_KEYS,
    WINDOWS_MODIFIER_ORDER,
    ActionAST,
    ActionVerb,
)
from kaya.core.schemas import (
    AffordanceNode,
    EffectLevel,
    ExecutionMode,
    ObservationBundle,
    RectPhys,
)
from kaya.safety.ledger import (
    AuthLedger,
    ValidityKey,
    compute_action_digest,
)
from kaya.safety.sanitizer import (
    are_identifiers_ambiguous,
    classify_browser_address,
    has_spoofing_chars,
    normalize_for_comparison,
    sanitize_untrusted_text,
    strip_template_delimiters,
    validate_guide_mark_label,
    validate_literal_text_payload,
    validate_open_url,
)

SCHEMA_VERSION: int = 1
DEFAULT_POLICY_RULES_PATH: pathlib.Path = (
    pathlib.Path(__file__).resolve().parents[2] / "spec" / "policy_rules.json"
)

_REQUIRED_RULE_KEYS: frozenset[str] = frozenset(
    {
        "schema_version",
        "reserved_chords",
        "committing_keywords",
        "protected_processes",
        "verified_app_aliases",
        "sensitive_path_segments",
        "auto_saving_roles_or_hints",
    }
)
_ALLOWED_RULE_KEYS: frozenset[str] = _REQUIRED_RULE_KEYS | frozenset({"description"})
_WINDOWS_MODIFIER_RANK: Mapping[str, int] = MappingProxyType(
    {name: idx for idx, name in enumerate(WINDOWS_MODIFIER_ORDER)}
)
_VALID_MODIFIERS: frozenset[str] = frozenset(WINDOWS_MODIFIER_ORDER)
_ALIAS_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_SAFE_EXE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_WIN_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:[/\\]")
_SHORT_NAME_83_RE = re.compile(r"~[0-9]+(?:\.|$)")
_FORBIDDEN_SCRIPT_EXTENSIONS: tuple[str, ...] = (
    ".bat",
    ".cmd",
    ".com",
    ".hta",
    ".js",
    ".jse",
    ".msc",
    ".msi",
    ".pif",
    ".ps1",
    ".scr",
    ".vbs",
    ".vbe",
    ".wsf",
)
_DOS_RESERVED_NAMES: frozenset[str] = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)
_CAMEL_BOUNDARY_RE = re.compile(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_SPOOFING_INVISIBLE_CODEPOINTS: frozenset[int] = frozenset(
    {
        *range(0x202A, 0x202F),
        *range(0x2066, 0x206A),
        0x00AD,
        0x061C,
        0x200B,
        0x200E,
        0x200F,
        0xFEFF,
    }
)
_BIDI_OVERRIDE_CODEPOINTS: frozenset[int] = frozenset(
    {
        *range(0x202A, 0x202F),
        *range(0x2066, 0x206A),
    }
)
_LINE_SEP_CHARS: tuple[str, ...] = ("\u2028", "\u2029")
_ROLE_ONLY_HINTS: frozenset[str] = frozenset({"hyperlink", "link"})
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
_FS_PATH_KEYS_BY_OP: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "list": ("path",),
        "move": ("src", "dst"),
        "copy": ("src", "dst"),
        "rename": ("src", "dst"),
        "trash": ("path",),
        "write": ("path",),
    }
)
_FS_MUTATING_OPS: frozenset[str] = frozenset({"move", "copy", "rename", "trash", "write"})
_EFFECTFUL_TARGET_VERBS: frozenset[ActionVerb] = frozenset(
    {
        ActionVerb.CLICK,
        ActionVerb.SET,
        ActionVerb.HOVER,
        ActionVerb.SCROLL,
    }
)


class ProposalSource(StrEnum):
    """Origin of a candidate ActionAST; every source receives identical policy evaluation."""

    SYSTEM1 = "SYSTEM1"
    SYSTEM2 = "SYSTEM2"
    FAST_JIT = "FAST_JIT"
    MACRO = "MACRO"
    SHORTCUT = "SHORTCUT"
    VOICE = "VOICE"
    ANDROID = "ANDROID"


class PolicyDecisionKind(StrEnum):
    """Deterministic admission outcome returned by PolicyShield.evaluate."""

    ALLOW = "ALLOW"
    REQUIRE_APPROVAL = "REQUIRE_APPROVAL"
    HANDOFF = "HANDOFF"
    DENY = "DENY"


def _require_str(value: object, name: str) -> str:
    if type(value) is not str:
        raise TypeError(f"{name} must be a str (got {type(value).__name__})")
    return value


def _require_nonempty_str(value: object, name: str) -> str:
    s = _require_str(value, name)
    if not s.strip():
        raise ValueError(f"{name} must be a non-empty str")
    return s


def _require_nonneg_int(value: object, name: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} must be a non-negative int (got {value!r})")
    return value


def _require_sha256_hex(value: object, name: str) -> str:
    s = _require_nonempty_str(value, name)
    if len(s) != 64 or not all(ch in "0123456789abcdef" for ch in s):
        raise ValueError(f"{name} must be a 64-char lowercase hex SHA-256 digest")
    return s


def _has_lone_surrogate(text: str) -> bool:
    return any(0xD800 <= ord(ch) <= 0xDFFF for ch in text)


def _has_line_sep(text: str) -> bool:
    return any(ch in text for ch in _LINE_SEP_CHARS)


def _action_ast_has_lone_surrogate(proposal: ActionAST) -> bool:
    for opt_field in (
        proposal.target_ref,
        proposal.button,
        proposal.text,
        proposal.label,
        proposal.open_target,
        proposal.fs_op,
        proposal.raw_command,
    ):
        if opt_field is not None and _has_lone_surrogate(opt_field):
            return True
    if any(_has_lone_surrogate(k) for k in proposal.key_combo):
        return True
    return any(_has_lone_surrogate(k) or _has_lone_surrogate(v) for k, v in proposal.fs_args)


def _tokenize_for_keywords(text: str) -> tuple[str, ...]:
    """Unicode-safe tokenizer preserving combining marks without truncation bypasses.

    Runs NFKC and strips controls/spoofing invisibles BEFORE camelCase and letter-digit
    splitting so leading-space padding, ZWSP ('btn\\u200bSend'), fullwidth NFKC
    ('ＳｅｎｄNow'), and digits ('Pay100') cannot evade committing-keyword detection.
    """
    nfkc = unicodedata.normalize("NFKC", text)
    pre_cleaned, _ = strip_template_delimiters(nfkc)
    chars: list[str] = []
    for ch in pre_cleaned:
        if ch.isspace():
            chars.append(" ")
            continue
        code = ord(ch)
        if code in _SPOOFING_INVISIBLE_CODEPOINTS or unicodedata.category(ch).startswith("C"):
            continue
        chars.append(ch)
    post_cleaned, _ = strip_template_delimiters("".join(chars))
    split_camel = _CAMEL_BOUNDARY_RE.sub(" ", post_cleaned)
    folded = split_camel.casefold()

    tokens: list[str] = []
    buf: list[str] = []
    buf_kind = ""  # "word" for L*/M*, "num" for N*
    for ch in folded:
        top = unicodedata.category(ch)[0]
        if top in ("L", "M"):
            if buf_kind == "num" and buf:
                tokens.append("".join(buf))
                buf.clear()
            buf.append(ch)
            buf_kind = "word"
        elif top == "N":
            if buf_kind == "word" and buf:
                tokens.append("".join(buf))
                buf.clear()
            buf.append(ch)
            buf_kind = "num"
        elif buf:
            tokens.append("".join(buf))
            buf.clear()
            buf_kind = ""
    if buf:
        tokens.append("".join(buf))
    return tuple(tokens)


def _contains_token_sequence(
    haystack: tuple[str, ...], needles: tuple[tuple[str, ...], ...]
) -> bool:
    if not haystack:
        return False
    n = len(haystack)
    for seq in needles:
        m = len(seq)
        if m == 0 or m > n:
            continue
        if m == 1:
            if seq[0] in haystack:
                return True
        else:
            for idx in range(n - m + 1):
                if haystack[idx : idx + m] == seq:
                    return True
    return False


def _parse_chord_str(raw: str) -> tuple[str, ...]:
    s = _require_nonempty_str(raw, "reserved_chord")
    if s != s.strip() or any(ch.isspace() for ch in s):
        raise ValueError(f"reserved_chord must not contain whitespace: {raw!r}")
    parts = tuple(s.lower().split("+"))
    if any(not p for p in parts):
        raise ValueError(f"malformed reserved_chord: {raw!r}")
    mods = parts[:-1]
    base = parts[-1]
    if base not in WINDOWS_BASE_KEYS:
        raise ValueError(f"unsupported base key {base!r} in reserved_chord {raw!r}")
    seen: set[str] = set()
    prev_rank = -1
    for mod in mods:
        if mod not in _VALID_MODIFIERS or mod in seen:
            raise ValueError(f"invalid or duplicate modifier {mod!r} in reserved_chord {raw!r}")
        rank = _WINDOWS_MODIFIER_RANK[mod]
        if rank < prev_rank:
            raise ValueError(
                f"modifiers must follow canonical order ctrl+alt+shift+win in {raw!r}"
            )
        seen.add(mod)
        prev_rank = rank
    return parts


def _parse_sensitive_segment(raw: str) -> tuple[str, ...]:
    s = _require_nonempty_str(raw, "sensitive_path_segment")
    if s != s.strip() or "\\" in s or s.startswith("/") or s.endswith("/"):
        raise ValueError(f"sensitive_path_segment must use normalized forward slashes: {raw!r}")
    parts = s.lower().split("/")
    if any(not p or p in (".", "..") for p in parts):
        raise ValueError(f"invalid component in sensitive_path_segment: {raw!r}")
    return tuple(normalize_for_comparison(p).rstrip(" .") for p in parts)


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    """Immutable decision produced by PolicyShield.evaluate."""

    decision: PolicyDecisionKind
    effect_level: EffectLevel
    reason_code: str
    action_digest: str
    requires_fresh_observation: bool = False
    detail: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.decision, PolicyDecisionKind):
            raise TypeError(
                f"decision must be a PolicyDecisionKind (got {type(self.decision).__name__})"
            )
        if not isinstance(self.effect_level, EffectLevel):
            raise TypeError(
                f"effect_level must be an EffectLevel (got {type(self.effect_level).__name__})"
            )
        _require_nonempty_str(self.reason_code, "reason_code")
        _require_sha256_hex(self.action_digest, "action_digest")
        if type(self.requires_fresh_observation) is not bool:
            raise TypeError("requires_fresh_observation must be a bool")
        _require_str(self.detail, "detail")


@dataclass(frozen=True, slots=True)
class VerifiedAppAlias:
    """Configured safe application alias (no arguments, scripts, or arbitrary paths)."""

    alias: str
    exe: str
    args: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        alias = _require_nonempty_str(self.alias, "alias")
        if _ALIAS_KEY_RE.match(alias) is None:
            raise ValueError(f"invalid verified app alias key: {alias!r}")
        exe = _require_nonempty_str(self.exe, "exe")
        if (
            _SAFE_EXE_NAME_RE.match(exe) is None
            or ".." in exe
            or exe.lower().endswith(_FORBIDDEN_SCRIPT_EXTENSIONS)
        ):
            raise ValueError(f"unsafe verified app alias executable: {exe!r}")
        if type(self.args) is not tuple or len(self.args) != 0:
            raise ValueError(
                f"verified app alias {alias!r} must have empty args tuple (got {self.args!r})"
            )


@dataclass(frozen=True, slots=True)
class ActionBinding:
    """Canonical origin, destination, target, payload, and digest binding for a proposal."""

    origin: str
    destination: str
    target_id: str
    payload: str
    action_digest: str


@dataclass(frozen=True, slots=True)
class PolicyRules:
    """Validated immutable rule bundle loaded from spec/policy_rules.json."""

    schema_version: int
    reserved_chords: frozenset[tuple[str, ...]]
    committing_keywords: frozenset[str]
    protected_processes: frozenset[str]
    verified_app_aliases: Mapping[str, VerifiedAppAlias]
    sensitive_path_segments: frozenset[str]
    auto_saving_roles_or_hints: frozenset[str]
    _reserved_chord_specs: tuple[tuple[frozenset[str], str], ...] = field(
        init=False, repr=False, compare=False, hash=False
    )
    _committing_token_seqs: tuple[tuple[str, ...], ...] = field(
        init=False, repr=False, compare=False, hash=False
    )
    _auto_saving_roles_norm: frozenset[str] = field(
        init=False, repr=False, compare=False, hash=False
    )
    _auto_saving_role_token_seqs: tuple[tuple[str, ...], ...] = field(
        init=False, repr=False, compare=False, hash=False
    )
    _auto_saving_hint_token_seqs: tuple[tuple[str, ...], ...] = field(
        init=False, repr=False, compare=False, hash=False
    )
    _sensitive_segment_seqs: tuple[tuple[str, ...], ...] = field(
        init=False, repr=False, compare=False, hash=False
    )

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != SCHEMA_VERSION:
            raise ValueError(f"unsupported policy_rules schema_version: {self.schema_version!r}")

        if not isinstance(self.reserved_chords, frozenset) or not self.reserved_chords:
            raise ValueError("reserved_chords must be a non-empty frozenset[tuple[str, ...]]")
        chord_specs: list[tuple[frozenset[str], str]] = []
        for chord in self.reserved_chords:
            if type(chord) is not tuple or not chord or any(type(p) is not str for p in chord):
                raise ValueError(f"invalid reserved_chords entry: {chord!r}")
            parsed = _parse_chord_str("+".join(chord))
            if parsed != chord:
                raise ValueError(f"reserved_chords entry must be canonical lowercase: {chord!r}")
            chord_specs.append((frozenset(chord[:-1]), chord[-1]))

        if not isinstance(self.committing_keywords, frozenset) or not self.committing_keywords:
            raise ValueError("committing_keywords must be a non-empty frozenset[str]")
        committing_seqs: set[tuple[str, ...]] = set()
        for kw in self.committing_keywords:
            _require_nonempty_str(kw, "committing_keyword")
            toks = _tokenize_for_keywords(kw)
            if not toks:
                raise ValueError(f"committing_keyword produced empty tokens: {kw!r}")
            committing_seqs.add(toks)

        if not isinstance(self.protected_processes, frozenset) or not self.protected_processes:
            raise ValueError("protected_processes must be a non-empty frozenset[str]")
        for proc in self.protected_processes:
            s_proc = _require_nonempty_str(proc, "protected_process")
            if (
                s_proc != s_proc.lower()
                or s_proc != s_proc.strip()
                or "/" in s_proc
                or "\\" in s_proc
                or any(ch.isspace() for ch in s_proc)
            ):
                raise ValueError(f"protected_process must be a lowercase basename: {proc!r}")

        if not isinstance(self.verified_app_aliases, Mapping) or not self.verified_app_aliases:
            raise ValueError("verified_app_aliases must be a non-empty mapping")
        alias_dict: dict[str, VerifiedAppAlias] = {}
        for key, entry in self.verified_app_aliases.items():
            if not isinstance(entry, VerifiedAppAlias):
                raise TypeError(
                    f"verified_app_aliases[{key!r}] must be a VerifiedAppAlias "
                    f"(got {type(entry).__name__})"
                )
            if key != entry.alias:
                raise ValueError(
                    f"verified_app_aliases key {key!r} does not match alias {entry.alias!r}"
                )
            if entry.exe.lower() in self.protected_processes:
                raise ValueError(
                    f"verified app alias {key!r} cannot target protected process {entry.exe!r}"
                )
            alias_dict[key] = entry
        object.__setattr__(self, "verified_app_aliases", MappingProxyType(alias_dict))

        if (
            not isinstance(self.sensitive_path_segments, frozenset)
            or not self.sensitive_path_segments
        ):
            raise ValueError("sensitive_path_segments must be a non-empty frozenset[str]")
        sensitive_seqs: list[tuple[str, ...]] = []
        for seg in self.sensitive_path_segments:
            sensitive_seqs.append(_parse_sensitive_segment(seg))

        if (
            not isinstance(self.auto_saving_roles_or_hints, frozenset)
            or not self.auto_saving_roles_or_hints
        ):
            raise ValueError("auto_saving_roles_or_hints must be a non-empty frozenset[str]")
        role_norms: set[str] = set()
        role_seqs: set[tuple[str, ...]] = set()
        hint_seqs: set[tuple[str, ...]] = set()
        for item in self.auto_saving_roles_or_hints:
            _require_nonempty_str(item, "auto_saving_roles_or_hints item")
            norm = normalize_for_comparison(item)
            toks = _tokenize_for_keywords(item)
            if not norm or not toks:
                raise ValueError(f"auto_saving_roles_or_hints item invalid: {item!r}")
            role_norms.add(norm)
            role_seqs.add(toks)
            if norm not in _ROLE_ONLY_HINTS:
                hint_seqs.add(toks)

        object.__setattr__(self, "_reserved_chord_specs", tuple(chord_specs))
        object.__setattr__(self, "_committing_token_seqs", tuple(sorted(committing_seqs)))
        object.__setattr__(self, "_auto_saving_roles_norm", frozenset(role_norms))
        object.__setattr__(self, "_auto_saving_role_token_seqs", tuple(sorted(role_seqs)))
        object.__setattr__(self, "_auto_saving_hint_token_seqs", tuple(sorted(hint_seqs)))
        object.__setattr__(self, "_sensitive_segment_seqs", tuple(sensitive_seqs))


def _no_duplicate_keys_hook(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, val in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key in policy rules: {key!r}")
        result[key] = val
    return result


def _reject_json_constant(token: str) -> object:
    raise ValueError(f"non-standard JSON constant {token!r} forbidden in policy rules")


def _require_str_list(obj: object, name: str) -> list[str]:
    if type(obj) is not list or not obj:
        raise ValueError(f"{name} must be a non-empty JSON array of strings")
    out: list[str] = []
    for item in obj:
        out.append(_require_nonempty_str(item, f"{name} item"))
    return out


def load_policy_rules(path: pathlib.Path | None = None) -> PolicyRules:
    """Load and strictly validate versioned PolicyRules from JSON."""
    if path is None:
        resolved = DEFAULT_POLICY_RULES_PATH
    elif isinstance(path, pathlib.Path):
        resolved = path
    else:
        raise TypeError(f"path must be a pathlib.Path or None (got {type(path).__name__})")

    raw_text = resolved.read_text(encoding="utf-8")
    parsed = json.loads(
        raw_text,
        strict=True,
        object_pairs_hook=_no_duplicate_keys_hook,
        parse_constant=_reject_json_constant,
    )
    if type(parsed) is not dict:
        raise ValueError("policy rules JSON root must be an object")

    keys = set(parsed.keys())
    missing = _REQUIRED_RULE_KEYS - keys
    if missing:
        raise ValueError(f"policy rules missing required keys: {sorted(missing)}")
    extra = keys - _ALLOWED_RULE_KEYS
    if extra:
        raise ValueError(f"policy rules contain unexpected keys: {sorted(extra)}")
    if "description" in parsed:
        _require_str(parsed["description"], "description")

    schema_version = parsed["schema_version"]
    if type(schema_version) is not int or schema_version != SCHEMA_VERSION:
        raise ValueError(f"unsupported policy_rules schema_version: {schema_version!r}")

    reserved_chords = frozenset(
        _parse_chord_str(ch)
        for ch in _require_str_list(parsed["reserved_chords"], "reserved_chords")
    )
    committing_keywords = frozenset(
        _require_str_list(parsed["committing_keywords"], "committing_keywords")
    )
    protected_processes = frozenset(
        _require_str_list(parsed["protected_processes"], "protected_processes")
    )
    sensitive_path_segments = frozenset(
        _require_str_list(parsed["sensitive_path_segments"], "sensitive_path_segments")
    )
    auto_saving_roles_or_hints = frozenset(
        _require_str_list(
            parsed["auto_saving_roles_or_hints"], "auto_saving_roles_or_hints"
        )
    )

    raw_aliases = parsed["verified_app_aliases"]
    if type(raw_aliases) is not dict or not raw_aliases:
        raise ValueError("verified_app_aliases must be a non-empty JSON object")
    aliases: dict[str, VerifiedAppAlias] = {}
    for alias_key, meta in raw_aliases.items():
        _require_nonempty_str(alias_key, "verified_app_aliases key")
        if type(meta) is not dict:
            raise ValueError(f"verified_app_aliases[{alias_key!r}] must be a JSON object")
        if set(meta.keys()) != {"exe", "args"}:
            raise ValueError(
                f"verified_app_aliases[{alias_key!r}] must have exact keys 'exe' and 'args'"
            )
        exe = _require_nonempty_str(meta["exe"], f"verified_app_aliases[{alias_key!r}].exe")
        raw_args = meta["args"]
        if type(raw_args) is not list or len(raw_args) != 0:
            raise ValueError(
                f"verified_app_aliases[{alias_key!r}].args must be an empty list []"
            )
        aliases[alias_key] = VerifiedAppAlias(alias=alias_key, exe=exe, args=())

    return PolicyRules(
        schema_version=schema_version,
        reserved_chords=reserved_chords,
        committing_keywords=committing_keywords,
        protected_processes=protected_processes,
        verified_app_aliases=aliases,
        sensitive_path_segments=sensitive_path_segments,
        auto_saving_roles_or_hints=auto_saving_roles_or_hints,
    )


def _derive_origin(observation: ObservationBundle) -> str:
    if observation.fg_verified_origin is not None and not _has_lone_surrogate(
        observation.fg_verified_origin
    ):
        cls = classify_browser_address(observation.fg_verified_origin)
        if cls.open_eligible and cls.verified_origin is not None:
            return cls.verified_origin
    return observation.source_id


def _safe_digest_str(value: str) -> str:
    if not _has_lone_surrogate(value):
        return value
    return value.encode("ascii", errors="backslashreplace").decode("ascii")


def compute_proposal_binding(
    proposal: ActionAST,
    observation: ObservationBundle,
    *,
    rules: PolicyRules | None = None,
) -> ActionBinding:
    """Compute canonical origin, destination, target_id, payload, and SHA-256 action_digest.

    ProposalSource is intentionally excluded so identical proposals from every source
    produce identical bindings and decisions (AC-09).
    """
    if not isinstance(proposal, ActionAST):
        raise TypeError(f"proposal must be an ActionAST (got {type(proposal).__name__})")
    if not isinstance(observation, ObservationBundle):
        raise TypeError(
            f"observation must be an ObservationBundle (got {type(observation).__name__})"
        )
    if rules is not None and not isinstance(rules, PolicyRules):
        raise TypeError(f"rules must be a PolicyRules or None (got {type(rules).__name__})")

    origin = _derive_origin(observation)
    node = observation.node_map.get(proposal.target_ref) if proposal.target_ref else None

    if proposal.target_ref is not None:
        target_id = proposal.target_ref
    elif proposal.coords is not None and proposal.end_coords is not None:
        target_id = (
            f"{proposal.coords[0]},{proposal.coords[1]}"
            f"->{proposal.end_coords[0]},{proposal.end_coords[1]}"
        )
    elif proposal.coords is not None:
        target_id = f"{proposal.coords[0]},{proposal.coords[1]}"
    elif proposal.rect_norm is not None:
        target_id = ",".join(str(v) for v in proposal.rect_norm)
    elif proposal.open_target is not None:
        target_id = proposal.open_target
    elif proposal.fs_op is not None:
        target_id = f"fs:{proposal.fs_op}"
    else:
        target_id = ""

    if proposal.verb is ActionVerb.OPEN and proposal.open_target is not None:
        if rules is not None and proposal.open_target in rules.verified_app_aliases:
            destination = proposal.open_target
        elif _has_lone_surrogate(proposal.open_target):
            destination = _safe_digest_str(proposal.open_target)
        else:
            open_cls = classify_browser_address(proposal.open_target)
            if open_cls.open_eligible and open_cls.verified_origin is not None:
                destination = open_cls.verified_origin
            else:
                destination = proposal.open_target
    elif proposal.verb is ActionVerb.FS:
        fs_map = proposal.fs_args_map
        destination = fs_map.get("dst") or fs_map.get("path") or ""
    else:
        destination = origin

    payload_obj: dict[str, object] = {
        "button": proposal.button,
        "coords": list(proposal.coords) if proposal.coords is not None else None,
        "end_coords": list(proposal.end_coords) if proposal.end_coords is not None else None,
        "fs_args": [list(pair) for pair in proposal.fs_args],
        "fs_op": proposal.fs_op,
        "key_combo": list(proposal.key_combo),
        "label": proposal.label,
        "open_target": proposal.open_target,
        "recall_step": proposal.recall_step,
        "rect_norm": list(proposal.rect_norm) if proposal.rect_norm is not None else None,
        "scroll_steps": proposal.scroll_steps,
        "target_node": (
            None
            if node is None
            else {
                "automation_id": node.automation_id,
                "name": node.name,
                "ref": node.ref,
                "role": node.role,
                "source": node.source,
            }
        ),
        "text": proposal.text,
        "wait_ms": proposal.wait_ms,
    }
    payload = json.dumps(payload_obj, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    safe_origin = _safe_digest_str(origin)
    safe_dest = _safe_digest_str(destination)
    safe_target = _safe_digest_str(target_id)
    digest = compute_action_digest(
        verb=proposal.verb.value,
        target_id=safe_target,
        origin=safe_origin,
        destination=safe_dest,
        payload=payload,
    )
    return ActionBinding(
        origin=safe_origin,
        destination=safe_dest,
        target_id=safe_target,
        payload=payload,
        action_digest=digest,
    )


def _is_committing_node(node: AffordanceNode, rules: PolicyRules) -> bool:
    role_norm = normalize_for_comparison(node.role)
    if role_norm in rules._auto_saving_roles_norm:
        return True
    role_tokens = _tokenize_for_keywords(node.role)
    if _contains_token_sequence(role_tokens, rules._auto_saving_role_token_seqs):
        return True

    for field_text in (node.name, node.automation_id, node.help_text):
        if not field_text:
            continue
        tokens = _tokenize_for_keywords(field_text)
        if _contains_token_sequence(tokens, rules._committing_token_seqs):
            return True
        if _contains_token_sequence(tokens, rules._auto_saving_hint_token_seqs):
            return True
    return False


def _classify_effect_level(
    proposal: ActionAST,
    node: AffordanceNode | None,
    rules: PolicyRules,
) -> EffectLevel:
    verb = proposal.verb
    if verb in (
        ActionVerb.MARK,
        ActionVerb.SAY,
        ActionVerb.WAIT,
        ActionVerb.ASK,
        ActionVerb.DONE,
        ActionVerb.ZOOM,
        ActionVerb.RECALL,
    ):
        return EffectLevel.PURE_READ

    if verb is ActionVerb.FS:
        if proposal.fs_op == "list":
            return EffectLevel.PURE_READ
        return EffectLevel.FS_REVERSIBLE

    if verb is ActionVerb.OPEN:
        if proposal.open_target is not None and proposal.open_target in rules.verified_app_aliases:
            return EffectLevel.LOCAL_EPHEMERAL
        return EffectLevel.IN_APP_REVERSIBLE

    if verb is ActionVerb.HOVER:
        if node is not None and _is_committing_node(node, rules):
            return EffectLevel.EXTERNAL_IRREVERSIBLE
        return EffectLevel.LOCAL_EPHEMERAL

    if verb is ActionVerb.KEY:
        if proposal.key_combo and proposal.key_combo[-1] == "enter":
            return EffectLevel.EXTERNAL_IRREVERSIBLE
        return EffectLevel.IN_APP_REVERSIBLE

    # CLICK, SET, TYPE, SCROLL, SWIPE
    if node is not None and _is_committing_node(node, rules):
        return EffectLevel.EXTERNAL_IRREVERSIBLE
    return EffectLevel.IN_APP_REVERSIBLE


def _check_key_combo(proposal: ActionAST, rules: PolicyRules) -> tuple[str, str] | None:
    """Strictly validate key_combo against canonical key tables before reserved-chord check."""
    combo = proposal.key_combo
    if not combo:
        return ("invalid_key_combo", "empty key_combo")

    for item in combo:
        if (
            not item
            or item != item.strip()
            or item != item.lower()
            or "+" in item
            or any(ch.isspace() for ch in item)
            or has_spoofing_chars(item)
            or _has_lone_surrogate(item)
        ):
            return ("invalid_key_combo", f"malformed key token {item!r}")

    if len(combo) == 1 and combo[0] in ANDROID_ALLOWED_KEYS:
        return None

    modifiers = combo[:-1]
    base_key = combo[-1]
    if base_key not in WINDOWS_BASE_KEYS:
        return ("invalid_key_combo", f"unsupported Windows base key {base_key!r}")

    seen_mods: set[str] = set()
    prev_rank = -1
    for mod in modifiers:
        if mod not in _WINDOWS_MODIFIER_RANK:
            return ("invalid_key_combo", f"non-modifier {mod!r} before final base key")
        if mod in seen_mods:
            return ("invalid_key_combo", f"duplicate modifier {mod!r}")
        rank = _WINDOWS_MODIFIER_RANK[mod]
        if rank < prev_rank:
            return ("invalid_key_combo", "modifiers must follow ctrl+alt+shift+win order")
        seen_mods.add(mod)
        prev_rank = rank

    mod_set = frozenset(modifiers)
    for reserved_mods, reserved_base in rules._reserved_chord_specs:
        if base_key == reserved_base and reserved_mods <= mod_set:
            return ("reserved_key_chord", "reserved Windows key chord is forbidden")
    return None


def _valid_coord_pair(pt: tuple[int, int]) -> bool:
    return MIN_COORD <= pt[0] <= MAX_COORD and MIN_COORD <= pt[1] <= MAX_COORD


def _validate_direct_ast_bounds(proposal: ActionAST) -> tuple[str, str] | None:
    """Validate per-verb ActionAST bounds and single-line text invariants."""
    verb = proposal.verb

    if verb is ActionVerb.WAIT:
        if proposal.wait_ms is None or not (MIN_WAIT_MS <= proposal.wait_ms <= MAX_WAIT_MS):
            return (
                "invalid_action_ast",
                f"wait_ms must be within [{MIN_WAIT_MS}, {MAX_WAIT_MS}]",
            )
        return None

    if verb is ActionVerb.RECALL:
        if proposal.recall_step is None or not (
            MIN_RECALL_STEP <= proposal.recall_step <= MAX_RECALL_STEP
        ):
            return (
                "invalid_action_ast",
                f"recall_step must be within [{MIN_RECALL_STEP}, {MAX_RECALL_STEP}]",
            )
        return None

    if verb is ActionVerb.ZOOM:
        if proposal.coords is None or not _valid_coord_pair(proposal.coords):
            return ("invalid_action_ast", "zoom requires coords within [0, 1000]")
        return None

    if verb is ActionVerb.SWIPE:
        if (
            proposal.coords is None
            or proposal.end_coords is None
            or not _valid_coord_pair(proposal.coords)
            or not _valid_coord_pair(proposal.end_coords)
        ):
            return ("invalid_action_ast", "swipe requires coords and end_coords within [0, 1000]")
        return None

    if verb is ActionVerb.SCROLL:
        if proposal.target_ref is None:
            return ("missing_target_ref", "scroll requires a structural UIA target_ref")
        if (
            proposal.scroll_steps is None
            or proposal.scroll_steps == 0
            or not (MIN_SCROLL_STEPS <= proposal.scroll_steps <= MAX_SCROLL_STEPS)
        ):
            return (
                "invalid_action_ast",
                f"scroll_steps must be non-zero within [{MIN_SCROLL_STEPS}, {MAX_SCROLL_STEPS}]",
            )
        return None

    if verb is ActionVerb.CLICK:
        if proposal.target_ref is not None and proposal.coords is not None:
            return ("invalid_action_ast", "click cannot specify both target_ref and coords")
        if proposal.coords is not None and not _valid_coord_pair(proposal.coords):
            return ("invalid_action_ast", "click coords out of bounds [0, 1000]")
        if proposal.target_ref is None and proposal.coords is None:
            return ("missing_target_ref", "click requires target_ref or coords")
        return None

    if verb is ActionVerb.HOVER:
        if proposal.target_ref is not None and proposal.coords is not None:
            return ("invalid_action_ast", "hover cannot specify both target_ref and coords")
        if proposal.coords is not None and not _valid_coord_pair(proposal.coords):
            return ("invalid_action_ast", "hover coords out of bounds [0, 1000]")
        if proposal.target_ref is None and proposal.coords is None:
            return ("missing_target_ref", "hover requires target_ref or coords")
        return None

    if verb is ActionVerb.MARK:
        if proposal.target_ref is not None and proposal.rect_norm is not None:
            return ("invalid_action_ast", "mark cannot specify both target_ref and rect_norm")
        if proposal.target_ref is None and proposal.rect_norm is None:
            return ("missing_target_ref", "mark requires target_ref or rect_norm")
        if proposal.rect_norm is not None:
            x1, y1, x2, y2 = proposal.rect_norm
            if not (MIN_COORD <= x1 < x2 <= MAX_COORD and MIN_COORD <= y1 < y2 <= MAX_COORD):
                return (
                    "invalid_action_ast",
                    "mark rect_norm must have positive area within [0, 1000]",
                )
        if proposal.label is None or _has_line_sep(proposal.label):
            return ("invalid_action_ast", "mark label missing or contains Unicode line separator")
        try:
            validate_guide_mark_label(proposal.label)
        except (TypeError, ValueError) as exc:
            return ("invalid_mark_label", str(exc))
        return None

    if verb is ActionVerb.SET:
        if proposal.target_ref is None:
            return ("missing_target_ref", "set requires a structural UIA target_ref")
        if proposal.text is None or _has_line_sep(proposal.text):
            return ("invalid_action_ast", "set text missing or contains Unicode line separator")
        try:
            validate_literal_text_payload(proposal.text)
        except (TypeError, ValueError) as exc:
            return ("invalid_text_payload", str(exc))
        return None

    if verb is ActionVerb.TYPE:
        if proposal.text is None or _has_line_sep(proposal.text):
            return ("invalid_action_ast", "type text missing or contains Unicode line separator")
        try:
            validate_literal_text_payload(proposal.text)
        except (TypeError, ValueError) as exc:
            return ("invalid_text_payload", str(exc))
        return None

    if verb in (ActionVerb.SAY, ActionVerb.ASK, ActionVerb.DONE):
        if proposal.text is None or not proposal.text.strip() or _has_line_sep(proposal.text):
            return (
                "invalid_action_ast",
                f"{verb.value} requires non-empty single-line text",
            )
        try:
            validate_literal_text_payload(proposal.text)
        except (TypeError, ValueError) as exc:
            return ("invalid_action_ast", str(exc))
        return None

    return None


def _parse_and_check_fs_path(
    raw_path: str, rules: PolicyRules
) -> tuple[tuple[str, tuple[str, ...]] | None, str | None]:
    """Validate a Windows filesystem path and return ((drive, norm_segments), error_detail).

    Requires an explicit Windows drive root (^[A-Za-z]:[/\\\\]) and hard-denies:
    - NT/Win32 device or object-manager prefixes, UNC, root-relative, and drive-relative paths
    - Windows alternate data streams (any colon after drive letter)
    - Path traversal ('.' / '..'), empty interior segments, and drive roots
    - Trailing dots or spaces on any segment (Win32 CreateFile aliasing)
    - NTFS 8.3 short-name segments (~[0-9]+)
    - Windows reserved DOS device names (CON, PRN, AUX, NUL, COM1..9, LPT1..9)
    - .env, .env.*, and *.env filenames
    - Lone surrogates, Unicode line separators (\\u2028/\\u2029), controls, and spoofing chars
    - Any path containing a configured sensitive_path_segments sequence
    """
    if not raw_path or not raw_path.strip():
        return (None, "empty fs path")
    if raw_path != raw_path.strip():
        return (None, "leading or trailing whitespace in fs path")
    if (
        "\x00" in raw_path
        or _has_lone_surrogate(raw_path)
        or _has_line_sep(raw_path)
        or has_spoofing_chars(raw_path)
    ):
        return (None, "unsafe control, line separator, surrogate, or spoofing character in fs path")

    if _WIN_DRIVE_PREFIX_RE.match(raw_path) is None:
        return (
            None,
            (
                "fs path must start with an explicit Windows drive root (UNC, NT device, "
                "root-relative, and drive-relative paths are forbidden)"
            ),
        )

    drive = raw_path[0].lower()
    remainder = raw_path[2:]
    if ":" in remainder:
        return (None, "Windows alternate data stream or extra colon in fs path is forbidden")

    # Strip the single leading separator after "X:" and at most one optional trailing separator.
    body = remainder[1:].replace("\\", "/").removesuffix("/")
    if not body:
        return (None, "filesystem drive root path is forbidden")

    raw_segments = body.split("/")
    if any(seg == "" for seg in raw_segments):
        return (None, "empty path segment or repeated separator in fs path is forbidden")

    norm_segments: list[str] = []
    for seg in raw_segments:
        if seg.endswith((".", " ")):
            return (None, f"trailing dot or space in path segment {seg!r} is forbidden")
        seg_norm = normalize_for_comparison(seg)
        if (
            not seg_norm
            or seg in (".", "..")
            or seg_norm in (".", "..")
            or seg_norm.endswith((".", " "))
        ):
            return (None, f"path traversal or ambiguous segment {seg!r} is forbidden")
        if _SHORT_NAME_83_RE.search(seg_norm) is not None:
            return (None, f"NTFS 8.3 short-name segment {seg!r} is forbidden")
        stem = seg_norm.split(".", 1)[0]
        if stem in _DOS_RESERVED_NAMES:
            return (None, f"Windows reserved DOS device name {seg!r} is forbidden")
        if seg_norm == ".env" or seg_norm.startswith(".env.") or seg_norm.endswith(".env"):
            return (None, f"sensitive .env filename {seg!r} is forbidden")
        norm_segments.append(seg_norm)

    seg_tuple = tuple(norm_segments)
    seg_len = len(seg_tuple)
    for sensitive in rules._sensitive_segment_seqs:
        m = len(sensitive)
        if m > seg_len:
            continue
        for idx in range(seg_len - m + 1):
            if seg_tuple[idx : idx + m] == sensitive:
                return (None, f"sensitive path segment {'/'.join(sensitive)!r} is forbidden")

    return ((drive, seg_tuple), None)


def _check_fs_path(raw_path: str, rules: PolicyRules) -> str | None:
    """Return a failure detail string if raw_path is prohibited, else None."""
    _parsed, err = _parse_and_check_fs_path(raw_path, rules)
    return err


def _check_fs_pattern(raw_pattern: str) -> str | None:
    if not raw_pattern or not raw_pattern.strip():
        return "empty fs pattern"
    if (
        "\x00" in raw_pattern
        or _has_lone_surrogate(raw_pattern)
        or _has_line_sep(raw_pattern)
        or has_spoofing_chars(raw_pattern)
    ):
        return "unsafe control, line separator, surrogate, or spoofing character in fs pattern"
    if any(tok in raw_pattern for tok in ("/", "\\", ":", "..")):
        return "path separator, colon, or traversal in fs pattern"
    return None


def _check_fs_content(content: str) -> str | None:
    if _has_lone_surrogate(content) or _has_line_sep(content):
        return "fs write content contains lone surrogate or Unicode line separator"
    encoded = content.encode("utf-8")
    if len(encoded) > MAX_FS_CONTENT_BYTES:
        return f"fs write content exceeds {MAX_FS_CONTENT_BYTES} UTF-8 bytes"
    for ch in content:
        if ch in ("\n", "\r", "\t"):
            continue
        code = ord(ch)
        if code <= 0x1F or 0x7F <= code <= 0x9F or code in _BIDI_OVERRIDE_CODEPOINTS:
            return "fs write content contains unsafe control or bidi character"
    return None


def _rects_colocated(a: RectPhys, b: RectPhys) -> bool:
    """Return True when two rects share >= 50% of the smaller rect's positive area."""
    area_a = a.width * a.height
    area_b = b.width * b.height
    if area_a <= 0 or area_b <= 0:
        return False
    inter_w = min(a.right, b.right) - max(a.left, b.left)
    inter_h = min(a.bottom, b.bottom) - max(a.top, b.top)
    if inter_w <= 0 or inter_h <= 0:
        return False
    inter_area = inter_w * inter_h
    return 2 * inter_area >= min(area_a, area_b)


def _primary_node_identifier(node: AffordanceNode) -> str:
    """Return the normalized primary identifier: name -> automation_id -> help_text."""
    return (
        normalize_for_comparison(node.name)
        or normalize_for_comparison(node.automation_id)
        or normalize_for_comparison(node.help_text)
    )


def _path_within_approved_roots(
    parsed_path: tuple[str, tuple[str, ...]],
    approved_roots: tuple[tuple[str, tuple[str, ...]], ...],
    *,
    strict_descendant: bool = False,
) -> bool:
    p_drive, p_segs = parsed_path
    for r_drive, r_segs in approved_roots:
        if p_drive != r_drive or p_segs[: len(r_segs)] != r_segs:
            continue
        if strict_descendant:
            if len(p_segs) > len(r_segs):
                return True
        elif len(p_segs) >= len(r_segs):
            return True
    return False


def _is_protected_fg_exe(fg_exe: str, rules: PolicyRules) -> bool:
    """Return True when non-empty fg_exe is spoofed, uses ADS, or matches protected_processes."""
    if _has_lone_surrogate(fg_exe) or _has_line_sep(fg_exe) or has_spoofing_chars(fg_exe):
        return True
    stripped = fg_exe.strip()
    if _WIN_DRIVE_PREFIX_RE.match(stripped):
        if ":" in stripped[2:]:
            return True
    elif ":" in stripped:
        return True
    norm = normalize_for_comparison(stripped).rstrip(" .")
    base = norm.replace("\\", "/").rsplit("/", 1)[-1].rstrip(" .")
    return norm in rules.protected_processes or base in rules.protected_processes


class PolicyShield:
    """Zero-LLM deterministic Policy Shield evaluating every ActionAST identically."""

    def __init__(self, rules: PolicyRules | None = None) -> None:
        if rules is None:
            self._rules = load_policy_rules()
        elif isinstance(rules, PolicyRules):
            self._rules = rules
        else:
            raise TypeError(f"rules must be a PolicyRules or None (got {type(rules).__name__})")

    @property
    def rules(self) -> PolicyRules:
        return self._rules

    def compute_binding(
        self, *, proposal: ActionAST, observation: ObservationBundle
    ) -> ActionBinding:
        """Compute canonical action binding using this shield's rules."""
        return compute_proposal_binding(proposal, observation, rules=self._rules)

    def evaluate(
        self,
        *,
        proposal: ActionAST,
        source: ProposalSource,
        observation: ObservationBundle,
        ledger: AuthLedger,
        grant_id: str,
        now_ms: int,
        mode: ExecutionMode,
        validity_key: ValidityKey,
        approval_request_id: str | None = None,
    ) -> PolicyDecision:
        """Evaluate one ActionAST with strict fail-closed precedence across all sources."""
        # Step 1: Strict input validation.
        if not isinstance(proposal, ActionAST):
            raise TypeError(f"proposal must be an ActionAST (got {type(proposal).__name__})")
        if not isinstance(source, ProposalSource):
            raise TypeError(f"source must be a ProposalSource (got {type(source).__name__})")
        if not isinstance(observation, ObservationBundle):
            raise TypeError(
                f"observation must be an ObservationBundle (got {type(observation).__name__})"
            )
        if not isinstance(ledger, AuthLedger):
            raise TypeError(f"ledger must be an AuthLedger (got {type(ledger).__name__})")
        _require_nonempty_str(grant_id, "grant_id")
        now = _require_nonneg_int(now_ms, "now_ms")
        if not isinstance(mode, ExecutionMode):
            raise TypeError(f"mode must be an ExecutionMode (got {type(mode).__name__})")
        if not isinstance(validity_key, ValidityKey):
            raise TypeError(
                f"validity_key must be a ValidityKey (got {type(validity_key).__name__})"
            )
        if approval_request_id is not None:
            _require_nonempty_str(approval_request_id, "approval_request_id")

        # Reject lone surrogates in any ActionAST field before touching binding/sanitizer.
        if _action_ast_has_lone_surrogate(proposal):
            safe_origin = _safe_digest_str(_derive_origin(observation))
            fallback_digest = compute_action_digest(
                verb=proposal.verb.value,
                target_id="",
                origin=safe_origin,
                destination=safe_origin,
                payload=_safe_digest_str(repr(proposal)),
            )
            return PolicyDecision(
                decision=PolicyDecisionKind.DENY,
                effect_level=_classify_effect_level(proposal, None, self._rules),
                reason_code="invalid_action_ast",
                action_digest=fallback_digest,
                requires_fresh_observation=False,
                detail="ActionAST contains lone surrogate codepoint",
            )

        node = observation.node_map.get(proposal.target_ref) if proposal.target_ref else None
        binding = compute_proposal_binding(proposal, observation, rules=self._rules)
        effect_level = _classify_effect_level(proposal, node, self._rules)

        def _decide(
            kind: PolicyDecisionKind,
            reason: str,
            *,
            fresh: bool = False,
            detail: str = "",
        ) -> PolicyDecision:
            return PolicyDecision(
                decision=kind,
                effect_level=effect_level,
                reason_code=reason,
                action_digest=binding.action_digest,
                requires_fresh_observation=fresh,
                detail=detail,
            )

        # Step 2: ValidityKey freshness check against ObservationBundle.
        if (
            validity_key.session_id != observation.session_id
            or validity_key.task_id != observation.task_id
            or validity_key.epoch_pair != observation.epoch_pair
            or validity_key.turn_gen != observation.turn_gen
            or (validity_key.obs_id is not None and validity_key.obs_id != observation.obs_id)
        ):
            return _decide(
                PolicyDecisionKind.HANDOFF,
                "stale_observation_key",
                fresh=True,
                detail="validity_key does not match observation metadata",
            )

        # Step 3a: Protected processes (hard DENY; spoofing/ADS/NFKC protected exes blocked).
        if observation.fg_exe.strip() and _is_protected_fg_exe(observation.fg_exe, self._rules):
            return _decide(
                PolicyDecisionKind.DENY,
                "protected_process",
                detail="foreground process is protected, spoofed, or uses an alternate stream",
            )

        # Step 3b: Protected surface flags & browser address screening (hard DENY).
        if (
            observation.protection == "RESTRICTED"
            or observation.is_elevated is True
            or observation.focused_is_password is True
            or observation.has_auth_or_password_screen is True
            or observation.is_secure_or_fullscreen_game is True
        ):
            return _decide(
                PolicyDecisionKind.DENY,
                "protected_surface",
                detail="restricted, elevated, password, auth, or secure/game surface blocked",
            )

        if observation.fg_verified_origin is not None and observation.fg_verified_origin.strip():
            if _has_lone_surrogate(observation.fg_verified_origin):
                return _decide(
                    PolicyDecisionKind.DENY,
                    "restricted_browser_context",
                    detail="fg_verified_origin contains lone surrogate",
                )
            v_cls = classify_browser_address(observation.fg_verified_origin)
            if (
                v_cls.is_internal_or_restricted
                or v_cls.has_auth_hint
                or v_cls.verified_origin is None
            ):
                return _decide(
                    PolicyDecisionKind.DENY,
                    "restricted_browser_context",
                    detail=f"fg_verified_origin blocked ({v_cls.reason})",
                )

        if observation.fg_display_address is not None and observation.fg_display_address.strip():
            if _has_lone_surrogate(observation.fg_display_address):
                return _decide(
                    PolicyDecisionKind.DENY,
                    "restricted_browser_context",
                    detail="fg_display_address contains lone surrogate",
                )
            d_cls = classify_browser_address(observation.fg_display_address)
            if d_cls.is_internal_or_restricted or d_cls.has_auth_hint:
                return _decide(
                    PolicyDecisionKind.DENY,
                    "restricted_browser_context",
                    detail=f"fg_display_address blocked ({d_cls.reason})",
                )

        # Step 3c: Guide isolation (AC-09) & non-Guide MARK restriction (hard DENY).
        if mode is ExecutionMode.GUIDE:
            if proposal.verb not in GUIDE_ALLOWED_VERBS:
                return _decide(
                    PolicyDecisionKind.DENY,
                    "guide_forbids_action",
                    detail=f"verb {proposal.verb.value!r} is forbidden in GUIDE mode",
                )
        elif proposal.verb is ActionVerb.MARK:
            return _decide(
                PolicyDecisionKind.DENY,
                "mark_only_in_guide",
                detail="mark is only permitted in GUIDE mode",
            )

        # Step 3d: Strict key_combo validation & reserved key chords (hard DENY).
        if proposal.verb is ActionVerb.KEY:
            key_err = _check_key_combo(proposal, self._rules)
            if key_err is not None:
                return _decide(PolicyDecisionKind.DENY, key_err[0], detail=key_err[1])

        # Step 3e: Direct ActionAST bounds & single-line text invariants (hard DENY).
        ast_err = _validate_direct_ast_bounds(proposal)
        if ast_err is not None:
            return _decide(PolicyDecisionKind.DENY, ast_err[0], detail=ast_err[1])

        # Step 3f: Proposal-level OPEN / FS hard denials (always outrank HANDOFF states).
        grant = ledger.get_grant(grant_id)
        open_url_origin: str | None = None
        if proposal.verb is ActionVerb.OPEN:
            target = proposal.open_target
            if target is None or not target:
                return _decide(PolicyDecisionKind.DENY, "invalid_open_target")
            if target not in self._rules.verified_app_aliases:
                open_cls = classify_browser_address(target)
                if (
                    not open_cls.open_eligible
                    or open_cls.verified_origin is None
                    or open_cls.is_internal_or_restricted
                ):
                    return _decide(
                        PolicyDecisionKind.DENY,
                        "invalid_open_target",
                        detail=f"open target rejected ({open_cls.reason})",
                    )
                if open_cls.has_auth_hint:
                    return _decide(
                        PolicyDecisionKind.DENY,
                        "restricted_browser_context",
                        detail="open target contains restricted auth/credential hint",
                    )
                open_url_origin = open_cls.verified_origin

        parsed_fs_paths: list[tuple[str, tuple[str, ...]]] = []
        if proposal.verb is ActionVerb.FS:
            if mode is not ExecutionMode.SCOPED_AUTO or (
                grant is not None and grant.mode is not ExecutionMode.SCOPED_AUTO
            ):
                return _decide(
                    PolicyDecisionKind.DENY,
                    "fs_requires_scoped_auto",
                    detail="filesystem operations are only permitted in SCOPED_AUTO mode",
                )
            fs_op = proposal.fs_op
            if fs_op is None or fs_op not in _FS_SCHEMAS:
                return _decide(PolicyDecisionKind.DENY, "invalid_fs_op")
            fs_map = proposal.fs_args_map
            present_keys = frozenset(fs_map.keys())
            req_keys, opt_keys = _FS_SCHEMAS[fs_op]
            if not (req_keys <= present_keys) or bool(present_keys - (req_keys | opt_keys)):
                return _decide(
                    PolicyDecisionKind.DENY,
                    "invalid_fs_schema",
                    detail=f"fs {fs_op!r} keys {sorted(present_keys)} violate schema",
                )
            if "content" in fs_map:
                content_err = _check_fs_content(fs_map["content"])
                if content_err is not None:
                    return _decide(
                        PolicyDecisionKind.DENY,
                        "invalid_fs_schema",
                        detail=content_err,
                    )
            for key in _FS_PATH_KEYS_BY_OP[fs_op]:
                parsed_path, path_err = _parse_and_check_fs_path(fs_map[key], self._rules)
                if path_err is not None or parsed_path is None:
                    return _decide(
                        PolicyDecisionKind.DENY,
                        "prohibited_fs_path",
                        detail=f"{key}: {path_err}",
                    )
                parsed_fs_paths.append(parsed_path)
            if "pattern" in fs_map:
                pat_err = _check_fs_pattern(fs_map["pattern"])
                if pat_err is not None:
                    return _decide(
                        PolicyDecisionKind.DENY,
                        "prohibited_fs_path",
                        detail=pat_err,
                    )

        # Step 3g: Unknown protection evidence (incl. empty fg_exe) and UIA timeout (fail closed).
        if (
            not observation.fg_exe.strip()
            or observation.protection != "PERMITTED"
            or observation.is_elevated is None
            or observation.focused_is_password is None
            or observation.has_auth_or_password_screen is None
            or observation.is_secure_or_fullscreen_game is None
        ):
            return _decide(
                PolicyDecisionKind.HANDOFF,
                "unknown_protection_state",
                fresh=True,
                detail="missing or unknown surface protection evidence",
            )

        if observation.uia_timed_out is True:
            return _decide(
                PolicyDecisionKind.HANDOFF,
                "uia_timed_out",
                fresh=True,
                detail="UIA observation timed out; protection and target evidence incomplete",
            )

        # Step 3h: Unresolved receipts block new effectful proposals.
        if effect_level > EffectLevel.PURE_READ and ledger.active_operations:
            return _decide(
                PolicyDecisionKind.HANDOFF,
                "unresolved_operation_pending",
                detail="an active or unresolved receipt blocks new effectful proposals",
            )

        # Step 3i: Target identity & structural capability verification.
        if proposal.verb in (ActionVerb.CLICK, ActionVerb.HOVER) and proposal.target_ref is None:
            return _decide(
                PolicyDecisionKind.HANDOFF,
                "ambiguous_unlabeled_target",
                detail=f"coordinate {proposal.verb.value} without structural node identity",
            )

        if proposal.target_ref is not None:
            if node is None:
                return _decide(
                    PolicyDecisionKind.HANDOFF,
                    "stale_or_missing_target",
                    fresh=True,
                    detail=f"target {proposal.target_ref!r} not present in observation.node_map",
                )

            if node.is_password is True:
                return _decide(
                    PolicyDecisionKind.DENY,
                    "password_target_blocked",
                    detail=f"target {node.ref!r} is a password control",
                )
            if node.is_password is None and proposal.verb in (
                ActionVerb.SET,
                ActionVerb.CLICK,
                ActionVerb.TYPE,
                ActionVerb.HOVER,
            ):
                return _decide(
                    PolicyDecisionKind.HANDOFF,
                    "unknown_password_state",
                    fresh=True,
                    detail=f"target {node.ref!r} has unknown is_password state",
                )

            if node.is_enabled is False:
                return _decide(
                    PolicyDecisionKind.DENY,
                    "target_disabled",
                    detail=f"target {node.ref!r} is disabled",
                )

            if proposal.verb is ActionVerb.SET and (
                node.source != "uia" or not node.supports_set_value
            ):
                return _decide(
                    PolicyDecisionKind.DENY,
                    "target_not_settable",
                    detail=f"target {node.ref!r} is not a UIA ValuePattern control",
                )

            if proposal.verb is ActionVerb.SCROLL and (
                node.source != "uia" or not node.is_scrollable
            ):
                return _decide(
                    PolicyDecisionKind.DENY,
                    "target_not_scrollable",
                    detail=f"target {node.ref!r} is not a scrollable UIA control",
                )

            if proposal.verb in (ActionVerb.CLICK, ActionVerb.HOVER):
                has_label = any(
                    bool(sanitize_untrusted_text(val).comparison)
                    or bool(_tokenize_for_keywords(val))
                    for val in (node.name, node.automation_id, node.help_text)
                )
                if not has_label:
                    return _decide(
                        PolicyDecisionKind.HANDOFF,
                        "ambiguous_unlabeled_target",
                        detail=(
                            f"{proposal.verb.value} target {node.ref!r} has empty "
                            "name, automation_id, and help_text"
                        ),
                    )

            check_exact_dup = proposal.verb in _EFFECTFUL_TARGET_VERBS
            node_primary_id = _primary_node_identifier(node) if check_exact_dup else ""
            node_auto_norm = (
                normalize_for_comparison(node.automation_id) if check_exact_dup else ""
            )
            for other in observation.nodes:
                if other.ref == node.ref:
                    continue
                if are_identifiers_ambiguous(node.name, other.name) or are_identifiers_ambiguous(
                    node.automation_id, other.automation_id
                ):
                    return _decide(
                        PolicyDecisionKind.HANDOFF,
                        "ambiguous_duplicate_target",
                        detail=f"target {node.ref!r} collides with lookalike node {other.ref!r}",
                    )
                if check_exact_dup and node_primary_id:
                    if _primary_node_identifier(other) != node_primary_id:
                        continue
                    if other.source != node.source and _rects_colocated(
                        node.rect_phys, other.rect_phys
                    ):
                        continue
                    other_auto_norm = normalize_for_comparison(other.automation_id)
                    if (
                        node_auto_norm
                        and other_auto_norm
                        and node_auto_norm != other_auto_norm
                    ):
                        continue
                    return _decide(
                        PolicyDecisionKind.HANDOFF,
                        "ambiguous_duplicate_target",
                        detail=(
                            f"target {node.ref!r} shares duplicate identifier "
                            f"with node {other.ref!r}"
                        ),
                    )

        # Step 4 already computed exact effect_level and canonical action_digest above.

        # Step 5: Ledger grant scope check (always enforced, including PURE_READ).
        if open_url_origin is not None and grant is not None and grant.mode is not ExecutionMode.GUIDE:
            assert proposal.open_target is not None
            try:
                validate_open_url(proposal.open_target, allowed_origins=grant.allowed_destinations)
            except ValueError:
                return _decide(
                    PolicyDecisionKind.HANDOFF,
                    "unauthorized_open_origin",
                    detail=f"origin {open_url_origin!r} not in grant allowed_destinations",
                )

        scope_destination: str | None = None
        if open_url_origin is not None:
            if grant is not None:
                if open_url_origin in grant.allowed_destinations:
                    scope_destination = open_url_origin
                else:
                    matched = next(
                        (
                            entry
                            for entry in grant.allowed_destinations
                            if classify_browser_address(entry).verified_origin == open_url_origin
                        ),
                        open_url_origin,
                    )
                    scope_destination = matched
            else:
                scope_destination = open_url_origin
        elif effect_level is EffectLevel.EXTERNAL_IRREVERSIBLE:
            scope_destination = binding.destination

        scope = ledger.check_scope(
            grant_id,
            now_ms=now,
            source=observation.source_id,
            effect_level=effect_level,
            verb=proposal.verb.value,
            destination=scope_destination,
            require_budget=(effect_level > EffectLevel.PURE_READ),
        )
        if not scope.allowed:
            if scope.reason.startswith("guide_forbids_"):
                return _decide(
                    PolicyDecisionKind.DENY,
                    f"grant_{scope.reason}",
                    detail="grant in GUIDE mode forbids non-Guide action or effect",
                )
            return _decide(
                PolicyDecisionKind.HANDOFF,
                f"grant_{scope.reason}",
                detail=f"grant scope check failed: {scope.reason}",
            )

        assert grant is not None
        if grant.session_id != validity_key.session_id or grant.task_id != validity_key.task_id:
            return _decide(
                PolicyDecisionKind.HANDOFF,
                "grant_session_task_mismatch",
                fresh=True,
                detail="grant session/task does not match validity_key",
            )

        # Strict FS path-root confinement against approved directory roots in grant.allowed_destinations.
        if proposal.verb is ActionVerb.FS:
            approved_roots: list[tuple[str, tuple[str, ...]]] = []
            for dest in grant.allowed_destinations:
                parsed_root, root_err = _parse_and_check_fs_path(dest, self._rules)
                if root_err is None and parsed_root is not None:
                    approved_roots.append(parsed_root)
            approved_tuple = tuple(approved_roots)
            is_mutating_fs = proposal.fs_op in _FS_MUTATING_OPS
            if (
                is_mutating_fs
                and approved_tuple
                and any(p in approved_tuple for p in parsed_fs_paths)
            ):
                return _decide(
                    PolicyDecisionKind.DENY,
                    "fs_root_mutation_forbidden",
                    detail="mutating fs operation cannot target an approved root directory",
                )
            if not approved_tuple or any(
                not _path_within_approved_roots(
                    p, approved_tuple, strict_descendant=is_mutating_fs
                )
                for p in parsed_fs_paths
            ):
                return _decide(
                    PolicyDecisionKind.HANDOFF,
                    "grant_destination_out_of_scope",
                    detail="fs path is outside approved directory roots in grant.allowed_destinations",
                )

        # Step 6: Mode ceiling & single-use approval verification.
        if effect_level is EffectLevel.EXTERNAL_IRREVERSIBLE:
            if mode is ExecutionMode.GUIDE:
                return _decide(PolicyDecisionKind.DENY, "guide_forbids_action")
            if approval_request_id is None:
                return _decide(
                    PolicyDecisionKind.REQUIRE_APPROVAL,
                    "approval_required_external_commit",
                    detail="committing or external action requires fresh single-use approval",
                )
            approval_res = ledger.consume_approval(
                request_id=approval_request_id,
                validity_key=validity_key,
                action_digest=binding.action_digest,
                origin=binding.origin,
                destination=binding.destination,
                now_ms=now,
            )
            if approval_res.approved:
                return _decide(
                    PolicyDecisionKind.ALLOW,
                    "approved_external_commit",
                    detail="single-use human approval verified and consumed",
                )
            return _decide(
                PolicyDecisionKind.HANDOFF,
                f"approval_{approval_res.reason}",
                fresh=(approval_res.reason == "validity_key_mismatch"),
                detail=f"approval consumption failed: {approval_res.reason}",
            )

        if effect_level is EffectLevel.FS_REVERSIBLE:
            if mode is not ExecutionMode.SCOPED_AUTO or grant.mode is not ExecutionMode.SCOPED_AUTO:
                return _decide(PolicyDecisionKind.DENY, "fs_requires_scoped_auto")
            return _decide(PolicyDecisionKind.ALLOW, "allowed_fs_reversible")

        if effect_level is EffectLevel.IN_APP_REVERSIBLE:
            if mode is ExecutionMode.GUIDE:
                return _decide(PolicyDecisionKind.DENY, "guide_forbids_action")
            return _decide(PolicyDecisionKind.ALLOW, "allowed_in_app_reversible")

        if effect_level is EffectLevel.LOCAL_EPHEMERAL:
            if mode is ExecutionMode.GUIDE:
                return _decide(PolicyDecisionKind.DENY, "guide_forbids_action")
            return _decide(PolicyDecisionKind.ALLOW, "allowed_local_ephemeral")

        return _decide(PolicyDecisionKind.ALLOW, "allowed_pure_read")
