"""Synthetic offline unit tests for kaya.watchdog.win32_watchdog.

Zero live OS hooks, zero live global hotkeys, zero SendInput calls, and zero
system-preference mutations.
"""

from __future__ import annotations

import ctypes
import pathlib
import struct
import subprocess
import sys
import unittest

from kaya.watchdog.shm import (
    OFFSET_CORE_SEQ,
    OFFSET_SESSION_ID,
    SHM_TOTAL_SIZE,
    ArmedState,
    CoreLineWrite,
    HaltReason,
    ShmReadStatus,
    init_shm_buffer,
    read_watchdog_line,
    write_core_line,
)
from kaya.watchdog.win32_watchdog import (
    HID_USAGE_GENERIC_KEYBOARD,
    HID_USAGE_GENERIC_MOUSE,
    HID_USAGE_PAGE_GENERIC,
    RI_MOUSE_LEFT_BUTTON_DOWN,
    RIDEV_INPUTSINK,
    RIDEV_REMOVE,
    RIM_TYPEKEYBOARD,
    RIM_TYPEMOUSE,
    VK_BACK,
    VK_CONTROL,
    VK_ESCAPE,
    VK_LCONTROL,
    VK_LMENU,
    VK_LSHIFT,
    VK_MENU,
    VK_RCONTROL,
    VK_RMENU,
    VK_RSHIFT,
    VK_SHIFT,
    VK_SPACE,
    VK_Y,
    CleanupAction,
    CleanupKind,
    FakeSignalSink,
    OwnedInputJournal,
    RawKeyboardEvent,
    RawMouseEvent,
    WatchdogConfig,
    WatchdogController,
)

if sys.platform == "win32":
    from kaya.watchdog.shm import Win32Event
    from kaya.watchdog.win32_watchdog import (
        RAWINPUT,
        RAWINPUTDEVICE,
        RAWINPUTHEADER,
        RAWKEYBOARD,
        RAWMOUSE,
        Win32SignalSink,
        _kernel32,
        _user32,
        build_keyboard_device,
        build_mouse_device,
        build_remove_mouse_device,
    )

SESSION_ID = bytes(range(1, 17))
OTHER_SESSION_ID = bytes(range(17, 33))
VK_A = 0x41


def _make_harness(
    *,
    armed_state: ArmedState = ArmedState.EXECUTING,
    expected_cursor_xy: tuple[int, int] = (500, 500),
    core_heartbeat_qpc: int = 1_000,
    inject_active_until_qpc: int = 0,
    halt_ack_epoch: int = 0,
    config: WatchdogConfig | None = None,
    sink: FakeSignalSink | None = None,
) -> tuple[bytearray, WatchdogConfig, FakeSignalSink, OwnedInputJournal, WatchdogController]:
    buf = bytearray(SHM_TOTAL_SIZE)
    init_shm_buffer(buf, session_id=SESSION_ID)
    write_core_line(
        buf,
        CoreLineWrite(
            armed_state=armed_state,
            core_epoch=1,
            inject_active_until_qpc=inject_active_until_qpc,
            expected_cursor_xy=expected_cursor_xy,
            esc_allow_until_qpc=0,
            core_heartbeat_qpc=core_heartbeat_qpc,
            active_modifiers_mask=0,
            halt_ack_epoch=halt_ack_epoch,
        ),
    )
    cfg = config or WatchdogConfig(session_id=SESSION_ID)
    event_sink = sink or FakeSignalSink()
    journal = OwnedInputJournal()
    ctrl = WatchdogController(buf, cfg, event_sink, journal)
    return buf, cfg, event_sink, journal, ctrl


def _write_core(
    buf: bytearray,
    *,
    armed_state: ArmedState = ArmedState.DISARMED,
    expected_cursor_xy: tuple[int, int] = (500, 500),
    core_heartbeat_qpc: int = 1_000,
    inject_active_until_qpc: int = 0,
    halt_ack_epoch: int = 0,
    core_epoch: int = 1,
) -> None:
    write_core_line(
        buf,
        CoreLineWrite(
            armed_state=armed_state,
            core_epoch=core_epoch,
            inject_active_until_qpc=inject_active_until_qpc,
            expected_cursor_xy=expected_cursor_xy,
            esc_allow_until_qpc=0,
            core_heartbeat_qpc=core_heartbeat_qpc,
            active_modifiers_mask=0,
            halt_ack_epoch=halt_ack_epoch,
        ),
    )


class WatchdogAbiAndImportTests(unittest.TestCase):
    def test_constants_and_stdlib_only_dash_s_import(self) -> None:
        self.assertEqual(RIDEV_REMOVE, 0x00000001)
        self.assertEqual(RIM_TYPEMOUSE, 0)
        self.assertEqual(RIM_TYPEKEYBOARD, 1)
        self.assertEqual(RI_MOUSE_LEFT_BUTTON_DOWN, 0x0001)
        self.assertEqual(VK_ESCAPE, 0x1B)
        self.assertEqual(VK_BACK, 0x08)
        self.assertEqual(VK_SPACE, 0x20)
        self.assertEqual(VK_CONTROL, 0x11)
        self.assertEqual(VK_MENU, 0x12)
        self.assertEqual(VK_SHIFT, 0x10)
        self.assertEqual(VK_Y, 0x59)

        repo_root = pathlib.Path(__file__).resolve().parents[2]
        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                "-S",
                "-c",
                "import kaya.watchdog.win32_watchdog as w; assert w.RIDEV_REMOVE == 1",
            ],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"-S import failed: {proc.stdout} {proc.stderr}")

    def test_config_and_event_validation(self) -> None:
        cfg = WatchdogConfig(session_id=SESSION_ID)
        self.assertEqual(cfg.heartbeat_interval_ms, 100)
        self.assertEqual(cfg.lease_timeout_ms, 300)
        self.assertEqual(cfg.mouse_drift_px, 60)
        self.assertEqual(cfg.double_esc_window_ms, 400)

        with self.assertRaises(ValueError):
            WatchdogConfig(session_id=b"\x00" * 16)
        with self.assertRaises(ValueError):
            WatchdogConfig(session_id=b"short")
        with self.assertRaises(ValueError):
            WatchdogConfig(session_id=SESSION_ID, mouse_drift_px=0)
        with self.assertRaises(ValueError):
            WatchdogConfig(session_id=SESSION_ID, lease_timeout_ms=True)

        with self.assertRaises(ValueError):
            RawKeyboardEvent(vk_code=-1, is_down=True, qpc_ms=10)
        with self.assertRaises(TypeError):
            RawKeyboardEvent(vk_code=VK_ESCAPE, is_down=1, qpc_ms=10)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            RawMouseEvent(x=0, y=0, qpc_ms=-5)

        # Precision Touchpad h_device == 0 and negative multi-monitor coords are valid.
        ptp = RawMouseEvent(x=-1920, y=-1080, qpc_ms=10, left_down=False, h_device=0)
        self.assertEqual(ptp.h_device, 0)
        self.assertFalse(ptp.is_injected)


