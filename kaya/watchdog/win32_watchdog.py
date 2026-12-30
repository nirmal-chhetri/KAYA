"""Offline-testable watchdog controller, owned-input journal, and Win32 Raw Input ABI.

Stdlib-only so WatchdogProc can import it under `python -B -S`.
All state-machine logic, event processing, owned-input cleanup planning, and SHM
publication run purely on synthetic values and `bytearray` / `memoryview` buffers.
Win32 Raw Input ctypes ABI structs and `argtypes`/`restype` declarations live under
`if sys.platform == "win32":` without installing live hooks or hotkeys on import.
"""

from __future__ import annotations

import pathlib
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

if __name__ == "__main__" and not __package__:
    _repo_root = str(pathlib.Path(__file__).resolve().parents[2])
    if _repo_root not in sys.path:
        sys.path.insert(0, _repo_root)

from kaya.watchdog.shm import (
    INT32_MAX,
    INT32_MIN,
    INT64_MAX,
    SESSION_ID_SIZE,
    ArmedState,
    HaltReason,
    ShmReadStatus,
    WatchdogLineWrite,
    read_core_line,
    read_watchdog_line,
    validate_session_object_name,
    write_watchdog_line,
)

# HID usage and Win32 Raw Input constants (winuser.h / hidusage.h)
HID_USAGE_PAGE_GENERIC: int = 0x01
HID_USAGE_GENERIC_MOUSE: int = 0x02
HID_USAGE_GENERIC_KEYBOARD: int = 0x06

RIDEV_REMOVE: int = 0x00000001
RIDEV_INPUTSINK: int = 0x00000100

RIM_TYPEMOUSE: int = 0
RIM_TYPEKEYBOARD: int = 1
RID_INPUT: int = 0x10000003

RI_MOUSE_LEFT_BUTTON_DOWN: int = 0x0001
RI_MOUSE_LEFT_BUTTON_UP: int = 0x0002
RI_KEY_MAKE: int = 0x00
RI_KEY_BREAK: int = 0x01

MOD_ALT: int = 0x0001
MOD_CONTROL: int = 0x0002
MOD_SHIFT: int = 0x0004
MOD_NOREPEAT: int = 0x4000

# Virtual-key codes
VK_BACK: int = 0x08
VK_SHIFT: int = 0x10
VK_CONTROL: int = 0x11
VK_MENU: int = 0x12
VK_ESCAPE: int = 0x1B
VK_SPACE: int = 0x20
VK_Y: int = 0x59
VK_LSHIFT: int = 0xA0
VK_RSHIFT: int = 0xA1
VK_LCONTROL: int = 0xA2
VK_RCONTROL: int = 0xA3
VK_LMENU: int = 0xA4
VK_RMENU: int = 0xA5

_CTRL_VKS: frozenset[int] = frozenset({VK_CONTROL, VK_LCONTROL, VK_RCONTROL})
_ALT_VKS: frozenset[int] = frozenset({VK_MENU, VK_LMENU, VK_RMENU})
_SHIFT_VKS: frozenset[int] = frozenset({VK_SHIFT, VK_LSHIFT, VK_RSHIFT})
_MODIFIER_FAMILIES: tuple[frozenset[int], ...] = (_SHIFT_VKS, _CTRL_VKS, _ALT_VKS)
_HALT_CHORD_VKS: frozenset[int] = _CTRL_VKS | _ALT_VKS | frozenset({VK_BACK})
_PTT_CHORD_VKS: frozenset[int] = _CTRL_VKS | _SHIFT_VKS | frozenset({VK_SPACE})


def _key_conflict_set(vk: int) -> frozenset[int]:
    """Return the full modifier family for a modifier VK, or {vk} otherwise."""
    for family in _MODIFIER_FAMILIES:
        if vk in family:
            return family
    return frozenset({vk})


def _require_exact_int(value: object, name: str, lo: int, hi: int) -> int:
    if type(value) is not int:
        raise ValueError(f"{name} must be an int (got {type(value).__name__})")
    if not lo <= value <= hi:
        raise ValueError(f"{name} out of range [{lo}, {hi}] (got {value})")
    return value


def _require_bool(value: object, name: str) -> bool:
    if type(value) is not bool:
        raise TypeError(f"{name} must be a bool (got {type(value).__name__})")
    return value


def _require_nonempty_str(value: object, name: str) -> str:
    if type(value) is not str:
        raise TypeError(f"{name} must be a str (got {type(value).__name__})")
    if not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


@dataclass(frozen=True, slots=True)
class WatchdogConfig:
    """Validated immutable configuration for WatchdogController."""

    session_id: bytes
    heartbeat_interval_ms: int = 100
    lease_timeout_ms: int = 300
    mouse_drift_px: int = 60
    double_esc_window_ms: int = 400

    def __post_init__(self) -> None:
        if type(self.session_id) is not bytes or len(self.session_id) != SESSION_ID_SIZE:
            raise ValueError(f"session_id must be exactly {SESSION_ID_SIZE} bytes")
        if self.session_id == b"\x00" * SESSION_ID_SIZE:
            raise ValueError("session_id must not be all zeros")
        _require_exact_int(self.heartbeat_interval_ms, "heartbeat_interval_ms", 1, INT32_MAX)
        _require_exact_int(self.lease_timeout_ms, "lease_timeout_ms", 1, INT32_MAX)
        _require_exact_int(self.mouse_drift_px, "mouse_drift_px", 1, INT32_MAX)
        _require_exact_int(self.double_esc_window_ms, "double_esc_window_ms", 1, INT32_MAX)


@dataclass(frozen=True, slots=True)
class RawKeyboardEvent:
    """Synthetic or decoded Win32 Raw Input keyboard transition."""

    vk_code: int
    is_down: bool
    qpc_ms: int
    h_device: int = 1
    is_injected: bool = False

    def __post_init__(self) -> None:
        _require_exact_int(self.vk_code, "vk_code", 0, 0xFFFF)
        _require_bool(self.is_down, "is_down")
        _require_exact_int(self.qpc_ms, "qpc_ms", 0, INT64_MAX)
        _require_exact_int(self.h_device, "h_device", 0, INT64_MAX)
        _require_bool(self.is_injected, "is_injected")


