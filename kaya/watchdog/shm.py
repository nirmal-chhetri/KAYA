"""Versioned WatchdogShm layout and writer-wait-free seqlock helpers.

Preserves all 19 verified field offsets in bytes 0..127 from docs/11 §3.1
(including core_seq at offset 52) and places watchdog_seq plus the versioned
session handshake metadata in the extension starting at byte 128.

Stdlib-only so WatchdogProc can import it under `python -S`.
"""

from __future__ import annotations

import ctypes
import struct
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from enum import IntEnum, StrEnum
from types import TracebackType
from typing import Literal, Self

SHM_MAGIC: int = 0x41435348  # b"HSCA" in little-endian memory
SHM_MAGIC_BYTES: bytes = b"HSCA"
SHM_BASE_SIZE: int = 128
SHM_LAYOUT_VERSION: int = 2
SHM_TOTAL_SIZE: int = 192  # 3 x 64-byte cache lines
SESSION_ID_SIZE: int = 16
MAX_SEQLOCK_RETRIES: int = 16
SESSION_OBJECT_PREFIX: str = "Local\\"
MAX_OBJECT_NAME_LEN: int = 240

INT32_MIN: int = -(1 << 31)
INT32_MAX: int = (1 << 31) - 1
UINT32_MAX: int = (1 << 32) - 1
INT64_MIN: int = -(1 << 63)
INT64_MAX: int = (1 << 63) - 1
UINT64_MAX: int = (1 << 64) - 1

OFFSET_CORE_SEQ: int = 52
OFFSET_WATCHDOG_SEQ: int = 128
OFFSET_LAYOUT_VERSION: int = 132
OFFSET_LAYOUT_SIZE: int = 136
OFFSET_SESSION_ID: int = 144

type ReadPhase = Literal["after_seq1", "after_copy"]
type ReadPhaseHook = Callable[[int, ReadPhase], None]

_U32_STRUCT = struct.Struct("<I")
_ZERO_SHM_BYTES = b"\x00" * SHM_TOTAL_SIZE
_FULL_SHM_STRUCT = struct.Struct(f"<{SHM_TOTAL_SIZE}s")
_HEADER_EXT_STRUCT = struct.Struct("<III16s")
_CORE_LINE_STRUCT = struct.Struct("<IIQqQqqIIQ")
_CORE_WRITE_BODY_STRUCT = struct.Struct("<IQqQqqI")
_U64_STRUCT = struct.Struct("<Q")
_WATCHDOG_LINE_STRUCT = struct.Struct("<QIIQqQQQq")


class ArmedState(IntEnum):
    DISARMED = 0
    EXECUTING = 1
    AWAIT_HUMAN = 2
    SUSPENDED = 3
    GUIDE = 4


class HaltReason(IntEnum):
    NONE = 0
    ESC_DOUBLE = 1
    MOUSE_OVERRIDE = 2
    HOTKEY = 3
    HEARTBEAT_LOST = 4


class ShmReadStatus(StrEnum):
    OK = "ok"
    BUFFER_TOO_SMALL = "buffer_too_small"
    INVALID_MAGIC = "invalid_magic"
    INVALID_VERSION = "invalid_version"
    INVALID_SIZE = "invalid_size"
    SESSION_MISMATCH = "session_mismatch"
    TORN_READ = "torn_read"
    INVALID_FIELD = "invalid_field"


class WatchdogShmLayout(ctypes.LittleEndianStructure):
    """Exact ABI layout for WatchdogShm (bytes 0..127 fixed, 128..191 extension)."""

    _pack_ = 1
    _fields_ = [
        # Cache Line 0 (offsets 0..63 — written only by CoreHostProc T1)
        ("magic", ctypes.c_uint32),
        ("armed_state", ctypes.c_uint32),
        ("core_epoch", ctypes.c_uint64),
        ("inject_active_until_qpc", ctypes.c_int64),
        ("expected_cursor_xy", ctypes.c_uint64),
        ("esc_allow_until_qpc", ctypes.c_int64),
        ("core_heartbeat_qpc", ctypes.c_int64),
        ("active_modifiers_mask", ctypes.c_uint32),
        ("core_seq", ctypes.c_uint32),
        ("halt_ack_epoch", ctypes.c_uint64),
        # Cache Line 1 (offsets 64..127 — written only by WatchdogProc)
        ("watchdog_epoch", ctypes.c_uint64),
        ("halt_reason", ctypes.c_uint32),
        ("ptt_held", ctypes.c_uint32),
        ("ptt_press_seq", ctypes.c_uint64),
        ("last_hw_left_down_qpc", ctypes.c_int64),
        ("hw_approve_seq", ctypes.c_uint64),
        ("last_guide_click_xy", ctypes.c_uint64),
        ("guide_click_seq", ctypes.c_uint64),
        ("watchdog_heartbeat_qpc", ctypes.c_int64),
        # Extension Line 2 (offsets 128..191 — watchdog seqlock & versioned handshake)
        ("watchdog_seq", ctypes.c_uint32),
        ("layout_version", ctypes.c_uint32),
        ("layout_size", ctypes.c_uint32),
        ("reserved_ext", ctypes.c_uint32),
        ("session_id", ctypes.c_ubyte * SESSION_ID_SIZE),
        ("reserved_tail", ctypes.c_ubyte * 32),
    ]


if ctypes.sizeof(WatchdogShmLayout) != SHM_TOTAL_SIZE:
    raise AssertionError(
        f"WatchdogShmLayout size mismatch: {ctypes.sizeof(WatchdogShmLayout)} != {SHM_TOTAL_SIZE}"
    )