if sys.platform == "win32":

    class Win32RawInputAbiTests(unittest.TestCase):
        def test_x64_raw_input_struct_sizes_offsets_and_builders(self) -> None:
            if ctypes.sizeof(ctypes.c_void_p) != 8:
                self.skipTest("x64-specific ABI check")

            self.assertEqual(ctypes.sizeof(RAWINPUTHEADER), 24)
            self.assertEqual(RAWINPUTHEADER.dwType.offset, 0)
            self.assertEqual(RAWINPUTHEADER.dwSize.offset, 4)
            self.assertEqual(RAWINPUTHEADER.hDevice.offset, 8)
            self.assertEqual(RAWINPUTHEADER.hDevice.size, 8)
            self.assertEqual(RAWINPUTHEADER.wParam.offset, 16)

            self.assertEqual(ctypes.sizeof(RAWMOUSE), 24)
            self.assertEqual(RAWMOUSE.usFlags.offset, 0)
            self.assertEqual(RAWMOUSE.ulButtons.offset, 4)
            self.assertEqual(RAWMOUSE.usButtonFlags.offset, 4)
            self.assertEqual(RAWMOUSE.usButtonData.offset, 6)
            self.assertEqual(RAWMOUSE.ulRawButtons.offset, 8)
            self.assertEqual(RAWMOUSE.lLastX.offset, 12)
            self.assertEqual(RAWMOUSE.lLastY.offset, 16)
            self.assertEqual(RAWMOUSE.ulExtraInformation.offset, 20)

            self.assertEqual(ctypes.sizeof(RAWKEYBOARD), 16)
            self.assertEqual(RAWKEYBOARD.MakeCode.offset, 0)
            self.assertEqual(RAWKEYBOARD.Flags.offset, 2)
            self.assertEqual(RAWKEYBOARD.VKey.offset, 6)
            self.assertEqual(RAWKEYBOARD.Message.offset, 8)
            self.assertEqual(RAWKEYBOARD.ExtraInformation.offset, 12)

            self.assertEqual(ctypes.sizeof(RAWINPUTDEVICE), 16)
            self.assertEqual(RAWINPUTDEVICE.usUsagePage.offset, 0)
            self.assertEqual(RAWINPUTDEVICE.usUsage.offset, 2)
            self.assertEqual(RAWINPUTDEVICE.dwFlags.offset, 4)
            self.assertEqual(RAWINPUTDEVICE.hwndTarget.offset, 8)

            self.assertEqual(ctypes.sizeof(RAWINPUT), 48)
            self.assertEqual(RAWINPUT.header.offset, 0)
            self.assertEqual(RAWINPUT.data.offset, 24)

            remove_dev = build_remove_mouse_device()
            self.assertEqual(remove_dev.usUsagePage, HID_USAGE_PAGE_GENERIC)
            self.assertEqual(remove_dev.usUsage, HID_USAGE_GENERIC_MOUSE)
            self.assertEqual(remove_dev.dwFlags, RIDEV_REMOVE)
            self.assertIsNone(remove_dev.hwndTarget)

            kb_dev = build_keyboard_device(0x1234)
            self.assertEqual(kb_dev.usUsagePage, HID_USAGE_PAGE_GENERIC)
            self.assertEqual(kb_dev.usUsage, HID_USAGE_GENERIC_KEYBOARD)
            self.assertEqual(kb_dev.dwFlags, RIDEV_INPUTSINK)
            self.assertEqual(kb_dev.hwndTarget, 0x1234)

            mouse_dev = build_mouse_device(0x5678)
            self.assertEqual(mouse_dev.usUsagePage, HID_USAGE_PAGE_GENERIC)
            self.assertEqual(mouse_dev.usUsage, HID_USAGE_GENERIC_MOUSE)
            self.assertEqual(mouse_dev.dwFlags, RIDEV_INPUTSINK)
            self.assertEqual(mouse_dev.hwndTarget, 0x5678)

            # Explicit Win32 argtypes/restype declarations present without calling live APIs.
            self.assertEqual(len(_user32.RegisterRawInputDevices.argtypes), 3)
            self.assertIsNotNone(_user32.RegisterRawInputDevices.restype)
            self.assertEqual(len(_user32.GetRawInputData.argtypes), 5)
            self.assertEqual(len(_user32.RegisterHotKey.argtypes), 4)
            self.assertEqual(len(_user32.UnregisterHotKey.argtypes), 2)
            self.assertEqual(len(_kernel32.QueryPerformanceCounter.argtypes), 1)

        def test_win32_signal_sink_wraps_anonymous_win32_events(self) -> None:
            with (
                Win32Event.create(name=None, manual_reset=True) as halt_evt,
                Win32Event.create(name=None, manual_reset=False) as ptt_evt,
            ):
                sink = Win32SignalSink(halt_event=halt_evt, ptt_event=ptt_evt)
                self.assertFalse(sink.is_halt_signaled())
                sink.signal_halt()
                self.assertTrue(sink.is_halt_signaled())
                sink.reset_halt()
                self.assertFalse(sink.is_halt_signaled())
                sink.signal_ptt()
                self.assertTrue(ptt_evt.wait(0))
                self.assertFalse(ptt_evt.wait(0))