@dataclass(frozen=True, slots=True)
class RawMouseEvent:
    """Synthetic or decoded Win32 Raw Input mouse / Precision Touchpad sample.

    Explicitly accepts `h_device == 0` as physical hardware input (Windows
    Precision Touchpads commonly deliver `RAWINPUTHEADER.hDevice == NULL`).
    Only `is_injected=True` marks non-physical injected input.
    """

    x: int
    y: int
    qpc_ms: int
    left_down: bool = False
    h_device: int = 0
    is_injected: bool = False

    def __post_init__(self) -> None:
        _require_exact_int(self.x, "x", INT32_MIN, INT32_MAX)
        _require_exact_int(self.y, "y", INT32_MIN, INT32_MAX)
        _require_exact_int(self.qpc_ms, "qpc_ms", 0, INT64_MAX)
        _require_bool(self.left_down, "left_down")
        _require_exact_int(self.h_device, "h_device", 0, INT64_MAX)
        _require_bool(self.is_injected, "is_injected")


class CleanupKind(StrEnum):
    KEY_UP = "key_up"
    BUTTON_UP = "button_up"


@dataclass(frozen=True, slots=True)
class CleanupAction:
    """Single synthetic release step for a confirmed agent-owned input."""

    kind: CleanupKind
    code: int | str

    def __post_init__(self) -> None:
        if not isinstance(self.kind, CleanupKind):
            raise TypeError("kind must be a CleanupKind")
        if self.kind is CleanupKind.KEY_UP:
            _require_exact_int(self.code, "code", 0, 0xFFFF)
        else:
            _require_nonempty_str(self.code, "code")


class OwnedInputJournal:
    """Per-side key/button ownership tracker and single-owner halt cleanup planner (AC-04).

    Never allows the agent to claim a key or button currently held by the user,
    elects at most one cleanup owner, emits zero cleanup in `ArmedState.GUIDE`,
    releases confirmed agent-owned inputs at most once per halt cycle, and tracks
    any failed or unconfirmed releases as unresolved residual risk.
    """

    def __init__(self) -> None:
        self._user_held_keys: set[int] = set()
        self._user_held_buttons: set[str] = set()
        self._agent_owned_keys: set[int] = set()
        self._agent_owned_buttons: set[str] = set()
        self._cleanup_owner: str | None = None
        self._cleanup_completed: bool = False
        self._unresolved_owned_inputs: set[CleanupAction] = set()

    @property
    def user_held_keys(self) -> set[int]:
        return set(self._user_held_keys)

    @property
    def user_held_buttons(self) -> set[str]:
        return set(self._user_held_buttons)

    @property
    def agent_owned_keys(self) -> set[int]:
        return set(self._agent_owned_keys)

    @property
    def agent_owned_buttons(self) -> set[str]:
        return set(self._agent_owned_buttons)

    @property
    def cleanup_owner(self) -> str | None:
        return self._cleanup_owner

    @property
    def unresolved_owned_inputs(self) -> set[CleanupAction]:
        return set(self._unresolved_owned_inputs)

    @property
    def has_unresolved_inputs(self) -> bool:
        return bool(
            self._unresolved_owned_inputs
            or self._agent_owned_keys
            or self._agent_owned_buttons
        )

    def record_user_key(self, vk: int, is_down: bool) -> None:
        code = _require_exact_int(vk, "vk", 0, 0xFFFF)
        down = _require_bool(is_down, "is_down")
        if down:
            self._user_held_keys.add(code)
            # Physical user press supersedes any agent claim in the same modifier family.
            self._agent_owned_keys.difference_update(_key_conflict_set(code))
        else:
            self._user_held_keys.discard(code)

    def record_agent_key(self, vk: int, is_down: bool) -> bool:
        code = _require_exact_int(vk, "vk", 0, 0xFFFF)
        down = _require_bool(is_down, "is_down")
        if down:
            if self._user_held_keys & _key_conflict_set(code):
                return False
            self._agent_owned_keys.add(code)
            return True
        if code in self._agent_owned_keys:
            self._agent_owned_keys.remove(code)
            return True
        return False

    def record_user_button(self, button: str, is_down: bool) -> None:
        name = _require_nonempty_str(button, "button")
        down = _require_bool(is_down, "is_down")
        if down:
            self._user_held_buttons.add(name)
            self._agent_owned_buttons.discard(name)
        else:
            self._user_held_buttons.discard(name)

    def record_agent_button(self, button: str, is_down: bool) -> bool:
        name = _require_nonempty_str(button, "button")
        down = _require_bool(is_down, "is_down")
        if down:
            if name in self._user_held_buttons:
                return False
            self._agent_owned_buttons.add(name)
            return True
        if name in self._agent_owned_buttons:
            self._agent_owned_buttons.remove(name)
            return True
        return False

    def elect_cleanup_owner(self, owner_id: str) -> bool:
        """Elect the sole cleanup owner. Refuses a second distinct owner."""
        owner = _require_nonempty_str(owner_id, "owner_id")
        if self._cleanup_owner is None:
            self._cleanup_owner = owner
            return True
        return self._cleanup_owner == owner

    def plan_halt_cleanup(
        self,
        *,
        armed_state: ArmedState,
        caller_id: str,
    ) -> tuple[CleanupAction, ...]:
        """Plan one-shot release of confirmed agent-owned inputs on halt.

        Returns an empty tuple in `ArmedState.GUIDE`, when `caller_id` is not
        the elected cleanup owner, or when cleanup has already run for this halt.
        """
        if not isinstance(armed_state, ArmedState):
            raise TypeError("armed_state must be an ArmedState")
        caller = _require_nonempty_str(caller_id, "caller_id")

        if armed_state is ArmedState.GUIDE:
            return ()
        if self._cleanup_owner is None or caller != self._cleanup_owner:
            return ()
        if self._cleanup_completed:
            return ()

        user_blocked_keys: set[int] = set()
        for user_vk in self._user_held_keys:
            user_blocked_keys.update(_key_conflict_set(user_vk))
        keys_to_release = sorted(self._agent_owned_keys - user_blocked_keys)
        buttons_to_release = sorted(self._agent_owned_buttons - self._user_held_buttons)

        actions: list[CleanupAction] = [
            CleanupAction(kind=CleanupKind.KEY_UP, code=vk) for vk in keys_to_release
        ]
        actions.extend(
            CleanupAction(kind=CleanupKind.BUTTON_UP, code=btn) for btn in buttons_to_release
        )
        planned = tuple(actions)

        self._agent_owned_keys.difference_update(keys_to_release)
        self._agent_owned_buttons.difference_update(buttons_to_release)
        # Keep planned releases unresolved until OS confirmation clears them.
        self._unresolved_owned_inputs.update(planned)
        self._cleanup_completed = True
        return planned

    def record_cleanup_result(
        self,
        *,
        planned: Sequence[CleanupAction],
        accepted_count: int,
    ) -> None:
        """Reconcile accepted OS cleanup count against planned actions.

        Any unaccepted tail (partial/zero acceptance) or out-of-range return
        marks the affected inputs as unresolved residual risk.
        """
        if type(accepted_count) is not int:
            raise ValueError("accepted_count must be an int")
        planned_tuple = tuple(planned)
        for action in planned_tuple:
            if not isinstance(action, CleanupAction):
                raise TypeError("planned must contain CleanupAction instances")

        total = len(planned_tuple)
        if accepted_count < 0 or accepted_count > total:
            self._unresolved_owned_inputs.update(planned_tuple)
            return

        for action in planned_tuple[:accepted_count]:
            self._unresolved_owned_inputs.discard(action)
        for action in planned_tuple[accepted_count:]:
            self._unresolved_owned_inputs.add(action)

    def record_unconfirmed_input(self, action: CleanupAction) -> None:
        """Explicitly record a failed or unconfirmed cleanup action as unresolved."""
        if not isinstance(action, CleanupAction):
            raise TypeError("action must be a CleanupAction")
        self._unresolved_owned_inputs.add(action)

    def resolve_input(self, action: CleanupAction) -> None:
        """Clear an unresolved input once independent evidence confirms release."""
        if not isinstance(action, CleanupAction):
            raise TypeError("action must be a CleanupAction")
        self._unresolved_owned_inputs.discard(action)

    def reset_cleanup_cycle(self) -> None:
        """Re-arm one-shot cleanup planning after an explicit resume succeeds."""
        self._cleanup_completed = False


