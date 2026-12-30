"""KAYA CLI / read-only Guide entrypoint with Line-1 Per-Monitor DPI v2 initialization.

Establishes DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 before any GUI, Qt, or
perception toolkit import (docs/11 §3.1 & §5.1). Slice 2 restricts runtime execution
strictly to ExecutionMode.GUIDE (zero OS actuation).
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys
from collections.abc import Sequence

from kaya.brain.server_manager import (
    ModelProfileKind,
    PowerKind,
    ServerManager,
    ServerProcessLauncher,
)
from kaya.config import (
    DEFAULT_BINARY_MANIFEST_PATH,
    BinaryManifest,
    KayaSettings,
    load_binary_manifest,
    verify_manifest_files,
)
from kaya.core.admission import Sample
from kaya.platform_win32 import (
    PowerSource,
    build_sample,
    enable_per_monitor_dpi_v2,
    sample_host_memory,
    sample_power_status,
)

KAYA_VERSION: str = "0.1.0-slice2-guide"


def resolve_guide_profile(
    *,
    requested: str,
    power: PowerSource,
    sample: Sample | None,
    now_ms: int,
    settings: KayaSettings,
    manifest: BinaryManifest,
    launcher: ServerProcessLauncher,
) -> ModelProfileKind:
    """Resolve --guide model profile using ServerManager admission for 'auto'."""
    if requested == "cuda":
        return ModelProfileKind.AC_4B_CUDA
    if requested == "cpu":
        return ModelProfileKind.BATTERY_0_8B_CPU
    if requested != "auto":
        raise ValueError(f"unsupported profile: {requested!r}")
    mgr = ServerManager(settings=settings, manifest=manifest, launcher=launcher)
    return mgr.select_profile(
        power=PowerKind(power.value),
        sample=sample,
        now_ms=now_ms,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kaya",
        description="KAYA local computer-use assistant (Slice 2 Read-Only Windows Guide)",
    )
    parser.add_argument(
        "--version",
        action="store_true",
        help="Print KAYA version and exit.",
    )
    parser.add_argument(
        "--check-manifest",
        action="store_true",
        help="Verify pinned binary_manifest.json SHA-256/sizes and bin/cpu CUDA isolation.",
    )
    parser.add_argument(
        "--manifest",
        type=pathlib.Path,
        default=DEFAULT_BINARY_MANIFEST_PATH,
        help="Path to binary_manifest.json.",
    )
    parser.add_argument(
        "--artifact-root",
        type=pathlib.Path,
        default=None,
        help="Override artifact root directory for --check-manifest.",
    )
    parser.add_argument(
        "--guide-fixture",
        action="store_true",
        help="Launch the consenting read-only Guide Settings Toggle fixture (Windows + PySide6).",
    )
    parser.add_argument(
        "--guide",
        action="store_true",
        help="Run a read-only Windows Guide session (ExecutionMode.GUIDE, 0 OS inputs injected).",
    )
    parser.add_argument(
        "--profile",
        choices=("auto", "cpu", "cuda"),
        default="auto",
        help="Model profile for --guide (auto selects 4B CUDA on AC if admitted, else 0.8B CPU).",
    )
    parser.add_argument(
        "--goal",
        type=str,
        default=None,
        help="Single-turn Guide goal (if omitted, runs an interactive stdin REPL).",
    )
    parser.add_argument(
        "--target-title",
        type=str,
        default=None,
        help="Optional exact window title to target for read-only Guide inspection.",
    )
    parser.add_argument(
        "--need-image",
        action="store_true",
        help="Attach a scoped WGC window frame on CUDA vision profiles.",
    )
    return parser


def _run_guide_cli(args: argparse.Namespace) -> int:
    """Run read-only 3-process Windows Guide session (0 OS actuation)."""
    if sys.platform != "win32":
        sys.stderr.write("--guide requires Windows\n")
        return 1

    try:
        manifest = load_binary_manifest(args.manifest)
        report = verify_manifest_files(manifest, root_dir=args.artifact_root)
    except Exception as exc:  # noqa: BLE001
        sys.stderr.write(f"manifest verification error: {exc}\n")
        return 2
    if not report.ok:
        sys.stderr.write(
            f"manifest verification failed ({len([r for r in report.results if not r.ok])} files)\n"
        )
        return 1

    import asyncio
    import ctypes
    import os
    import secrets
    import socket
    import time
    from ctypes import wintypes

    from PySide6.QtWidgets import QApplication, QWidget

    from kaya.brain.client import LlamaServerClient
    from kaya.brain.conformal import SplitConformalZoomGate, TemperatureScaler
    from kaya.brain.server_manager import build_llama_server_args
    from kaya.core.coords import MonitorGeometry
    from kaya.core.schemas import EffectLevel, ExecutionMode, RectPhys
    from kaya.guide_runner import GuideSessionRunner
    from kaya.inference_adapter import (
        HttpxLoopbackTransport,
        SupervisedLlamaLauncher,
        sample_gpu_memory_nvml,
    )
    from kaya.memory.flight_recorder import FlightRecorder
    from kaya.perception.operator_win32 import Win32GuideOperator, Win32WindowInfoProvider
    from kaya.perception.win32_uia import UiaWorker, Win32ComMtaUiaBackend
    from kaya.perception.win32_vision import (
        VisionFrameImageProvider,
        VisionSessionManager,
        Win32WgcBackend,
    )
    from kaya.platform_win32 import (
        WDA_EXCLUDEFROMCAPTURE,
        GpuMemoryReading,
        set_and_verify_display_affinity,
    )
    from kaya.runtime_adapters import WatchdogShmHaltProbe
    from kaya.safety.ledger import AuthLedger, TaskCapabilities
    from kaya.safety.policy_shield import load_policy_rules
    from kaya.supervisor import BoundedChildSupervisor, Win32JobBackend
    from kaya.ui.control_pill import (
        ControlPillController,
        create_control_pill_window,
        create_tray_controller,
    )
    from kaya.ui.overlay_canvas import OverlayController, create_overlay_canvas_window
    from kaya.watchdog.shm import (
        ArmedState,
        CoreHeartbeatThread,
        HaltWaitHandle,
        ShmReadStatus,
        WatchdogShm,
        Win32Event,
    )
    from kaya.watchdog.win32_watchdog import build_watchdog_popen_args

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.QueryPerformanceCounter.argtypes = [ctypes.POINTER(ctypes.c_int64)]
    k32.QueryPerformanceCounter.restype = wintypes.BOOL
    k32.QueryPerformanceFrequency.argtypes = [ctypes.POINTER(ctypes.c_int64)]
    k32.QueryPerformanceFrequency.restype = wintypes.BOOL

    def _qpc_ms() -> int:
        c = ctypes.c_int64(0)
        f = ctypes.c_int64(0)
        k32.QueryPerformanceCounter(ctypes.byref(c))
        k32.QueryPerformanceFrequency(ctypes.byref(f))
        return (int(c.value) * 1000) // max(1, int(f.value))

    target_hwnd: int | None = None
    if args.target_title:
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        u32.FindWindowW.restype = wintypes.HWND
        found = int(u32.FindWindowW(None, args.target_title) or 0)
        if found <= 0:
            sys.stderr.write(f"target window not found: {args.target_title!r}\n")
            return 1
        target_hwnd = found

    settings = (
        KayaSettings(artifact_root=args.artifact_root, manifest_path=args.manifest)
        if args.artifact_root is not None
        else KayaSettings.from_manifest(manifest, manifest_path=args.manifest)
    )
    wd_sup = BoundedChildSupervisor(Win32JobBackend())
    llm_sup = BoundedChildSupervisor(Win32JobBackend())
    llm_launcher = SupervisedLlamaLauncher(supervisor=llm_sup, manifest=manifest)

    power = sample_power_status()
    now_ms_boot = int(time.monotonic() * 1000)
    gpu_reading: GpuMemoryReading | None = None
    if args.profile == "auto" and power is PowerSource.AC:
        raw_gpu = sample_gpu_memory_nvml(owner="llama-server")
        if isinstance(raw_gpu, GpuMemoryReading):
            gpu_reading = raw_gpu
    admission_sample = build_sample(now_ms_boot, sample_host_memory(), gpu=gpu_reading)
    profile = resolve_guide_profile(
        requested=args.profile,
        power=power,
        sample=admission_sample,
        now_ms=now_ms_boot,
        settings=settings,
        manifest=manifest,
        launcher=llm_launcher,
    )
    if profile is ModelProfileKind.UNAVAILABLE:
        sys.stderr.write(
            f"resource admission denied all model profiles (power={power.value})\n"
        )
        return 1

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        llm_port = int(sock.getsockname()[1])
    llm_key = secrets.token_hex(24)
    llm_spec = build_llama_server_args(
        settings=settings,
        manifest=manifest,
        profile=profile,
        port=llm_port,
        api_key=llm_key,
    )

    app = QApplication.instance() or QApplication([])
    primary_screen = QApplication.primaryScreen()
    dpr = float(primary_screen.devicePixelRatio()) if primary_screen is not None else 1.25
    geo = primary_screen.geometry() if primary_screen is not None else None
    phys_w = round(geo.width() * dpr) if geo is not None else 1920
    phys_h = round(geo.height() * dpr) if geo is not None else 1080
    monitors = (MonitorGeometry(RectPhys(0, 0, phys_w, phys_h), 0, 0, dpr),)

    overlay_ctrl = OverlayController()
    pill_ctrl = ControlPillController()
    overlay_win = create_overlay_canvas_window(overlay_ctrl)
    pill_win = create_control_pill_window(pill_ctrl)
    tray_icon = create_tray_controller(pill_ctrl, on_quit=app.quit)
    assert isinstance(overlay_win, QWidget)
    assert isinstance(pill_win, QWidget)
    app.processEvents()

    overlay_hwnd = int(overlay_win.winId())
    pill_hwnd = int(pill_win.winId())
    hud_ok = set_and_verify_display_affinity(
        overlay_hwnd, WDA_EXCLUDEFROMCAPTURE
    ) and set_and_verify_display_affinity(pill_hwnd, WDA_EXCLUDEFROMCAPTURE)

    tag = secrets.token_hex(6)
    session_id = secrets.token_bytes(16)
    shm_name = f"Local\\kaya-shm-{tag}"
    halt_name = f"Local\\kaya-halt-{tag}"
    ptt_name = f"Local\\kaya-ptt-{tag}"
    transport = HttpxLoopbackTransport(host="127.0.0.1", port=llm_port, api_key=llm_key)
    llm_client = LlamaServerClient(
        host="127.0.0.1",
        port=llm_port,
        api_key=llm_key,
        transport=transport,
        default_timeout_s=45.0,
    )

    with (
        WatchdogShm.create(name=shm_name, session_id=session_id) as shm,
        Win32Event.create(name=halt_name, manual_reset=True) as halt_evt,
        Win32Event.create(name=ptt_name, manual_reset=False),
        HaltWaitHandle(halt_evt, lambda: None),
    ):
        hb = CoreHeartbeatThread(
            write_fn=shm.write_core,
            qpc_ms_fn=_qpc_ms,
            armed_state_fn=lambda: ArmedState.GUIDE,
            interval_s=0.025,
        )
        hb_started = False
        operator: Win32GuideOperator | None = None
        try:
            # 1. Start llama-server and warm up COM MTA UIA before starting 300ms watchdog lease.
            llm_launcher.start(llm_spec)
            props = None
            srv_deadline = time.monotonic() + 35.0
            while time.monotonic() < srv_deadline:
                if not llm_launcher.is_running():
                    break
                try:
                    props = llm_client.fetch_props(timeout_s=2.0)
                    break
                except Exception:  # noqa: BLE001
                    time.sleep(0.15)
            if props is None:
                sys.stderr.write("llama-server failed to become ready\n")
                return 1

            uia_backend = Win32ComMtaUiaBackend()
            uia_backend.warmup()

            # 2. Publish Core Line 0 via elevated-priority sole-writer thread, then spawn WatchdogProc.
            hb.start()
            hb_started = True

            wd_script = pathlib.Path(__file__).resolve().parent / "watchdog" / "win32_watchdog.py"
            wd_sup.start(
                build_watchdog_popen_args(
                    wd_script,
                    shm_name=shm_name,
                    halt_event_name=halt_name,
                    ptt_event_name=ptt_name,
                    parent_pid=os.getpid(),
                    session_id_hex=session_id.hex(),
                )
            )
            wd_deadline = time.monotonic() + 3.0
            wd_ready = False
            while time.monotonic() < wd_deadline:
                snap = shm.read_watchdog()
                if (
                    snap.status is ShmReadStatus.OK
                    and snap.snapshot is not None
                    and snap.snapshot.watchdog_heartbeat_qpc > 0
                ):
                    wd_ready = True
                    break
                time.sleep(0.03)
            if not wd_ready:
                sys.stderr.write("WatchdogProc failed to become ready\n")
                return 1

            win_info = Win32WindowInfoProvider(
                hud_excluded_checker=lambda: hud_ok,
                target_hwnd_override=target_hwnd,
            )
            fg = win_info.get_foreground()
            if fg is None:
                sys.stderr.write("no foreground window available\n")
                return 1

            ledger = AuthLedger()
            allowed_data = (
                frozenset({"ui_text", "screen_pixels"})
                if (args.need_image and props.vision_enabled)
                else frozenset({"ui_text"})
            )
            allowed_verbs = (
                frozenset({"mark", "zoom", "say", "wait", "ask", "done"})
                if props.vision_enabled
                else frozenset({"mark", "say", "wait", "ask", "done"})
            )
            ledger.issue_grant(
                TaskCapabilities(
                    grant_id="grant-cli-guide",
                    session_id="sess-cli-guide",
                    task_id="task-cli-guide",
                    mode=ExecutionMode.GUIDE,
                    allowed_sources=frozenset({fg.source_id}),
                    allowed_data_classes=allowed_data,
                    allowed_sinks=frozenset({"hud", "model_prompt"}),
                    allowed_verbs=allowed_verbs,
                    allowed_destinations=frozenset(),
                    max_effect_level=EffectLevel.PURE_READ,
                    max_operations=50,
                    expires_ms=win_info.now_ms() + 3_600_000,
                )
            )
            uia_worker = UiaWorker(
                uia_backend,
                excluded_pids=frozenset({os.getpid()}),
                excluded_hwnds=frozenset({overlay_hwnd, pill_hwnd}),
            )
            vision_mgr: VisionSessionManager | None = None
            img_provider: VisionFrameImageProvider | None = None
            if args.need_image and props.vision_enabled:
                vision_mgr = VisionSessionManager(
                    Win32WgcBackend(source_id_resolver=lambda _h: fg.source_id),
                    max_edge_delta_px=24,
                )
                img_provider = VisionFrameImageProvider(vision_mgr)

            operator = Win32GuideOperator(
                session_id="sess-cli-guide",
                task_id="task-cli-guide",
                ledger=ledger,
                window_info=win_info,
                uia_worker=uia_worker,
                vision_manager=vision_mgr,
            )
            runner = GuideSessionRunner(
                operator=operator,
                ledger=ledger,
                rules=load_policy_rules(),
                halt_probe=WatchdogShmHaltProbe(shm.view, expected_session_id=session_id),
                llm_client=llm_client,
                overlay=overlay_ctrl,
                control_pill=pill_ctrl,
                flight_recorder=FlightRecorder(),
                monitors=monitors,
                conformal_gate=SplitConformalZoomGate(
                    scaler=TemperatureScaler(temperature=1.0),
                    default_threshold=0.95,
                ),
                image_provider=img_provider,
            )

            def _emit_turn(goal_text: str) -> None:
                res = asyncio.run(
                    runner.run_guide_turn(
                        grant_id="grant-cli-guide",
                        user_goal=goal_text,
                        now_ms=win_info.now_ms(),
                        need_image=bool(args.need_image and props.vision_enabled),
                    )
                )
                app.processEvents()
                print(
                    json.dumps(
                        {
                            "profile": profile.value,
                            "n_ctx": props.n_ctx,
                            "vision_enabled": props.vision_enabled,
                            "status": res.status.value,
                            "state": res.state.value,
                            "reason_code": res.reason_code,
                            "command": res.command,
                            "target_ref": res.target_ref,
                            "zoom_refined": res.zoom_refined,
                            "obs_ms": res.obs_ms,
                            "infer_ms": res.infer_ms,
                            "policy_ms": res.policy_ms,
                            "overlay_visible": overlay_ctrl.state.visible,
                            "heartbeat_max_gap_ms": round(hb.max_gap_ms, 1),
                            "written_bytes": operator.byte_counters.written_bytes
                            if operator is not None
                            else 0,
                            "injected_input_events": 0,
                        },
                        indent=2,
                        sort_keys=True,
                    )
                )

            if args.goal:
                _emit_turn(args.goal)
                return 0

            print(
                f"KAYA Read-Only Guide ready ({profile.value}, n_ctx={props.n_ctx}, "
                f"vision={props.vision_enabled}). Type a goal, 'chat: <msg>', or 'quit'."
            )
            while True:
                app.processEvents()
                try:
                    line = input("kaya-guide> ").strip()
                except EOFError:
                    break
                if not line or line.lower() in {"quit", "exit"}:
                    break
                if line.lower().startswith("chat:"):
                    print(
                        runner.run_chat_turn(
                            user_message=line[5:].strip(), now_ms=win_info.now_ms()
                        )
                    )
                else:
                    _emit_turn(line)
            return 0
        finally:
            if hb_started:
                hb.stop(timeout_s=1.0)
            if operator is not None:
                operator.close()
            llm_launcher.stop(timeout_ms=3000)
            wd_sup.stop(timeout_ms=2000)
            transport.close()
            if tray_icon is not None:
                hide_fn = getattr(tray_icon, "hide", None)
                if callable(hide_fn):
                    hide_fn()
            overlay_win.close()
            pill_win.close()
            app.processEvents()


def main(argv: Sequence[str] | None = None) -> int:
    """KAYA main entrypoint (DPI-v2 initialized before any GUI import)."""
    # Line 1 runtime invariant: establish Per-Monitor DPI v2 before any GUI/Qt import.
    dpi_result = enable_per_monitor_dpi_v2()

    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.version:
        print(f"KAYA {KAYA_VERSION} (dpi_v2={dpi_result.per_monitor_v2})")
        return 0

    if args.check_manifest:
        try:
            manifest = load_binary_manifest(args.manifest)
            report = verify_manifest_files(manifest, root_dir=args.artifact_root)
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write(f"manifest verification error: {exc}\n")
            return 2
        summary = {
            "ok": report.ok,
            "checked": len(report.results),
            "failed": [r.path for r in report.results if not r.ok],
            "cpu_cuda_dlls_found": list(report.cpu_cuda_dlls_found),
            "power_source": sample_power_status().value,
            "dpi_v2_ok": dpi_result.ok,
        }
        print(json.dumps(summary, indent=2, sort_keys=True))
        return 0 if report.ok else 1

    if args.guide:
        return _run_guide_cli(args)

    if args.guide_fixture:
        if sys.platform != "win32":
            sys.stderr.write("--guide-fixture requires Windows\n")
            return 1
        from PySide6.QtWidgets import QApplication, QWidget

        from kaya.ui.guide_fixture import (
            ConsentingFixtureModel,
            create_consenting_fixture_window,
        )

        app = QApplication.instance() or QApplication([])
        model = ConsentingFixtureModel()
        window = create_consenting_fixture_window(model)
        assert isinstance(window, QWidget)
        window.show()
        return int(app.exec())

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
