"""Opt-in live Windows Slice 2 Guide verification harness (NEVER auto-collected by unit/pytest).

Run manually on Windows 11 with:
    $env:PYTHONPATH="."; .venv\\Scripts\\python.exe tests\\replay\\live_slice2_guide_check.py

Gathers real live Windows evidence per docs/04 §1.D, docs/11 §6, and docs/13:
1. Per-Monitor DPI v2 verification and host power source
2. Real D:\\Models\\AutoControl BinaryManifest SHA-256 & bin/cpu CUDA isolation check
3. Consenting PySide6 fixture in its own Win32 Job Object child process (0 OS inputs)
4. Live cross-process COM MTA UIA (IUIAutomation2 / CUIAutomation8) collection
5. Live per-HWND WGC capture (Win32WgcBackend + VisionSessionManager) & 384 px ZoomClick crop
6. Live positive-control WDA_EXCLUDEFROMCAPTURE pixel test:
   - Inclusion control (WDA_NONE): proves magenta (#FF00FF) overlay marker IS captured
   - Exclusion test (WDA_EXCLUDEFROMCAPTURE): proves 0 magenta pixels appear in capture
7. Live WinRT OCR (WinRtOcrBackend + OcrPipeline) capability probe & recognition on live frame
"""

from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
import time

from kaya.config import load_binary_manifest, verify_manifest_files
from kaya.platform_win32 import (
    WDA_EXCLUDEFROMCAPTURE,
    WDA_NONE,
    enable_per_monitor_dpi_v2,
    query_window_dwm_bounds,
    sample_power_status,
    set_and_verify_display_affinity,
)


def _git_head_short() -> str:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], text=True, stderr=subprocess.DEVNULL
        )
        return out.strip()
    except Exception:  # noqa: BLE001
        return "unknown"


def _count_magenta_pixels_bgra(bgra: bytes) -> int:
    """Count pure/near-pure #FF00FF magenta pixels (B>=240, G<=15, R>=240) in BGRA buffer."""
    import numpy as np

    arr = np.frombuffer(bgra, dtype=np.uint8).reshape(-1, 4)
    mask = (arr[:, 0] >= 240) & (arr[:, 1] <= 15) & (arr[:, 2] >= 240)
    return int(np.count_nonzero(mask))