def _require_int_in_range(value: object, name: str, lo: int, hi: int) -> int:
    if type(value) is not int:
        raise ValueError(f"{name} must be an int (got {type(value).__name__})")
    if not lo <= value <= hi:
        raise ValueError(f"{name} out of range [{lo}, {hi}] (got {value})")
    return value


def _require_session_id(session_id: object) -> bytes:
    if type(session_id) is not bytes or len(session_id) != SESSION_ID_SIZE:
        raise ValueError(f"session_id must be exactly {SESSION_ID_SIZE} bytes")
    if session_id == b"\x00" * SESSION_ID_SIZE:
        raise ValueError("session_id must not be all zeros")
    return session_id


def _require_max_retries(max_retries: object) -> int:
    return _require_int_in_range(max_retries, "max_retries", 1, MAX_SEQLOCK_RETRIES)


def _require_writable_buf(buf: bytearray | memoryview) -> None:
    if isinstance(buf, memoryview):
        if buf.readonly:
            raise ValueError("buffer must be writable")
        if not buf.c_contiguous:
            raise ValueError("buffer must be contiguous")
    elif not isinstance(buf, bytearray):
        raise TypeError(
            f"buffer must be bytearray or writable memoryview (got {type(buf).__name__})"
        )
    if len(buf) < SHM_TOTAL_SIZE:
        raise ValueError(f"buffer too small: {len(buf)} < {SHM_TOTAL_SIZE}")


def validate_session_object_name(name: str) -> str:
    """Require a Windows session-scoped kernel object name under Local\\."""
    if type(name) is not str:
        raise TypeError(f"name must be a str (got {type(name).__name__})")
    if not name.startswith(SESSION_OBJECT_PREFIX):
        raise ValueError(f"object name must start with {SESSION_OBJECT_PREFIX!r}")
    if len(name) > MAX_OBJECT_NAME_LEN:
        raise ValueError(f"object name too long: {len(name)} > {MAX_OBJECT_NAME_LEN}")
    suffix = name[len(SESSION_OBJECT_PREFIX) :]
    if not suffix or "\\" in suffix or "\x00" in suffix:
        raise ValueError("object name suffix must be non-empty without backslashes or NUL")
    return name


def _load_seq_u32(buf: bytes | bytearray | memoryview, offset: int) -> int:
    """Aligned 32-bit sequence counter load."""
    if isinstance(buf, bytearray) or (isinstance(buf, memoryview) and not buf.readonly):
        return int(ctypes.c_uint32.from_buffer(buf, offset).value)
    return int(_U32_STRUCT.unpack_from(buf, offset)[0])


def _store_seq_u32(buf: bytearray | memoryview, offset: int, value: int) -> None:
    """Aligned 32-bit sequence counter store."""
    ctypes.c_uint32.from_buffer(buf, offset).value = value


def _memory_fence() -> None:
    """Cross-core memory fence on Windows (no-op on other platforms)."""
    if sys.platform == "win32":
        _win32_memory_fence()


def pack_signed_xy(x: int, y: int) -> int:
    """Pack signed int32 (x, y) into a uint64 (low 32 bits x, high 32 bits y)."""
    ix = _require_int_in_range(x, "x", INT32_MIN, INT32_MAX)
    iy = _require_int_in_range(y, "y", INT32_MIN, INT32_MAX)
    return (ix & UINT32_MAX) | ((iy & UINT32_MAX) << 32)


def unpack_signed_xy(packed: int) -> tuple[int, int]:
    """Unpack uint64 (low 32 bits x, high 32 bits y) into signed int32 (x, y)."""
    raw = _require_int_in_range(packed, "packed", 0, UINT64_MAX)
    x = raw & UINT32_MAX
    y = (raw >> 32) & UINT32_MAX
    if x >= 0x80000000:
        x -= 0x100000000
    if y >= 0x80000000:
        y -= 0x100000000
    return (x, y)


@dataclass(frozen=True, slots=True)
class CoreLineWrite:
    """Fields written exclusively by CoreHostProc T1 into cache line 0."""

    armed_state: ArmedState
    core_epoch: int
    inject_active_until_qpc: int
    expected_cursor_xy: tuple[int, int]
    esc_allow_until_qpc: int
    core_heartbeat_qpc: int
    active_modifiers_mask: int
    halt_ack_epoch: int


@dataclass(frozen=True, slots=True)
class CoreLineSnapshot:
    """Consistent snapshot of cache line 0 verified by its seqlock counter."""

    armed_state: ArmedState
    core_epoch: int
    inject_active_until_qpc: int
    expected_cursor_xy: tuple[int, int]
    esc_allow_until_qpc: int
    core_heartbeat_qpc: int
    active_modifiers_mask: int
    core_seq: int
    halt_ack_epoch: int


@dataclass(frozen=True, slots=True)
class WatchdogLineWrite:
    """Fields written exclusively by WatchdogProc into cache line 1."""

    watchdog_epoch: int
    halt_reason: HaltReason
    ptt_held: bool
    ptt_press_seq: int
    last_hw_left_down_qpc: int
    hw_approve_seq: int
    last_guide_click_xy: tuple[int, int]
    guide_click_seq: int
    watchdog_heartbeat_qpc: int


@dataclass(frozen=True, slots=True)
class WatchdogLineSnapshot:
    """Consistent snapshot of cache line 1 verified by its seqlock counter."""

    watchdog_epoch: int
    halt_reason: HaltReason
    ptt_held: bool
    ptt_press_seq: int
    last_hw_left_down_qpc: int
    hw_approve_seq: int
    last_guide_click_xy: tuple[int, int]
    guide_click_seq: int
    watchdog_heartbeat_qpc: int
    watchdog_seq: int


