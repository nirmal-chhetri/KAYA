"""Untrusted text sanitization, Guide label validation, stop-phrase matching, and URL screening.

Implements docs/05 Layer 2, docs/07 AC-06 & AC-28, and docs/11 §3.2, §4.3, Subsystem 8.
Stdlib-only and free of urllib/network/native/UI/model imports.
"""

from __future__ import annotations

import ipaddress
import re
import unicodedata
from dataclasses import dataclass

MAX_TEXT_CODEPOINTS: int = 400
MAX_TEXT_BYTES: int = 1600
MAX_VIEW_SOURCE_DEPTH: int = 4

_BIDI_OVERRIDE_CODEPOINTS: frozenset[int] = frozenset(
    {
        *range(0x202A, 0x202F),  # LRE, RLE, PDF, LRO, RLO
        *range(0x2066, 0x206A),  # LRI, RLI, FSI, PDI
    }
)
_SPOOFING_INVISIBLE_CODEPOINTS: frozenset[int] = frozenset(
    {
        *_BIDI_OVERRIDE_CODEPOINTS,
        0x00AD,  # Soft hyphen
        0x061C,  # Arabic Letter Mark
        0x200B,  # Zero-width space
        0x200E,  # Left-to-right mark
        0x200F,  # Right-to-left mark
        0xFEFF,  # Zero-width no-break space / BOM
    }
)

# Matches ASCII and fullwidth chat-template role/control delimiters.
_TEMPLATE_TOKEN_RE = re.compile(
    r"(?:"
    r"[<\uff1c][|\uff5c][^|\uff5c>\uff1e]{1,48}[|\uff5c][>\uff1e]"
    r"|<</?SYS>>"
    r"|\[/?INST\]"
    r"|</?s>"
    r")",
    re.IGNORECASE,
)

_STOP_BASE_PHRASES: frozenset[str] = frozenset(
    {
        "stop",
        "stop now",
        "abort",
        "halt",
        "auto stop",
        "wait stop",
    }
)

_COLON_INTERNAL_SCHEMES: frozenset[str] = frozenset(
    {
        "about",
        "blob",
        "chrome",
        "data",
        "edge",
        "file",
        "filesystem",
        "javascript",
        "mailto",
        "ms-settings",
        "tel",
        "vbscript",
    }
)

_AUTH_TOKENS: frozenset[str] = frozenset(
    {
        "2fa",
        "auth",
        "bank",
        "banking",
        "checkout",
        "credential",
        "credentials",
        "keychain",
        "login",
        "logins",
        "mfa",
        "oauth",
        "oauth2",
        "otp",
        "passkey",
        "passwd",
        "password",
        "passwords",
        "payment",
        "payments",
        "signin",
        "sso",
        "token",
        "tokens",
        "vault",
        "wallet",
        "webauthn",
    }
)

_TOKEN_SPLIT_RE = re.compile(r"[/\\?&=#:\-_.+]+")
_PERCENT_HEX_RE = re.compile(r"%([0-9a-fA-F]{2})")
_PERCENT_CONTROL_RE = re.compile(r"%(?:0[0-9a-fA-F]|1[0-9a-fA-F]|7[fF]|5[cC])")
_AUTH_TOKEN_BIGRAMS: frozenset[tuple[str, str]] = frozenset(
    {
        ("log", "in"),
        ("sign", "in"),
        ("two", "factor"),
    }
)
_ASCII_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def _require_str(value: object, name: str) -> str:
    if type(value) is not str:
        raise TypeError(f"{name} must be a str (got {type(value).__name__})")
    return value


def _is_unsafe_control(ch: str) -> bool:
    code = ord(ch)
    return code <= 0x1F or 0x7F <= code <= 0x9F or code in _BIDI_OVERRIDE_CODEPOINTS


def _truncate_utf8(text: str, *, max_codepoints: int, max_bytes: int) -> str:
    if max_codepoints <= 0 or max_bytes <= 0:
        raise ValueError("max_codepoints and max_bytes must be > 0")
    trimmed = text[:max_codepoints]
    if len(trimmed.encode("utf-8")) <= max_bytes:
        return trimmed
    out: list[str] = []
    used = 0
    for ch in trimmed:
        size = len(ch.encode("utf-8"))
        if used + size > max_bytes:
            break
        out.append(ch)
        used += size
    return "".join(out)


@dataclass(frozen=True, slots=True)
class SanitizedText:
    """Dual representation: preserved display form and normalized comparison key."""

    display: str
    comparison: str
    had_template_tokens: bool
    had_unsafe_controls: bool