class SignalSink(Protocol):
    """Event sink interface for manual-reset HaltEvent and auto-reset PttEvent."""

    def signal_halt(self) -> None: ...

    def reset_halt(self) -> None: ...

    def signal_ptt(self) -> None: ...

    def is_halt_signaled(self) -> bool: ...


class FakeSignalSink:
    """Pure in-memory SignalSink for synthetic offline watchdog tests."""

    def __init__(self, *, on_reset_halt: Callable[[], None] | None = None) -> None:
        self._halt_signaled: bool = False
        self._halt_signal_count: int = 0
        self._halt_reset_count: int = 0
        self._ptt_signal_count: int = 0
        self._events: list[str] = []
        self._on_reset_halt = on_reset_halt

    @property
    def halt_signal_count(self) -> int:
        return self._halt_signal_count

    @property
    def halt_reset_count(self) -> int:
        return self._halt_reset_count

    @property
    def ptt_signal_count(self) -> int:
        return self._ptt_signal_count

    @property
    def events(self) -> tuple[str, ...]:
        return tuple(self._events)

    def signal_halt(self) -> None:
        self._halt_signaled = True
        self._halt_signal_count += 1
        self._events.append("signal_halt")

    def reset_halt(self) -> None:
        self._halt_signaled = False
        self._halt_reset_count += 1
        self._events.append("reset_halt")
        if self._on_reset_halt is not None:
            self._on_reset_halt()

    def signal_ptt(self) -> None:
        self._ptt_signal_count += 1
        self._events.append("signal_ptt")

    def is_halt_signaled(self) -> bool:
        return self._halt_signaled


