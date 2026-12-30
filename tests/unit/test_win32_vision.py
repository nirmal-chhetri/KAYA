"""Unit tests for non-blocking per-HWND WGC frame pool and ZoomClick crop (AC-13, AC-15)."""

from __future__ import annotations

import unittest
from collections.abc import Callable

from kaya.core.schemas import RectPhys
from kaya.perception.win32_vision import (
    MAX_TOTAL_POOL_BYTES,
    SLOT_COUNT,
    OwnedFramePool,
    RawCapturedFrame,
    VisionSessionManager,
    VisionState,
)


def _solid_bgra(width: int, height: int, *, fill_byte: int = 0x5A) -> bytes:
    return bytes([fill_byte]) * (width * height * 4)


def _patterned_bgra(width: int, height: int) -> bytes:
    buf = bytearray(width * height * 4)
    for y in range(height):
        for x in range(width):
            off = (y * width + x) * 4
            buf[off] = x & 0xFF
            buf[off + 1] = y & 0xFF
            buf[off + 2] = (x + y) & 0xFF
            buf[off + 3] = 255
    return bytes(buf)


def _raw_frame(
    *,
    hwnd: int = 1001,
    source_id: str = "app:settings_fixture",
    generation: int = 1,
    sequence: int = 1,
    captured_qpc: int = 1000,
    origin_phys: tuple[int, int] = (0, 0),
    content_width: int = 120,
    content_height: int = 80,
    buffer_width: int | None = None,
    buffer_height: int | None = None,
    pitch: int | None = None,
    pixel_format: str = "BGRA8",
    bgra_bytes: bytes | None = None,
) -> RawCapturedFrame:
    bw = content_width if buffer_width is None else buffer_width
    bh = content_height if buffer_height is None else buffer_height
    stride = bw * 4 if pitch is None else pitch
    data = _solid_bgra(bw, bh) if bgra_bytes is None else bgra_bytes
    return RawCapturedFrame(
        hwnd=hwnd,
        source_id=source_id,
        generation=generation,
        sequence=sequence,
        captured_qpc=captured_qpc,
        origin_phys=origin_phys,
        content_width=content_width,
        content_height=content_height,
        buffer_width=bw,
        buffer_height=bh,
        pitch=stride,
        pixel_format=pixel_format,
        bgra_bytes=data,
    )


class _FakeWgcBackend:
    def __init__(self, *, stop_ok: bool = True) -> None:
        self.stop_ok = stop_ok
        self.starts: list[tuple[int, int]] = []
        self.stops: int = 0
        self.callback: Callable[[RawCapturedFrame], None] | None = None

    def start_window_capture(
        self,
        hwnd: int,
        generation: int,
        on_frame: Callable[[RawCapturedFrame], None],
    ) -> None:
        self.starts.append((hwnd, generation))
        self.callback = on_frame

    def stop_capture(self, *, timeout_ms: int = 500) -> bool:
        _ = timeout_ms
        self.stops += 1
        return self.stop_ok


