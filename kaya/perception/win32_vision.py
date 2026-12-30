"""Non-blocking per-HWND WGC frame-slot pool and ZoomClick crop (AC-13, AC-15).

Implements docs/11 Subsystem 3.3 #1-3:
- Scope + HUD display-affinity verification before starting per-HWND capture.
- Two bounded owned frame slots (double-buffered) with hard dimension and byte caps.
- Never overwrites a borrowed slot; drops incoming frames while both slots are leased.
- Cross-checks ContentSize, mapped buffer dimensions, pitch, pixel format, and DWM bounds.
- Zeroes retired owned slot bytes on last consumer release; revokes stale leases on
  window switch, resize, or teardown; suspends vision on stop timeout.
- Slices clamped 384 px ZoomClick crops in buffer-local indices (docs/11 §3.1 #6).
"""

from __future__ import annotations

import hashlib
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from kaya.brain.prompt_builder import ImageAttachmentSpec

from kaya.core.coords import (
    LetterboxTransform,
    ZoomCrop,
    compute_zoom_crop,
    derive_content_rect_phys,
)
from kaya.core.schemas import RectPhys

SLOT_COUNT: int = 2
MAX_CAPTURE_WIDTH: int = 3840
MAX_CAPTURE_HEIGHT: int = 2160
MAX_TOTAL_POOL_BYTES: int = 67_108_864  # 64 MiB hard ceiling across both slots
TARGET_VISION_WIDTH: int = 1280
TARGET_VISION_HEIGHT: int = 720
SUPPORTED_PIXEL_FORMAT: str = "BGRA8"


def _require_int(value: object, name: str) -> int:
    if type(value) is not int:
        raise TypeError(f"{name} must be an int (got {type(value).__name__})")
    return value


def _require_bool(value: object, name: str) -> bool:
    if type(value) is not bool:
        raise TypeError(f"{name} must be a bool (got {type(value).__name__})")
    return value


def _require_nonempty_str(value: object, name: str) -> str:
    if type(value) is not str or not value.strip():
        raise ValueError(f"{name} must be a non-empty str")
    return value


class VisionState(StrEnum):
    IDLE = "idle"
    CAPTURING = "capturing"
    SUSPENDED = "suspended"


@dataclass(frozen=True, slots=True)
class RawCapturedFrame:
    """Native frame callback payload before validation and copy into an owned slot."""

    hwnd: int
    source_id: str
    generation: int
    sequence: int
    captured_qpc: int
    origin_phys: tuple[int, int]
    content_width: int
    content_height: int
    buffer_width: int
    buffer_height: int
    pitch: int
    pixel_format: str
    bgra_bytes: bytes


@dataclass(frozen=True, slots=True)
class FrameLease:
    """Immutable metadata for a pinned owned frame slot."""

    lease_id: str
    slot_index: int
    source_id: str
    hwnd: int
    generation: int
    sequence: int
    captured_qpc: int
    content_rect_phys: RectPhys
    width: int
    height: int
    pitch: int
    pixel_format: str
    transform: LetterboxTransform
    thumb_160x90_hash: int


@dataclass(frozen=True, slots=True)
class ZoomCropBuffer:
    """Clamped 384 px (or smaller) BGRA crop extracted from a live pinned lease."""

    crop: ZoomCrop
    width: int
    height: int
    bgra_bytes: bytes


@dataclass(frozen=True, slots=True)
class FramePoolStats:
    """Diagnostic counters for OwnedFramePool."""

    published: int
    dropped_while_borrowed: int
    rejected_invalid: int
    stale_dropped: int
    active_leases: int
    retained_bytes: int


class WgcBackend(Protocol):
    """Per-HWND capture backend protocol (real WGC or synthetic test harness)."""

    def start_window_capture(
        self,
        hwnd: int,
        generation: int,
        on_frame: Callable[[RawCapturedFrame], None],
    ) -> None: ...

    def stop_capture(self, *, timeout_ms: int = 500) -> bool: ...


