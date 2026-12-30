"""Opt-in live Windows Slice 2 Guide verification harness (NEVER auto-collected by unit/pytest).

Run manually on Windows 11 with `.venv\\Scripts\\python.exe tests\\replay\\live_slice2_guide_check.py`
to gather real live evidence per docs/11 §6 and docs/13:
- Per-Monitor DPI v2 verification
- Consenting PySide6 fixture window + real DWM bounds
- WDA_EXCLUDEFROMCAPTURE read-back verification on overlay and control pill HWNDs
- Live COM MTA UIA collection on the consenting fixture
- Redacted JSON evidence record distinguishing live measurements from offline replay (AC-35).
"""

from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
import time

from kaya.platform_win32 import (
    WDA_EXCLUDEFROMCAPTURE,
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


def run_live_slice2_probe() -> dict[str, object]:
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

    if sys.platform != "win32":
        record["status"] = "skipped_non_windows"
        return record

    from PySide6.QtWidgets import QApplication, QWidget

    from kaya.perception.win32_uia import UiaScopeTarget, UiaWorker, Win32ComMtaUiaBackend
    from kaya.ui.control_pill import ControlPillController, create_control_pill_window
    from kaya.ui.guide_fixture import ConsentingFixtureModel, create_consenting_fixture_window
    from kaya.ui.overlay_canvas import OverlayController, create_overlay_canvas_window

    app = QApplication.instance() or QApplication([])
    model = ConsentingFixtureModel(pid=os.getpid())
    fixture = create_consenting_fixture_window(model)
    overlay_ctrl = OverlayController()
    pill_ctrl = ControlPillController()
    overlay_win = create_overlay_canvas_window(overlay_ctrl)
    pill_win = create_control_pill_window(pill_ctrl)
    assert isinstance(fixture, QWidget)
    assert isinstance(overlay_win, QWidget)
    assert isinstance(pill_win, QWidget)

    fixture.show()
    app.processEvents()

    fixture_hwnd = int(fixture.winId())
    overlay_hwnd = int(overlay_win.winId())
    pill_hwnd = int(pill_win.winId())

    dwm_bounds = query_window_dwm_bounds(fixture_hwnd)
    overlay_aff_ok = set_and_verify_display_affinity(overlay_hwnd, WDA_EXCLUDEFROMCAPTURE)
    pill_aff_ok = set_and_verify_display_affinity(pill_hwnd, WDA_EXCLUDEFROMCAPTURE)

    uia_worker = UiaWorker(
        Win32ComMtaUiaBackend(),
        excluded_hwnds=frozenset({overlay_hwnd, pill_hwnd}),
    )
    uia_res = uia_worker.collect_observation(
        obs_id="live-obs-1",
        target=UiaScopeTarget(
            hwnd=fixture_hwnd,
            pid=os.getpid(),
            exe="python.exe",
            title="KAYA Consenting Settings Fixture",
            source_id="app:consenting_fixture",
            is_elevated=False,
            is_secure_or_fullscreen_game=False,
            is_browser=False,
        ),
        scope_permitted=True,
    )
    uia_worker.close()

    for win in (fixture, overlay_win, pill_win):
        win.close()
    app.processEvents()

    record.update(
        {
            "status": "completed",
            "elapsed_ms": int((time.monotonic() - started) * 1000),
            "dwm_bounds_detected": dwm_bounds is not None,
            "overlay_affinity_verified": overlay_aff_ok,
            "pill_affinity_verified": pill_aff_ok,
            "uia_ok": uia_res.ok,
            "uia_node_count": len(uia_res.nodes),
            "uia_elapsed_ms": uia_res.elapsed_ms,
            "fixture_injected_events": model.injected_event_count,
        }
    )
    return record


if __name__ == "__main__":
    print(json.dumps(run_live_slice2_probe(), indent=2, sort_keys=True))