def strip_template_delimiters(text: str) -> tuple[str, bool]:
    """Iteratively strip chat-template role/control tokens until a fixed point."""
    raw = _require_str(text, "text")
    current = raw
    total = 0
    while True:
        cleaned, count = _TEMPLATE_TOKEN_RE.subn("", current)
        if count == 0:
            break
        total += count
        current = cleaned
    return (current, total > 0)


def normalize_for_comparison(text: str) -> str:
    """Canonical comparison key: NFKC -> whitespace-to-space -> strip C* -> casefold."""
    raw = _require_str(text, "text")
    nfkc = unicodedata.normalize("NFKC", raw)
    # Map whitespace to ASCII space BEFORE stripping other controls (docs/11 Subsystem 8).
    chars: list[str] = []
    for ch in nfkc:
        if ch.isspace():
            chars.append(" ")
            continue
        code = ord(ch)
        if code in _SPOOFING_INVISIBLE_CODEPOINTS or unicodedata.category(ch).startswith("C"):
            continue
        chars.append(ch)
    return " ".join("".join(chars).casefold().split())


def sanitize_untrusted_text(
    text: str,
    *,
    max_codepoints: int = MAX_TEXT_CODEPOINTS,
    max_bytes: int = MAX_TEXT_BYTES,
) -> SanitizedText:
    """Sanitize untrusted UI/OCR text while preserving legitimate emoji/Indic/joiners.

    Strips unsafe controls before fixed-point template-token stripping so embedded
    controls (e.g. '<\\x00|im_start|>') cannot reassemble into a role delimiter.
    """
    raw = _require_str(text, "text")
    if type(max_codepoints) is not int or max_codepoints <= 0:
        raise ValueError("max_codepoints must be a positive int")
    if type(max_bytes) is not int or max_bytes <= 0:
        raise ValueError("max_bytes must be a positive int")

    pre_cleaned, had_pre_tokens = strip_template_delimiters(raw)
    had_controls = False
    display_chars: list[str] = []
    for ch in pre_cleaned:
        if ch in ("\r", "\n", "\t"):
            had_controls = True
            display_chars.append(" ")
        elif _is_unsafe_control(ch):
            had_controls = True
        else:
            display_chars.append(ch)
    post_cleaned, had_post_tokens = strip_template_delimiters("".join(display_chars))
    display = _truncate_utf8(
        post_cleaned,
        max_codepoints=max_codepoints,
        max_bytes=max_bytes,
    )
    return SanitizedText(
        display=display,
        comparison=normalize_for_comparison(display),
        had_template_tokens=(had_pre_tokens or had_post_tokens),
        had_unsafe_controls=had_controls,
    )


def has_spoofing_chars(text: str) -> bool:
    """Return True if text contains bidi overrides, invisible spoofing chars, or controls."""
    raw = _require_str(text, "text")
    for ch in raw:
        code = ord(ch)
        if code <= 0x1F or 0x7F <= code <= 0x9F or code in _SPOOFING_INVISIBLE_CODEPOINTS:
            return True
    return False


def are_identifiers_ambiguous(display_a: str, display_b: str) -> bool:
    """Return True when two distinct display identifiers collide after normalization."""
    a = _require_str(display_a, "display_a")
    b = _require_str(display_b, "display_b")
    if a == b:
        return False
    comp_a = normalize_for_comparison(a)
    comp_b = normalize_for_comparison(b)
    return bool(comp_a) and comp_a == comp_b


def validate_guide_mark_label(label: str) -> str:
    """Validate a single-line Guide mark label without mutating legitimate Unicode.

    Rejects pipe ('|'), control characters, line breaks, bidi overrides,
    chat-template delimiters, empty strings, and payloads exceeding 400 code points.
    """
    raw = _require_str(label, "label")
    if not raw or not raw.strip():
        raise ValueError("Guide mark label must be non-empty")
    if len(raw) > MAX_TEXT_CODEPOINTS:
        raise ValueError(f"Guide mark label exceeds {MAX_TEXT_CODEPOINTS} code points")
    if len(raw.encode("utf-8")) > MAX_TEXT_BYTES:
        raise ValueError(f"Guide mark label exceeds {MAX_TEXT_BYTES} UTF-8 bytes")
    if "|" in raw:
        raise ValueError("Guide mark label must not contain pipe separator '|'")
    if has_spoofing_chars(raw):
        raise ValueError("Guide mark label contains unsafe control, bidi, or invisible chars")
    _, had_tokens = strip_template_delimiters(raw)
    if had_tokens:
        raise ValueError("Guide mark label contains reserved template delimiters")
    return raw