class Win32VisionTests(unittest.TestCase):
    def test_scope_and_hud_affinity_gate_before_capture(self) -> None:
        backend = _FakeWgcBackend()
        mgr = VisionSessionManager(backend)
        bounds = RectPhys(0, 0, 120, 80)

        with self.assertRaises(PermissionError):
            mgr.start_session(
                hwnd=1001,
                source_id="app:settings",
                dwm_bounds_phys=bounds,
                scope_permitted=False,
                hud_excluded_verified=True,
            )
        with self.assertRaises(PermissionError):
            mgr.start_session(
                hwnd=1001,
                source_id="app:settings",
                dwm_bounds_phys=bounds,
                scope_permitted=True,
                hud_excluded_verified=False,
            )
        self.assertEqual(backend.starts, [])
        self.assertIs(mgr.state, VisionState.IDLE)

    def test_content_size_pitch_format_dwm_and_byte_cap_validation(self) -> None:
        pool = OwnedFramePool(max_total_bytes=64_000)
        bounds = RectPhys(0, 0, 120, 80)

        # Clipped/mismatched ContentSize vs buffer
        self.assertIsNone(
            pool.publish_frame(
                _raw_frame(content_width=100, buffer_width=120),
                dwm_bounds_phys=bounds,
            )
        )
        # Invalid pitch
        self.assertIsNone(
            pool.publish_frame(
                _raw_frame(pitch=100),
                dwm_bounds_phys=bounds,
            )
        )
        # Unsupported pixel format
        self.assertIsNone(
            pool.publish_frame(
                _raw_frame(pixel_format="RGBA8"),
                dwm_bounds_phys=bounds,
            )
        )
        # DWM mismatch
        self.assertIsNone(
            pool.publish_frame(
                _raw_frame(origin_phys=(50, 50)),
                dwm_bounds_phys=bounds,
                max_edge_delta_px=0,
            )
        )
        # Exceeds max_total_bytes across 2 slots (100x100x4 = 40,000 * 2 = 80,000 > 64,000)
        self.assertIsNone(
            pool.publish_frame(
                _raw_frame(content_width=100, content_height=100),
                dwm_bounds_phys=RectPhys(0, 0, 100, 100),
            )
        )
        self.assertEqual(SLOT_COUNT, 2)
        self.assertGreater(MAX_TOTAL_POOL_BYTES, 0)

    def test_borrowed_slots_never_overwritten_and_drop_incoming_frames(self) -> None:
        pool = OwnedFramePool()
        bounds = RectPhys(0, 0, 40, 30)

        lease1 = pool.publish_frame(
            _raw_frame(
                sequence=1,
                content_width=40,
                content_height=30,
                bgra_bytes=_solid_bgra(40, 30, fill_byte=0x11),
            ),
            dwm_bounds_phys=bounds,
        )
        self.assertIsNotNone(lease1)
        assert lease1 is not None

        lease2 = pool.publish_frame(
            _raw_frame(
                sequence=2,
                content_width=40,
                content_height=30,
                bgra_bytes=_solid_bgra(40, 30, fill_byte=0x22),
            ),
            dwm_bounds_phys=bounds,
        )
        self.assertIsNotNone(lease2)
        assert lease2 is not None

        # Both slots are now borrowed: next 3 incoming frames MUST be dropped
        for seq in (3, 4, 5):
            dropped = pool.publish_frame(
                _raw_frame(
                    sequence=seq,
                    content_width=40,
                    content_height=30,
                    bgra_bytes=_solid_bgra(40, 30, fill_byte=0x99),
                ),
                dwm_bounds_phys=bounds,
            )
            self.assertIsNone(dropped)

        self.assertEqual(pool.stats.dropped_while_borrowed, 3)
        self.assertEqual(pool.read_leased_bytes(lease1.lease_id)[0], 0x11)
        self.assertEqual(pool.read_leased_bytes(lease2.lease_id)[0], 0x22)

        # Releasing lease1 frees a slot and zeroes retired bytes
        pool.release_lease(lease1.lease_id)
        with self.assertRaises(KeyError):
            pool.read_leased_bytes(lease1.lease_id)

        lease3 = pool.publish_frame(
            _raw_frame(
                sequence=6,
                content_width=40,
                content_height=30,
                bgra_bytes=_solid_bgra(40, 30, fill_byte=0x33),
            ),
            dwm_bounds_phys=bounds,
        )
        self.assertIsNotNone(lease3)

    def test_stale_callbacks_revocation_and_stop_timeout_suspends_vision(self) -> None:
        backend = _FakeWgcBackend(stop_ok=True)
        mgr = VisionSessionManager(backend)
        bounds = RectPhys(0, 0, 40, 30)

        gen1 = mgr.start_session(
            hwnd=1001,
            source_id="app:one",
            dwm_bounds_phys=bounds,
            scope_permitted=True,
            hud_excluded_verified=True,
        )
        self.assertEqual(gen1, 1)
        lease = mgr.on_native_frame(
            _raw_frame(hwnd=1001, source_id="app:one", generation=gen1, content_width=40, content_height=30)
        )
        self.assertIsNotNone(lease)
        assert lease is not None

        # Switch session -> revokes old leases and ignores late gen1 callbacks
        gen2 = mgr.start_session(
            hwnd=2002,
            source_id="app:two",
            dwm_bounds_phys=bounds,
            scope_permitted=True,
            hud_excluded_verified=True,
        )
        self.assertEqual(gen2, 2)
        with self.assertRaises(KeyError):
            mgr.pool.read_leased_bytes(lease.lease_id)

        stale = mgr.on_native_frame(
            _raw_frame(hwnd=1001, source_id="app:one", generation=gen1, content_width=40, content_height=30)
        )
        self.assertIsNone(stale)
        self.assertGreaterEqual(mgr.pool.stats.stale_dropped, 1)

        # Hung teardown transitions to SUSPENDED and blocks future sessions
        hung_backend = _FakeWgcBackend(stop_ok=False)
        hung_mgr = VisionSessionManager(hung_backend)
        hung_mgr.start_session(
            hwnd=1001,
            source_id="app:one",
            dwm_bounds_phys=bounds,
            scope_permitted=True,
            hud_excluded_verified=True,
        )
        self.assertFalse(hung_mgr.stop_session(timeout_ms=50))
        self.assertIs(hung_mgr.state, VisionState.SUSPENDED)
        with self.assertRaises(RuntimeError):
            hung_mgr.start_session(
                hwnd=1001,
                source_id="app:one",
                dwm_bounds_phys=bounds,
                scope_permitted=True,
                hud_excluded_verified=True,
            )

    def test_zoom_crop_slices_exact_local_bgra_on_negative_origin_and_small_window(self) -> None:
        pool = OwnedFramePool()
        # Negative-origin 400x400 window at (-800, 100) -> (-400, 500)
        w, h = 400, 400
        bounds = RectPhys(-800, 100, -400, 500)
        frame = _raw_frame(
            origin_phys=(-800, 100),
            content_width=w,
            content_height=h,
            bgra_bytes=_patterned_bgra(w, h),
        )
        lease = pool.publish_frame(frame, dwm_bounds_phys=bounds)
        self.assertIsNotNone(lease)
        assert lease is not None

        crop_buf = pool.extract_zoom_crop(lease.lease_id, x_phys=-600, y_phys=300)
        self.assertEqual((crop_buf.width, crop_buf.height), (384, 384))
        self.assertEqual(crop_buf.crop.local_left, 8)
        self.assertEqual(crop_buf.crop.local_top, 8)
        # Pixel (0, 0) of crop corresponds to local (8, 8) of source -> B=8, G=8, R=16, A=255
        self.assertEqual(crop_buf.bgra_bytes[:4], bytes([8, 8, 16, 255]))
        self.assertEqual(lease.transform.content_w, 400)
        self.assertEqual(lease.transform.content_h, 400)

    def test_streaming_wgc_recycles_unpinned_slots_and_concurrent_readers_get_distinct_leases(
        self,
    ) -> None:
        # C4: Streaming 5 WGC frames through VisionSessionManager must NOT exhaust 2-slot pool
        backend = _FakeWgcBackend(stop_ok=True)
        mgr = VisionSessionManager(backend)
        bounds = RectPhys(0, 0, 40, 30)
        gen = mgr.start_session(
            hwnd=1001,
            source_id="app:stream",
            dwm_bounds_phys=bounds,
            scope_permitted=True,
            hud_excluded_verified=True,
        )
        for seq in range(1, 6):
            mgr.on_native_frame(
                _raw_frame(
                    hwnd=1001,
                    source_id="app:stream",
                    generation=gen,
                    sequence=seq,
                    content_width=40,
                    content_height=30,
                    bgra_bytes=_solid_bgra(40, 30, fill_byte=seq),
                )
            )
        self.assertEqual(mgr.pool.stats.dropped_while_borrowed, 0)
        self.assertEqual(mgr.pool.stats.published, 5)

        # Two concurrent acquire_frame readers get distinct lease_ids; releasing one preserves the other!
        r1 = mgr.acquire_frame(source_id="app:stream")
        r2 = mgr.acquire_frame(source_id="app:stream")
        self.assertIsNotNone(r1)
        self.assertIsNotNone(r2)
        assert r1 is not None and r2 is not None
        self.assertNotEqual(r1.lease_id, r2.lease_id)
        self.assertEqual(r1.sequence, 5)
        mgr.pool.release_lease(r1.lease_id)
        self.assertEqual(mgr.pool.read_leased_bytes(r2.lease_id)[0], 5)
        mgr.pool.release_lease(r2.lease_id)