def _capture_screen_region_bgra(left: int, top: int, width: int, height: int) -> bytes:
    """Capture a physical desktop rectangle via Win32 BitBlt for WDA positive/negative control."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

    class _BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    user32.GetDC.argtypes = [wintypes.HWND]
    user32.GetDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.ReleaseDC.restype = ctypes.c_int
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.DeleteDC.restype = wintypes.BOOL
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteObject.restype = wintypes.BOOL
    gdi32.BitBlt.argtypes = [
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.DWORD,
    ]
    gdi32.BitBlt.restype = wintypes.BOOL
    gdi32.GetDIBits.argtypes = [
        wintypes.HDC,
        wintypes.HBITMAP,
        wintypes.UINT,
        wintypes.UINT,
        ctypes.c_void_p,
        ctypes.POINTER(_BITMAPINFOHEADER),
        wintypes.UINT,
    ]
    gdi32.GetDIBits.restype = ctypes.c_int

    srccopy_captureblt = 0x00CC0020 | 0x40000000
    hdc_screen = user32.GetDC(None)
    hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
    hbm = gdi32.CreateCompatibleBitmap(hdc_screen, width, height)
    old = gdi32.SelectObject(hdc_mem, hbm)
    try:
        gdi32.BitBlt(hdc_mem, 0, 0, width, height, hdc_screen, left, top, srccopy_captureblt)
        bmi = _BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.biWidth = width
        bmi.biHeight = -height  # top-down BGRA
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0  # BI_RGB
        buf = ctypes.create_string_buffer(width * height * 4)
        gdi32.GetDIBits(hdc_mem, hbm, 0, height, buf, ctypes.byref(bmi), 0)
        return bytes(buf.raw)
    finally:
        gdi32.SelectObject(hdc_mem, old)
        gdi32.DeleteObject(hbm)
        gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(None, hdc_screen)


def run_live_slice2_probe(*, verify_manifest: bool = True) -> dict[str, object]:
    """Execute a bounded read-only live probe on a consenting local fixture (0 OS inputs)."""
    dpi = enable_per_monitor_dpi_v2()
    power = sample_power_status()
    started = time.monotonic()

    record: dict[str, object] = {
        "evidence_kind": "live_windows_probe",
        "slice": 2,
        "git_rev": _git_head_short(),
        "python": platform.python_version(),
        "platform": sys.platform,
        "dpi_v2_ok": dpi.ok,
        "dpi_v2_reason": dpi.reason,
        "power_source": power.value,
        "injected_input_events": 0,
    }

    if verify_manifest:
        m_t0 = time.monotonic()
        manifest = load_binary_manifest()
        m_report = verify_manifest_files(manifest)
        record["manifest"] = {
            "ok": m_report.ok,
            "checked": len(m_report.results),
            "failed": [r.path for r in m_report.results if not r.ok],
            "cpu_cuda_dlls_found": list(m_report.cpu_cuda_dlls_found),
            "elapsed_ms": int((time.monotonic() - m_t0) * 1000),
        }

    if sys.platform != "win32":
        record["status"] = "skipped_non_windows"
        return record

    import ctypes
    from ctypes import wintypes

    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QWidget

    from kaya.perception.win32_ocr import OcrPipeline, WinRtOcrBackend
    from kaya.perception.win32_uia import UiaScopeTarget, UiaWorker, Win32ComMtaUiaBackend
    from kaya.perception.win32_vision import VisionSessionManager, Win32WgcBackend
    from kaya.supervisor import BoundedChildSupervisor, Win32JobBackend
    from kaya.ui.control_pill import ControlPillController, create_control_pill_window
    from kaya.ui.overlay_canvas import OverlayController, create_overlay_canvas_window

    app = QApplication.instance() or QApplication([])
    primary_screen = QApplication.primaryScreen()
    primary_dpr = float(primary_screen.devicePixelRatio()) if primary_screen is not None else 1.0

    overlay_ctrl = OverlayController()
    pill_ctrl = ControlPillController()
    overlay_win = create_overlay_canvas_window(overlay_ctrl)
    pill_win = create_control_pill_window(pill_ctrl)
    assert isinstance(overlay_win, QWidget)
    assert isinstance(pill_win, QWidget)

    # Positive-control magenta marker window for WDA_EXCLUDEFROMCAPTURE verification
    marker_win = QWidget(
        None,
        Qt.WindowType.FramelessWindowHint
        | Qt.WindowType.WindowStaysOnTopHint
        | Qt.WindowType.Tool
        | Qt.WindowType.WindowDoesNotAcceptFocus,
    )
    marker_win.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
    marker_win.setStyleSheet("background-color: #FF00FF;")
    marker_win.setGeometry(120, 120, 160, 120)
    marker_win.show()
    app.processEvents()
    time.sleep(0.15)
    app.processEvents()

    overlay_hwnd = int(overlay_win.winId())
    pill_hwnd = int(pill_win.winId())
    marker_hwnd = int(marker_win.winId())

    overlay_aff_ok = set_and_verify_display_affinity(overlay_hwnd, WDA_EXCLUDEFROMCAPTURE)
    pill_aff_ok = set_and_verify_display_affinity(pill_hwnd, WDA_EXCLUDEFROMCAPTURE)

    marker_bounds = query_window_dwm_bounds(marker_hwnd)
    positive_magenta_px = -1
    excluded_magenta_px = -1
    marker_wda_none_ok = False
    marker_wda_excl_ok = False
    if marker_bounds is not None:
        # 1. Inclusion control (WDA_NONE): magenta pixels MUST be visible in capture
        marker_wda_none_ok = set_and_verify_display_affinity(marker_hwnd, WDA_NONE)
        app.processEvents()
        time.sleep(0.1)
        pos_bgra = _capture_screen_region_bgra(
            marker_bounds.left,
            marker_bounds.top,
            marker_bounds.width,
            marker_bounds.height,
        )
        positive_magenta_px = _count_magenta_pixels_bgra(pos_bgra)

        # 2. Exclusion test (WDA_EXCLUDEFROMCAPTURE): magenta pixels MUST drop to 0
        marker_wda_excl_ok = set_and_verify_display_affinity(marker_hwnd, WDA_EXCLUDEFROMCAPTURE)
        app.processEvents()
        time.sleep(0.1)
        excl_bgra = _capture_screen_region_bgra(
            marker_bounds.left,
            marker_bounds.top,
            marker_bounds.width,
            marker_bounds.height,
        )
        excluded_magenta_px = _count_magenta_pixels_bgra(excl_bgra)

    marker_win.close()
    app.processEvents()

    # Launch the consenting fixture in its OWN process inside a kill-on-close Win32 Job Object
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowW.restype = wintypes.HWND

    sup = BoundedChildSupervisor(Win32JobBackend())
    sup.start([sys.executable, "-m", "kaya", "--guide-fixture"])
    fixture_hwnd = 0
    wgc_ok = False
    wgc_frame_size: list[int] = []
    zoom_crop_size: list[int] = []
    ocr_summary: dict[str, object] = {}
    try:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            found = int(user32.FindWindowW(None, "KAYA Consenting Settings Fixture") or 0)
            if found > 0:
                fixture_hwnd = found
                break
            time.sleep(0.05)

        fixture_pid = sup.pid or 0
        dwm_bounds = query_window_dwm_bounds(fixture_hwnd) if fixture_hwnd > 0 else None

        # Live cross-process COM MTA UIA
        uia_backend = Win32ComMtaUiaBackend()
        uia_backend.warmup()
        uia_worker = UiaWorker(
            uia_backend,
            excluded_pids=frozenset({os.getpid()}),
            excluded_hwnds=frozenset({overlay_hwnd, pill_hwnd, marker_hwnd}),
        )
        try:
            uia_res = uia_worker.collect_observation(
                obs_id="live-obs-1",
                target=UiaScopeTarget(
                    hwnd=fixture_hwnd,
                    pid=fixture_pid,
                    exe="python.exe",
                    title="KAYA Consenting Settings Fixture",
                    source_id="app:consenting_fixture",
                    is_elevated=False,
                    is_secure_or_fullscreen_game=False,
                    is_browser=False,
                ),
                scope_permitted=True,
            )
        finally:
            uia_worker.close()

        # Live per-HWND WGC capture + ZoomClick crop + WinRT OCR
        ocr_pipe = OcrPipeline(WinRtOcrBackend())
        ocr_cap = ocr_pipe.probe()
        ocr_summary = {
            "availability": ocr_cap.availability.value,
            "languages": list(ocr_cap.languages),
            "max_image_dimension": ocr_cap.max_image_dimension,
        }

        if fixture_hwnd > 0 and dwm_bounds is not None:
            wgc_backend = Win32WgcBackend(
                source_id_resolver=lambda _h: "app:consenting_fixture",
                origin_resolver=lambda _h: (dwm_bounds.left, dwm_bounds.top),
            )
            vision_mgr = VisionSessionManager(wgc_backend, max_edge_delta_px=32)
            try:
                vision_mgr.start_session(
                    hwnd=fixture_hwnd,
                    source_id="app:consenting_fixture",
                    dwm_bounds_phys=dwm_bounds,
                    scope_permitted=True,
                    hud_excluded_verified=(
                        overlay_aff_ok and pill_aff_ok and excluded_magenta_px == 0
                    ),
                )
                lease = vision_mgr.acquire_frame(
                    source_id="app:consenting_fixture",
                    wait_timeout_ms=1500,
                )
                if lease is not None:
                    wgc_ok = True
                    wgc_frame_size = [lease.width, lease.height]
                    cx, cy = lease.content_rect_phys.center
                    crop_buf = vision_mgr.pool.extract_zoom_crop(
                        lease.lease_id, x_phys=cx, y_phys=cy
                    )
                    zoom_crop_size = [crop_buf.width, crop_buf.height]

                    frame_bytes = vision_mgr.pool.read_leased_bytes(lease.lease_id)
                    ocr_res = ocr_pipe.run_ocr(
                        bgra_bytes=frame_bytes,
                        width=lease.width,
                        height=lease.height,
                        origin_phys=(
                            lease.content_rect_phys.left,
                            lease.content_rect_phys.top,
                        ),
                        uia_nodes=uia_res.nodes,
                        remaining_budget_ms=250,
                        scope_permitted=True,
                    )
                    ocr_summary.update(
                        {
                            "ok": ocr_res.ok,
                            "reason_code": ocr_res.reason_code,
                            "elapsed_ms": ocr_res.elapsed_ms,
                            "raw_word_count": ocr_res.raw_word_count,
                            "deduped_count": ocr_res.deduped_count,
                            "ocr_node_count": len(ocr_res.nodes),
                            "has_auth_or_password_screen": ocr_res.has_auth_or_password_screen,
                        }
                    )
                    vision_mgr.pool.release_lease(lease.lease_id)
            finally:
                wgc_stopped = vision_mgr.stop_session(timeout_ms=1000)
                record["wgc_stopped"] = wgc_stopped
    finally:
        job_stopped = sup.stop(timeout_ms=2000)
        for win in (overlay_win, pill_win):
            win.close()
        app.processEvents()

    record.update(
        {
            "status": "completed",
            "elapsed_ms": int((time.monotonic() - started) * 1000),
            "primary_dpr": primary_dpr,
            "fixture_job_stopped": job_stopped,
            "dwm_bounds_detected": dwm_bounds is not None,
            "overlay_affinity_verified": overlay_aff_ok,
            "pill_affinity_verified": pill_aff_ok,
            "wda_positive_control": {
                "wda_none_readback_ok": marker_wda_none_ok,
                "wda_exclude_readback_ok": marker_wda_excl_ok,
                "inclusion_magenta_px": positive_magenta_px,
                "excluded_magenta_px": excluded_magenta_px,
                "passed": (
                    marker_wda_none_ok
                    and marker_wda_excl_ok
                    and positive_magenta_px > 0
                    and excluded_magenta_px == 0
                ),
            },
            "uia_ok": uia_res.ok,
            "uia_reason_code": uia_res.reason_code,
            "uia_protection": uia_res.protection,
            "uia_node_count": len(uia_res.nodes),
            "uia_node_names": [n.name for n in uia_res.nodes if n.name],
            "uia_elapsed_ms": uia_res.elapsed_ms,
            "wgc_ok": wgc_ok,
            "wgc_frame_size": wgc_frame_size,
            "zoom_crop_size": zoom_crop_size,
            "ocr": ocr_summary,
        }
    )
    return record


if __name__ == "__main__":
    print(json.dumps(run_live_slice2_probe(), indent=2, sort_keys=True))