def validate_literal_text_payload(text: str) -> str:
    """Validate literal text payload for set/type actions.

    Preserves legitimate '|' characters while rejecting C0/C1/DEL controls
    (including tab/newlines), bidi overrides, and oversized payloads.
    """
    raw = _require_str(text, "text")
    if not raw:
        raise ValueError("literal text payload must be non-empty")
    if len(raw) > MAX_TEXT_CODEPOINTS:
        raise ValueError(f"literal text payload exceeds {MAX_TEXT_CODEPOINTS} code points")
    if len(raw.encode("utf-8")) > MAX_TEXT_BYTES:
        raise ValueError(f"literal text payload exceeds {MAX_TEXT_BYTES} UTF-8 bytes")
    if any(_is_unsafe_control(ch) for ch in raw):
        raise ValueError("literal text payload contains unsafe control or bidi characters")
    return raw


def is_standalone_stop_command(transcript: str) -> bool:
    """Match standalone voice stop commands per docs/11 Subsystem 8.

    NFKC -> map whitespace to spaces before control removal -> separate punctuation
    -> case-fold -> collapse spaces. Matches stop / stop now / abort / halt /
    auto stop / wait stop with optional 'please'. Excludes 'cancel' and longer phrases.
    """
    raw = _require_str(transcript, "transcript")
    if not raw.strip():
        return False
    nfkc = unicodedata.normalize("NFKC", raw)
    chars: list[str] = []
    for ch in nfkc:
        if ch.isspace():
            chars.append(" ")
            continue
        cat = unicodedata.category(ch)
        if cat.startswith("C"):
            continue
        if cat.startswith("P"):
            chars.append(" ")
            continue
        chars.append(ch)
    normalized = " ".join("".join(chars).casefold().split())
    if not normalized:
        return False
    if normalized in _STOP_BASE_PHRASES:
        return True
    if normalized.startswith("please ") and normalized[7:] in _STOP_BASE_PHRASES:
        return True
    return normalized.endswith(" please") and normalized[:-7] in _STOP_BASE_PHRASES


@dataclass(frozen=True, slots=True)
class OriginClassification:
    """Result of screening a browser URL or untrusted Omnibox display string."""

    verified_origin: str | None
    display_address: str | None
    canonical_host: str | None
    is_internal_or_restricted: bool
    has_auth_hint: bool
    open_eligible: bool
    reason: str


def _percent_decode_ascii(text: str) -> str:
    """Decode percent-encoded printable ASCII bytes for restriction screening."""

    def _repl(match: re.Match[str]) -> str:
        byte_val = int(match.group(1), 16)
        if 0x20 <= byte_val <= 0x7E:
            return chr(byte_val)
        return " "

    return _PERCENT_HEX_RE.sub(_repl, text)


def _has_auth_token(text: str) -> bool:
    if not text:
        return False
    # Check both raw and percent-decoded/spoof-stripped forms so '%6cogin' or 'lo\u200bgin'
    # cannot evade restriction screening.
    stripped = "".join(
        ch
        for ch in text
        if ord(ch) not in _SPOOFING_INVISIBLE_CODEPOINTS and not _is_unsafe_control(ch)
    )
    candidates = (stripped, _percent_decode_ascii(stripped))
    for candidate in candidates:
        tokens = [tok for tok in _TOKEN_SPLIT_RE.split(candidate.casefold()) if tok]
        if any(tok in _AUTH_TOKENS for tok in tokens):
            return True
        if any(
            (tokens[i], tokens[i + 1]) in _AUTH_TOKEN_BIGRAMS
            for i in range(len(tokens) - 1)
        ):
            return True
    return False


def _canonicalize_host(raw_host: str) -> tuple[str, bool] | None:
    """Return (canonical_host, is_ipv6) or None if host is malformed."""
    if not raw_host:
        return None
    if raw_host.startswith("["):
        if not raw_host.endswith("]"):
            return None
        inner = raw_host[1:-1]
        if "%" in inner:  # Reject zone IDs in URLs
            return None
        try:
            addr = ipaddress.IPv6Address(inner)
        except ValueError:
            return None
        return (addr.compressed, True)

    if "]" in raw_host or ":" in raw_host:
        return None

    # Check IPv4 first
    try:
        v4 = ipaddress.IPv4Address(raw_host)
    except ValueError:
        v4 = None
    if v4 is not None:
        return (str(v4), False)

    host_clean = raw_host.removesuffix(".")
    if not host_clean or ".." in host_clean:
        return None
    try:
        ascii_host = host_clean.encode("idna").decode("ascii").lower()
    except UnicodeError:
        return None
    if not ascii_host or len(ascii_host) > 253:
        return None
    labels = ascii_host.split(".")
    if not all(_ASCII_LABEL_RE.match(label) for label in labels):
        return None
    return (ascii_host, False)