@dataclass(frozen=True, slots=True)
class ShmReadResult[T]:
    """Fail-closed result of a bounded seqlock read."""

    status: ShmReadStatus
    snapshot: T | None
    attempts: int

    def __post_init__(self) -> None:
        if not isinstance(self.status, ShmReadStatus):
            raise TypeError("status must be a ShmReadStatus")
        _require_int_in_range(self.attempts, "attempts", 0, MAX_SEQLOCK_RETRIES)
        if (self.status is ShmReadStatus.OK) != (self.snapshot is not None):
            raise ValueError("snapshot must be present if and only if status is OK")


def _validate_header(
    buf: bytes | bytearray | memoryview,
    *,
    expected_session_id: bytes | None,
) -> ShmReadStatus:
    if len(buf) < SHM_TOTAL_SIZE:
        return ShmReadStatus.BUFFER_TOO_SMALL
    (magic,) = _U32_STRUCT.unpack_from(buf, 0)
    if magic != SHM_MAGIC:
        return ShmReadStatus.INVALID_MAGIC
    layout_version, layout_size, _reserved, session_id = _HEADER_EXT_STRUCT.unpack_from(
        buf, OFFSET_LAYOUT_VERSION
    )
    if layout_version != SHM_LAYOUT_VERSION:
        return ShmReadStatus.INVALID_VERSION
    if layout_size != SHM_TOTAL_SIZE:
        return ShmReadStatus.INVALID_SIZE
    if expected_session_id is not None and session_id != expected_session_id:
        return ShmReadStatus.SESSION_MISMATCH
    return ShmReadStatus.OK


def _validate_core_write(data: CoreLineWrite) -> tuple[int, int, int, int, int, int, int, int]:
    if not isinstance(data, CoreLineWrite):
        raise TypeError("data must be a CoreLineWrite")
    if not isinstance(data.armed_state, ArmedState):
        raise TypeError("armed_state must be an ArmedState")
    if type(data.expected_cursor_xy) is not tuple or len(data.expected_cursor_xy) != 2:
        raise ValueError("expected_cursor_xy must be a 2-tuple of signed int32")
    packed_xy = pack_signed_xy(data.expected_cursor_xy[0], data.expected_cursor_xy[1])
    esc_allow = _require_int_in_range(data.esc_allow_until_qpc, "esc_allow_until_qpc", 0, 0)
    return (
        int(data.armed_state),
        _require_int_in_range(data.core_epoch, "core_epoch", 0, UINT64_MAX),
        _require_int_in_range(
            data.inject_active_until_qpc, "inject_active_until_qpc", INT64_MIN, INT64_MAX
        ),
        packed_xy,
        esc_allow,
        _require_int_in_range(data.core_heartbeat_qpc, "core_heartbeat_qpc", INT64_MIN, INT64_MAX),
        _require_int_in_range(
            data.active_modifiers_mask, "active_modifiers_mask", 0, UINT32_MAX
        ),
        _require_int_in_range(data.halt_ack_epoch, "halt_ack_epoch", 0, UINT64_MAX),
    )


def _validate_watchdog_write(
    data: WatchdogLineWrite,
) -> tuple[int, int, int, int, int, int, int, int, int]:
    if not isinstance(data, WatchdogLineWrite):
        raise TypeError("data must be a WatchdogLineWrite")
    if not isinstance(data.halt_reason, HaltReason):
        raise TypeError("halt_reason must be a HaltReason")
    if type(data.ptt_held) is not bool:
        raise TypeError(f"ptt_held must be a bool (got {type(data.ptt_held).__name__})")
    if type(data.last_guide_click_xy) is not tuple or len(data.last_guide_click_xy) != 2:
        raise ValueError("last_guide_click_xy must be a 2-tuple of signed int32")
    packed_xy = pack_signed_xy(data.last_guide_click_xy[0], data.last_guide_click_xy[1])
    return (
        _require_int_in_range(data.watchdog_epoch, "watchdog_epoch", 0, UINT64_MAX),
        int(data.halt_reason),
        1 if data.ptt_held else 0,
        _require_int_in_range(data.ptt_press_seq, "ptt_press_seq", 0, UINT64_MAX),
        _require_int_in_range(
            data.last_hw_left_down_qpc, "last_hw_left_down_qpc", INT64_MIN, INT64_MAX
        ),
        _require_int_in_range(data.hw_approve_seq, "hw_approve_seq", 0, UINT64_MAX),
        packed_xy,
        _require_int_in_range(data.guide_click_seq, "guide_click_seq", 0, UINT64_MAX),
        _require_int_in_range(
            data.watchdog_heartbeat_qpc, "watchdog_heartbeat_qpc", INT64_MIN, INT64_MAX
        ),
    )


def init_shm_buffer(buf: bytearray | memoryview, *, session_id: bytes) -> None:
    """Zero-initialize bytes 0..191 and stamp magic, version, size, and session ID."""
    _require_writable_buf(buf)
    sid = _require_session_id(session_id)
    _FULL_SHM_STRUCT.pack_into(buf, 0, _ZERO_SHM_BYTES)
    _U32_STRUCT.pack_into(buf, 0, SHM_MAGIC)
    _HEADER_EXT_STRUCT.pack_into(
        buf, OFFSET_LAYOUT_VERSION, SHM_LAYOUT_VERSION, SHM_TOTAL_SIZE, 0, sid
    )


