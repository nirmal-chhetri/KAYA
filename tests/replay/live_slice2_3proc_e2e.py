"""Opt-in live 3-process Slice 2 Read-Only Windows Guide E2E probe.

NEVER auto-collected by unittest or pytest. Run manually on Windows 11:
    $env:PYTHONPATH="."; .venv\\Scripts\\python.exe tests\\replay\\live_slice2_3proc_e2e.py

Exercises the full 3-process KAYA Read-Only Guide stack live (0 OS inputs injected):
1. Process 1: Standalone `-S` WatchdogProc (`kaya/watchdog/win32_watchdog.py`) with named
   WatchdogShm + HaltEvent + PttEvent + HaltWaitHandle handshake.
2. Target Fixture: Consenting Settings Toggle window (`python -m kaya --guide-fixture`)
   inspected via real `Win32WindowInfoProvider` + `Win32ComMtaUiaBackend` + `Win32GuideOperator`.
3. Process 3: Isolated `bin/cpu/llama-server.exe` (`Qwen3.5-0.8B-Q4_K_M.gguf`, `-c 4096`)
   launched via `SupervisedLlamaLauncher` + `Win32JobBackend` after manifest verification,
   queried through `HttpxLoopbackTransport` + `LlamaServerClient` + `GuideSessionRunner`
   with dynamic per-observation Guide GBNF + PolicyShield + OverlayCanvasWindow.
"""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import json
import os
import pathlib
import platform
import secrets
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Sequence
from ctypes import wintypes

from kaya.brain.client import LlamaServerClient
from kaya.brain.conformal import (
    ConformalAction,
    ConformalDecision,
    SplitConformalZoomGate,
    TemperatureScaler,
)
from kaya.brain.server_manager import ModelProfileKind, build_llama_server_args
from kaya.config import KayaSettings, load_binary_manifest
from kaya.core.coords import MonitorGeometry
from kaya.core.schemas import EffectLevel, ExecutionMode, RectPhys
from kaya.guide_runner import GuideSessionRunner
from kaya.inference_adapter import HttpxLoopbackTransport, SupervisedLlamaLauncher
from kaya.memory.flight_recorder import FlightRecorder
from kaya.perception.operator_win32 import (
    Win32GuideOperator,
    Win32WindowInfoProvider,
)
from kaya.perception.win32_uia import UiaWorker, Win32ComMtaUiaBackend
from kaya.perception.win32_vision import (
    VisionFrameImageProvider,
    VisionSessionManager,
    Win32WgcBackend,
)
from kaya.platform_win32 import (
    WDA_EXCLUDEFROMCAPTURE,
    enable_per_monitor_dpi_v2,
    sample_host_memory,
    sample_power_status,
    sample_process_memory,
    set_and_verify_display_affinity,
)
from kaya.runtime_adapters import WatchdogShmHaltProbe
from kaya.safety.ledger import AuthLedger, TaskCapabilities
from kaya.safety.policy_shield import load_policy_rules
from kaya.supervisor import BoundedChildSupervisor, Win32JobBackend
from kaya.watchdog.shm import (
    ArmedState,
    CoreLineWrite,
    HaltWaitHandle,
    ShmReadStatus,
    WatchdogShm,
    Win32Event,
)
from kaya.watchdog.win32_watchdog import build_watchdog_popen_args

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]


def _pick_free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _qpc_ms() -> int:
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.QueryPerformanceCounter.argtypes = [ctypes.POINTER(ctypes.c_int64)]
    k32.QueryPerformanceCounter.restype = wintypes.BOOL
    k32.QueryPerformanceFrequency.argtypes = [ctypes.POINTER(ctypes.c_int64)]
    k32.QueryPerformanceFrequency.restype = wintypes.BOOL
    c = ctypes.c_int64(0)
    f = ctypes.c_int64(0)
    k32.QueryPerformanceCounter(ctypes.byref(c))
    k32.QueryPerformanceFrequency(ctypes.byref(f))
    return (int(c.value) * 1000) // max(1, int(f.value))