class OwnedInputJournalTests(unittest.TestCase):
    def test_user_held_modifier_preserved_and_agent_claim_refused(self) -> None:
        journal = OwnedInputJournal()
        self.assertTrue(journal.elect_cleanup_owner("watchdog"))

        # User physically holds Shift and right mouse button.
        journal.record_user_key(VK_SHIFT, True)
        journal.record_user_button("right", True)

        # Agent is refused ownership of user-held key/button (including modifier-family aliases).
        self.assertFalse(journal.record_agent_key(VK_SHIFT, True))
        self.assertFalse(journal.record_agent_key(VK_LSHIFT, True))
        self.assertFalse(journal.record_agent_key(VK_RSHIFT, True))
        self.assertFalse(journal.record_agent_button("right", True))
        self.assertEqual(journal.user_held_keys, {VK_SHIFT})
        self.assertEqual(journal.user_held_buttons, {"right"})
        self.assertEqual(journal.agent_owned_keys, set())
        self.assertEqual(journal.agent_owned_buttons, set())

        # Reverse modifier-family aliasing: side-specific user hold blocks generic agent claim.
        journal.record_user_key(VK_LCONTROL, True)
        journal.record_user_key(VK_RMENU, True)
        self.assertFalse(journal.record_agent_key(VK_CONTROL, True))
        self.assertFalse(journal.record_agent_key(VK_RCONTROL, True))
        self.assertFalse(journal.record_agent_key(VK_MENU, True))
        self.assertFalse(journal.record_agent_key(VK_LMENU, True))
        journal.record_user_key(VK_LCONTROL, False)
        journal.record_user_key(VK_RMENU, False)

        # Agent legitimately claims an unheld key and left button.
        self.assertTrue(journal.record_agent_key(VK_A, True))
        self.assertTrue(journal.record_agent_button("left", True))

        # Halt cleanup releases ONLY agent-owned inputs, once, and keeps them
        # unresolved until OS cleanup confirmation clears them.
        first = journal.plan_halt_cleanup(armed_state=ArmedState.EXECUTING, caller_id="watchdog")
        self.assertEqual(
            first,
            (
                CleanupAction(CleanupKind.KEY_UP, VK_A),
                CleanupAction(CleanupKind.BUTTON_UP, "left"),
            ),
        )
        self.assertEqual(journal.user_held_keys, {VK_SHIFT})
        self.assertEqual(journal.user_held_buttons, {"right"})
        self.assertEqual(journal.agent_owned_keys, set())
        self.assertEqual(journal.agent_owned_buttons, set())
        self.assertEqual(journal.unresolved_owned_inputs, set(first))
        self.assertTrue(journal.has_unresolved_inputs)

        # Confirming OS cleanup clears unresolved_owned_inputs.
        journal.record_cleanup_result(planned=first, accepted_count=len(first))
        self.assertEqual(journal.unresolved_owned_inputs, set())
        self.assertFalse(journal.has_unresolved_inputs)

        # Second call returns empty tuple (exactly-once cleanup).
        second = journal.plan_halt_cleanup(armed_state=ArmedState.EXECUTING, caller_id="watchdog")
        self.assertEqual(second, ())

        # Before owner election, cleanup returns empty tuple; user takeover across
        # modifier family (VK_SHIFT superseding agent VK_LSHIFT) prevents cleanup KEY_UP.
        j2 = OwnedInputJournal()
        self.assertTrue(j2.record_agent_key(VK_LSHIFT, True))
        self.assertEqual(
            j2.plan_halt_cleanup(armed_state=ArmedState.EXECUTING, caller_id="watchdog"),
            (),
        )
        j2.record_user_key(VK_SHIFT, True)
        self.assertEqual(j2.agent_owned_keys, set())
        self.assertEqual(j2.user_held_keys, {VK_SHIFT})
        self.assertTrue(j2.elect_cleanup_owner("watchdog"))
        self.assertEqual(
            j2.plan_halt_cleanup(armed_state=ArmedState.EXECUTING, caller_id="watchdog"),
            (),
        )

    def test_single_cleanup_owner_and_guide_forbids_cleanup(self) -> None:
        journal = OwnedInputJournal()
        self.assertTrue(journal.elect_cleanup_owner("watchdog"))
        self.assertTrue(journal.elect_cleanup_owner("watchdog"))
        self.assertFalse(journal.elect_cleanup_owner("core"))
        self.assertEqual(journal.cleanup_owner, "watchdog")

        self.assertTrue(journal.record_agent_key(VK_A, True))

        # Wrong caller receives nothing and leaves agent ownership intact.
        self.assertEqual(
            journal.plan_halt_cleanup(armed_state=ArmedState.EXECUTING, caller_id="core"),
            (),
        )
        self.assertEqual(journal.agent_owned_keys, {VK_A})

        # Guide mode NEVER injects cleanup.
        self.assertEqual(
            journal.plan_halt_cleanup(armed_state=ArmedState.GUIDE, caller_id="watchdog"),
            (),
        )
        self.assertEqual(journal.agent_owned_keys, {VK_A})

        # Owner in non-Guide state cleans up exactly once.
        self.assertEqual(
            journal.plan_halt_cleanup(armed_state=ArmedState.EXECUTING, caller_id="watchdog"),
            (CleanupAction(CleanupKind.KEY_UP, VK_A),),
        )
        self.assertEqual(
            journal.plan_halt_cleanup(armed_state=ArmedState.EXECUTING, caller_id="watchdog"),
            (),
        )

    def test_partial_or_failed_cleanup_tracks_unresolved_inputs(self) -> None:
        journal = OwnedInputJournal()
        journal.elect_cleanup_owner("watchdog")
        self.assertTrue(journal.record_agent_key(VK_A, True))
        self.assertTrue(journal.record_agent_button("left", True))

        planned = journal.plan_halt_cleanup(
            armed_state=ArmedState.EXECUTING,
            caller_id="watchdog",
        )
        self.assertEqual(len(planned), 2)

        # Simulate partial SendInput acceptance: only 1 of 2 succeeded.
        journal.record_cleanup_result(planned=planned, accepted_count=1)
        self.assertEqual(journal.unresolved_owned_inputs, {planned[1]})
        self.assertTrue(journal.has_unresolved_inputs)

        # Out-of-range ambiguous OS return marks all planned actions unresolved.
        journal.record_cleanup_result(planned=planned, accepted_count=5)
        self.assertEqual(journal.unresolved_owned_inputs, set(planned))

        # Resolving each clears unresolved state.
        for action in planned:
            journal.resolve_input(action)
        self.assertEqual(journal.unresolved_owned_inputs, set())
        self.assertFalse(journal.has_unresolved_inputs)