def write_core_line(
    buf: bytearray | memoryview, data: CoreLineWrite, *, use_fence: bool = False
) -> int:
    """Wait-free seqlock write to cache line 0 (offsets 4..63 only).

    Validates all fields before touching the buffer. Returns the new even core_seq.
    """
    _require_writable_buf(buf)
    header_status = _validate_header(buf, expected_session_id=None)
    if header_status is not ShmReadStatus.OK:
        raise ValueError(f"cannot write core line with invalid header: {header_status}")

    (
        armed_state,
        core_epoch,
        inject_active_until_qpc,
        expected_cursor_xy,
        esc_allow_until_qpc,
        core_heartbeat_qpc,
        active_modifiers_mask,
        halt_ack_epoch,
    ) = _validate_core_write(data)

    seq = _load_seq_u32(buf, OFFSET_CORE_SEQ)
    if seq & 1:
        raise ValueError(f"core_seq is odd ({seq}); concurrent or interrupted write")

    odd_seq = (seq + 1) & UINT32_MAX
    even_seq = (odd_seq + 1) & UINT32_MAX
    _store_seq_u32(buf, OFFSET_CORE_SEQ, odd_seq)
    if use_fence:
        _memory_fence()
    _CORE_WRITE_BODY_STRUCT.pack_into(
        buf,
        4,
        armed_state,
        core_epoch,
        inject_active_until_qpc,
        expected_cursor_xy,
        esc_allow_until_qpc,
        core_heartbeat_qpc,
        active_modifiers_mask,
    )
    _U64_STRUCT.pack_into(buf, 56, halt_ack_epoch)
    if use_fence:
        _memory_fence()
    _store_seq_u32(buf, OFFSET_CORE_SEQ, even_seq)
    return even_seq


def write_watchdog_line(
    buf: bytearray | memoryview, data: WatchdogLineWrite, *, use_fence: bool = False
) -> int:
    """Wait-free seqlock write to cache line 1 (offsets 64..127 and watchdog_seq at 128).

    Validates all fields before touching the buffer. Returns the new even watchdog_seq.
    """
    _require_writable_buf(buf)
    header_status = _validate_header(buf, expected_session_id=None)
    if header_status is not ShmReadStatus.OK:
        raise ValueError(f"cannot write watchdog line with invalid header: {header_status}")

    values = _validate_watchdog_write(data)

    seq = _load_seq_u32(buf, OFFSET_WATCHDOG_SEQ)
    if seq & 1:
        raise ValueError(f"watchdog_seq is odd ({seq}); concurrent or interrupted write")

    odd_seq = (seq + 1) & UINT32_MAX
    even_seq = (odd_seq + 1) & UINT32_MAX
    _store_seq_u32(buf, OFFSET_WATCHDOG_SEQ, odd_seq)
    if use_fence:
        _memory_fence()
    _WATCHDOG_LINE_STRUCT.pack_into(buf, SHM_BASE_SIZE - 64, *values)
    if use_fence:
        _memory_fence()
    _store_seq_u32(buf, OFFSET_WATCHDOG_SEQ, even_seq)
    return even_seq


def read_core_line(
    buf: bytes | bytearray | memoryview,
    *,
    expected_session_id: bytes,
    max_retries: int = MAX_SEQLOCK_RETRIES,
    on_read_phase: ReadPhaseHook | None = None,
    use_fence: bool = False,
) -> ShmReadResult[CoreLineSnapshot]:
    """Bounded seqlock read of cache line 0. Fails closed on header/field/torn errors."""
    sid = _require_session_id(expected_session_id)
    retries = _require_max_retries(max_retries)

    header_status = _validate_header(buf, expected_session_id=sid)
    if header_status is not ShmReadStatus.OK:
        return ShmReadResult(status=header_status, snapshot=None, attempts=0)

    for attempt in range(1, retries + 1):
        seq1 = _load_seq_u32(buf, OFFSET_CORE_SEQ)
        if use_fence:
            _memory_fence()
        if on_read_phase is not None:
            on_read_phase(attempt, "after_seq1")
        if seq1 & 1:
            continue
        raw_line = bytes(buf[0:64])
        if on_read_phase is not None:
            on_read_phase(attempt, "after_copy")
        if use_fence:
            _memory_fence()
        seq2 = _load_seq_u32(buf, OFFSET_CORE_SEQ)
        if seq2 != seq1:
            continue

        (
            magic,
            armed_raw,
            core_epoch,
            inject_active_until_qpc,
            expected_xy_raw,
            esc_allow_until_qpc,
            core_heartbeat_qpc,
            active_modifiers_mask,
            copied_seq,
            halt_ack_epoch,
        ) = _CORE_LINE_STRUCT.unpack(raw_line)
        if magic != SHM_MAGIC:
            return ShmReadResult(
                status=ShmReadStatus.INVALID_MAGIC, snapshot=None, attempts=attempt
            )
        if copied_seq != seq1:
            continue
        if esc_allow_until_qpc != 0:
            return ShmReadResult(
                status=ShmReadStatus.INVALID_FIELD, snapshot=None, attempts=attempt
            )
        try:
            armed_state = ArmedState(armed_raw)
            expected_xy = unpack_signed_xy(expected_xy_raw)
        except ValueError:
            return ShmReadResult(
                status=ShmReadStatus.INVALID_FIELD, snapshot=None, attempts=attempt
            )
        return ShmReadResult(
            status=ShmReadStatus.OK,
            snapshot=CoreLineSnapshot(
                armed_state=armed_state,
                core_epoch=core_epoch,
                inject_active_until_qpc=inject_active_until_qpc,
                expected_cursor_xy=expected_xy,
                esc_allow_until_qpc=esc_allow_until_qpc,
                core_heartbeat_qpc=core_heartbeat_qpc,
                active_modifiers_mask=active_modifiers_mask,
                core_seq=copied_seq,
                halt_ack_epoch=halt_ack_epoch,
            ),
            attempts=attempt,
        )

    return ShmReadResult(status=ShmReadStatus.TORN_READ, snapshot=None, attempts=retries)


