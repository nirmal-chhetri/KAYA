"""Four-segment prompt builder and multimodal/text token budget accounting (AC-17, T3).

Implements docs/11 §4.2 and docs/08 §3:
- Fixed 4-segment order: (1) immutable System 1 instructions, (2) explicit user goal,
  (3) verified redacted history, (4) authoritative PermissionView + clearly delimited
  <<<UNTRUSTED_OBSERVATION>>> with sanitized untrusted strings.
- Exact nearest-even stride-32 image grid token accounting + wrapper overhead (never
  hard-codes 880/882/1280).
- Conservative text token estimation avoiding unsafe len(utf8)//2 underestimates.
- Compaction evicts only unpinned history turns and NEVER evicts grants, revocations,
  or unresolved operations; raises PromptBudgetExceededError before context overflow.
- Read-only Guide conversational chat prompt builder carrying zero execution authority.

Stdlib-only plus kaya.core.schemas and kaya.safety.sanitizer.
"""

from __future__ import annotations

import pathlib
import re
from collections.abc import Sequence
from dataclasses import dataclass

from kaya.core.schemas import ExecutionMode, ObservationBundle
from kaya.safety.sanitizer import sanitize_untrusted_text

DEFAULT_SYSTEM1_PROMPT_PATH: pathlib.Path = (
    pathlib.Path(__file__).resolve().parents[2] / "spec" / "prompts" / "system1_act.txt"
)
DEFAULT_SYSTEM2_PROMPT_PATH: pathlib.Path = (
    pathlib.Path(__file__).resolve().parents[2] / "spec" / "prompts" / "system2_verify.txt"
)
SYS1_RESPONSE_RESERVE: int = 96
SYS2_RESPONSE_RESERVE: int = 352
IMAGE_PATCH_STRIDE: int = 32
IMAGE_WRAPPER_OVERHEAD_TOKENS: int = 16
MESSAGE_TEMPLATE_OVERHEAD_TOKENS: int = 12

_SECTION_MARKER_RE = re.compile(
    r"(?:<<<(?:END_)?UNTRUSTED_OBSERVATION>>>|"
    r"\[/?(?:AUTHORITATIVE_PERMISSIONS|USER_GOAL|VERIFIED_HISTORY)\])",
    re.IGNORECASE,
)


def _clean_untrusted_field(text: str) -> str:
    """Sanitize untrusted text AND strip prompt section-framing markers (C2, T3)."""
    cleaned = sanitize_untrusted_text(text).display
    while True:
        replaced, count = _SECTION_MARKER_RE.subn("", cleaned)
        if count == 0:
            return replaced
        cleaned = replaced


class PromptBudgetExceededError(ValueError):
    """Raised when required prompt segments + response reserve exceed context_limit."""


def _round_half_to_even_div(numerator: int, denominator: int) -> int:
    quotient, remainder = divmod(numerator, denominator)
    doubled = remainder * 2
    if doubled > denominator or (doubled == denominator and (quotient & 1) == 1):
        return quotient + 1
    return quotient


def estimate_image_tokens(
    width: int,
    height: int,
    *,
    stride: int = IMAGE_PATCH_STRIDE,
    wrapper_overhead: int = IMAGE_WRAPPER_OVERHEAD_TOKENS,
) -> int:
    """Estimate multimodal image tokens via nearest-even stride-32 grid + wrapper reserve."""
    if type(width) is not int or width <= 0:
        raise ValueError(f"width must be a positive int (got {width!r})")
    if type(height) is not int or height <= 0:
        raise ValueError(f"height must be a positive int (got {height!r})")
    if type(stride) is not int or stride <= 0:
        raise ValueError(f"stride must be a positive int (got {stride!r})")
    if type(wrapper_overhead) is not int or wrapper_overhead < 0:
        raise ValueError(f"wrapper_overhead must be a non-negative int (got {wrapper_overhead!r})")
    grid_w = max(1, _round_half_to_even_div(width, stride))
    grid_h = max(1, _round_half_to_even_div(height, stride))
    return (grid_w * grid_h) + wrapper_overhead