class WatchdogHaltReasonTests(unittest.TestCase):
    def test_hotkey_halt_signals_before_and_after_shm_publish(self) -> None:
        buf = bytearray(SHM_TOTAL_SIZE)
        init_shm_buffer(buf, session_id=SESSION_ID)
        _write_core(buf, armed_state=ArmedState.EXECUTING)
        cfg = WatchdogConfig(session_id=SESSION_ID)
        journal = OwnedInputJournal()
        journal.elect_cleanup_owner("watchdog")
        self.assertTrue(journal.record_agent_key(VK_A, True))

        observed_epochs_at_signal: list[int] = []

        class InspectingSink(FakeSignalSink):
            def signal_halt(self) -> None:
                res = read_watchdog_line(buf, expected_session_id=SESSION_ID)
                assert res.status is ShmReadStatus.OK and res.snapshot is not None
                observed_epochs_at_signal.append(res.snapshot.watchdog_epoch)
                super().signal_halt()

        sink = InspectingSink()
        ctrl = WatchdogController(buf, cfg, sink, journal)

        # Injected chord must be ignored.
        ctrl.on_keyboard(RawKeyboardEvent(VK_CONTROL, True, 100, is_injected=True))
        ctrl.on_keyboard(RawKeyboardEvent(VK_MENU, True, 105, is_injected=True))
        ctrl.on_keyboard(RawKeyboardEvent(VK_BACK, True, 110, is_injected=True))
        self.assertFalse(ctrl.is_halted)

        # Physical Ctrl+Alt+Backspace triggers HOTKEY halt immediately.
        ctrl.on_keyboard(RawKeyboardEvent(VK_LCONTROL, True, 200))
        ctrl.on_keyboard(RawKeyboardEvent(VK_LMENU, True, 210))
        ctrl.on_keyboard(RawKeyboardEvent(VK_BACK, True, 220))

        self.assertTrue(ctrl.is_halted)
        self.assertEqual(ctrl.halt_reason, HaltReason.HOTKEY)
        self.assertEqual(ctrl.watchdog_epoch, 1)
        self.assertTrue(sink.is_halt_signaled())
        self.assertEqual(sink.halt_signal_count, 2)
        # First signal occurred BEFORE SHM publication (epoch 0), second AFTER (epoch 1).
        self.assertEqual(observed_epochs_at_signal, [0, 1])

        snap_res = read_watchdog_line(buf, expected_session_id=SESSION_ID)
        self.assertEqual(snap_res.status, ShmReadStatus.OK)
        assert snap_res.snapshot is not None
        self.assertEqual(snap_res.snapshot.watchdog_epoch, 1)
        self.assertEqual(snap_res.snapshot.halt_reason, HaltReason.HOTKEY)

        # Cleanup releases only agent-owned VK_A, never user-held Ctrl/Alt/Backspace.
        actions = journal.plan_halt_cleanup(
            armed_state=ArmedState.EXECUTING,
            caller_id="watchdog",
        )
        self.assertEqual(actions, (CleanupAction(CleanupKind.KEY_UP, VK_A),))

    def test_double_escape_inside_boundary_vs_outside_window(self) -> None:
        buf, _cfg, sink, _journal, ctrl = _make_harness()

        # Single held Escape key with auto-repeat (no intervening key-up) MUST NOT halt.
        ctrl.on_keyboard(RawKeyboardEvent(VK_ESCAPE, True, 1_000))
        ctrl.on_keyboard(RawKeyboardEvent(VK_ESCAPE, True, 1_150))
        ctrl.on_keyboard(RawKeyboardEvent(VK_ESCAPE, True, 1_250))
        self.assertFalse(ctrl.is_halted)
        ctrl.on_keyboard(RawKeyboardEvent(VK_ESCAPE, False, 1_260))
        self.assertFalse(ctrl.is_halted)

        # Second distinct Escape outside 400 ms window from first press (delta = 401)
        # does not halt, and becomes the new baseline press.
        ctrl.on_keyboard(RawKeyboardEvent(VK_ESCAPE, True, 1_401))
        ctrl.on_keyboard(RawKeyboardEvent(VK_ESCAPE, False, 1_450))
        self.assertFalse(ctrl.is_halted)

        # Third distinct Escape at exact 400 ms boundary from 1_401 (1_801) halts.
        ctrl.on_keyboard(RawKeyboardEvent(VK_ESCAPE, True, 1_801))
        self.assertTrue(ctrl.is_halted)
        self.assertEqual(ctrl.halt_reason, HaltReason.ESC_DOUBLE)
        self.assertEqual(ctrl.watchdog_epoch, 1)
        self.assertEqual(sink.halt_signal_count, 2)

        snap_res = read_watchdog_line(buf, expected_session_id=SESSION_ID)
        assert snap_res.snapshot is not None
        self.assertEqual(snap_res.snapshot.halt_reason, HaltReason.ESC_DOUBLE)

    def test_mouse_override_touchpad_hdevice_zero_and_active_inject_window(self) -> None:
        # inject_active_until_qpc far in the future MUST NOT suppress MOUSE_OVERRIDE.
        buf, _cfg, sink, _journal, ctrl = _make_harness(
            armed_state=ArmedState.EXECUTING,
            expected_cursor_xy=(-500, 200),
            inject_active_until_qpc=999_999,
        )

        # Injected movement > 60 px is ignored.
        ctrl.on_mouse(RawMouseEvent(x=-700, y=200, qpc_ms=1_010, h_device=0, is_injected=True))
        self.assertFalse(ctrl.is_halted)

        # Exact 60 px boundary does not exceed mouse_drift_px.
        ctrl.on_mouse(RawMouseEvent(x=-560, y=200, qpc_ms=1_020, h_device=0, is_injected=False))
        self.assertFalse(ctrl.is_halted)

        # Precision Touchpad (h_device == 0) moving 61 px during active inject halts immediately.
        ctrl.on_mouse(RawMouseEvent(x=-561, y=200, qpc_ms=1_030, h_device=0, is_injected=False))
        self.assertTrue(ctrl.is_halted)
        self.assertEqual(ctrl.halt_reason, HaltReason.MOUSE_OVERRIDE)
        self.assertEqual(ctrl.watchdog_epoch, 1)
        self.assertEqual(sink.halt_signal_count, 2)

        snap_res = read_watchdog_line(buf, expected_session_id=SESSION_ID)
        assert snap_res.snapshot is not None
        self.assertEqual(snap_res.snapshot.halt_reason, HaltReason.MOUSE_OVERRIDE)

        # Diagonal drag (45, 45) -> hypot ~63.6 px > 60 px also triggers MOUSE_OVERRIDE.
        _b2, _c2, _s2, _j2, ctrl2 = _make_harness(
            armed_state=ArmedState.EXECUTING,
            expected_cursor_xy=(100, 100),
            inject_active_until_qpc=999_999,
        )
        ctrl2.on_mouse(RawMouseEvent(x=145, y=145, qpc_ms=1_050, h_device=0, is_injected=False))
        self.assertTrue(ctrl2.is_halted)
        self.assertEqual(ctrl2.halt_reason, HaltReason.MOUSE_OVERRIDE)

    def test_heartbeat_lost_on_stale_lease_core_exit_and_corrupt_or_torn_shm(self) -> None:
        # 1. Exact lease boundary (300 ms) is healthy; 301 ms expires and halts.
        buf, _cfg, sink, _journal, ctrl = _make_harness(core_heartbeat_qpc=1_000)
        ctrl.on_tick(1_300, core_alive=True)
        self.assertFalse(ctrl.is_halted)
        snap = read_watchdog_line(buf, expected_session_id=SESSION_ID).snapshot
        assert snap is not None
        self.assertEqual(snap.watchdog_heartbeat_qpc, 1_300)

        ctrl.on_tick(1_301, core_alive=True)
        self.assertTrue(ctrl.is_halted)
        self.assertEqual(ctrl.halt_reason, HaltReason.HEARTBEAT_LOST)
        self.assertEqual(ctrl.watchdog_epoch, 1)
        self.assertEqual(sink.halt_signal_count, 2)

        # Repeated stale ticks advance watchdog heartbeat without spinning watchdog_epoch.
        ctrl.on_tick(1_401, core_alive=True)
        self.assertEqual(ctrl.watchdog_epoch, 1)
        snap2 = read_watchdog_line(buf, expected_session_id=SESSION_ID).snapshot
        assert snap2 is not None
        self.assertEqual(snap2.watchdog_heartbeat_qpc, 1_401)

        # 2. Core process death (core_alive=False) halts immediately even with fresh timestamp.
        _b2, _c2, s2, _j2, ctrl2 = _make_harness(core_heartbeat_qpc=1_000)
        ctrl2.on_tick(1_050, core_alive=False)
        self.assertTrue(ctrl2.is_halted)
        self.assertEqual(ctrl2.halt_reason, HaltReason.HEARTBEAT_LOST)
        self.assertTrue(s2.is_halt_signaled())

        # 3. Torn SHM (odd core_seq) fails closed into HEARTBEAT_LOST.
        b3, _c3, s3, _j3, ctrl3 = _make_harness(core_heartbeat_qpc=1_000)
        struct.pack_into("<I", b3, OFFSET_CORE_SEQ, 3)
        ctrl3.on_tick(1_050, core_alive=True)
        self.assertTrue(ctrl3.is_halted)
        self.assertEqual(ctrl3.halt_reason, HaltReason.HEARTBEAT_LOST)
        self.assertTrue(s3.is_halt_signaled())
        snap3 = read_watchdog_line(b3, expected_session_id=SESSION_ID).snapshot
        assert snap3 is not None
        self.assertEqual(snap3.halt_reason, HaltReason.HEARTBEAT_LOST)

        # 4. Invalid magic fails closed and still signals HaltEvent without crashing.
        b4, _c4, s4, _j4, ctrl4 = _make_harness(core_heartbeat_qpc=1_000)
        struct.pack_into("<I", b4, 0, 0xDEADBEEF)
        ctrl4.on_tick(1_050, core_alive=True)
        self.assertTrue(ctrl4.is_halted)
        self.assertEqual(ctrl4.halt_reason, HaltReason.HEARTBEAT_LOST)
        self.assertTrue(s4.is_halt_signaled())
        self.assertEqual(s4.halt_signal_count, 2)

        # 5. Session ID mismatch fails closed on mouse read too.
        b5, _c5, s5, _j5, ctrl5 = _make_harness(core_heartbeat_qpc=1_000)
        b5[OFFSET_SESSION_ID : OFFSET_SESSION_ID + 16] = OTHER_SESSION_ID
        ctrl5.on_mouse(RawMouseEvent(x=500, y=500, qpc_ms=1_050))
        self.assertTrue(ctrl5.is_halted)
        self.assertEqual(ctrl5.halt_reason, HaltReason.HEARTBEAT_LOST)
        self.assertTrue(s5.is_halt_signaled())

        # 6. Future core_heartbeat_qpc (negative delta / clock skew) trips HEARTBEAT_LOST.
        _b6, _c6, s6, _j6, ctrl6 = _make_harness(core_heartbeat_qpc=999_999_999)
        ctrl6.on_tick(1_300, core_alive=True)
        self.assertTrue(ctrl6.is_halted)
        self.assertEqual(ctrl6.halt_reason, HaltReason.HEARTBEAT_LOST)
        self.assertTrue(s6.is_halt_signaled())