def _parse_authority(authority: str) -> tuple[str, bool, int | None, str | None]:
    """Parse authority into (canonical_host, is_ipv6, port, error_reason)."""
    if not authority:
        return ("", False, None, "empty_authority")
    if "@" in authority:
        return ("", False, None, "userinfo_forbidden")

    if authority.startswith("["):
        close_idx = authority.find("]")
        if close_idx == -1:
            return ("", False, None, "malformed_ipv6")
        raw_host = authority[: close_idx + 1]
        rest = authority[close_idx + 1 :]
        port: int | None = None
        if rest:
            if not rest.startswith(":"):
                return ("", False, None, "malformed_ipv6")
            port_str = rest[1:]
            if not port_str or not port_str.isascii() or not port_str.isdigit():
                return ("", False, None, "invalid_port")
            port = int(port_str)
            if not 1 <= port <= 65535:
                return ("", False, None, "invalid_port")
    else:
        colon_count = authority.count(":")
        if colon_count > 1:
            return ("", False, None, "malformed_authority")
        if colon_count == 1:
            raw_host, port_str = authority.split(":", 1)
            if not port_str or not port_str.isascii() or not port_str.isdigit():
                return ("", False, None, "invalid_port")
            port = int(port_str)
            if not 1 <= port <= 65535:
                return ("", False, None, "invalid_port")
        else:
            raw_host = authority
            port = None

    canon = _canonicalize_host(raw_host)
    if canon is None:
        return ("", False, None, "invalid_host")
    host, is_ipv6 = canon
    return (host, is_ipv6, port, None)


def _split_authority_and_rest(after_slashes: str) -> tuple[str, str]:
    cut = len(after_slashes)
    for sep in ("/", "?", "#"):
        idx = after_slashes.find(sep)
        if idx != -1 and idx < cut:
            cut = idx
    return (after_slashes[:cut], after_slashes[cut:])