def _git_head_short() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], text=True, stderr=subprocess.DEVNULL
        ).strip()
    except Exception:  # noqa: BLE001
        return "unknown"


def run_live_3proc_guide_e2e(
    *,
    profile_name: str = "cpu",
    need_image: bool = False,
    exercise_zoom: bool = False,
) -> dict[str, object]:
    """Run live 3-process Read-Only Windows Guide E2E probe (0 OS inputs injected)."""
    if sys.platform != "win32":
        return {"status": "skipped_non_windows"}

    dpi = enable_per_monitor_dpi_v2()
    power = sample_power_status()
    host_mem = sample_host_memory()
    proc_mem = sample_process_memory()
    t_start = time.monotonic()

    from PySide6.QtWidgets import QApplication, QWidget

    from kaya.ui.control_pill import ControlPillController, create_control_pill_window
    from kaya.ui.overlay_canvas import OverlayController, create_overlay_canvas_window

    app = QApplication.instance() or QApplication([])
    primary_screen = QApplication.primaryScreen()
    dpr = float(primary_screen.devicePixelRatio()) if primary_screen is not None else 1.25
    screen_geo = primary_screen.geometry() if primary_screen is not None else None
    phys_w = round(screen_geo.width() * dpr) if screen_geo is not None else 1920
    phys_h = round(screen_geo.height() * dpr) if screen_geo is not None else 1080
    monitors = (MonitorGeometry(RectPhys(0, 0, phys_w, phys_h), 0, 0, dpr),)

    overlay_ctrl = OverlayController()
    pill_ctrl = ControlPillController()
    overlay_win = create_overlay_canvas_window(overlay_ctrl)
    pill_win = create_control_pill_window(pill_ctrl)
    assert isinstance(overlay_win, QWidget)
    assert isinstance(pill_win, QWidget)
    app.processEvents()

    overlay_hwnd = int(overlay_win.winId())
    pill_hwnd = int(pill_win.winId())
    overlay_aff_ok = set_and_verify_display_affinity(overlay_hwnd, WDA_EXCLUDEFROMCAPTURE)
    pill_aff_ok = set_and_verify_display_affinity(pill_hwnd, WDA_EXCLUDEFROMCAPTURE)

    # Session-scoped IPC objects for Process 1 WatchdogProc
    tag = secrets.token_hex(6)
    session_id = secrets.token_bytes(16)
    shm_name = f"Local\\kaya-shm-{tag}"
    halt_name = f"Local\\kaya-halt-{tag}"
    ptt_name = f"Local\\kaya-ptt-{tag}"

    wd_sup = BoundedChildSupervisor(Win32JobBackend())
    fx_sup = BoundedChildSupervisor(Win32JobBackend())
    llm_sup = BoundedChildSupervisor(Win32JobBackend())

    manifest = load_binary_manifest()
    settings = KayaSettings.from_manifest(manifest)
    llm_port = _pick_free_loopback_port()
    llm_key = secrets.token_hex(24)
    profile = (
        ModelProfileKind.AC_4B_CUDA
        if profile_name == "cuda"
        else ModelProfileKind.BATTERY_0_8B_CPU
    )
    llm_spec = build_llama_server_args(
        settings=settings,
        manifest=manifest,
        profile=profile,
        port=llm_port,
        api_key=llm_key,
    )
    llm_launcher = SupervisedLlamaLauncher(supervisor=llm_sup, manifest=manifest)
    transport = HttpxLoopbackTransport(host="127.0.0.1", port=llm_port, api_key=llm_key)
    llm_client = LlamaServerClient(
        host="127.0.0.1",
        port=llm_port,
        api_key=llm_key,
        transport=transport,
        default_timeout_s=45.0,
    )

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowW.restype = wintypes.HWND

    result: dict[str, object] = {
        "evidence_kind": "live_3proc_guide_e2e",
        "slice": 2,
        "profile": profile.value,
        "need_image": need_image,
        "exercise_zoom": exercise_zoom,
        "git_rev": _git_head_short(),
        "python": platform.python_version(),
        "dpi_v2_ok": dpi.ok,
        "power_source": power.value,
        "host_avail_ram_mb": round(host_mem.available_ram / (1024 * 1024), 1)
        if host_mem
        else None,
        "core_ws_mb": round(proc_mem.working_set_bytes / (1024 * 1024), 1)
        if proc_mem
        else None,
        "overlay_affinity_verified": overlay_aff_ok,
        "pill_affinity_verified": pill_aff_ok,
        "injected_input_events": 0,
    }

    with (
        WatchdogShm.create(name=shm_name, session_id=session_id) as shm,
        Win32Event.create(name=halt_name, manual_reset=True) as halt_evt,
        Win32Event.create(name=ptt_name, manual_reset=False),
    ):
        halt_fired = False

        def _on_halt() -> None:
            nonlocal halt_fired
            halt_fired = True

        with HaltWaitHandle(halt_evt, _on_halt) as halt_wait:
            try:
                # Publish healthy Core Line 0 before spawning WatchdogProc
                def _beat_core() -> None:
                    shm.write_core(
                        CoreLineWrite(
                            armed_state=ArmedState.GUIDE,
                            core_epoch=0,
                            inject_active_until_qpc=0,
                            expected_cursor_xy=(0, 0),
                            esc_allow_until_qpc=0,
                            core_heartbeat_qpc=_qpc_ms(),
                            active_modifiers_mask=0,
                            halt_ack_epoch=0,
                        )
                    )

                # 1. Start consenting fixture, llama-server, and UIA warmup BEFORE arming
                # the 300ms WatchdogProc lease (docs/03: separate startup from active loop).
                fx_sup.start([sys.executable, "-m", "kaya", "--guide-fixture"])
                llm_t0 = time.monotonic()
                llm_launcher.start(llm_spec)

                fixture_hwnd = 0
                fx_deadline = time.monotonic() + 5.0
                while time.monotonic() < fx_deadline:
                    found = int(user32.FindWindowW(None, "KAYA Consenting Settings Fixture") or 0)
                    if found > 0:
                        fixture_hwnd = found
                        break
                    time.sleep(0.05)

                # Poll llama-server /props until ready
                props = None
                srv_deadline = time.monotonic() + (
                    45.0 if profile is ModelProfileKind.AC_4B_CUDA else 20.0
                )
                while time.monotonic() < srv_deadline:
                    if not llm_launcher.is_running():
                        break
                    try:
                        props = llm_client.fetch_props(timeout_s=2.0)
                        break
                    except Exception:  # noqa: BLE001
                        time.sleep(0.15)
                result["llm_startup_ms"] = int((time.monotonic() - llm_t0) * 1000)
                result["llm_ready"] = props is not None
                if props is not None:
                    result["llm_n_ctx"] = props.n_ctx
                    result["llm_vision_enabled"] = props.vision_enabled

                uia_backend = Win32ComMtaUiaBackend()
                uia_backend.warmup()

                # 2. Now publish Core Line 0 and spawn standalone -S WatchdogProc.
                _beat_core()
                hb_stop = threading.Event()

                def _heartbeat_loop() -> None:
                    while not hb_stop.wait(0.04):
                        _beat_core()

                hb_thread = threading.Thread(target=_heartbeat_loop, daemon=True)
                hb_thread.start()
                wd_script = REPO_ROOT / "kaya" / "watchdog" / "win32_watchdog.py"
                wd_argv = build_watchdog_popen_args(
                    wd_script,
                    shm_name=shm_name,
                    halt_event_name=halt_name,
                    ptt_event_name=ptt_name,
                    parent_pid=os.getpid(),
                    session_id_hex=session_id.hex(),
                )
                wd_sup.start(wd_argv)

                # Wait for WatchdogProc Cache Line 1 heartbeat (hb_thread is sole Line-0 writer)
                wd_ready = False
                wd_deadline = time.monotonic() + 3.0
                while time.monotonic() < wd_deadline:
                    wd_snap = shm.read_watchdog()
                    if (
                        wd_snap.status is ShmReadStatus.OK
                        and wd_snap.snapshot is not None
                        and wd_snap.snapshot.watchdog_heartbeat_qpc > 0
                    ):
                        wd_ready = True
                        break
                    time.sleep(0.03)
                result["watchdog_ready"] = wd_ready
                result["watchdog_halted_at_start"] = halt_wait.is_halted

                if wd_ready and fixture_hwnd > 0 and props is not None:
                    win_info = Win32WindowInfoProvider(
                        hud_excluded_checker=lambda: overlay_aff_ok and pill_aff_ok,
                        target_hwnd_override=fixture_hwnd,
                    )
                    fg_snap = win_info.get_foreground()
                    assert fg_snap is not None

                    use_vision = bool(need_image and props.vision_enabled)
                    ledger = AuthLedger()
                    ledger.issue_grant(
                        TaskCapabilities(
                            grant_id="grant-live-s2",
                            session_id="sess-live-s2",
                            task_id="task-live-s2",
                            mode=ExecutionMode.GUIDE,
                            allowed_sources=frozenset({fg_snap.source_id}),
                            allowed_data_classes=(
                                frozenset({"ui_text", "screen_pixels"})
                                if use_vision
                                else frozenset({"ui_text"})
                            ),
                            allowed_sinks=frozenset({"hud", "model_prompt"}),
                            allowed_verbs=(
                                frozenset({"mark", "zoom", "say", "wait", "ask", "done"})
                                if use_vision
                                else frozenset({"mark", "say", "wait", "ask", "done"})
                            ),
                            allowed_destinations=frozenset(),
                            max_effect_level=EffectLevel.PURE_READ,
                            max_operations=10,
                            expires_ms=300_000,
                        )
                    )
                    uia_worker = UiaWorker(
                        uia_backend,
                        excluded_pids=frozenset({os.getpid()}),
                        excluded_hwnds=frozenset({overlay_hwnd, pill_hwnd}),
                    )
                    vision_mgr: VisionSessionManager | None = None
                    img_provider: VisionFrameImageProvider | None = None
                    if use_vision:
                        vision_mgr = VisionSessionManager(
                            Win32WgcBackend(source_id_resolver=lambda _h: fg_snap.source_id),
                            max_edge_delta_px=24,
                        )
                        img_provider = VisionFrameImageProvider(vision_mgr)
                    operator = Win32GuideOperator(
                        session_id="sess-live-s2",
                        task_id="task-live-s2",
                        ledger=ledger,
                        window_info=win_info,
                        uia_worker=uia_worker,
                        vision_manager=vision_mgr,
                    )
                    recorder = FlightRecorder()
                    halt_probe = WatchdogShmHaltProbe(
                        shm.view,
                        expected_session_id=session_id,
                    )
                    class _ForceFirstZoomGate(SplitConformalZoomGate):
                        def decide(
                            self,
                            *,
                            token_logprobs: Sequence[float],
                            already_refined: bool,
                            vision_enabled: bool,
                            nearby_destructive_overlap: bool = False,
                        ) -> ConformalDecision:
                            if not already_refined and vision_enabled:
                                return ConformalDecision(
                                    action=ConformalAction.ZOOM_REFINE,
                                    calibrated_confidence=0.5,
                                    threshold=0.95,
                                    reason_code="live_probe_force_first_zoom",
                                )
                            return super().decide(
                                token_logprobs=token_logprobs,
                                already_refined=already_refined,
                                vision_enabled=vision_enabled,
                                nearby_destructive_overlap=nearby_destructive_overlap,
                            )

                    gate: SplitConformalZoomGate = (
                        _ForceFirstZoomGate(
                            scaler=TemperatureScaler(temperature=1.0),
                            default_threshold=0.95,
                        )
                        if (use_vision and exercise_zoom)
                        else SplitConformalZoomGate(
                            scaler=TemperatureScaler(temperature=1.0),
                            default_threshold=0.95,
                        )
                    )
                    runner = GuideSessionRunner(
                        operator=operator,
                        ledger=ledger,
                        rules=load_policy_rules(),
                        halt_probe=halt_probe,
                        llm_client=llm_client,
                        overlay=overlay_ctrl,
                        control_pill=pill_ctrl,
                        flight_recorder=recorder,
                        monitors=monitors,
                        conformal_gate=gate,
                        image_provider=img_provider,
                    )
                    try:
                        guide_res = asyncio.run(
                            runner.run_guide_turn(
                                grant_id="grant-live-s2",
                                user_goal=(
                                    "Highlight the Dark Mode checkbox control using mark."
                                ),
                                now_ms=win_info.now_ms(),
                                need_image=use_vision,
                            )
                        )
                        chat_reply = runner.run_chat_turn(
                            user_message="In one short sentence, what does Dark Mode do?",
                            now_ms=win_info.now_ms(),
                        )
                        result["guide_turn"] = {
                            "status": guide_res.status.value,
                            "state": guide_res.state.value,
                            "reason_code": guide_res.reason_code,
                            "command": guide_res.command,
                            "target_ref": guide_res.target_ref,
                            "zoom_refined": guide_res.zoom_refined,
                            "obs_ms": guide_res.obs_ms,
                            "infer_ms": guide_res.infer_ms,
                            "policy_ms": guide_res.policy_ms,
                            "overlay_visible": overlay_ctrl.state.visible,
                            "overlay_slice_count": len(overlay_ctrl.state.slices),
                        }
                        if vision_mgr is not None:
                            result["vision_pool_retained_bytes_after"] = (
                                vision_mgr.pool.stats.retained_bytes
                            )
                            result["vision_pool_active_leases_after"] = (
                                vision_mgr.pool.stats.active_leases
                            )
                        result["chat_reply_nonempty"] = bool(chat_reply.strip())
                        result["chat_reply_len"] = len(chat_reply)
                        result["traces_recorded"] = len(recorder.export_redacted())
                        result["written_bytes"] = operator.byte_counters.written_bytes
                    finally:
                        operator.close()

                # Exercise live HaltEvent -> HaltWaitHandle callback delivery
                halt_evt.set()
                time.sleep(0.05)
                result["halt_callback_fired"] = halt_fired
                result["halt_wait_latched"] = halt_wait.is_halted
            finally:
                if "hb_stop" in locals():
                    hb_stop.set()
                if "hb_thread" in locals():
                    hb_thread.join(timeout=1.0)
                result["llm_stopped"] = llm_launcher.stop(timeout_ms=3000)
                result["fixture_stopped"] = fx_sup.stop(timeout_ms=2000)
                result["watchdog_stopped"] = wd_sup.stop(timeout_ms=2000)
                transport.close()
                for win in (overlay_win, pill_win):
                    win.close()
                app.processEvents()

    result["elapsed_ms"] = int((time.monotonic() - t_start) * 1000)
    result["status"] = "completed"
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", choices=("cpu", "cuda"), default="cpu")
    parser.add_argument("--need-image", action="store_true")
    parser.add_argument("--exercise-zoom", action="store_true")
    cli_args = parser.parse_args()
    print(
        json.dumps(
            run_live_3proc_guide_e2e(
                profile_name=cli_args.profile,
                need_image=cli_args.need_image,
                exercise_zoom=cli_args.exercise_zoom,
            ),
            indent=2,
            sort_keys=True,
        )
    )