class WatchdogPttApprovalAndGuideTests(unittest.TestCase):
    def test_ptt_press_counting_and_release_of_any_member_or_focus_loss(self) -> None:
        buf, _cfg, sink, _journal, ctrl = _make_harness(armed_state=ArmedState.DISARMED)

        # Press Ctrl+Shift+Space -> ptt_held=True, ptt_press_seq=1, signal_ptt once.
        ctrl.on_keyboard(RawKeyboardEvent(VK_CONTROL, True, 100))
        ctrl.on_keyboard(RawKeyboardEvent(VK_SHIFT, True, 110))
        ctrl.on_keyboard(RawKeyboardEvent(VK_SPACE, True, 120))
        self.assertTrue(ctrl.ptt_held)
        self.assertEqual(ctrl.ptt_press_seq, 1)
        self.assertEqual(sink.ptt_signal_count, 1)

        # Key auto-repeat while held does not double-count PTT press.
        ctrl.on_keyboard(RawKeyboardEvent(VK_SPACE, True, 150))
        self.assertEqual(ctrl.ptt_press_seq, 1)
        self.assertEqual(sink.ptt_signal_count, 1)

        # Releasing Ctrl alone clears ptt_held immediately.
        ctrl.on_keyboard(RawKeyboardEvent(VK_CONTROL, False, 180))
        self.assertFalse(ctrl.ptt_held)
        snap = read_watchdog_line(buf, expected_session_id=SESSION_ID).snapshot
        assert snap is not None
        self.assertFalse(snap.ptt_held)
        self.assertEqual(snap.ptt_press_seq, 1)

        # Re-press Ctrl (while Shift+Space still held) -> second PTT press.
        ctrl.on_keyboard(RawKeyboardEvent(VK_RCONTROL, True, 200))
        self.assertTrue(ctrl.ptt_held)
        self.assertEqual(ctrl.ptt_press_seq, 2)
        self.assertEqual(sink.ptt_signal_count, 2)

        # Releasing Shift clears ptt_held.
        ctrl.on_keyboard(RawKeyboardEvent(VK_SHIFT, False, 220))
        self.assertFalse(ctrl.ptt_held)

        # Re-press Shift -> third PTT press, cleared by Space release.
        ctrl.on_keyboard(RawKeyboardEvent(VK_LSHIFT, True, 240))
        self.assertTrue(ctrl.ptt_held)
        self.assertEqual(ctrl.ptt_press_seq, 3)
        ctrl.on_keyboard(RawKeyboardEvent(VK_SPACE, False, 260))
        self.assertFalse(ctrl.ptt_held)

        # Re-press Space -> fourth PTT press, cleared by on_focus_or_device_lost().
        ctrl.on_keyboard(RawKeyboardEvent(VK_SPACE, True, 280))
        self.assertTrue(ctrl.ptt_held)
        self.assertEqual(ctrl.ptt_press_seq, 4)
        ctrl.on_focus_or_device_lost()
        self.assertFalse(ctrl.ptt_held)
        snap_final = read_watchdog_line(buf, expected_session_id=SESSION_ID).snapshot
        assert snap_final is not None
        self.assertFalse(snap_final.ptt_held)
        self.assertEqual(snap_final.ptt_press_seq, 4)

        # Halting clears active ptt_held and blocks new PTT activation/signaling while halted.
        ctrl.on_keyboard(RawKeyboardEvent(VK_CONTROL, True, 300))
        ctrl.on_keyboard(RawKeyboardEvent(VK_SHIFT, True, 310))
        ctrl.on_keyboard(RawKeyboardEvent(VK_SPACE, True, 320))
        self.assertTrue(ctrl.ptt_held)
        self.assertEqual(ctrl.ptt_press_seq, 5)
        self.assertEqual(sink.ptt_signal_count, 5)

        # Trigger halt via heartbeat loss while PTT is held -> clears ptt_held immediately.
        ctrl.on_tick(5_000, core_alive=True)
        self.assertTrue(ctrl.is_halted)
        self.assertFalse(ctrl.ptt_held)

        # Re-pressing Ctrl+Shift+Space while halted neither sets ptt_held nor signals PttEvent.
        ctrl.on_keyboard(RawKeyboardEvent(VK_SPACE, False, 5_010))
        ctrl.on_keyboard(RawKeyboardEvent(VK_SPACE, True, 5_020))
        self.assertFalse(ctrl.ptt_held)
        self.assertEqual(ctrl.ptt_press_seq, 5)
        self.assertEqual(sink.ptt_signal_count, 5)

    def test_ctrl_alt_y_approval_only_in_await_human_and_guide_click_isolation(self) -> None:
        buf, _cfg, _sink, _journal, ctrl = _make_harness(armed_state=ArmedState.DISARMED)

        def press_ctrl_alt_y(ts: int, *, injected: bool = False) -> None:
            ctrl.on_keyboard(RawKeyboardEvent(VK_CONTROL, True, ts, is_injected=injected))
            ctrl.on_keyboard(RawKeyboardEvent(VK_MENU, True, ts + 1, is_injected=injected))
            ctrl.on_keyboard(RawKeyboardEvent(VK_Y, True, ts + 2, is_injected=injected))
            ctrl.on_keyboard(RawKeyboardEvent(VK_Y, False, ts + 3, is_injected=injected))
            ctrl.on_keyboard(RawKeyboardEvent(VK_MENU, False, ts + 4, is_injected=injected))
            ctrl.on_keyboard(RawKeyboardEvent(VK_CONTROL, False, ts + 5, is_injected=injected))

        # Ignored in DISARMED, EXECUTING, SUSPENDED, GUIDE.
        for state in (
            ArmedState.DISARMED,
            ArmedState.EXECUTING,
            ArmedState.SUSPENDED,
            ArmedState.GUIDE,
        ):
            _write_core(buf, armed_state=state)
            press_ctrl_alt_y(100)
            self.assertEqual(ctrl.hw_approve_seq, 0, f"should ignore Ctrl+Alt+Y in {state}")

        # Accepted in AWAIT_HUMAN for physical make only (no double-count on auto-repeat).
        _write_core(buf, armed_state=ArmedState.AWAIT_HUMAN)
        press_ctrl_alt_y(200, injected=True)
        self.assertEqual(ctrl.hw_approve_seq, 0)

        ctrl.on_keyboard(RawKeyboardEvent(VK_CONTROL, True, 300))
        ctrl.on_keyboard(RawKeyboardEvent(VK_MENU, True, 301))
        ctrl.on_keyboard(RawKeyboardEvent(VK_Y, True, 302))
        ctrl.on_keyboard(RawKeyboardEvent(VK_Y, True, 303))  # auto-repeat ignored
        ctrl.on_keyboard(RawKeyboardEvent(VK_Y, False, 304))
        ctrl.on_keyboard(RawKeyboardEvent(VK_MENU, False, 305))
        ctrl.on_keyboard(RawKeyboardEvent(VK_CONTROL, False, 306))
        self.assertEqual(ctrl.hw_approve_seq, 1)

        # Physical left-down in AWAIT_HUMAN stamps last_hw_left_down_qpc (incl. h_device=0).
        ctrl.on_mouse(RawMouseEvent(x=320, y=240, qpc_ms=350, left_down=True, h_device=0))
        self.assertEqual(ctrl.last_hw_left_down_qpc, 350)
        self.assertEqual(ctrl.guide_click_seq, 0)

        # Injected left-down in AWAIT_HUMAN is ignored.
        ctrl.on_mouse(
            RawMouseEvent(x=320, y=240, qpc_ms=360, left_down=True, h_device=0, is_injected=True)
        )
        self.assertEqual(ctrl.last_hw_left_down_qpc, 350)

        # GUIDE clicks update last_guide_click_xy and guide_click_seq ONLY in GUIDE,
        # and NEVER increment hw_approve_seq or stamp last_hw_left_down_qpc.
        _write_core(buf, armed_state=ArmedState.GUIDE)
        ctrl.on_mouse(RawMouseEvent(x=100, y=200, qpc_ms=400, left_down=False, h_device=0))
        self.assertEqual(ctrl.guide_click_seq, 0)

        ctrl.on_mouse(RawMouseEvent(x=640, y=480, qpc_ms=410, left_down=True, h_device=0))
        self.assertEqual(ctrl.guide_click_seq, 1)
        self.assertEqual(ctrl.last_guide_click_xy, (640, 480))
        self.assertEqual(ctrl.hw_approve_seq, 1)
        self.assertEqual(ctrl.last_hw_left_down_qpc, 350)

        snap = read_watchdog_line(buf, expected_session_id=SESSION_ID).snapshot
        assert snap is not None
        self.assertEqual(snap.hw_approve_seq, 1)
        self.assertEqual(snap.last_hw_left_down_qpc, 350)
        self.assertEqual(snap.guide_click_seq, 1)
        self.assertEqual(snap.last_guide_click_xy, (640, 480))

        # STOP wins over approval and Guide clicks: neither increments while halted.
        _write_core(buf, armed_state=ArmedState.AWAIT_HUMAN)
        ctrl.on_keyboard(RawKeyboardEvent(VK_ESCAPE, True, 500))
        ctrl.on_keyboard(RawKeyboardEvent(VK_ESCAPE, False, 510))
        ctrl.on_keyboard(RawKeyboardEvent(VK_ESCAPE, True, 550))
        self.assertTrue(ctrl.is_halted)
        press_ctrl_alt_y(600, injected=False)
        ctrl.on_mouse(RawMouseEvent(x=10, y=20, qpc_ms=610, left_down=True, h_device=0))
        self.assertEqual(ctrl.hw_approve_seq, 1)
        self.assertEqual(ctrl.last_hw_left_down_qpc, 350)
        _write_core(buf, armed_state=ArmedState.GUIDE)
        ctrl.on_mouse(RawMouseEvent(x=30, y=40, qpc_ms=620, left_down=True, h_device=0))
        self.assertEqual(ctrl.guide_click_seq, 1)


