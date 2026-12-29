"""Canonical immutable schemas and read-only DeviceOperator boundary.

Stdlib-only. Keeps kaya/core free of native, UI, device, network, and model imports.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import IntEnum, StrEnum
from types import MappingProxyType
from typing import Protocol

PROVENANCE_MAGIC: int = 0x0A070C72  # Valid 32-bit hex fitting Win32 ULONG & ULONG_PTR
MAX_UIA_NODES: int = 80
MAX_OCR_NODES: int = 100
VALID_PROTECTION_STATES: frozenset[str] = frozenset({"PERMITTED", "RESTRICTED", "UNKNOWN"})
type EpochPair = tuple[int, int]


class ExecutionMode(StrEnum):
    GUIDE = "GUIDE"  # Visual highlights only (0 OS inputs)
    SMART_ASSIST = "SMART_ASSIST"  # Explicitly enabled after controlled tests
    SCOPED_AUTO = "SCOPED_AUTO"  # Auto inside pinned apps/paths, confirm external/comms


class EffectLevel(IntEnum):
    PURE_READ = 0  # Display, ask, wait. Reads still need scope.
    LOCAL_EPHEMERAL = 1  # Proven transient behavior only
    IN_APP_REVERSIBLE = 2  # Verified target, reversible effect
    FS_REVERSIBLE = 3  # Scoped with tested recovery
    EXTERNAL_IRREVERSIBLE = 4  # Known commit. Unknown effects require handoff.


class RuntimeState(StrEnum):
    IDLE = "IDLE"
    LISTENING = "LISTENING"
    OBSERVING = "OBSERVING"
    FAST_JIT = "FAST_JIT"
    SYS1_INFER = "SYS1_INFER"
    POLICY_CHECK = "POLICY_CHECK"
    GUIDE_WAIT_CLICK = "GUIDE_WAIT_CLICK"
    AWAIT_HUMAN = "AWAIT_HUMAN"
    EXECUTING = "EXECUTING"
    SETTLE_VERIFY = "SETTLE_VERIFY"
    SYS2_RECOVER = "SYS2_RECOVER"
    HALTED = "HALTED"
    SUSPENDED_GAME = "SUSPENDED_GAME"
    RECONCILING = "RECONCILING"


def _require_int(value: object, name: str) -> int:
    if type(value) is not int:
        raise ValueError(f"{name} must be an int (got {type(value).__name__})")
    return value


def _require_nonneg_int(value: object, name: str) -> int:
    ivalue = _require_int(value, name)
    if ivalue < 0:
        raise ValueError(f"{name} must be >= 0 (got {ivalue})")
    return ivalue


def _require_bool(value: object, name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{name} must be a bool (got {type(value).__name__})")
    return value


def _require_opt_bool(value: object, name: str) -> bool | None:
    if value is None:
        return None
    return _require_bool(value, name)


def _require_str(value: object, name: str) -> str:
    if type(value) is not str:
        raise ValueError(f"{name} must be a str (got {type(value).__name__})")
    return value


def _require_nonempty_str(value: object, name: str) -> str:
    svalue = _require_str(value, name)
    if not svalue.strip():
        raise ValueError(f"{name} must be a non-empty str")
    return svalue


def _require_opt_str(value: object, name: str) -> str | None:
    if value is None:
        return None
    return _require_str(value, name)


def _require_int_pair(value: object, name: str) -> tuple[int, int]:
    if type(value) is not tuple or len(value) != 2:
        raise ValueError(f"{name} must be a 2-tuple of ints")
    return (_require_int(value[0], f"{name}[0]"), _require_int(value[1], f"{name}[1]"))


def _validate_node_ref(ref: str, source: str) -> None:
    if source == "uia":
        prefix, limit = "#", MAX_UIA_NODES
    elif source == "ocr":
        prefix, limit = "@", MAX_OCR_NODES
    else:
        raise ValueError(f"source must be 'uia' or 'ocr' (got {source!r})")

    if not ref.startswith(prefix):
        raise ValueError(f"ref {ref!r} must start with {prefix!r} for source {source!r}")
    digits = ref[1:]
    if not digits or not digits.isascii() or not digits.isdigit() or digits.startswith("0"):
        raise ValueError(f"ref {ref!r} must have a canonical positive ASCII integer index")
    index = int(digits)
    if not 1 <= index <= limit:
        raise ValueError(f"ref {ref!r} index {index} out of range 1..{limit} for {source!r}")


@dataclass(frozen=True, slots=True)
class RectPhys:
    """Rectangle in physical virtual-desktop pixel coordinates."""

    left: int
    top: int
    right: int
    bottom: int

    def __post_init__(self) -> None:
        _require_int(self.left, "left")
        _require_int(self.top, "top")
        _require_int(self.right, "right")
        _require_int(self.bottom, "bottom")

    @property
    def center(self) -> tuple[int, int]:
        return ((self.left + self.right) // 2, (self.top + self.bottom) // 2)

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)


@dataclass(frozen=True, slots=True)
class AffordanceNode:
    """Normalized UIA or OCR node inside an ObservationBundle."""

    ref: str  # "#1".."#80" (UIA) or "@1".."@100" (OCR)
    source: str  # "uia" | "ocr"
    role: str  # "Button", "Edit", "ToolTip", "Text", etc.
    name: str  # Sanitized visible text
    automation_id: str  # UIA AutomationId or Android viewIdResourceName
    help_text: str  # UIA HelpText (30013) or Android tooltipText
    rect_phys: RectPhys  # Physical virtual-desktop pixels
    is_enabled: bool | None = None
    is_password: bool | None = None
    is_scrollable: bool = False
    supports_invoke: bool = False
    supports_set_value: bool = False

    def __post_init__(self) -> None:
        _require_str(self.ref, "ref")
        _require_str(self.source, "source")
        _validate_node_ref(self.ref, self.source)
        _require_str(self.role, "role")
        _require_str(self.name, "name")
        _require_str(self.automation_id, "automation_id")
        _require_str(self.help_text, "help_text")
        if not isinstance(self.rect_phys, RectPhys):
            raise TypeError("rect_phys must be a RectPhys")
        _require_opt_bool(self.is_enabled, "is_enabled")
        _require_opt_bool(self.is_password, "is_password")
        _require_bool(self.is_scrollable, "is_scrollable")
        _require_bool(self.supports_invoke, "supports_invoke")
        _require_bool(self.supports_set_value, "supports_set_value")


@dataclass(frozen=True, slots=True)
class DeicticAnchor:
    """Pointer/selection context captured for a granted deictic lookup."""

    cursor_phys: tuple[int, int]
    cursor_norm_in_window: tuple[int, int] | None  # [0..1000] inside capture_rect_phys
    hovered_node_ref: str | None
    hovered_node_name: str | None
    selected_text: str | None  # Only after source and content clearance
    fg_hwnd: int
    fg_exe: str
    fg_title: str
    fg_verified_origin: str | None = None  # Validated complete URL/origin only
    fg_display_address: str | None = None  # Untrusted Omnibox text; restriction-only

    def __post_init__(self) -> None:
        _require_int_pair(self.cursor_phys, "cursor_phys")
        if self.cursor_norm_in_window is not None:
            nx, ny = _require_int_pair(self.cursor_norm_in_window, "cursor_norm_in_window")
            if not (0 <= nx <= 1000 and 0 <= ny <= 1000):
                raise ValueError(
                    f"cursor_norm_in_window must be within [0, 1000] (got {(nx, ny)})"
                )
        _require_opt_str(self.hovered_node_ref, "hovered_node_ref")
        _require_opt_str(self.hovered_node_name, "hovered_node_name")
        _require_opt_str(self.selected_text, "selected_text")
        _require_nonneg_int(self.fg_hwnd, "fg_hwnd")
        _require_str(self.fg_exe, "fg_exe")
        _require_str(self.fg_title, "fg_title")
        _require_opt_str(self.fg_verified_origin, "fg_verified_origin")
        _require_opt_str(self.fg_display_address, "fg_display_address")


@dataclass(frozen=True, slots=True)
class HudViewModel:
    """Read-only display payload pushed to the passive HUD overlay."""

    mode: ExecutionMode
    state: RuntimeState
    message: str = ""
    highlight_rect_phys: RectPhys | None = None
    highlight_label: str | None = None
    target_ref: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.mode, ExecutionMode):
            raise TypeError("mode must be an ExecutionMode")
        if not isinstance(self.state, RuntimeState):
            raise TypeError("state must be a RuntimeState")
        _require_str(self.message, "message")
        if self.highlight_rect_phys is not None and not isinstance(
            self.highlight_rect_phys, RectPhys
        ):
            raise ValueError("highlight_rect_phys must be a RectPhys or None")
        _require_opt_str(self.highlight_label, "highlight_label")
        _require_opt_str(self.target_ref, "target_ref")


@dataclass(frozen=True, slots=True)
class ObservationBundle:
    """Immutable observation snapshot with validated, duplicate-free node map."""

    obs_id: str
    session_id: str
    task_id: str
    source_id: str  # Process lifetime, window, document and display
    protection: str  # PERMITTED, RESTRICTED or UNKNOWN
    epoch_pair: EpochPair
    turn_gen: int
    captured_qpc: int
    capture_rect_phys: RectPhys  # Verified visible content and origin
    fg_hwnd: int
    fg_pid: int
    fg_exe: str
    fg_title: str
    fg_verified_origin: str | None  # Validated complete URL/origin only; None if uncertain
    fg_display_address: str | None  # Untrusted Omnibox text; restriction-only, never grants trust
    is_elevated: bool | None
    focused_is_password: bool | None
    has_auth_or_password_screen: bool | None
    is_secure_or_fullscreen_game: bool | None
    uia_timed_out: bool
    nodes: tuple[AffordanceNode, ...]
    frame_lease_id: str | None  # Valid only while a reader holds the slot
    thumb_160x90_hash: int | None
    _node_map: Mapping[str, AffordanceNode] = field(
        init=False, repr=False, compare=False, hash=False
    )

    def __post_init__(self) -> None:
        _require_nonempty_str(self.obs_id, "obs_id")
        _require_nonempty_str(self.session_id, "session_id")
        _require_nonempty_str(self.task_id, "task_id")
        _require_nonempty_str(self.source_id, "source_id")
        _require_str(self.protection, "protection")
        if self.protection not in VALID_PROTECTION_STATES:
            raise ValueError(
                f"protection must be one of {sorted(VALID_PROTECTION_STATES)} "
                f"(got {self.protection!r})"
            )
        w_epoch, c_epoch = _require_int_pair(self.epoch_pair, "epoch_pair")
        if w_epoch < 0 or c_epoch < 0:
            raise ValueError(f"epoch_pair entries must be >= 0 (got {(w_epoch, c_epoch)})")
        _require_nonneg_int(self.turn_gen, "turn_gen")
        _require_nonneg_int(self.captured_qpc, "captured_qpc")
        if not isinstance(self.capture_rect_phys, RectPhys):
            raise TypeError("capture_rect_phys must be a RectPhys")
        _require_nonneg_int(self.fg_hwnd, "fg_hwnd")
        _require_nonneg_int(self.fg_pid, "fg_pid")
        _require_str(self.fg_exe, "fg_exe")
        _require_str(self.fg_title, "fg_title")
        _require_opt_str(self.fg_verified_origin, "fg_verified_origin")
        _require_opt_str(self.fg_display_address, "fg_display_address")
        _require_opt_bool(self.is_elevated, "is_elevated")
        _require_opt_bool(self.focused_is_password, "focused_is_password")
        _require_opt_bool(self.has_auth_or_password_screen, "has_auth_or_password_screen")
        _require_opt_bool(self.is_secure_or_fullscreen_game, "is_secure_or_fullscreen_game")
        _require_bool(self.uia_timed_out, "uia_timed_out")
        _require_opt_str(self.frame_lease_id, "frame_lease_id")
        if self.thumb_160x90_hash is not None:
            _require_int(self.thumb_160x90_hash, "thumb_160x90_hash")

        if type(self.nodes) is not tuple:
            raise ValueError(f"nodes must be an immutable tuple (got {type(self.nodes).__name__})")

        node_dict: dict[str, AffordanceNode] = {}
        uia_count = 0
        ocr_count = 0
        for node in self.nodes:
            if not isinstance(node, AffordanceNode):
                raise TypeError(f"nodes entries must be AffordanceNode (got {type(node).__name__})")
            if node.ref in node_dict:
                raise ValueError(f"duplicate AffordanceNode ref {node.ref!r}")
            if node.source == "uia":
                uia_count += 1
                if uia_count > MAX_UIA_NODES:
                    raise ValueError(f"UIA node count exceeds MAX_UIA_NODES ({MAX_UIA_NODES})")
            else:
                ocr_count += 1
                if ocr_count > MAX_OCR_NODES:
                    raise ValueError(f"OCR node count exceeds MAX_OCR_NODES ({MAX_OCR_NODES})")
            node_dict[node.ref] = node

        object.__setattr__(self, "_node_map", MappingProxyType(node_dict))

    @property
    def node_map(self) -> Mapping[str, AffordanceNode]:
        return self._node_map


class DeviceOperator(Protocol):
    """Read-only observation and HUD interface visible to Guide mode."""

    async def observe(
        self, *, grant_id: str, need_image: bool = False, force_ocr: bool = False
    ) -> ObservationBundle: ...

    async def capture_deictic_anchor(self, *, grant_id: str) -> DeicticAnchor: ...

    def render_hud(self, view_model: HudViewModel) -> None: ...