def read_watchdog_line(
    buf: bytes | bytearray | memoryview,
    *,
    expected_session_id: bytes,
    max_retries: int = MAX_SEQLOCK_RETRIES,
    on_read_phase: ReadPhaseHook | None = None,
    use_fence: bool = False,
) -> ShmReadResult[WatchdogLineSnapshot]:
    """Bounded seqlock read of cache line 1. Fails closed on header/field/torn errors."""
    sid = _require_session_id(expected_session_id)
    retries = _require_max_retries(max_retries)

    header_status = _validate_header(buf, expected_session_id=sid)
    if header_status is not ShmReadStatus.OK:
        return ShmReadResult(status=header_status, snapshot=None, attempts=0)

    for attempt in range(1, retries + 1):
        seq1 = _load_seq_u32(buf, OFFSET_WATCHDOG_SEQ)
        if use_fence:
            _memory_fence()
        if on_read_phase is not None:
            on_read_phase(attempt, "after_seq1")
        if seq1 & 1:
            continue
        raw_line = bytes(buf[64:128])
        if on_read_phase is not None:
            on_read_phase(attempt, "after_copy")
        if use_fence:
            _memory_fence()
        seq2 = _load_seq_u32(buf, OFFSET_WATCHDOG_SEQ)
        if seq2 != seq1:
            continue

        (
            watchdog_epoch,
            halt_raw,
            ptt_raw,
            ptt_press_seq,
            last_hw_left_down_qpc,
            hw_approve_seq,
            last_guide_xy_raw,
            guide_click_seq,
            watchdog_heartbeat_qpc,
        ) = _WATCHDOG_LINE_STRUCT.unpack(raw_line)
        if ptt_raw not in (0, 1):
            return ShmReadResult(
                status=ShmReadStatus.INVALID_FIELD, snapshot=None, attempts=attempt
            )
        try:
            halt_reason = HaltReason(halt_raw)
            last_guide_xy = unpack_signed_xy(last_guide_xy_raw)
        except ValueError:
            return ShmReadResult(
                status=ShmReadStatus.INVALID_FIELD, snapshot=None, attempts=attempt
            )
        return ShmReadResult(
            status=ShmReadStatus.OK,
            snapshot=WatchdogLineSnapshot(
                watchdog_epoch=watchdog_epoch,
                halt_reason=halt_reason,
                ptt_held=(ptt_raw == 1),
                ptt_press_seq=ptt_press_seq,
                last_hw_left_down_qpc=last_hw_left_down_qpc,
                hw_approve_seq=hw_approve_seq,
                last_guide_click_xy=last_guide_xy,
                guide_click_seq=guide_click_seq,
                watchdog_heartbeat_qpc=watchdog_heartbeat_qpc,
                watchdog_seq=seq1,
            ),
            attempts=attempt,
        )

    return ShmReadResult(status=ShmReadStatus.TORN_READ, snapshot=None, attempts=retries)