def classify_browser_address(raw_address: str | None) -> OriginClassification:
    """Classify a browser URL or scheme-less Omnibox string without trusting display text.

    Verified origins are emitted ONLY for validated absolute http/https URLs without
    credentials, control characters, backslashes, or view-source wrappers.
    """
    if raw_address is None:
        return OriginClassification(None, None, None, False, False, False, "empty")
    raw = _require_str(raw_address, "raw_address")
    if not raw or not raw.strip():
        return OriginClassification(None, None, None, False, False, False, "empty")

    # Reject whitespace, controls, bidi/invisible spoof chars, backslashes, or encoded C0/DEL/\.
    if (
        any(ch.isspace() for ch in raw)
        or has_spoofing_chars(raw)
        or "\\" in raw
        or _PERCENT_CONTROL_RE.search(raw) is not None
    ):
        return OriginClassification(
            verified_origin=None,
            display_address=sanitize_untrusted_text(raw).display,
            canonical_host=None,
            is_internal_or_restricted=True,
            has_auth_hint=_has_auth_token(raw),
            open_eligible=False,
            reason="invalid_characters",
        )

    # Unwrap view-source: iteratively (bounded depth, no unbounded recursion); never trusted.
    if raw.lower().startswith("view-source:"):
        inner = raw
        depth = 0
        while inner.lower().startswith("view-source:") and depth < MAX_VIEW_SOURCE_DEPTH:
            inner = inner[len("view-source:") :]
            depth += 1
        if inner.lower().startswith("view-source:"):
            return OriginClassification(
                verified_origin=None,
                display_address=raw,
                canonical_host=None,
                is_internal_or_restricted=True,
                has_auth_hint=_has_auth_token(inner),
                open_eligible=False,
                reason="view_source_depth_exceeded",
            )
        inner_cls = classify_browser_address(inner) if inner else None
        return OriginClassification(
            verified_origin=None,
            display_address=raw,
            canonical_host=None if inner_cls is None else inner_cls.canonical_host,
            is_internal_or_restricted=True,
            has_auth_hint=(
                _has_auth_token(inner)
                or (inner_cls is not None and inner_cls.has_auth_hint)
            ),
            open_eligible=False,
            reason="view_source_wrapper",
        )

    # Reject Windows drive paths like C:/...
    if len(raw) >= 2 and raw[0].isascii() and raw[0].isalpha() and raw[1] == ":":
        rest_after_drive = raw[2:]
        if not rest_after_drive or rest_after_drive.startswith("/"):
            return OriginClassification(
                verified_origin=None,
                display_address=raw,
                canonical_host=None,
                is_internal_or_restricted=True,
                has_auth_hint=_has_auth_token(raw),
                open_eligible=False,
                reason="local_path",
            )

    # Explicit scheme:// URLs
    if "://" in raw:
        scheme_raw, after = raw.split("://", 1)
        scheme = scheme_raw.lower()
        if not scheme or not scheme[0].isascii() or not scheme[0].isalpha():
            return OriginClassification(
                None, raw, None, True, _has_auth_token(raw), False, "invalid_scheme"
            )
        if scheme not in ("http", "https"):
            authority, rest = _split_authority_and_rest(after)
            return OriginClassification(
                verified_origin=None,
                display_address=raw,
                canonical_host=None,
                is_internal_or_restricted=True,
                has_auth_hint=_has_auth_token(authority) or _has_auth_token(rest),
                open_eligible=False,
                reason="internal_or_non_http_scheme",
            )

        authority, rest = _split_authority_and_rest(after)
        host, is_ipv6, port, err = _parse_authority(authority)
        if err is not None:
            return OriginClassification(
                verified_origin=None,
                display_address=raw,
                canonical_host=None,
                is_internal_or_restricted=True,
                has_auth_hint=_has_auth_token(rest),
                open_eligible=False,
                reason=err,
            )

        default_port = 80 if scheme == "http" else 443
        host_fmt = f"[{host}]" if is_ipv6 else host
        port_fmt = "" if port is None or port == default_port else f":{port}"
        origin = f"{scheme}://{host_fmt}{port_fmt}"
        return OriginClassification(
            verified_origin=origin,
            display_address=raw,
            canonical_host=host,
            is_internal_or_restricted=False,
            has_auth_hint=_has_auth_token(host) or _has_auth_token(rest),
            open_eligible=True,
            reason="verified_http_origin",
        )

    # Internal colon schemes without '//' (e.g. about:blank, about:logins, javascript:...)
    colon_idx = raw.find(":")
    if colon_idx != -1:
        prefix = raw[:colon_idx].lower()
        if prefix in ("http", "https"):
            return OriginClassification(
                verified_origin=None,
                display_address=raw,
                canonical_host=None,
                is_internal_or_restricted=True,
                has_auth_hint=_has_auth_token(raw[colon_idx + 1 :]),
                open_eligible=False,
                reason="malformed_scheme",
            )
        if prefix in _COLON_INTERNAL_SCHEMES:
            remainder = raw[colon_idx + 1 :]
            return OriginClassification(
                verified_origin=None,
                display_address=raw,
                canonical_host=None,
                is_internal_or_restricted=True,
                has_auth_hint=_has_auth_token(remainder),
                open_eligible=False,
                reason="internal_scheme",
            )

    # Scheme-less Omnibox display text (e.g. "localhost:3000/login", "example.com/author")
    authority, rest = _split_authority_and_rest(raw)
    host, _is_ipv6, _port, err = _parse_authority(authority)
    return OriginClassification(
        verified_origin=None,
        display_address=raw,
        canonical_host=host if err is None else None,
        is_internal_or_restricted=(err is not None),
        has_auth_hint=(_has_auth_token(host) if err is None else False) or _has_auth_token(rest),
        open_eligible=False,
        reason="scheme_less_display_address" if err is None else err,
    )


def validate_open_url(raw_url: str, *, allowed_origins: frozenset[str]) -> str:
    """Validate an HTTP(S) launch target against an explicit set of canonical origins."""
    if not isinstance(allowed_origins, frozenset):
        raise TypeError("allowed_origins must be a frozenset[str]")
    cls = classify_browser_address(raw_url)
    if not cls.open_eligible or cls.verified_origin is None:
        raise ValueError(f"URL is not eligible for open(): {cls.reason}")
    canonical_allowed: set[str] = set()
    for allowed in allowed_origins:
        allowed_cls = classify_browser_address(allowed)
        if allowed_cls.open_eligible and allowed_cls.verified_origin is not None:
            canonical_allowed.add(allowed_cls.verified_origin)
    if cls.verified_origin not in canonical_allowed:
        raise ValueError(
            f"origin {cls.verified_origin!r} is not in authorized allowed_origins"
        )
    return raw_url