class WatchdogResetGateTests(unittest.TestCase):
    def test_reset_gate_enforces_all_preconditions(self) -> None:
        buf, _cfg, sink, journal, ctrl = _make_harness(
            armed_state=ArmedState.EXECUTING,
            core_heartbeat_qpc=1_000,
        )
        journal.elect_cleanup_owner("watchdog")
        self.assertTrue(journal.record_agent_key(VK_A, True))

        # Trigger halt (epoch=1).
        ctrl.on_keyboard(RawKeyboardEvent(VK_CONTROL, True, 1_010))
        ctrl.on_keyboard(RawKeyboardEvent(VK_MENU, True, 1_015))
        ctrl.on_keyboard(RawKeyboardEvent(VK_BACK, True, 1_020))
        self.assertTrue(ctrl.is_halted)
        self.assertEqual(ctrl.watchdog_epoch, 1)

        # Core disarms, acks epoch 1, fresh heartbeat.
        _write_core(
            buf,
            armed_state=ArmedState.DISARMED,
            core_heartbeat_qpc=1_050,
            halt_ack_epoch=1,
        )

        # 1. Refused without explicit_resume=True.
        self.assertFalse(
            ctrl.try_reset_after_resume(now_qpc_ms=1_100, explicit_resume=False, core_alive=True)
        )
        self.assertTrue(sink.is_halt_signaled())
        self.assertEqual(sink.halt_reset_count, 0)

        # 2. Refused while agent-owned input has not been cleaned up yet.
        self.assertFalse(
            ctrl.try_reset_after_resume(now_qpc_ms=1_100, explicit_resume=True, core_alive=True)
        )
        self.assertEqual(sink.halt_reset_count, 0)

        # Run cleanup: before OS confirmation, planned actions remain unresolved -> refused!
        planned = journal.plan_halt_cleanup(
            armed_state=ArmedState.EXECUTING,
            caller_id="watchdog",
        )
        self.assertTrue(journal.has_unresolved_inputs)
        self.assertEqual(journal.unresolved_owned_inputs, set(planned))
        self.assertFalse(
            ctrl.try_reset_after_resume(now_qpc_ms=1_100, explicit_resume=True, core_alive=True)
        )
        self.assertEqual(sink.halt_reset_count, 0)

        # Simulate failed cleanup -> still unresolved -> refused!
        journal.record_cleanup_result(planned=planned, accepted_count=0)
        self.assertFalse(
            ctrl.try_reset_after_resume(now_qpc_ms=1_100, explicit_resume=True, core_alive=True)
        )
        self.assertEqual(sink.halt_reset_count, 0)

        # Confirm OS cleanup -> clears unresolved state.
        journal.record_cleanup_result(planned=planned, accepted_count=len(planned))
        self.assertFalse(journal.has_unresolved_inputs)

        # 3. Refused on non-DISARMED armed_state (EXECUTING, AWAIT_HUMAN, SUSPENDED, GUIDE).
        for non_disarmed in (
            ArmedState.EXECUTING,
            ArmedState.AWAIT_HUMAN,
            ArmedState.SUSPENDED,
            ArmedState.GUIDE,
        ):
            _write_core(
                buf,
                armed_state=non_disarmed,
                core_heartbeat_qpc=1_050,
                halt_ack_epoch=1,
            )
            self.assertFalse(
                ctrl.try_reset_after_resume(
                    now_qpc_ms=1_100,
                    explicit_resume=True,
                    core_alive=True,
                ),
                f"reset must refuse armed_state={non_disarmed}",
            )
            self.assertEqual(sink.halt_reset_count, 0)

        # 4. Refused on mismatched halt_ack_epoch.
        _write_core(
            buf,
            armed_state=ArmedState.DISARMED,
            core_heartbeat_qpc=1_050,
            halt_ack_epoch=0,
        )
        self.assertFalse(
            ctrl.try_reset_after_resume(now_qpc_ms=1_100, explicit_resume=True, core_alive=True)
        )
        self.assertEqual(sink.halt_reset_count, 0)

        # 5. Refused on stale core heartbeat (1_351 - 1_050 = 301 > 300) AND future heartbeat.
        _write_core(
            buf,
            armed_state=ArmedState.DISARMED,
            core_heartbeat_qpc=1_050,
            halt_ack_epoch=1,
        )
        self.assertFalse(
            ctrl.try_reset_after_resume(now_qpc_ms=1_351, explicit_resume=True, core_alive=True)
        )
        self.assertEqual(sink.halt_reset_count, 0)

        _write_core(
            buf,
            armed_state=ArmedState.DISARMED,
            core_heartbeat_qpc=999_999_999,
            halt_ack_epoch=1,
        )
        self.assertFalse(
            ctrl.try_reset_after_resume(now_qpc_ms=1_100, explicit_resume=True, core_alive=True)
        )
        self.assertEqual(sink.halt_reset_count, 0)

        # 6. Refused when now_qpc_ms goes backwards below watchdog_heartbeat_qpc.
        _write_core(
            buf,
            armed_state=ArmedState.DISARMED,
            core_heartbeat_qpc=1_050,
            halt_ack_epoch=1,
        )
        ctrl.on_tick(5_001, core_alive=True)  # advances watchdog_heartbeat_qpc=5_001, epoch=2
        self.assertEqual(ctrl.watchdog_epoch, 2)
        self.assertEqual(ctrl.halt_reason, HaltReason.HEARTBEAT_LOST)
        _write_core(
            buf,
            armed_state=ArmedState.DISARMED,
            core_heartbeat_qpc=1_050,
            halt_ack_epoch=2,
        )
        self.assertFalse(
            ctrl.try_reset_after_resume(now_qpc_ms=1_100, explicit_resume=True, core_alive=True)
        )
        self.assertEqual(sink.halt_reset_count, 0)

        # 7. Refused when core_alive=False (stays at HEARTBEAT_LOST, epoch=2).
        self.assertFalse(
            ctrl.try_reset_after_resume(now_qpc_ms=5_100, explicit_resume=True, core_alive=False)
        )
        self.assertEqual(ctrl.watchdog_epoch, 2)
        self.assertEqual(ctrl.halt_reason, HaltReason.HEARTBEAT_LOST)

        # Ack epoch 2 with fresh monotonic heartbeat and DISARMED -> clean reset succeeds!
        _write_core(
            buf,
            armed_state=ArmedState.DISARMED,
            core_heartbeat_qpc=5_150,
            halt_ack_epoch=2,
        )
        self.assertTrue(
            ctrl.try_reset_after_resume(now_qpc_ms=5_200, explicit_resume=True, core_alive=True)
        )
        self.assertFalse(ctrl.is_halted)
        self.assertEqual(ctrl.halt_reason, HaltReason.NONE)
        self.assertFalse(sink.is_halt_signaled())
        self.assertEqual(sink.halt_reset_count, 1)

        snap = read_watchdog_line(buf, expected_session_id=SESSION_ID).snapshot
        assert snap is not None
        self.assertEqual(snap.watchdog_epoch, 2)
        self.assertEqual(snap.halt_reason, HaltReason.NONE)

        # Cleanup cycle re-armed after resume: a subsequent halt cleans up new owned inputs.
        self.assertTrue(journal.record_agent_key(VK_A, True))
        self.assertEqual(
            journal.plan_halt_cleanup(armed_state=ArmedState.EXECUTING, caller_id="watchdog"),
            (CleanupAction(CleanupKind.KEY_UP, VK_A),),
        )

    def test_second_stop_right_at_reset_fails_closed_and_relatches_halt(self) -> None:
        buf, _cfg, sink, _journal, ctrl = _make_harness(
            armed_state=ArmedState.EXECUTING,
            core_heartbeat_qpc=1_000,
        )
        # First halt via double-Escape (epoch=1).
        ctrl.on_keyboard(RawKeyboardEvent(VK_ESCAPE, True, 1_010))
        ctrl.on_keyboard(RawKeyboardEvent(VK_ESCAPE, False, 1_020))
        ctrl.on_keyboard(RawKeyboardEvent(VK_ESCAPE, True, 1_100))
        self.assertEqual(ctrl.watchdog_epoch, 1)

        _write_core(
            buf,
            armed_state=ArmedState.DISARMED,
            core_heartbeat_qpc=1_150,
            halt_ack_epoch=1,
        )

        # Inject a second STOP right after sink.reset_halt() before re-read completes.
        def second_stop_during_reset() -> None:
            ctrl.on_keyboard(RawKeyboardEvent(VK_CONTROL, True, 1_190))
            ctrl.on_keyboard(RawKeyboardEvent(VK_MENU, True, 1_191))
            ctrl.on_keyboard(RawKeyboardEvent(VK_BACK, True, 1_192))

        resumed = ctrl.try_reset_after_resume(
            now_qpc_ms=1_200,
            explicit_resume=True,
            core_alive=True,
            on_after_reset=second_stop_during_reset,
        )
        self.assertFalse(resumed)
        self.assertTrue(ctrl.is_halted)
        self.assertEqual(ctrl.watchdog_epoch, 2)
        self.assertEqual(ctrl.halt_reason, HaltReason.HOTKEY)
        self.assertTrue(sink.is_halt_signaled())

        # Also verify a concurrent SHM corruption right after reset fails closed.
        _write_core(
            buf,
            armed_state=ArmedState.DISARMED,
            core_heartbeat_qpc=1_250,
            halt_ack_epoch=2,
        )

        def corrupt_shm_after_reset() -> None:
            struct.pack_into("<I", buf, OFFSET_CORE_SEQ, 7)

        resumed2 = ctrl.try_reset_after_resume(
            now_qpc_ms=1_300,
            explicit_resume=True,
            core_alive=True,
            on_after_reset=corrupt_shm_after_reset,
        )
        self.assertFalse(resumed2)
        self.assertTrue(ctrl.is_halted)
        self.assertTrue(sink.is_halt_signaled())

        # Also verify a second STOP triggered directly inside SignalSink.reset_halt().
        ctrl_ref: list[WatchdogController] = []

        def stop_inside_sink_reset() -> None:
            c = ctrl_ref[0]
            c.on_keyboard(RawKeyboardEvent(VK_ESCAPE, True, 2_000))
            c.on_keyboard(RawKeyboardEvent(VK_ESCAPE, False, 2_010))
            c.on_keyboard(RawKeyboardEvent(VK_ESCAPE, True, 2_050))

        sink3 = FakeSignalSink(on_reset_halt=stop_inside_sink_reset)
        b3, _c3, _s3, _j3, ctrl3 = _make_harness(
            armed_state=ArmedState.EXECUTING,
            core_heartbeat_qpc=1_900,
            sink=sink3,
        )
        ctrl_ref.append(ctrl3)
        ctrl3.on_keyboard(RawKeyboardEvent(VK_CONTROL, True, 1_910))
        ctrl3.on_keyboard(RawKeyboardEvent(VK_MENU, True, 1_915))
        ctrl3.on_keyboard(RawKeyboardEvent(VK_BACK, True, 1_920))
        self.assertEqual(ctrl3.watchdog_epoch, 1)

        _write_core(
            b3,
            armed_state=ArmedState.DISARMED,
            core_heartbeat_qpc=1_950,
            halt_ack_epoch=1,
        )
        self.assertFalse(
            ctrl3.try_reset_after_resume(now_qpc_ms=2_060, explicit_resume=True, core_alive=True)
        )
        self.assertTrue(ctrl3.is_halted)
        self.assertEqual(ctrl3.watchdog_epoch, 2)
        self.assertEqual(ctrl3.halt_reason, HaltReason.ESC_DOUBLE)
        self.assertTrue(sink3.is_halt_signaled())


        # Also verify post-reset re-read rejects armed_state flipping to EXECUTING after reset.
        b4, _c4, s4, _j4, ctrl4 = _make_harness(
            armed_state=ArmedState.EXECUTING,
            core_heartbeat_qpc=2_000,
        )
        ctrl4.on_keyboard(RawKeyboardEvent(VK_CONTROL, True, 2_010))
        ctrl4.on_keyboard(RawKeyboardEvent(VK_MENU, True, 2_015))
        ctrl4.on_keyboard(RawKeyboardEvent(VK_BACK, True, 2_020))
        _write_core(
            b4,
            armed_state=ArmedState.DISARMED,
            core_heartbeat_qpc=2_050,
            halt_ack_epoch=1,
        )

        def rearm_during_reset() -> None:
            _write_core(
                b4,
                armed_state=ArmedState.EXECUTING,
                core_heartbeat_qpc=2_060,
                halt_ack_epoch=1,
            )

        self.assertFalse(
            ctrl4.try_reset_after_resume(
                now_qpc_ms=2_070,
                explicit_resume=True,
                core_alive=True,
                on_after_reset=rearm_during_reset,
            )
        )
        self.assertTrue(ctrl4.is_halted)
        self.assertTrue(s4.is_halt_signaled())


if __name__ == "__main__":
    unittest.main()