if sys.platform == "win32":
    from ctypes import wintypes

    _PAGE_READWRITE = 0x04
    _FILE_MAP_ALL_ACCESS = 0x000F001F
    _ERROR_ALREADY_EXISTS = 183
    _SYNCHRONIZE = 0x00100000
    _EVENT_MODIFY_STATE = 0x0002
    _WAIT_OBJECT_0 = 0x00000000
    _WAIT_TIMEOUT = 0x00000102
    _WAIT_FAILED = 0xFFFFFFFF
    _INFINITE = 0xFFFFFFFF
    _WT_EXECUTEONLYONCE = 0x00000008
    _INVALID_HANDLE_VALUE = wintypes.HANDLE(-1)

    _WAITORTIMERCALLBACK = ctypes.WINFUNCTYPE(None, ctypes.c_void_p, wintypes.BOOLEAN)

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _kernel32.CreateFileMappingW.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPCWSTR,
    ]
    _kernel32.CreateFileMappingW.restype = wintypes.HANDLE

    _kernel32.OpenFileMappingW.argtypes = [
        wintypes.DWORD,
        wintypes.BOOL,
        wintypes.LPCWSTR,
    ]
    _kernel32.OpenFileMappingW.restype = wintypes.HANDLE

    _kernel32.MapViewOfFile.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_size_t,
    ]
    _kernel32.MapViewOfFile.restype = ctypes.c_void_p

    _kernel32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
    _kernel32.UnmapViewOfFile.restype = wintypes.BOOL

    _kernel32.CreateEventW.argtypes = [
        ctypes.c_void_p,
        wintypes.BOOL,
        wintypes.BOOL,
        wintypes.LPCWSTR,
    ]
    _kernel32.CreateEventW.restype = wintypes.HANDLE

    _kernel32.OpenEventW.argtypes = [
        wintypes.DWORD,
        wintypes.BOOL,
        wintypes.LPCWSTR,
    ]
    _kernel32.OpenEventW.restype = wintypes.HANDLE

    _kernel32.SetEvent.argtypes = [wintypes.HANDLE]
    _kernel32.SetEvent.restype = wintypes.BOOL

    _kernel32.ResetEvent.argtypes = [wintypes.HANDLE]
    _kernel32.ResetEvent.restype = wintypes.BOOL

    _kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _kernel32.WaitForSingleObject.restype = wintypes.DWORD

    _kernel32.RegisterWaitForSingleObject.argtypes = [
        ctypes.POINTER(wintypes.HANDLE),
        wintypes.HANDLE,
        _WAITORTIMERCALLBACK,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.ULONG,
    ]
    _kernel32.RegisterWaitForSingleObject.restype = wintypes.BOOL

    _kernel32.UnregisterWaitEx.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _kernel32.UnregisterWaitEx.restype = wintypes.BOOL

    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL

    _kernel32.FlushProcessWriteBuffers.argtypes = []
    _kernel32.FlushProcessWriteBuffers.restype = None

    def _win32_memory_fence() -> None:
        _kernel32.FlushProcessWriteBuffers()

    class WatchdogShm:
        """Session-scoped Win32 named shared memory with hardware-fenced seqlock access."""

        def __init__(
            self,
            *,
            name: str,
            session_id: bytes,
            mapping_handle: int,
            view_ptr: int,
        ) -> None:
            self._name = name
            self._session_id = session_id
            self._mapping_handle: int | None = mapping_handle
            self._view_ptr: int | None = view_ptr
            raw_array = (ctypes.c_ubyte * SHM_TOTAL_SIZE).from_address(view_ptr)
            self._raw_array: ctypes.Array[ctypes.c_ubyte] | None = raw_array
            self._view: memoryview | None = memoryview(raw_array).cast("B")

        @classmethod
        def create(cls, *, name: str, session_id: bytes) -> Self:
            """Create a new session-scoped SHM mapping, failing on name collision."""
            valid_name = validate_session_object_name(name)
            sid = _require_session_id(session_id)
            ctypes.set_last_error(0)
            handle = _kernel32.CreateFileMappingW(
                _INVALID_HANDLE_VALUE,
                None,
                _PAGE_READWRITE,
                0,
                SHM_TOTAL_SIZE,
                valid_name,
            )
            err = ctypes.get_last_error()
            if not handle:
                raise OSError(err, f"CreateFileMappingW failed for {valid_name!r}")
            if err == _ERROR_ALREADY_EXISTS:
                _kernel32.CloseHandle(handle)
                raise FileExistsError(f"WatchdogShm already exists: {valid_name!r}")

            ptr = _kernel32.MapViewOfFile(handle, _FILE_MAP_ALL_ACCESS, 0, 0, SHM_TOTAL_SIZE)
            if not ptr:
                map_err = ctypes.get_last_error()
                _kernel32.CloseHandle(handle)
                raise OSError(map_err, f"MapViewOfFile failed for {valid_name!r}")

            shm = cls(
                name=valid_name,
                session_id=sid,
                mapping_handle=int(handle),
                view_ptr=int(ptr),
            )
            try:
                assert shm._view is not None
                init_shm_buffer(shm._view, session_id=sid)
                _win32_memory_fence()
            except BaseException:
                shm.close()
                raise
            return shm

        @classmethod
        def open(cls, *, name: str, expected_session_id: bytes) -> Self:
            """Open an existing session-scoped SHM mapping and verify its handshake header."""
            valid_name = validate_session_object_name(name)
            sid = _require_session_id(expected_session_id)
            handle = _kernel32.OpenFileMappingW(_FILE_MAP_ALL_ACCESS, False, valid_name)
            if not handle:
                err = ctypes.get_last_error()
                raise OSError(err, f"OpenFileMappingW failed for {valid_name!r}")

            ptr = _kernel32.MapViewOfFile(handle, _FILE_MAP_ALL_ACCESS, 0, 0, SHM_TOTAL_SIZE)
            if not ptr:
                map_err = ctypes.get_last_error()
                _kernel32.CloseHandle(handle)
                raise OSError(map_err, f"MapViewOfFile failed for {valid_name!r}")

            shm = cls(
                name=valid_name,
                session_id=sid,
                mapping_handle=int(handle),
                view_ptr=int(ptr),
            )
            try:
                _win32_memory_fence()
                assert shm._view is not None
                status = _validate_header(shm._view, expected_session_id=sid)
                if status is not ShmReadStatus.OK:
                    raise ValueError(
                        f"WatchdogShm handshake failed for {valid_name!r}: {status}"
                    )
            except BaseException:
                shm.close()
                raise
            return shm

        @property
        def name(self) -> str:
            return self._name

        @property
        def session_id(self) -> bytes:
            return self._session_id

        @property
        def is_closed(self) -> bool:
            return self._view is None

        @property
        def view(self) -> memoryview:
            return self._require_view()

        def _require_view(self) -> memoryview:
            if self._view is None:
                raise ValueError("WatchdogShm is closed")
            return self._view

        def write_core(self, data: CoreLineWrite) -> int:
            return write_core_line(self._require_view(), data, use_fence=True)

        def write_watchdog(self, data: WatchdogLineWrite) -> int:
            return write_watchdog_line(self._require_view(), data, use_fence=True)

        def read_core(
            self,
            *,
            max_retries: int = MAX_SEQLOCK_RETRIES,
            on_read_phase: ReadPhaseHook | None = None,
        ) -> ShmReadResult[CoreLineSnapshot]:
            return read_core_line(
                self._require_view(),
                expected_session_id=self._session_id,
                max_retries=max_retries,
                on_read_phase=on_read_phase,
                use_fence=True,
            )

        def read_watchdog(
            self,
            *,
            max_retries: int = MAX_SEQLOCK_RETRIES,
            on_read_phase: ReadPhaseHook | None = None,
        ) -> ShmReadResult[WatchdogLineSnapshot]:
            return read_watchdog_line(
                self._require_view(),
                expected_session_id=self._session_id,
                max_retries=max_retries,
                on_read_phase=on_read_phase,
                use_fence=True,
            )

        def close(self) -> None:
            view = self._view
            self._view = None
            if view is not None:
                view.release()
            self._raw_array = None
            ptr = self._view_ptr
            self._view_ptr = None
            if ptr is not None:
                _kernel32.UnmapViewOfFile(ctypes.c_void_p(ptr))
            handle = self._mapping_handle
            self._mapping_handle = None
            if handle is not None:
                _kernel32.CloseHandle(handle)

        def __enter__(self) -> Self:
            return self

        def __exit__(
            self,
            exc_type: type[BaseException] | None,
            exc: BaseException | None,
            tb: TracebackType | None,
        ) -> None:
            self.close()

    class Win32Event:
        """Session-scoped or anonymous Win32 kernel Event object."""

        def __init__(self, *, handle: int, name: str | None, manual_reset: bool) -> None:
            self._handle: int | None = handle
            self._name = name
            self._manual_reset = manual_reset

        @classmethod
        def create(
            cls,
            *,
            name: str | None = None,
            manual_reset: bool = True,
            initial_state: bool = False,
        ) -> Self:
            if type(manual_reset) is not bool or type(initial_state) is not bool:
                raise TypeError("manual_reset and initial_state must be bool")
            valid_name = None if name is None else validate_session_object_name(name)
            ctypes.set_last_error(0)
            handle = _kernel32.CreateEventW(None, manual_reset, initial_state, valid_name)
            err = ctypes.get_last_error()
            if not handle:
                raise OSError(err, f"CreateEventW failed for {valid_name!r}")
            if valid_name is not None and err == _ERROR_ALREADY_EXISTS:
                _kernel32.CloseHandle(handle)
                raise FileExistsError(f"Win32Event already exists: {valid_name!r}")
            return cls(handle=int(handle), name=valid_name, manual_reset=manual_reset)

        @classmethod
        def open(cls, *, name: str, modify_state: bool = True) -> Self:
            if type(modify_state) is not bool:
                raise TypeError("modify_state must be bool")
            valid_name = validate_session_object_name(name)
            access = _SYNCHRONIZE | (_EVENT_MODIFY_STATE if modify_state else 0)
            handle = _kernel32.OpenEventW(access, False, valid_name)
            if not handle:
                err = ctypes.get_last_error()
                raise OSError(err, f"OpenEventW failed for {valid_name!r}")
            return cls(handle=int(handle), name=valid_name, manual_reset=True)

        @property
        def handle(self) -> int:
            if self._handle is None:
                raise ValueError("Win32Event is closed")
            return self._handle

        @property
        def name(self) -> str | None:
            return self._name

        @property
        def is_closed(self) -> bool:
            return self._handle is None

        def set(self) -> None:
            if not _kernel32.SetEvent(self.handle):
                raise OSError(ctypes.get_last_error(), "SetEvent failed")

        def reset(self) -> None:
            if not _kernel32.ResetEvent(self.handle):
                raise OSError(ctypes.get_last_error(), "ResetEvent failed")

        def is_signaled(self) -> bool:
            result = int(_kernel32.WaitForSingleObject(self.handle, 0))
            if result == _WAIT_OBJECT_0:
                return True
            if result == _WAIT_TIMEOUT:
                return False
            raise OSError(ctypes.get_last_error(), f"WaitForSingleObject failed: {result}")

        def wait(self, timeout_ms: int) -> bool:
            timeout = _require_int_in_range(timeout_ms, "timeout_ms", 0, UINT32_MAX - 1)
            result = int(_kernel32.WaitForSingleObject(self.handle, timeout))
            if result == _WAIT_OBJECT_0:
                return True
            if result == _WAIT_TIMEOUT:
                return False
            raise OSError(ctypes.get_last_error(), f"WaitForSingleObject failed: {result}")

        def close(self) -> None:
            handle = self._handle
            self._handle = None
            if handle is not None:
                _kernel32.CloseHandle(handle)

        def __enter__(self) -> Self:
            return self

        def __exit__(
            self,
            exc_type: type[BaseException] | None,
            exc: BaseException | None,
            tb: TracebackType | None,
        ) -> None:
            self.close()

    class HaltWaitHandle:
        """One-shot (WT_EXECUTEONLYONCE) wait registration on a manual-reset HaltEvent.

        Implements docs/11 §4 Subsystem 2 rearm protocol: never resets HaltEvent itself,
        reinstalls the one-shot wait before re-reading watchdog_epoch, and fails closed
        on any epoch change, unreadable SHM, or resurgent signal.
        """

        def __init__(self, event: Win32Event, on_halt: Callable[[], None]) -> None:
            if not isinstance(event, Win32Event):
                raise TypeError("event must be a Win32Event")
            if event.is_closed:
                raise ValueError("event must be open")
            if not callable(on_halt):
                raise TypeError("on_halt must be callable")
            self._event = event
            self._on_halt = on_halt
            self._lock = threading.Lock()
            self._halted = False
            self._generation = 0
            self._last_fired_gen = -1
            self._callback_count = 0
            self._closed = False
            self._wait_handle: int | None = None
            self._callback_ref: object | None = None
            self._install_wait(generation=0)

        def _install_wait(self, *, generation: int) -> None:
            def _cb(_ctx: int | None, _timed_out: int) -> None:
                should_notify = False
                with self._lock:
                    if not self._closed and generation == self._generation:
                        self._last_fired_gen = generation
                        self._halted = True
                        self._callback_count += 1
                        should_notify = True
                if should_notify:
                    self._on_halt()

            c_cb = _WAITORTIMERCALLBACK(_cb)
            wait_handle = wintypes.HANDLE()
            ok = _kernel32.RegisterWaitForSingleObject(
                ctypes.byref(wait_handle),
                self._event.handle,
                c_cb,
                None,
                _INFINITE,
                _WT_EXECUTEONLYONCE,
            )
            if not ok or not wait_handle.value:
                with self._lock:
                    self._halted = True
                raise OSError(ctypes.get_last_error(), "RegisterWaitForSingleObject failed")
            self._callback_ref = c_cb
            self._wait_handle = int(wait_handle.value)

        def _unregister_current(self) -> None:
            wh = self._wait_handle
            self._wait_handle = None
            if wh is not None:
                _kernel32.UnregisterWaitEx(wh, _INVALID_HANDLE_VALUE)
            self._callback_ref = None

        @property
        def is_halted(self) -> bool:
            with self._lock:
                latched = self._halted
            if latched:
                return True
            if not self._event.is_closed and self._event.is_signaled():
                with self._lock:
                    self._halted = True
                return True
            return False

        @property
        def callback_count(self) -> int:
            with self._lock:
                return self._callback_count

        @property
        def is_closed(self) -> bool:
            return self._closed

        def rearm(
            self,
            *,
            expected_watchdog_epoch: int,
            read_watchdog_epoch: Callable[[], int | None],
        ) -> bool:
            """Reinstall one-shot wait and re-verify watchdog_epoch and signal state."""
            if self._closed:
                raise ValueError("HaltWaitHandle is closed")
            expected = _require_int_in_range(
                expected_watchdog_epoch, "expected_watchdog_epoch", 0, UINT64_MAX
            )
            if not callable(read_watchdog_epoch):
                raise TypeError("read_watchdog_epoch must be callable")

            with self._lock:
                self._halted = True

            if self._event.is_signaled():
                return False

            self._unregister_current()
            with self._lock:
                self._generation += 1
                next_gen = self._generation
            self._install_wait(generation=next_gen)

            observed_epoch = read_watchdog_epoch()
            if (
                observed_epoch is None
                or type(observed_epoch) is not int
                or observed_epoch != expected
            ):
                return False

            with self._lock:
                if (
                    self._closed
                    or self._last_fired_gen == next_gen
                    or self._event.is_signaled()
                ):
                    self._halted = True
                    return False
                self._halted = False
                return True

        def close(self) -> None:
            with self._lock:
                if self._closed:
                    return
                self._closed = True
            self._unregister_current()

        def __enter__(self) -> Self:
            return self

        def __exit__(
            self,
            exc_type: type[BaseException] | None,
            exc: BaseException | None,
            tb: TracebackType | None,
        ) -> None:
            self.close()