class WatchdogController:
    """Pure, deterministic watchdog state machine and Cache Line 1 publisher.

    Reads CoreHostProc's Cache Line 0 via `read_core_line` (failing closed into
    `HaltReason.HEARTBEAT_LOST` on any non-OK status), writes WatchdogProc's
    Cache Line 1 via `write_watchdog_line`, drives `SignalSink`, and enforces
    explicit post-resume reset verification per docs/11 Subsystem 2.
    """

    def __init__(
        self,
        shm_buf: bytearray | memoryview,
        config: WatchdogConfig,
        sink: SignalSink,
        journal: OwnedInputJournal,
        *,
        use_fence: bool = False,
    ) -> None:
        if isinstance(shm_buf, memoryview):
            if shm_buf.readonly:
                raise ValueError("shm_buf must be writable")
            if not shm_buf.c_contiguous:
                raise ValueError("shm_buf must be contiguous")
        elif not isinstance(shm_buf, bytearray):
            raise TypeError(
                f"shm_buf must be bytearray or writable memoryview (got {type(shm_buf).__name__})"
            )
        if not isinstance(config, WatchdogConfig):
            raise TypeError("config must be a WatchdogConfig")
        if not isinstance(journal, OwnedInputJournal):
            raise TypeError("journal must be an OwnedInputJournal")
        _require_bool(use_fence, "use_fence")

        self._shm_buf: bytearray | memoryview = shm_buf
        self._config = config
        self._sink = sink
        self._journal = journal
        self._use_fence = use_fence

        # Published Line 1 state
        self._watchdog_epoch: int = 0
        self._halt_reason: HaltReason = HaltReason.NONE
        self._ptt_held: bool = False
        self._ptt_press_seq: int = 0
        self._last_hw_left_down_qpc: int = 0
        self._hw_approve_seq: int = 0
        self._last_guide_click_xy: tuple[int, int] = (0, 0)
        self._guide_click_seq: int = 0
        self._watchdog_heartbeat_qpc: int = 0

        # Internal stop latch and physical key state
        self._halted: bool = False
        self._pressed_vks: set[int] = set()
        self._last_esc_down_qpc: int | None = None

    @property
    def config(self) -> WatchdogConfig:
        return self._config

    @property
    def journal(self) -> OwnedInputJournal:
        return self._journal

    @property
    def is_halted(self) -> bool:
        return self._halted

    @property
    def halt_reason(self) -> HaltReason:
        return self._halt_reason

    @property
    def watchdog_epoch(self) -> int:
        return self._watchdog_epoch

    @property
    def ptt_held(self) -> bool:
        return self._ptt_held

    @property
    def ptt_press_seq(self) -> int:
        return self._ptt_press_seq

    @property
    def last_hw_left_down_qpc(self) -> int:
        return self._last_hw_left_down_qpc

    @property
    def hw_approve_seq(self) -> int:
        return self._hw_approve_seq

    @property
    def last_guide_click_xy(self) -> tuple[int, int]:
        return self._last_guide_click_xy

    @property
    def guide_click_seq(self) -> int:
        return self._guide_click_seq

    @property
    def watchdog_heartbeat_qpc(self) -> int:
        return self._watchdog_heartbeat_qpc

    def _ctrl_held(self) -> bool:
        return bool(self._pressed_vks & _CTRL_VKS)

    def _alt_held(self) -> bool:
        return bool(self._pressed_vks & _ALT_VKS)

    def _shift_held(self) -> bool:
        return bool(self._pressed_vks & _SHIFT_VKS)

    def _current_line_write(self) -> WatchdogLineWrite:
        return WatchdogLineWrite(
            watchdog_epoch=self._watchdog_epoch,
            halt_reason=self._halt_reason,
            ptt_held=self._ptt_held,
            ptt_press_seq=self._ptt_press_seq,
            last_hw_left_down_qpc=self._last_hw_left_down_qpc,
            hw_approve_seq=self._hw_approve_seq,
            last_guide_click_xy=self._last_guide_click_xy,
            guide_click_seq=self._guide_click_seq,
            watchdog_heartbeat_qpc=self._watchdog_heartbeat_qpc,
        )

    def _try_publish_watchdog_line(self) -> bool:
        try:
            write_watchdog_line(
                self._shm_buf,
                self._current_line_write(),
                use_fence=self._use_fence,
            )
            return True
        except ValueError:
            return False

    def _publish_or_fail_closed(self) -> None:
        if not self._try_publish_watchdog_line():
            self._trigger_liveness_halt()

    def _trigger_halt(self, reason: HaltReason) -> None:
        if reason is HaltReason.NONE:
            raise ValueError("halt reason must not be NONE")
        self._halted = True
        self._halt_reason = reason
        self._ptt_held = False
        self._watchdog_epoch += 1
        # Signal immediately before SHM publication, then again after publication.
        self._sink.signal_halt()
        self._try_publish_watchdog_line()
        self._sink.signal_halt()

    def _trigger_liveness_halt(self) -> None:
        if self._halted and self._halt_reason is HaltReason.HEARTBEAT_LOST:
            self._sink.signal_halt()
            self._try_publish_watchdog_line()
            self._sink.signal_halt()
            return
        self._trigger_halt(HaltReason.HEARTBEAT_LOST)

    def _is_core_heartbeat_fresh(self, *, core_heartbeat_qpc: int, now_qpc_ms: int) -> bool:
        if core_heartbeat_qpc < 0:
            return False
        return 0 <= (now_qpc_ms - core_heartbeat_qpc) <= self._config.lease_timeout_ms

    def on_keyboard(self, event: RawKeyboardEvent) -> None:
        """Process one Raw Input keyboard event (physical events only)."""
        if not isinstance(event, RawKeyboardEvent):
            raise TypeError("event must be a RawKeyboardEvent")
        if event.is_injected:
            return

        vk = event.vk_code
        was_down = vk in self._pressed_vks
        self._journal.record_user_key(vk, event.is_down)

        if not event.is_down:
            self._pressed_vks.discard(vk)
            if self._ptt_held and vk in _PTT_CHORD_VKS:
                self._ptt_held = False
                self._publish_or_fail_closed()
            return

        self._pressed_vks.add(vk)

        # Priority 1A: Physical emergency chord Ctrl+Alt+Backspace.
        if (
            vk in _HALT_CHORD_VKS
            and (vk == VK_BACK or not was_down)
            and self._ctrl_held()
            and self._alt_held()
            and VK_BACK in self._pressed_vks
        ):
            self._last_esc_down_qpc = None
            self._trigger_halt(HaltReason.HOTKEY)
            return

        # Priority 1B: Physical double-Escape within double_esc_window_ms.
        if vk == VK_ESCAPE:
            if was_down:
                return
            prev_esc = self._last_esc_down_qpc
            if prev_esc is not None:
                delta = event.qpc_ms - prev_esc
                if delta < 0:
                    return
                if delta <= self._config.double_esc_window_ms:
                    self._last_esc_down_qpc = None
                    self._trigger_halt(HaltReason.ESC_DOUBLE)
                    return
            self._last_esc_down_qpc = event.qpc_ms
            return

        # Priority 2: Physical PTT chord Ctrl+Shift+Space (blocked while halted).
        if (
            vk in _PTT_CHORD_VKS
            and self._ctrl_held()
            and self._shift_held()
            and not self._alt_held()
            and VK_SPACE in self._pressed_vks
        ):
            if not self._halted and not self._ptt_held:
                self._ptt_held = True
                self._ptt_press_seq += 1
                self._publish_or_fail_closed()
                self._sink.signal_ptt()
            return

        # Priority 3: Physical Ctrl+Alt+Y make ONLY during AWAIT_HUMAN (and not halted).
        if (
            vk == VK_Y
            and not was_down
            and self._ctrl_held()
            and self._alt_held()
            and not self._shift_held()
        ):
            core_res = read_core_line(
                self._shm_buf,
                expected_session_id=self._config.session_id,
                use_fence=self._use_fence,
            )
            if core_res.status is not ShmReadStatus.OK or core_res.snapshot is None:
                self._trigger_liveness_halt()
                return
            if not self._halted and core_res.snapshot.armed_state is ArmedState.AWAIT_HUMAN:
                self._hw_approve_seq += 1
                self._publish_or_fail_closed()

    def on_halt_hotkey(self) -> None:
        """Latch HaltReason.HOTKEY on WM_HOTKEY without sticking fake pressed keys."""
        self._last_esc_down_qpc = None
        self._trigger_halt(HaltReason.HOTKEY)

    def on_focus_or_device_lost(self) -> None:
        """Clear transient physical key/PTT state on focus or device loss."""
        self._pressed_vks.clear()
        self._last_esc_down_qpc = None
        if self._ptt_held:
            self._ptt_held = False
            self._publish_or_fail_closed()

    def on_mouse(self, event: RawMouseEvent) -> None:
        """Process one physical mouse / Precision Touchpad sample.

        Handles `h_device == 0` Precision Touchpads as physical input and NEVER
        suppresses `MOUSE_OVERRIDE` based on `inject_active_until_qpc`.
        """
        if not isinstance(event, RawMouseEvent):
            raise TypeError("event must be a RawMouseEvent")
        if event.is_injected:
            return

        core_res = read_core_line(
            self._shm_buf,
            expected_session_id=self._config.session_id,
            use_fence=self._use_fence,
        )
        if core_res.status is not ShmReadStatus.OK or core_res.snapshot is None:
            self._trigger_liveness_halt()
            return

        snap = core_res.snapshot
        if snap.armed_state is ArmedState.EXECUTING:
            dx = event.x - snap.expected_cursor_xy[0]
            dy = event.y - snap.expected_cursor_xy[1]
            limit = self._config.mouse_drift_px
            if (dx * dx) + (dy * dy) > (limit * limit):
                self._trigger_halt(HaltReason.MOUSE_OVERRIDE)
            return

        if snap.armed_state is ArmedState.AWAIT_HUMAN:
            if event.left_down and not self._halted:
                self._last_hw_left_down_qpc = event.qpc_ms
                self._publish_or_fail_closed()
            return

        if snap.armed_state is ArmedState.GUIDE and event.left_down and not self._halted:
            self._last_guide_click_xy = (event.x, event.y)
            self._guide_click_seq += 1
            self._publish_or_fail_closed()

    def on_tick(self, now_qpc_ms: int, *, core_alive: bool = True) -> None:
        """Advance watchdog heartbeat and verify peer liveness and core lease."""
        now = _require_exact_int(now_qpc_ms, "now_qpc_ms", 0, INT64_MAX)
        alive = _require_bool(core_alive, "core_alive")
        if now < self._watchdog_heartbeat_qpc:
            raise ValueError(
                f"now_qpc_ms must not decrease ({now} < {self._watchdog_heartbeat_qpc})"
            )

        self._watchdog_heartbeat_qpc = now

        if not alive:
            self._trigger_liveness_halt()
            return

        core_res = read_core_line(
            self._shm_buf,
            expected_session_id=self._config.session_id,
            use_fence=self._use_fence,
        )
        if core_res.status is not ShmReadStatus.OK or core_res.snapshot is None:
            self._trigger_liveness_halt()
            return

        if not self._is_core_heartbeat_fresh(
            core_heartbeat_qpc=core_res.snapshot.core_heartbeat_qpc,
            now_qpc_ms=now,
        ):
            self._trigger_liveness_halt()
            return

        self._publish_or_fail_closed()

    def try_reset_after_resume(
        self,
        *,
        now_qpc_ms: int,
        explicit_resume: bool,
        core_alive: bool = True,
        on_after_reset: Callable[[], None] | None = None,
    ) -> bool:
        """Reset HaltEvent only when every safety gate holds before AND after reset.

        Fails closed (re-latching and re-signaling HaltEvent) if a second STOP,
        SHM corruption, heartbeat expiry, or epoch change occurs at the reset
        boundary.
        """
        now = _require_exact_int(now_qpc_ms, "now_qpc_ms", 0, INT64_MAX)
        resume = _require_bool(explicit_resume, "explicit_resume")
        alive = _require_bool(core_alive, "core_alive")
        if on_after_reset is not None and not callable(on_after_reset):
            raise TypeError("on_after_reset must be callable or None")

        if not resume:
            return False
        if now < self._watchdog_heartbeat_qpc:
            return False
        if not alive:
            self._trigger_liveness_halt()
            return False
        if self._journal.has_unresolved_inputs:
            return False

        epoch_before = self._watchdog_epoch

        pre_core = read_core_line(
            self._shm_buf,
            expected_session_id=self._config.session_id,
            use_fence=self._use_fence,
        )
        if pre_core.status is not ShmReadStatus.OK or pre_core.snapshot is None:
            self._trigger_liveness_halt()
            return False
        if pre_core.snapshot.armed_state is not ArmedState.DISARMED:
            return False
        if pre_core.snapshot.halt_ack_epoch != epoch_before:
            return False
        if not self._is_core_heartbeat_fresh(
            core_heartbeat_qpc=pre_core.snapshot.core_heartbeat_qpc,
            now_qpc_ms=now,
        ):
            return False

        # All pre-reset gates passed: clear HaltEvent, then immediately re-read.
        self._sink.reset_halt()
        if on_after_reset is not None:
            on_after_reset()

        post_core = read_core_line(
            self._shm_buf,
            expected_session_id=self._config.session_id,
            use_fence=self._use_fence,
        )
        post_wd = read_watchdog_line(
            self._shm_buf,
            expected_session_id=self._config.session_id,
            use_fence=self._use_fence,
        )

        changed_or_unsafe = (
            self._watchdog_epoch != epoch_before
            or self._sink.is_halt_signaled()
            or self._journal.has_unresolved_inputs
            or post_core.status is not ShmReadStatus.OK
            or post_core.snapshot is None
            or post_core.snapshot.armed_state is not ArmedState.DISARMED
            or post_core.snapshot.halt_ack_epoch != epoch_before
            or not self._is_core_heartbeat_fresh(
                core_heartbeat_qpc=post_core.snapshot.core_heartbeat_qpc,
                now_qpc_ms=now,
            )
            or post_wd.status is not ShmReadStatus.OK
            or post_wd.snapshot is None
            or post_wd.snapshot.watchdog_epoch != epoch_before
        )
        if changed_or_unsafe:
            self._halted = True
            self._sink.signal_halt()
            return False

        self._halted = False
        self._halt_reason = HaltReason.NONE
        self._last_esc_down_qpc = None
        self._watchdog_heartbeat_qpc = max(self._watchdog_heartbeat_qpc, now)
        self._journal.reset_cleanup_cycle()
        if not self._try_publish_watchdog_line():
            self._trigger_liveness_halt()
            return False
        return True


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    from kaya.watchdog.shm import Win32Event

    class RAWINPUTHEADER(ctypes.Structure):
        """Win32 RAWINPUTHEADER (24 bytes on x64; pointer-sized hDevice at offset 8)."""

        _fields_ = [
            ("dwType", wintypes.DWORD),
            ("dwSize", wintypes.DWORD),
            ("hDevice", wintypes.HANDLE),
            ("wParam", wintypes.WPARAM),
        ]

    class _RAWMOUSE_BUTTONS(ctypes.Structure):
        _fields_ = [
            ("usButtonFlags", wintypes.USHORT),
            ("usButtonData", wintypes.USHORT),
        ]

    class _RAWMOUSE_UNION(ctypes.Union):
        _anonymous_ = ("_buttons",)
        _fields_ = [
            ("ulButtons", wintypes.ULONG),
            ("_buttons", _RAWMOUSE_BUTTONS),
        ]

    class RAWMOUSE(ctypes.Structure):
        """Win32 RAWMOUSE (24 bytes; usFlags at offset 0, usButtonFlags at offset 4)."""

        _anonymous_ = ("_u",)
        _fields_ = [
            ("usFlags", wintypes.USHORT),
            ("_u", _RAWMOUSE_UNION),
            ("ulRawButtons", wintypes.ULONG),
            ("lLastX", wintypes.LONG),
            ("lLastY", wintypes.LONG),
            ("ulExtraInformation", wintypes.ULONG),
        ]

    class RAWKEYBOARD(ctypes.Structure):
        """Win32 RAWKEYBOARD (16 bytes)."""

        _fields_ = [
            ("MakeCode", wintypes.USHORT),
            ("Flags", wintypes.USHORT),
            ("Reserved", wintypes.USHORT),
            ("VKey", wintypes.USHORT),
            ("Message", wintypes.UINT),
            ("ExtraInformation", wintypes.ULONG),
        ]

    class _RAWINPUT_DATA(ctypes.Union):
        _fields_ = [
            ("mouse", RAWMOUSE),
            ("keyboard", RAWKEYBOARD),
        ]

    class RAWINPUT(ctypes.Structure):
        """Win32 RAWINPUT header + mouse/keyboard data union (48 bytes on x64)."""

        _fields_ = [
            ("header", RAWINPUTHEADER),
            ("data", _RAWINPUT_DATA),
        ]

    class RAWINPUTDEVICE(ctypes.Structure):
        """Win32 RAWINPUTDEVICE (16 bytes on x64; hwndTarget is NULL for RIDEV_REMOVE)."""

        _fields_ = [
            ("usUsagePage", wintypes.USHORT),
            ("usUsage", wintypes.USHORT),
            ("dwFlags", wintypes.DWORD),
            ("hwndTarget", wintypes.HWND),
        ]

    if ctypes.sizeof(ctypes.c_void_p) == 8:
        if ctypes.sizeof(RAWINPUTHEADER) != 24:
            raise AssertionError(
                f"RAWINPUTHEADER x64 size mismatch: {ctypes.sizeof(RAWINPUTHEADER)} != 24"
            )
        if ctypes.sizeof(RAWMOUSE) != 24:
            raise AssertionError(f"RAWMOUSE x64 size mismatch: {ctypes.sizeof(RAWMOUSE)} != 24")
        if RAWMOUSE.usFlags.offset != 0 or RAWMOUSE.usButtonFlags.offset != 4:
            raise AssertionError("RAWMOUSE field offset mismatch")
        if ctypes.sizeof(RAWKEYBOARD) != 16:
            raise AssertionError(
                f"RAWKEYBOARD x64 size mismatch: {ctypes.sizeof(RAWKEYBOARD)} != 16"
            )
        if ctypes.sizeof(RAWINPUTDEVICE) != 16:
            raise AssertionError(
                f"RAWINPUTDEVICE x64 size mismatch: {ctypes.sizeof(RAWINPUTDEVICE)} != 16"
            )

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _user32.RegisterRawInputDevices.argtypes = [
        ctypes.POINTER(RAWINPUTDEVICE),
        wintypes.UINT,
        wintypes.UINT,
    ]
    _user32.RegisterRawInputDevices.restype = wintypes.BOOL

    _user32.GetRawInputData.argtypes = [
        wintypes.HANDLE,
        wintypes.UINT,
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.UINT),
        wintypes.UINT,
    ]
    _user32.GetRawInputData.restype = wintypes.UINT

    _user32.RegisterHotKey.argtypes = [
        wintypes.HWND,
        ctypes.c_int,
        wintypes.UINT,
        wintypes.UINT,
    ]
    _user32.RegisterHotKey.restype = wintypes.BOOL

    _user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.UnregisterHotKey.restype = wintypes.BOOL

    _user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    _user32.GetCursorPos.restype = wintypes.BOOL

    _kernel32.QueryPerformanceCounter.argtypes = [ctypes.POINTER(ctypes.c_int64)]
    _kernel32.QueryPerformanceCounter.restype = wintypes.BOOL

    _kernel32.QueryPerformanceFrequency.argtypes = [ctypes.POINTER(ctypes.c_int64)]
    _kernel32.QueryPerformanceFrequency.restype = wintypes.BOOL

    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE

    _kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _kernel32.WaitForSingleObject.restype = wintypes.DWORD

    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL

    def build_remove_mouse_device() -> RAWINPUTDEVICE:
        """Build a RIDEV_REMOVE mouse registration with NULL hwndTarget (docs/11 Subsystem 2)."""
        return RAWINPUTDEVICE(
            usUsagePage=HID_USAGE_PAGE_GENERIC,
            usUsage=HID_USAGE_GENERIC_MOUSE,
            dwFlags=RIDEV_REMOVE,
            hwndTarget=None,
        )

    def build_keyboard_device(hwnd_target: int) -> RAWINPUTDEVICE:
        """Build a RIDEV_INPUTSINK keyboard Raw Input descriptor for a message window."""
        hwnd = _require_exact_int(hwnd_target, "hwnd_target", 1, INT64_MAX)
        return RAWINPUTDEVICE(
            usUsagePage=HID_USAGE_PAGE_GENERIC,
            usUsage=HID_USAGE_GENERIC_KEYBOARD,
            dwFlags=RIDEV_INPUTSINK,
            hwndTarget=hwnd,
        )

    def build_mouse_device(hwnd_target: int) -> RAWINPUTDEVICE:
        """Build a RIDEV_INPUTSINK mouse Raw Input descriptor for states 2 and 4."""
        hwnd = _require_exact_int(hwnd_target, "hwnd_target", 1, INT64_MAX)
        return RAWINPUTDEVICE(
            usUsagePage=HID_USAGE_PAGE_GENERIC,
            usUsage=HID_USAGE_GENERIC_MOUSE,
            dwFlags=RIDEV_INPUTSINK,
            hwndTarget=hwnd,
        )

    class Win32SignalSink:
        """SignalSink adapter wrapping Win32Event handles for HaltEvent and PttEvent."""

        def __init__(self, *, halt_event: Win32Event, ptt_event: Win32Event) -> None:
            if not isinstance(halt_event, Win32Event):
                raise TypeError("halt_event must be a Win32Event")
            if not isinstance(ptt_event, Win32Event):
                raise TypeError("ptt_event must be a Win32Event")
            if halt_event.is_closed or ptt_event.is_closed:
                raise ValueError("halt_event and ptt_event must be open")
            self._halt_event = halt_event
            self._ptt_event = ptt_event

        def signal_halt(self) -> None:
            self._halt_event.set()

        def reset_halt(self) -> None:
            self._halt_event.reset()

        def signal_ptt(self) -> None:
            self._ptt_event.set()

        def is_halt_signaled(self) -> bool:
            return self._halt_event.is_signaled()

    def decode_raw_input_buffer(
        buf: bytes | bytearray,
        *,
        now_qpc_ms: int,
        cursor_xy: tuple[int, int] = (0, 0),
    ) -> RawKeyboardEvent | RawMouseEvent | None:
        """Decode a Win32 GetRawInputData payload into a keyboard or mouse event.

        Handles exact-size keyboard buffers (40 bytes on x64 < sizeof(RAWINPUT) 48)
        without raising BufferError/ValueError, and reads `RAWMOUSE.usButtonFlags`
        via the anonymous union field.
        """
        hdr_sz = ctypes.sizeof(RAWINPUTHEADER)
        if len(buf) < hdr_sz:
            return None
        padded = bytearray(max(len(buf), ctypes.sizeof(RAWINPUT)))
        padded[: len(buf)] = buf
        raw_pkt = RAWINPUT.from_buffer(padded)
        h_dev = int(raw_pkt.header.hDevice or 0)
        if raw_pkt.header.dwType == RIM_TYPEKEYBOARD:
            if len(buf) < hdr_sz + ctypes.sizeof(RAWKEYBOARD):
                return None
            kb = raw_pkt.data.keyboard
            return RawKeyboardEvent(
                vk_code=int(kb.VKey),
                is_down=(int(kb.Flags) & RI_KEY_BREAK) == 0,
                qpc_ms=now_qpc_ms,
                h_device=h_dev,
            )
        if raw_pkt.header.dwType == RIM_TYPEMOUSE:
            if len(buf) < hdr_sz + ctypes.sizeof(RAWMOUSE):
                return None
            ms = raw_pkt.data.mouse
            btn_flags = int(ms.usButtonFlags)
            return RawMouseEvent(
                x=int(cursor_xy[0]),
                y=int(cursor_xy[1]),
                qpc_ms=now_qpc_ms,
                h_device=h_dev,
                left_down=bool(btn_flags & RI_MOUSE_LEFT_BUTTON_DOWN),
            )
        return None