def compute_letterbox_720p(
    content_w: int,
    content_h: int,
    *,
    target_w: int = TARGET_VISION_WIDTH,
    target_h: int = TARGET_VISION_HEIGHT,
) -> LetterboxTransform:
    """Compute aspect-preserving resize + letterbox padding into target canvas."""
    if content_w <= 0 or content_h <= 0:
        raise ValueError("content dimensions must be > 0")
    if content_w <= target_w and content_h <= target_h:
        return LetterboxTransform(
            content_w=content_w,
            content_h=content_h,
            scaled_w=content_w,
            scaled_h=content_h,
        )
    scale = min(target_w / content_w, target_h / content_h)
    scaled_w = max(1, min(target_w, round(content_w * scale)))
    scaled_h = max(1, min(target_h, round(content_h * scale)))
    pad_x = target_w - scaled_w
    pad_y = target_h - scaled_h
    pad_left = pad_x // 2
    pad_top = pad_y // 2
    return LetterboxTransform(
        content_w=content_w,
        content_h=content_h,
        scaled_w=scaled_w,
        scaled_h=scaled_h,
        pad_left=pad_left,
        pad_top=pad_top,
        pad_right=pad_x - pad_left,
        pad_bottom=pad_y - pad_top,
    )


def _compute_thumb_hash(bgra: bytes, width: int, height: int) -> int:
    """Compute a fast deterministic 64-bit thumbnail hash by strided sampling."""
    if not bgra or width <= 0 or height <= 0:
        return 0
    step_x = max(1, width // 160)
    step_y = max(1, height // 90)
    hasher = hashlib.blake2b(digest_size=8)
    row_stride = width * 4
    for y in range(0, height, step_y):
        row_base = y * row_stride
        row_sample = bytearray()
        for x in range(0, width, step_x):
            off = row_base + x * 4
            # Fast integer luma approximation from BGRA
            b, g, r = bgra[off], bgra[off + 1], bgra[off + 2]
            row_sample.append((29 * b + 150 * g + 77 * r) >> 8)
        hasher.update(row_sample)
    return int.from_bytes(hasher.digest(), "little")


@dataclass
class _OwnedSlot:
    buffer: bytearray
    lease: FrameLease | None = None
    refcount: int = 0
    revoked: bool = False


class OwnedFramePool:
    """Two-slot owned BGRA buffer pool with pinning, drop-on-full, and zero-on-release."""

    def __init__(
        self,
        *,
        max_width: int = MAX_CAPTURE_WIDTH,
        max_height: int = MAX_CAPTURE_HEIGHT,
        max_total_bytes: int = MAX_TOTAL_POOL_BYTES,
    ) -> None:
        if _require_int(max_width, "max_width") <= 0:
            raise ValueError("max_width must be > 0")
        if _require_int(max_height, "max_height") <= 0:
            raise ValueError("max_height must be > 0")
        if _require_int(max_total_bytes, "max_total_bytes") <= 0:
            raise ValueError("max_total_bytes must be > 0")
        self._max_width = max_width
        self._max_height = max_height
        self._max_total_bytes = max_total_bytes
        self._lock = threading.Lock()
        self._slots: tuple[_OwnedSlot, _OwnedSlot] = (
            _OwnedSlot(buffer=bytearray()),
            _OwnedSlot(buffer=bytearray()),
        )
        self._leases: dict[str, int] = {}
        self._lease_seq: int = 0
        self._published: int = 0
        self._dropped_while_borrowed: int = 0
        self._rejected_invalid: int = 0
        self._stale_dropped: int = 0

    def record_stale_drop(self) -> None:
        with self._lock:
            self._stale_dropped += 1

    @property
    def stats(self) -> FramePoolStats:
        with self._lock:
            retained = sum(len(slot.buffer) for slot in self._slots)
            return FramePoolStats(
                published=self._published,
                dropped_while_borrowed=self._dropped_while_borrowed,
                rejected_invalid=self._rejected_invalid,
                stale_dropped=self._stale_dropped,
                active_leases=len(self._leases),
                retained_bytes=retained,
            )

    def _validate_frame(
        self,
        frame: RawCapturedFrame,
        *,
        dwm_bounds_phys: RectPhys,
        max_edge_delta_px: int,
    ) -> RectPhys | None:
        if not isinstance(frame, RawCapturedFrame):
            return None
        if frame.pixel_format != SUPPORTED_PIXEL_FORMAT:
            return None
        if (
            frame.content_width <= 0
            or frame.content_height <= 0
            or frame.buffer_width <= 0
            or frame.buffer_height <= 0
        ):
            return None
        if (
            frame.content_width != frame.buffer_width
            or frame.content_height != frame.buffer_height
        ):
            return None
        if frame.content_width > self._max_width or frame.content_height > self._max_height:
            return None
        min_pitch = frame.content_width * 4
        if frame.pitch < min_pitch:
            return None
        expected_min_bytes = frame.pitch * frame.content_height
        if len(frame.bgra_bytes) < expected_min_bytes:
            return None
        tight_bytes = frame.content_width * frame.content_height * 4
        if tight_bytes * SLOT_COUNT > self._max_total_bytes:
            return None
        try:
            return derive_content_rect_phys(
                dwm_bounds_phys=dwm_bounds_phys,
                frame_origin_phys=frame.origin_phys,
                frame_w=frame.content_width,
                frame_h=frame.content_height,
                max_edge_delta_px=max_edge_delta_px,
            )
        except (TypeError, ValueError):
            return None

    def _pack_tight_bgra(self, frame: RawCapturedFrame) -> bytearray:
        row_bytes = frame.content_width * 4
        if frame.pitch == row_bytes and len(frame.bgra_bytes) == row_bytes * frame.content_height:
            return bytearray(frame.bgra_bytes)
        out = bytearray(row_bytes * frame.content_height)
        for y in range(frame.content_height):
            src_off = y * frame.pitch
            dst_off = y * row_bytes
            out[dst_off : dst_off + row_bytes] = frame.bgra_bytes[src_off : src_off + row_bytes]
        return out

    def publish_frame(
        self,
        frame: RawCapturedFrame,
        *,
        dwm_bounds_phys: RectPhys,
        max_edge_delta_px: int = 0,
        pin: bool = True,
    ) -> FrameLease | None:
        """Validate frame and copy into an unpinned slot; pin immediately only when pin=True."""
        content_rect = self._validate_frame(
            frame,
            dwm_bounds_phys=dwm_bounds_phys,
            max_edge_delta_px=max_edge_delta_px,
        )
        if content_rect is None:
            with self._lock:
                self._rejected_invalid += 1
            return None

        tight = self._pack_tight_bgra(frame)
        transform = compute_letterbox_720p(frame.content_width, frame.content_height)
        thumb_hash = _compute_thumb_hash(bytes(tight), frame.content_width, frame.content_height)

        with self._lock:
            # Prefer an empty unpinned slot; otherwise recycle the oldest unpinned slot.
            free_index: int | None = None
            oldest_seq: int | None = None
            for idx, slot in enumerate(self._slots):
                if slot.refcount != 0:
                    continue
                if slot.lease is None:
                    free_index = idx
                    break
                if oldest_seq is None or slot.lease.sequence < oldest_seq:
                    oldest_seq = slot.lease.sequence
                    free_index = idx
            if free_index is None:
                self._dropped_while_borrowed += 1
                return None

            self._lease_seq += 1
            lease_id = f"lease-{frame.generation}-{self._lease_seq}"
            lease = FrameLease(
                lease_id=lease_id,
                slot_index=free_index,
                source_id=frame.source_id,
                hwnd=frame.hwnd,
                generation=frame.generation,
                sequence=frame.sequence,
                captured_qpc=frame.captured_qpc,
                content_rect_phys=content_rect,
                width=frame.content_width,
                height=frame.content_height,
                pitch=frame.content_width * 4,
                pixel_format=frame.pixel_format,
                transform=transform,
                thumb_160x90_hash=thumb_hash,
            )
            slot = self._slots[free_index]
            if slot.buffer:
                slot.buffer[:] = b"\x00" * len(slot.buffer)
            slot.buffer = tight
            slot.lease = lease
            slot.refcount = 1 if pin else 0
            slot.revoked = False
            if pin:
                self._leases[lease_id] = free_index
            self._published += 1
            return lease

    def acquire_latest(
        self,
        *,
        expected_source_id: str,
        expected_generation: int,
    ) -> FrameLease | None:
        """Pin the newest unrevoked slot with a unique consumer lease_id and refcount += 1."""
        with self._lock:
            best_idx: int | None = None
            best_lease: FrameLease | None = None
            for idx, slot in enumerate(self._slots):
                lease = slot.lease
                if (
                    lease is not None
                    and not slot.revoked
                    and lease.source_id == expected_source_id
                    and lease.generation == expected_generation
                    and (best_lease is None or lease.sequence > best_lease.sequence)
                ):
                    best_lease = lease
                    best_idx = idx
            if best_idx is None or best_lease is None:
                return None
            slot = self._slots[best_idx]
            self._lease_seq += 1
            consumer_lease_id = f"lease-{best_lease.generation}-{self._lease_seq}"
            slot.refcount += 1
            self._leases[consumer_lease_id] = best_idx
            return FrameLease(
                lease_id=consumer_lease_id,
                slot_index=best_idx,
                source_id=best_lease.source_id,
                hwnd=best_lease.hwnd,
                generation=best_lease.generation,
                sequence=best_lease.sequence,
                captured_qpc=best_lease.captured_qpc,
                content_rect_phys=best_lease.content_rect_phys,
                width=best_lease.width,
                height=best_lease.height,
                pitch=best_lease.pitch,
                pixel_format=best_lease.pixel_format,
                transform=best_lease.transform,
                thumb_160x90_hash=best_lease.thumb_160x90_hash,
            )

    def get_lease(self, lease_id: str) -> FrameLease | None:
        """Return metadata for an active, unrevoked frame lease, or None."""
        with self._lock:
            slot_idx = self._leases.get(lease_id)
            if slot_idx is None:
                return None
            slot = self._slots[slot_idx]
            if slot.revoked or slot.lease is None or slot.refcount <= 0:
                return None
            return slot.lease

    def read_leased_bytes(self, lease_id: str) -> bytes:
        """Return a snapshot copy of BGRA bytes for an active, unrevoked lease."""
        with self._lock:
            slot_idx = self._leases.get(lease_id)
            if slot_idx is None:
                raise KeyError(f"unknown or released frame lease: {lease_id!r}")
            slot = self._slots[slot_idx]
            if slot.revoked or slot.lease is None or slot.refcount <= 0:
                raise KeyError(f"revoked frame lease: {lease_id!r}")
            return bytes(slot.buffer)

    def extract_zoom_crop(
        self, lease_id: str, *, x_phys: int, y_phys: int
    ) -> ZoomCropBuffer:
        """Extract one clamped 384 px ZoomClick crop in buffer-local coordinates."""
        with self._lock:
            slot_idx = self._leases.get(lease_id)
            if slot_idx is None:
                raise KeyError(f"unknown or released frame lease: {lease_id!r}")
            slot = self._slots[slot_idx]
            if slot.revoked or slot.lease is None or slot.refcount <= 0:
                raise KeyError(f"revoked frame lease: {lease_id!r}")
            lease = slot.lease
            crop = compute_zoom_crop(
                x_phys,
                y_phys,
                lease.content_rect_phys,
                lease.width,
                lease.height,
            )
            crop_w = crop.local_right - crop.local_left
            crop_h = crop.local_bottom - crop.local_top
            out = bytearray(crop_w * crop_h * 4)
            src_stride = lease.width * 4
            dst_stride = crop_w * 4
            for row in range(crop_h):
                src_off = (crop.local_top + row) * src_stride + crop.local_left * 4
                dst_off = row * dst_stride
                out[dst_off : dst_off + dst_stride] = slot.buffer[src_off : src_off + dst_stride]
            return ZoomCropBuffer(
                crop=crop,
                width=crop_w,
                height=crop_h,
                bgra_bytes=bytes(out),
            )

    def release_lease(self, lease_id: str) -> None:
        """Release a consumer lease and zero owned slot bytes when refcount reaches 0."""
        with self._lock:
            slot_idx = self._leases.pop(lease_id, None)
            if slot_idx is None:
                return
            slot = self._slots[slot_idx]
            if slot.refcount > 0:
                slot.refcount -= 1
            if slot.refcount == 0:
                if slot.buffer:
                    slot.buffer[:] = b"\x00" * len(slot.buffer)
                slot.buffer = bytearray()
                slot.lease = None
                slot.revoked = False

    def revoke_all(self) -> None:
        """Immediately revoke all active leases and clear owned slot memory."""
        with self._lock:
            self._leases.clear()
            for slot in self._slots:
                slot.revoked = True
                slot.refcount = 0
                if slot.buffer:
                    slot.buffer[:] = b"\x00" * len(slot.buffer)
                slot.buffer = bytearray()
                slot.lease = None


class VisionSessionManager:
    """Supervises one per-HWND WGC session with HUD-exclusion and generation fences."""

    def __init__(
        self,
        backend: WgcBackend,
        *,
        pool: OwnedFramePool | None = None,
        max_edge_delta_px: int = 0,
    ) -> None:
        self._backend = backend
        self._pool = OwnedFramePool() if pool is None else pool
        self._max_edge_delta_px = max_edge_delta_px
        self._lock = threading.Lock()
        self._state: VisionState = VisionState.IDLE
        self._generation: int = 0
        self._active_hwnd: int | None = None
        self._active_source_id: str | None = None
        self._active_dwm_bounds: RectPhys | None = None
        self._frame_ready_evt = threading.Event()

    def matches_active_session(
        self, *, hwnd: int, source_id: str, dwm_bounds_phys: RectPhys
    ) -> bool:
        with self._lock:
            return (
                self._state is VisionState.CAPTURING
                and self._active_hwnd == hwnd
                and self._active_source_id == source_id
                and self._active_dwm_bounds == dwm_bounds_phys
            )

    @property
    def state(self) -> VisionState:
        with self._lock:
            return self._state

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    @property
    def pool(self) -> OwnedFramePool:
        return self._pool

    def start_session(
        self,
        *,
        hwnd: int,
        source_id: str,
        dwm_bounds_phys: RectPhys,
        scope_permitted: bool,
        hud_excluded_verified: bool,
    ) -> int:
        """Start per-HWND capture after verifying scope and HUD display-affinity exclusion."""
        if _require_int(hwnd, "hwnd") <= 0:
            raise ValueError("hwnd must be > 0")
        _require_nonempty_str(source_id, "source_id")
        if not isinstance(dwm_bounds_phys, RectPhys):
            raise TypeError("dwm_bounds_phys must be a RectPhys")
        _require_bool(scope_permitted, "scope_permitted")
        _require_bool(hud_excluded_verified, "hud_excluded_verified")

        if not scope_permitted:
            raise PermissionError("capture refused: read scope not permitted")
        if not hud_excluded_verified:
            raise PermissionError("capture refused: HUD display affinity exclusion not verified")

        with self._lock:
            if self._state is VisionState.SUSPENDED:
                raise RuntimeError("vision is suspended after teardown timeout")
            was_capturing = self._state is VisionState.CAPTURING

        if was_capturing and not self.stop_session():
            raise RuntimeError("failed to retire prior WGC session; vision suspended")

        with self._lock:
            self._pool.revoke_all()
            self._frame_ready_evt.clear()
            self._generation += 1
            gen = self._generation
            self._active_hwnd = hwnd
            self._active_source_id = source_id
            self._active_dwm_bounds = dwm_bounds_phys
            self._state = VisionState.CAPTURING

        try:
            self._backend.start_window_capture(hwnd, gen, self._on_backend_frame)
        except Exception:
            with self._lock:
                self._state = VisionState.IDLE
                self._active_hwnd = None
                self._active_source_id = None
                self._active_dwm_bounds = None
                self._pool.revoke_all()
            raise
        return gen

    def _on_backend_frame(self, frame: RawCapturedFrame) -> None:
        self.on_native_frame(frame)

    def on_native_frame(self, frame: RawCapturedFrame) -> FrameLease | None:
        """Publish a native callback frame (unpinned until acquired) if session is current."""
        with self._lock:
            if (
                self._state is not VisionState.CAPTURING
                or self._active_hwnd != frame.hwnd
                or self._active_source_id != frame.source_id
                or self._generation != frame.generation
                or self._active_dwm_bounds is None
            ):
                self._pool.record_stale_drop()
                return None
            dwm_bounds = self._active_dwm_bounds

        lease = self._pool.publish_frame(
            frame,
            dwm_bounds_phys=dwm_bounds,
            max_edge_delta_px=self._max_edge_delta_px,
            pin=False,
        )
        if lease is not None:
            self._frame_ready_evt.set()
        return lease

    def acquire_frame(
        self, *, source_id: str, wait_timeout_ms: int = 0
    ) -> FrameLease | None:
        """Return a newly pinned lease for source_id, optionally awaiting first frame."""
        if wait_timeout_ms > 0 and not self._frame_ready_evt.is_set():
            self._frame_ready_evt.wait(timeout=wait_timeout_ms / 1000.0)
        with self._lock:
            if self._state is not VisionState.CAPTURING or self._active_source_id != source_id:
                return None
            gen = self._generation
        return self._pool.acquire_latest(expected_source_id=source_id, expected_generation=gen)

    def stop_session(self, *, timeout_ms: int = 500) -> bool:
        """Retire current capture session outside callback locks; suspend vision on timeout."""
        with self._lock:
            self._pool.revoke_all()
            self._active_hwnd = None
            self._active_source_id = None
            self._active_dwm_bounds = None
            was_capturing = self._state is VisionState.CAPTURING
            if not was_capturing:
                return self._state is not VisionState.SUSPENDED

        stopped = self._backend.stop_capture(timeout_ms=timeout_ms)
        with self._lock:
            if stopped:
                self._state = VisionState.IDLE
                return True
            self._state = VisionState.SUSPENDED
            return False


class Win32WgcBackend:
    """Concrete windows-capture>=2.0.1 per-HWND backend (lazy import on win32)."""

    def __init__(
        self,
        *,
        source_id_resolver: Callable[[int], str] | None = None,
        origin_resolver: Callable[[int], tuple[int, int]] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._control: object | None = None
        self._stop_requested = threading.Event()
        self._closed_evt = threading.Event()
        self._seq: int = 0
        self._source_id_resolver = source_id_resolver
        self._origin_resolver = origin_resolver

    def start_window_capture(
        self,
        hwnd: int,
        generation: int,
        on_frame: Callable[[RawCapturedFrame], None],
    ) -> None:
        if sys.platform != "win32":
            raise RuntimeError("Win32WgcBackend requires Windows")
        import ctypes
        from ctypes import wintypes

        from windows_capture import (  # type: ignore[import-untyped]
            Frame,
            InternalCaptureControl,
            WindowsCapture,
        )

        from kaya.platform_win32 import query_window_dwm_bounds

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.QueryPerformanceCounter.argtypes = [ctypes.POINTER(ctypes.c_int64)]
        kernel32.QueryPerformanceCounter.restype = wintypes.BOOL

        self._stop_requested.clear()
        self._closed_evt.clear()
        capture = WindowsCapture(
            cursor_capture=False,
            draw_border=False,
            window_hwnd=hwnd,
        )

        def on_frame_arrived(frame: Frame, capture_control: InternalCaptureControl) -> None:
            if self._stop_requested.is_set():
                capture_control.stop()
                return
            qpc = ctypes.c_int64(0)
            kernel32.QueryPerformanceCounter(ctypes.byref(qpc))
            buf = frame.frame_buffer
            h, w = int(buf.shape[0]), int(buf.shape[1])
            origin = (0, 0)
            if self._origin_resolver is not None:
                origin = self._origin_resolver(hwnd)
            else:
                dwm = query_window_dwm_bounds(hwnd)
                if dwm is not None:
                    origin = (dwm.left, dwm.top)
            src_id = (
                self._source_id_resolver(hwnd)
                if self._source_id_resolver is not None
                else f"hwnd:{hwnd}"
            )
            with self._lock:
                self._seq += 1
                seq = self._seq
            on_frame(
                RawCapturedFrame(
                    hwnd=hwnd,
                    source_id=src_id,
                    generation=generation,
                    sequence=seq,
                    captured_qpc=int(qpc.value),
                    origin_phys=origin,
                    content_width=w,
                    content_height=h,
                    buffer_width=w,
                    buffer_height=h,
                    pitch=w * 4,
                    pixel_format=SUPPORTED_PIXEL_FORMAT,
                    bgra_bytes=bytes(buf.tobytes()),
                )
            )

        def on_closed() -> None:
            self._closed_evt.set()

        capture.event(on_frame_arrived)
        capture.event(on_closed)

        control = capture.start_free_threaded()
        with self._lock:
            self._control = control

    def stop_capture(self, *, timeout_ms: int = 500) -> bool:
        import time

        self._stop_requested.set()
        with self._lock:
            control = self._control
            self._control = None
        if control is None:
            return True
        stop_fn = getattr(control, "stop", None)
        if callable(stop_fn):
            stop_fn()
        is_finished_fn = getattr(control, "is_finished", None)
        deadline = time.monotonic() + max(0.01, timeout_ms / 1000.0)
        while True:
            if callable(is_finished_fn) and bool(is_finished_fn()):
                return True
            if self._closed_evt.is_set():
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                return False
            self._closed_evt.wait(timeout=min(0.02, remaining))


def encode_bgra_to_jpeg_data_uri(
    bgra_bytes: bytes,
    width: int,
    height: int,
    *,
    max_width: int = TARGET_VISION_WIDTH,
    max_height: int = TARGET_VISION_HEIGHT,
    quality: int = 85,
) -> tuple[str, int, int]:
    """Encode tight BGRA8 bytes into an in-memory JPEG data URI (zero disk writes).

    Lazily imports numpy and opencv-python-headless so win32_vision stays importable
    under `python -B -S`.
    """
    import base64

    import cv2
    import numpy as np

    if width <= 0 or height <= 0:
        raise ValueError("image dimensions must be positive")
    arr = np.frombuffer(bgra_bytes, dtype=np.uint8).reshape((height, width, 4))
    bgr = arr[:, :, :3]
    out_w, out_h = width, height
    if width > max_width or height > max_height:
        scale = min(max_width / width, max_height / height)
        out_w = max(1, min(max_width, round(width * scale)))
        out_h = max(1, min(max_height, round(height * scale)))
        encoded_img = cv2.resize(bgr, (out_w, out_h), interpolation=cv2.INTER_AREA)
    else:
        encoded_img = bgr
    ok, enc = cv2.imencode(".jpg", encoded_img, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    if not ok:
        raise RuntimeError("cv2.imencode('.jpg', ...) failed")
    b64 = base64.b64encode(enc.tobytes()).decode("ascii")
    return (f"data:image/jpeg;base64,{b64}", out_w, out_h)


class VisionFrameImageProvider:
    """Adapter turning pinned OwnedFramePool leases into JPEG data-URI prompt attachments."""

    def __init__(self, vision_manager: VisionSessionManager, *, quality: int = 85) -> None:
        self._vision = vision_manager
        self._quality = quality

    def encode_full_frame(self, lease_id: str) -> ImageAttachmentSpec | None:
        from kaya.brain.prompt_builder import ImageAttachmentSpec

        lease = self._vision.pool.get_lease(lease_id)
        if lease is None:
            return None
        try:
            raw = self._vision.pool.read_leased_bytes(lease_id)
        except KeyError:
            return None
        uri, out_w, out_h = encode_bgra_to_jpeg_data_uri(
            raw, lease.width, lease.height, quality=self._quality
        )
        return ImageAttachmentSpec(width=out_w, height=out_h, data_uri=uri)

    def encode_zoom_crop(
        self, lease_id: str, *, x_phys: int, y_phys: int
    ) -> ImageAttachmentSpec | None:
        from kaya.brain.prompt_builder import ImageAttachmentSpec

        try:
            crop = self._vision.pool.extract_zoom_crop(
                lease_id, x_phys=x_phys, y_phys=y_phys
            )
        except KeyError:
            return None
        uri, out_w, out_h = encode_bgra_to_jpeg_data_uri(
            crop.bgra_bytes,
            crop.width,
            crop.height,
            max_width=crop.width,
            max_height=crop.height,
            quality=self._quality,
        )
        return ImageAttachmentSpec(width=out_w, height=out_h, data_uri=uri)

    def release_lease(self, lease_id: str) -> None:
        self._vision.pool.release_lease(lease_id)