else:
    def _win32_memory_fence() -> None:
        return None


_THREAD_PRIORITY_HIGHEST: int = 2


class CoreHeartbeatThread:
    """Single-writer elevated-priority Core Line 0 heartbeat producer.

    Publishes one initial beat synchronously before starting its background thread
    so WatchdogShm Cache Line 0 never has concurrent writers, then beats at
    `interval_s` (default 25 ms, well below the 300 ms WatchdogProc lease) with
    elevated Win32 thread priority (`THREAD_PRIORITY_HIGHEST`) to resist jitter
    during CPU-bound local inference.
    """

    def __init__(
        self,
        *,
        write_fn: Callable[[CoreLineWrite], object],
        qpc_ms_fn: Callable[[], int],
        armed_state_fn: Callable[[], ArmedState],
        interval_s: float = 0.025,
    ) -> None:
        if not callable(write_fn):
            raise TypeError("write_fn must be callable")
        if not callable(qpc_ms_fn):
            raise TypeError("qpc_ms_fn must be callable")
        if not callable(armed_state_fn):
            raise TypeError("armed_state_fn must be callable")
        if interval_s <= 0.0:
            raise ValueError("interval_s must be > 0")
        self._write_fn = write_fn
        self._qpc_ms_fn = qpc_ms_fn
        self._armed_state_fn = armed_state_fn
        self._interval_s = float(interval_s)
        self._stop_evt = threading.Event()
        self._thread: threading.Thread | None = None
        self._beats: int = 0
        self._max_gap_ms: float = 0.0
        self._last_mono: float | None = None

    @property
    def beats(self) -> int:
        return self._beats

    @property
    def max_gap_ms(self) -> float:
        return self._max_gap_ms

    def _beat_once(self) -> None:
        import time

        now_mono = time.monotonic()
        if self._last_mono is not None:
            gap_ms = (now_mono - self._last_mono) * 1000.0
            self._max_gap_ms = max(self._max_gap_ms, gap_ms)
        self._last_mono = now_mono
        self._write_fn(
            CoreLineWrite(
                armed_state=self._armed_state_fn(),
                core_epoch=0,
                inject_active_until_qpc=0,
                expected_cursor_xy=(0, 0),
                esc_allow_until_qpc=0,
                core_heartbeat_qpc=self._qpc_ms_fn(),
                active_modifiers_mask=0,
                halt_ack_epoch=0,
            )
        )
        self._beats += 1

    def _elevate_current_thread(self) -> None:
        if sys.platform != "win32":
            return
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.GetCurrentThread.argtypes = []
            k32.GetCurrentThread.restype = wintypes.HANDLE
            k32.SetThreadPriority.argtypes = [wintypes.HANDLE, ctypes.c_int]
            k32.SetThreadPriority.restype = wintypes.BOOL
            k32.SetThreadPriority(k32.GetCurrentThread(), _THREAD_PRIORITY_HIGHEST)
        except OSError:
            pass

    def _run(self) -> None:
        self._elevate_current_thread()
        while not self._stop_evt.wait(self._interval_s):
            self._beat_once()

    def start(self) -> None:
        """Publish initial Line 0 snapshot synchronously, then start sole-writer loop."""
        if self._thread is not None:
            raise RuntimeError("CoreHeartbeatThread already started")
        self._stop_evt.clear()
        self._beat_once()
        self._thread = threading.Thread(
            target=self._run, name="kaya-core-heartbeat", daemon=True
        )
        self._thread.start()

    def stop(self, *, timeout_s: float = 1.0) -> None:
        """Stop the background heartbeat thread cleanly."""
        self._stop_evt.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout_s)
            self._thread = None