@dataclass(frozen=True, slots=True)
class WatchdogLaunchArgs:
    """Validated CLI arguments for standalone -S WatchdogProc launch."""

    shm_name: str
    halt_event_name: str
    ptt_event_name: str
    parent_pid: int
    session_id: bytes

    def __post_init__(self) -> None:
        validate_session_object_name(self.shm_name)
        validate_session_object_name(self.halt_event_name)
        validate_session_object_name(self.ptt_event_name)
        _require_exact_int(self.parent_pid, "parent_pid", 1, INT32_MAX)
        if type(self.session_id) is not bytes or len(self.session_id) != SESSION_ID_SIZE:
            raise ValueError(f"session_id must be exactly {SESSION_ID_SIZE} bytes")
        if self.session_id == b"\x00" * SESSION_ID_SIZE:
            raise ValueError("session_id must not be all zeros")


def parse_watchdog_argv(argv: Sequence[str]) -> WatchdogLaunchArgs:
    """Parse and strictly validate WatchdogProc CLI arguments."""
    if len(argv) != 5:
        raise ValueError(
            "expected 5 args: <shm_name> <halt_event_name> <ptt_event_name> "
            "<parent_pid> <session_id_hex>"
        )
    shm_name, halt_name, ptt_name, raw_pid, raw_session = argv
    if not raw_pid.isascii() or not raw_pid.isdigit():
        raise ValueError(f"parent_pid must be a positive integer (got {raw_pid!r})")
    parent_pid = int(raw_pid)
    if len(raw_session) != SESSION_ID_SIZE * 2 or not all(
        ch in "0123456789abcdefABCDEF" for ch in raw_session
    ):
        raise ValueError(
            f"session_id_hex must be {SESSION_ID_SIZE * 2} hex characters"
        )
    return WatchdogLaunchArgs(
        shm_name=shm_name,
        halt_event_name=halt_name,
        ptt_event_name=ptt_name,
        parent_pid=parent_pid,
        session_id=bytes.fromhex(raw_session),
    )