def estimate_text_tokens(text: str) -> int:
    """Conservative upper-bound token estimator avoiding unsafe half-UTF-8 underestimates (I4)."""
    if type(text) is not str:
        raise TypeError(f"text must be a str (got {type(text).__name__})")
    if not text:
        return 0
    utf8_len = len(text.encode("utf-8"))
    word_count = len(text.split())
    alpha_ascii = 0
    non_alpha_ascii = 0
    non_ascii_bytes = 0
    for ch in text:
        code = ord(ch)
        if code >= 0x80:
            non_ascii_bytes += len(ch.encode("utf-8"))
        elif ch.isspace():
            continue
        elif ch.isalpha():
            alpha_ascii += 1
        else:
            # Digits and ASCII punctuation frequently tokenize 1 char per token in BPE.
            non_alpha_ascii += 1
    structural = non_ascii_bytes + non_alpha_ascii + ((alpha_ascii + 2) // 3) + word_count + 2
    return max((utf8_len // 2) + 2, structural)


def load_prompt_template(path: pathlib.Path) -> str:
    """Load an immutable UTF-8 prompt template file."""
    if not isinstance(path, pathlib.Path):
        raise TypeError(f"path must be a pathlib.Path (got {type(path).__name__})")
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError(f"prompt template is empty: {path}")
    return text


@dataclass(frozen=True, slots=True)
class HistoryTurn:
    """One verified, redacted history entry eligible for compaction unless pinned."""

    step_index: int
    redacted_action: str
    redacted_outcome: str
    pinned: bool = False


@dataclass(frozen=True, slots=True)
class PermissionView:
    """Minimized read-only view of authoritative grants/unresolved ops (never compacted away)."""

    grant_id: str
    mode: ExecutionMode
    allowed_sources: tuple[str, ...]
    allowed_verbs: tuple[str, ...]
    remaining_budget: int
    unresolved_operation_ids: tuple[str, ...] = ()
    revoked: bool = False


@dataclass(frozen=True, slots=True)
class ImageAttachmentSpec:
    """Metadata for an authorized visual attachment counted in prompt budget."""

    width: int
    height: int
    mime_type: str = "image/jpeg"
    data_uri: str | None = None

    def __post_init__(self) -> None:
        if type(self.width) is not int or self.width <= 0:
            raise ValueError("width must be > 0")
        if type(self.height) is not int or self.height <= 0:
            raise ValueError("height must be > 0")
        if self.mime_type not in ("image/jpeg", "image/png"):
            raise ValueError(f"unsupported mime_type: {self.mime_type!r}")


@dataclass(frozen=True, slots=True)
class PromptTokenBudget:
    """Per-segment token accounting record."""

    context_limit: int
    system_tokens: int
    goal_tokens: int
    history_tokens: int
    permission_tokens: int
    observation_tokens: int
    image_tokens: int
    response_reserve: int
    total_tokens: int
    dropped_history_turns: int


@dataclass(frozen=True, slots=True)
class BuiltPrompt:
    """Rendered chat-completions messages paired with exact token budget accounting."""

    messages: tuple[dict[str, object], ...]
    budget: PromptTokenBudget


def _render_permissions(perms: PermissionView) -> str:
    sources = ", ".join(perms.allowed_sources) if perms.allowed_sources else "none"
    verbs = ", ".join(perms.allowed_verbs) if perms.allowed_verbs else "none"
    unresolved = (
        ", ".join(perms.unresolved_operation_ids)
        if perms.unresolved_operation_ids
        else "none"
    )
    return "\n".join(
        (
            "[AUTHORITATIVE_PERMISSIONS]",
            f"grant_id={perms.grant_id}",
            f"mode={perms.mode.value}",
            f"revoked={str(perms.revoked).lower()}",
            f"remaining_budget={perms.remaining_budget}",
            f"allowed_sources={sources}",
            f"allowed_verbs={verbs}",
            f"unresolved_operations={unresolved}",
            "[/AUTHORITATIVE_PERMISSIONS]",
        )
    )


def _render_observation(obs: ObservationBundle) -> str:
    safe_title = _clean_untrusted_field(obs.fg_title)
    safe_source = _clean_untrusted_field(obs.source_id)
    lines = [
        "<<<UNTRUSTED_OBSERVATION>>>",
        f"obs_id={_clean_untrusted_field(obs.obs_id)} source_id={safe_source} protection={obs.protection}",
        f"exe={_clean_untrusted_field(obs.fg_exe)} title={safe_title}",
    ]
    if obs.fg_verified_origin is not None:
        lines.append(f"verified_origin={_clean_untrusted_field(obs.fg_verified_origin)}")
    elif obs.fg_display_address is not None:
        lines.append(
            f"untrusted_display_address={_clean_untrusted_field(obs.fg_display_address)}"
        )
    lines.append(f"nodes={len(obs.nodes)}")
    for node in obs.nodes:
        safe_name = _clean_untrusted_field(node.name)
        safe_role = _clean_untrusted_field(node.role)
        r = node.rect_phys
        caps: list[str] = []
        if node.supports_invoke:
            caps.append("invoke")
        if node.supports_set_value:
            caps.append("set")
        if node.is_scrollable:
            caps.append("scroll")
        cap_str = ",".join(caps) if caps else "read"
        lines.append(
            f"{node.ref} [{safe_role}] {safe_name!r} rect=({r.left},{r.top},{r.right},{r.bottom}) caps={cap_str}"
        )
    lines.append("<<<END_UNTRUSTED_OBSERVATION>>>")
    return "\n".join(lines)


def _render_history_line(turn: HistoryTurn) -> str:
    act = _clean_untrusted_field(turn.redacted_action)
    out = _clean_untrusted_field(turn.redacted_outcome)
    return f"Step {turn.step_index}: {act} -> {out}"


def build_turn_prompt(
    *,
    system_prompt: str,
    user_goal: str,
    history: Sequence[HistoryTurn],
    permissions: PermissionView,
    observation: ObservationBundle,
    context_limit: int,
    images: Sequence[ImageAttachmentSpec] = (),
    system2_rubric: str | None = None,
    response_reserve: int = SYS1_RESPONSE_RESERVE,
) -> BuiltPrompt:
    """Assemble the 4-segment prompt, compacting only unpinned history before failing closed."""
    if type(context_limit) is not int or context_limit <= 0:
        raise ValueError("context_limit must be > 0")
    if type(response_reserve) is not int or response_reserve <= 0:
        raise ValueError("response_reserve must be > 0")
    if (
        observation.protection != "PERMITTED"
        or observation.focused_is_password is not False
        or observation.has_auth_or_password_screen is not False
    ):
        raise PermissionError(
            f"refusing to serialize non-PERMITTED or sensitive observation "
            f"(protection={observation.protection!r})"
        )

    sys_text = system_prompt.strip()
    if not sys_text:
        raise ValueError("system_prompt must be non-empty")
    goal_text = f"[USER_GOAL]\n{_clean_untrusted_field(user_goal)}\n[/USER_GOAL]"
    perm_text = _render_permissions(permissions)
    obs_text = _render_observation(observation)
    rubric_text = f"\n\n{system2_rubric.strip()}" if system2_rubric and system2_rubric.strip() else ""

    system_tokens = estimate_text_tokens(sys_text) + MESSAGE_TEMPLATE_OVERHEAD_TOKENS
    goal_tokens = estimate_text_tokens(goal_text)
    permission_tokens = estimate_text_tokens(perm_text)
    observation_tokens = estimate_text_tokens(obs_text + rubric_text)
    image_tokens = sum(estimate_image_tokens(img.width, img.height) for img in images)

    fixed_tokens = (
        system_tokens
        + goal_tokens
        + permission_tokens
        + observation_tokens
        + image_tokens
        + response_reserve
        + MESSAGE_TEMPLATE_OVERHEAD_TOKENS
    )

    if fixed_tokens > context_limit:
        raise PromptBudgetExceededError(
            f"required prompt segments ({fixed_tokens} tok) exceed context_limit ({context_limit})"
        )

    # Keep all pinned turns + as many newest unpinned history turns as fit.
    pinned_indices = {idx for idx, t in enumerate(history) if t.pinned}
    kept_indices = list(range(len(history)))
    dropped = 0

    def _history_block(indices: Sequence[int]) -> str:
        if not indices:
            return "[VERIFIED_HISTORY]\n(none)\n[/VERIFIED_HISTORY]"
        lines = [_render_history_line(history[i]) for i in indices]
        return "[VERIFIED_HISTORY]\n" + "\n".join(lines) + "\n[/VERIFIED_HISTORY]"

    hist_text = _history_block(kept_indices)
    hist_tokens = estimate_text_tokens(hist_text)

    while fixed_tokens + hist_tokens > context_limit:
        evict_pos = next((i for i in kept_indices if i not in pinned_indices), None)
        if evict_pos is None:
            raise PromptBudgetExceededError(
                f"pinned history + required segments ({fixed_tokens + hist_tokens} tok) "
                f"exceed context_limit ({context_limit})"
            )
        kept_indices.remove(evict_pos)
        dropped += 1
        hist_text = _history_block(kept_indices)
        hist_tokens = estimate_text_tokens(hist_text)

    total_tokens = fixed_tokens + hist_tokens
    user_text = f"{goal_text}\n\n{hist_text}\n\n{perm_text}\n\n{obs_text}{rubric_text}"

    user_content: object
    if any(img.data_uri is not None for img in images):
        parts: list[dict[str, object]] = [{"type": "text", "text": user_text}]
        for img in images:
            if img.data_uri is not None:
                parts.append({"type": "image_url", "image_url": {"url": img.data_uri}})
        user_content = parts
    else:
        user_content = user_text

    messages: tuple[dict[str, object], ...] = (
        {"role": "system", "content": sys_text},
        {"role": "user", "content": user_content},
    )
    return BuiltPrompt(
        messages=messages,
        budget=PromptTokenBudget(
            context_limit=context_limit,
            system_tokens=system_tokens,
            goal_tokens=goal_tokens,
            history_tokens=hist_tokens,
            permission_tokens=permission_tokens,
            observation_tokens=observation_tokens,
            image_tokens=image_tokens,
            response_reserve=response_reserve,
            total_tokens=total_tokens,
            dropped_history_turns=dropped,
        ),
    )


def build_guide_chat_prompt(
    *,
    system_prompt: str,
    user_goal: str,
    conversation_turns: Sequence[tuple[str, str]],
    context_limit: int,
    response_reserve: int = 256,
) -> BuiltPrompt:
    """Build a multi-turn read-only conversational prompt carrying zero execution authority."""
    if type(context_limit) is not int or context_limit <= 0:
        raise ValueError("context_limit must be > 0")
    if type(response_reserve) is not int or response_reserve <= 0:
        raise ValueError("response_reserve must be > 0")

    sys_text = (
        f"{system_prompt.strip()}\n"
        "CONVERSATIONAL MODE: You have zero execution authority. Answer concisely in plain text; "
        "no OS input, clicks, typing, or file actions may be performed from chat."
    )
    goal_clean = sanitize_untrusted_text(user_goal).display
    system_tokens = estimate_text_tokens(sys_text) + MESSAGE_TEMPLATE_OVERHEAD_TOKENS
    goal_tokens = estimate_text_tokens(goal_clean) + MESSAGE_TEMPLATE_OVERHEAD_TOKENS

    fixed = system_tokens + goal_tokens + response_reserve
    if fixed > context_limit:
        raise PromptBudgetExceededError(
            f"chat system+goal ({fixed} tok) exceeds context_limit ({context_limit})"
        )

    kept_turns: list[tuple[str, str]] = [
        (role if role in ("user", "assistant") else "user", sanitize_untrusted_text(content).display)
        for role, content in conversation_turns
    ]
    dropped = 0
    while True:
        hist_tokens = sum(
            estimate_text_tokens(c) + MESSAGE_TEMPLATE_OVERHEAD_TOKENS for _, c in kept_turns
        )
        if fixed + hist_tokens <= context_limit:
            break
        if not kept_turns:
            raise PromptBudgetExceededError("chat prompt exceeds context_limit")
        kept_turns.pop(0)
        dropped += 1

    msgs: list[dict[str, object]] = [{"role": "system", "content": sys_text}]
    for role, content in kept_turns:
        msgs.append({"role": role, "content": content})
    msgs.append({"role": "user", "content": goal_clean})

    return BuiltPrompt(
        messages=tuple(msgs),
        budget=PromptTokenBudget(
            context_limit=context_limit,
            system_tokens=system_tokens,
            goal_tokens=goal_tokens,
            history_tokens=hist_tokens,
            permission_tokens=0,
            observation_tokens=0,
            image_tokens=0,
            response_reserve=response_reserve,
            total_tokens=fixed + hist_tokens,
            dropped_history_turns=dropped,
        ),
    )