def build_watchdog_popen_args(
    script_path: pathlib.Path,
    *,
    shm_name: str,
    halt_event_name: str,
    ptt_event_name: str,
    parent_pid: int,
    session_id_hex: str,
) -> tuple[str, ...]:
    """Build the verified `-S` direct script Popen argument tuple for WatchdogProc."""
    if not isinstance(script_path, pathlib.Path):
        raise TypeError("script_path must be a pathlib.Path")
    if not script_path.is_absolute() or script_path.suffix != ".py":
        raise ValueError(f"script_path must be an absolute .py path (got {script_path!r})")
    parsed = parse_watchdog_argv(
        (shm_name, halt_event_name, ptt_event_name, str(parent_pid), session_id_hex)
    )
    return (
        sys.executable,
        "-S",
        str(script_path.resolve()),
        parsed.shm_name,
        parsed.halt_event_name,
        parsed.ptt_event_name,
        str(parsed.parent_pid),
        parsed.session_id.hex(),
    )


def run_watchdog_main(argv: Sequence[str]) -> int:
    """Standalone stdlib-only WatchdogProc entrypoint (supports `python -B -S`)."""
    if len(argv) == 1 and argv[0] in ("-h", "--help"):
        print(
            "KAYA WatchdogProc (-S isolated): "
            "win32_watchdog.py <shm_name> <halt_evt> <ptt_evt> <parent_pid> <session_id_hex>"
        )
        return 0
    try:
        launch = parse_watchdog_argv(argv)
    except ValueError as exc:
        sys.stderr.write(f"WatchdogProc argument error: {exc}\n")
        return 2

    if sys.platform != "win32":
        sys.stderr.write("WatchdogProc live message pump requires Windows\n")
        return 1

    from kaya.watchdog.shm import WatchdogShm

    _hwnd_message = ctypes.c_void_p(-3)
    _dpi_pmv2 = ctypes.c_void_p(-4)
    _id_halt_hotkey = 1
    _id_ptt_hotkey = 2
    _pm_remove = 0x0001
    _wm_quit = 0x0012
    _wm_input = 0x00FF
    _wm_hotkey = 0x0312
    _qs_allinput = 0x04FF
    _synchronize = 0x00100000
    _wait_object_0 = 0x00000000

    class _MSG(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("message", wintypes.UINT),
            ("wParam", wintypes.WPARAM),
            ("lParam", wintypes.LPARAM),
            ("time", wintypes.DWORD),
            ("pt", wintypes.POINT),
        ]

    _user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    _user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
    _user32.SetProcessDpiAwarenessContext(_dpi_pmv2)

    _user32.CreateWindowExW.argtypes = [
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.HMENU,
        wintypes.HINSTANCE,
        wintypes.LPVOID,
    ]
    _user32.CreateWindowExW.restype = wintypes.HWND
    _user32.DestroyWindow.argtypes = [wintypes.HWND]
    _user32.DestroyWindow.restype = wintypes.BOOL
    _user32.PeekMessageW.argtypes = [
        ctypes.POINTER(_MSG),
        wintypes.HWND,
        wintypes.UINT,
        wintypes.UINT,
        wintypes.UINT,
    ]
    _user32.PeekMessageW.restype = wintypes.BOOL
    _user32.MsgWaitForMultipleObjects.argtypes = [
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
        wintypes.BOOL,
        wintypes.DWORD,
        wintypes.DWORD,
    ]
    _user32.MsgWaitForMultipleObjects.restype = wintypes.DWORD

    parent_handle = _kernel32.OpenProcess(_synchronize, False, launch.parent_pid)
    if not parent_handle:
        return 1

    hwnd: int | None = None
    halt_registered = False
    ptt_registered = False
    mouse_registered = False
    try:
        with (
            WatchdogShm.open(
                name=launch.shm_name,
                expected_session_id=launch.session_id,
            ) as shm,
            Win32Event.open(name=launch.halt_event_name) as halt_evt,
            Win32Event.open(name=launch.ptt_event_name) as ptt_evt,
        ):
            hwnd_raw = _user32.CreateWindowExW(
                0, "STATIC", "KayaWatchdogMsg", 0, 0, 0, 0, 0, _hwnd_message, None, None, None
            )
            if not hwnd_raw:
                halt_evt.set()
                return 1
            hwnd = int(hwnd_raw)

            halt_registered = bool(
                _user32.RegisterHotKey(
                    hwnd, _id_halt_hotkey, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_BACK
                )
            )
            ptt_registered = bool(
                _user32.RegisterHotKey(
                    hwnd, _id_ptt_hotkey, MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, VK_SPACE
                )
            )
            kbd_dev = build_keyboard_device(hwnd)
            kbd_ok = bool(
                _user32.RegisterRawInputDevices(
                    ctypes.byref(kbd_dev), 1, ctypes.sizeof(RAWINPUTDEVICE)
                )
            )
            if not (halt_registered and ptt_registered and kbd_ok):
                halt_evt.set()
                return 1

            sink = Win32SignalSink(halt_event=halt_evt, ptt_event=ptt_evt)
            journal = OwnedInputJournal()
            ctrl = WatchdogController(
                shm_buf=shm.view,
                config=WatchdogConfig(session_id=launch.session_id),
                sink=sink,
                journal=journal,
                use_fence=True,
            )
            qpc_freq = ctypes.c_int64(0)
            _kernel32.QueryPerformanceFrequency(ctypes.byref(qpc_freq))
            freq = max(1, int(qpc_freq.value))

            def _now_ms() -> int:
                qpc = ctypes.c_int64(0)
                _kernel32.QueryPerformanceCounter(ctypes.byref(qpc))
                return (int(qpc.value) * 1000) // freq

            def _handle_wm_input(lparam: int) -> None:
                size = wintypes.UINT(0)
                hdr_sz = ctypes.sizeof(RAWINPUTHEADER)
                _user32.GetRawInputData(
                    ctypes.c_void_p(lparam), RID_INPUT, None, ctypes.byref(size), hdr_sz
                )
                if size.value < hdr_sz or size.value > 256:
                    return
                buf = (ctypes.c_ubyte * size.value)()
                got = _user32.GetRawInputData(
                    ctypes.c_void_p(lparam),
                    RID_INPUT,
                    ctypes.byref(buf),
                    ctypes.byref(size),
                    hdr_sz,
                )
                if got == 0xFFFFFFFF or got < hdr_sz:
                    return
                pt = wintypes.POINT()
                _user32.GetCursorPos(ctypes.byref(pt))
                decoded = decode_raw_input_buffer(
                    bytes(buf[:got]),
                    now_qpc_ms=_now_ms(),
                    cursor_xy=(int(pt.x), int(pt.y)),
                )
                if isinstance(decoded, RawKeyboardEvent):
                    ctrl.on_keyboard(decoded)
                elif isinstance(decoded, RawMouseEvent):
                    ctrl.on_mouse(decoded)

            handles = (wintypes.HANDLE * 1)(parent_handle)
            msg = _MSG()
            while True:
                wait_rc = _user32.MsgWaitForMultipleObjects(1, handles, False, 10, _qs_allinput)
                if wait_rc == _wait_object_0:
                    ctrl.on_tick(_now_ms(), core_alive=False)
                    break
                while _user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, _pm_remove):
                    if msg.message == _wm_quit:
                        return 0
                    if msg.message == _wm_input:
                        _handle_wm_input(int(msg.lParam))
                    elif msg.message == _wm_hotkey and int(msg.wParam) == _id_halt_hotkey:
                        ctrl.on_halt_hotkey()
                core_res = shm.read_core()
                want_mouse = (
                    core_res.status is ShmReadStatus.OK
                    and core_res.snapshot is not None
                    and core_res.snapshot.armed_state
                    in (ArmedState.EXECUTING, ArmedState.AWAIT_HUMAN, ArmedState.GUIDE)
                )
                if want_mouse and not mouse_registered:
                    m_dev = build_mouse_device(hwnd)
                    mouse_registered = bool(
                        _user32.RegisterRawInputDevices(
                            ctypes.byref(m_dev), 1, ctypes.sizeof(RAWINPUTDEVICE)
                        )
                    )
                elif not want_mouse and mouse_registered:
                    rem = build_remove_mouse_device()
                    _user32.RegisterRawInputDevices(
                        ctypes.byref(rem), 1, ctypes.sizeof(RAWINPUTDEVICE)
                    )
                    mouse_registered = False
                if (
                    core_res.status is ShmReadStatus.OK
                    and core_res.snapshot is not None
                    and core_res.snapshot.armed_state is ArmedState.EXECUTING
                ):
                    pt = wintypes.POINT()
                    if _user32.GetCursorPos(ctypes.byref(pt)):
                        ctrl.on_mouse(
                            RawMouseEvent(
                                x=int(pt.x),
                                y=int(pt.y),
                                qpc_ms=_now_ms(),
                                h_device=0,
                                left_down=False,
                            )
                        )
                ctrl.on_tick(_now_ms(), core_alive=True)
        return 0
    finally:
        remove_mouse = build_remove_mouse_device()
        _user32.RegisterRawInputDevices(
            ctypes.byref(remove_mouse), 1, ctypes.sizeof(RAWINPUTDEVICE)
        )
        if hwnd is not None:
            if halt_registered:
                _user32.UnregisterHotKey(hwnd, _id_halt_hotkey)
            if ptt_registered:
                _user32.UnregisterHotKey(hwnd, _id_ptt_hotkey)
            _user32.DestroyWindow(hwnd)
        _kernel32.CloseHandle(parent_handle)


if __name__ == "__main__":
    raise SystemExit(run_watchdog_main(sys.argv[1:]))
