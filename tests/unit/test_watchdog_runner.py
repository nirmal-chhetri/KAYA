"""Unit tests for standalone -S WatchdogProc launch contract and CLI parser."""

from __future__ import annotations

import pathlib
import subprocess
import sys
import unittest

from kaya.watchdog.win32_watchdog import (
    WatchdogLaunchArgs,
    build_watchdog_popen_args,
    parse_watchdog_argv,
    run_watchdog_main,
)

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
WATCHDOG_SCRIPT = REPO_ROOT / "kaya" / "watchdog" / "win32_watchdog.py"


class WatchdogRunnerTests(unittest.TestCase):
    def test_parse_watchdog_argv_valid_and_invalid(self) -> None:
        session_hex = "0123456789abcdef0123456789abcdef"
        parsed = parse_watchdog_argv(
            ["Local\\kaya-shm-1", "Local\\kaya-halt-1", "Local\\kaya-ptt-1", "4242", session_hex]
        )
        self.assertIsInstance(parsed, WatchdogLaunchArgs)
        self.assertEqual(parsed.parent_pid, 4242)
        self.assertEqual(parsed.session_id, bytes.fromhex(session_hex))

        # Reject wrong arg count, non-positive PID, all-zero session ID, empty names
        with self.assertRaises(ValueError):
            parse_watchdog_argv(["a", "b"])
        with self.assertRaises(ValueError):
            parse_watchdog_argv(["Local\\s", "Local\\h", "Local\\p", "0", session_hex])
        with self.assertRaises(ValueError):
            parse_watchdog_argv(["Local\\s", "Local\\h", "Local\\p", "4242", "00" * 16])
        with self.assertRaises(ValueError):
            parse_watchdog_argv(["", "Local\\h", "Local\\p", "4242", session_hex])

    def test_build_watchdog_popen_args_uses_dash_s_and_absolute_py_path(self) -> None:
        session_hex = "fedcba9876543210fedcba9876543210"
        argv = build_watchdog_popen_args(
            WATCHDOG_SCRIPT,
            shm_name="Local\\kaya-shm-1",
            halt_event_name="Local\\kaya-halt-1",
            ptt_event_name="Local\\kaya-ptt-1",
            parent_pid=1234,
            session_id_hex=session_hex,
        )
        self.assertEqual(argv[0], sys.executable)
        self.assertEqual(argv[1], "-S")
        self.assertEqual(argv[2], str(WATCHDOG_SCRIPT.resolve()))
        self.assertEqual(argv[6], "1234")
        self.assertEqual(argv[7], session_hex)

        with self.assertRaises(ValueError):
            build_watchdog_popen_args(
                pathlib.Path("relative/win32_watchdog.py"),
                shm_name="Local\\s",
                halt_event_name="Local\\h",
                ptt_event_name="Local\\p",
                parent_pid=1234,
                session_id_hex=session_hex,
            )

    def test_dash_s_help_runs_cleanly_without_site_packages(self) -> None:
        self.assertEqual(run_watchdog_main(["--help"]), 0)
        proc = subprocess.run(
            [sys.executable, "-B", "-S", str(WATCHDOG_SCRIPT), "--help"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("WatchdogProc", proc.stdout)

    def test_on_halt_hotkey_latches_without_sticking_fake_keys_in_journal(self) -> None:
        from kaya.watchdog.shm import SHM_TOTAL_SIZE, HaltReason, init_shm_buffer
        from kaya.watchdog.win32_watchdog import (
            FakeSignalSink,
            OwnedInputJournal,
            WatchdogConfig,
            WatchdogController,
        )

        sid = b"kaya-hotkey-test"
        shm = bytearray(SHM_TOTAL_SIZE)
        init_shm_buffer(shm, session_id=sid)
        sink = FakeSignalSink()
        journal = OwnedInputJournal()
        ctrl = WatchdogController(shm, WatchdogConfig(session_id=sid), sink, journal)
        ctrl.on_halt_hotkey()
        self.assertTrue(ctrl.is_halted)
        self.assertIs(ctrl.halt_reason, HaltReason.HOTKEY)
        self.assertEqual(journal.user_held_keys, frozenset())

    @unittest.skipUnless(sys.platform == "win32", "Win32 RAWINPUT ctypes structs only")
    def test_decode_raw_input_buffer_handles_40b_keyboard_and_48b_mouse(self) -> None:
        import ctypes

        from kaya.watchdog.win32_watchdog import (
            RAWINPUT,
            RAWINPUTHEADER,
            RAWKEYBOARD,
            RAWMOUSE,
            RI_KEY_BREAK,
            RI_MOUSE_LEFT_BUTTON_DOWN,
            RIM_TYPEKEYBOARD,
            RIM_TYPEMOUSE,
            RawKeyboardEvent,
            RawMouseEvent,
            decode_raw_input_buffer,
        )

        # 1) Exact 40-byte x64 keyboard RAWINPUT (header 24 + keyboard 16 < sizeof(RAWINPUT) 48)
        kb_hdr = RAWINPUTHEADER(
            dwType=RIM_TYPEKEYBOARD,
            dwSize=ctypes.sizeof(RAWINPUTHEADER) + ctypes.sizeof(RAWKEYBOARD),
            hDevice=0x1234,
            wParam=0,
        )
        kb_body = RAWKEYBOARD(MakeCode=1, Flags=0, Reserved=0, VKey=0x1B, Message=0x0100)
        kb_buf = bytes(kb_hdr) + bytes(kb_body)
        self.assertEqual(len(kb_buf), ctypes.sizeof(RAWINPUTHEADER) + ctypes.sizeof(RAWKEYBOARD))

        ev_down = decode_raw_input_buffer(kb_buf, now_qpc_ms=500, cursor_xy=(10, 20))
        self.assertEqual(
            ev_down,
            RawKeyboardEvent(vk_code=0x1B, is_down=True, qpc_ms=500, h_device=0x1234),
        )

        kb_up = RAWKEYBOARD(MakeCode=1, Flags=RI_KEY_BREAK, Reserved=0, VKey=0x1B, Message=0x0101)
        ev_up = decode_raw_input_buffer(
            bytes(kb_hdr) + bytes(kb_up), now_qpc_ms=510, cursor_xy=(10, 20)
        )
        self.assertEqual(
            ev_up,
            RawKeyboardEvent(vk_code=0x1B, is_down=False, qpc_ms=510, h_device=0x1234),
        )

        # 2) 48-byte mouse RAWINPUT exercising anonymous usButtonFlags
        ms_pkt = RAWINPUT()
        ms_pkt.header.dwType = RIM_TYPEMOUSE
        ms_pkt.header.dwSize = ctypes.sizeof(RAWINPUTHEADER) + ctypes.sizeof(RAWMOUSE)
        ms_pkt.header.hDevice = 0x5678
        ms_pkt.data.mouse.usButtonFlags = RI_MOUSE_LEFT_BUTTON_DOWN
        ev_mouse = decode_raw_input_buffer(
            bytes(ms_pkt), now_qpc_ms=600, cursor_xy=(320, 240)
        )
        self.assertEqual(
            ev_mouse,
            RawMouseEvent(x=320, y=240, qpc_ms=600, h_device=0x5678, left_down=True),
        )

        ms_pkt.data.mouse.usButtonFlags = 0
        ev_move = decode_raw_input_buffer(
            bytes(ms_pkt), now_qpc_ms=610, cursor_xy=(325, 245)
        )
        self.assertEqual(
            ev_move,
            RawMouseEvent(x=325, y=245, qpc_ms=610, h_device=0x5678, left_down=False),
        )

        # 3) Truncated buffer returns None safely
        self.assertIsNone(decode_raw_input_buffer(b"\x00" * 8, now_qpc_ms=700, cursor_xy=(0, 0)))

    def test_core_heartbeat_thread_beats_sole_writer_and_tracks_gap(self) -> None:
        import time

        from kaya.watchdog.shm import (
            SHM_TOTAL_SIZE,
            ArmedState,
            CoreHeartbeatThread,
            ShmReadStatus,
            init_shm_buffer,
            read_core_line,
            write_core_line,
        )

        sid = b"kaya-hb-thread!!"
        buf = bytearray(SHM_TOTAL_SIZE)
        init_shm_buffer(buf, session_id=sid)

        clock_ms = [100]

        def _now_qpc() -> int:
            clock_ms[0] += 20
            return clock_ms[0]

        hb = CoreHeartbeatThread(
            write_fn=lambda payload: write_core_line(buf, payload),
            qpc_ms_fn=_now_qpc,
            armed_state_fn=lambda: ArmedState.GUIDE,
            interval_s=0.01,
        )
        hb.start()
        try:
            time.sleep(0.08)
        finally:
            hb.stop(timeout_s=1.0)

        self.assertGreaterEqual(hb.beats, 3)
        self.assertGreaterEqual(hb.max_gap_ms, 0.0)
        res = read_core_line(buf, expected_session_id=sid)
        self.assertIs(res.status, ShmReadStatus.OK)
        assert res.snapshot is not None
        self.assertIs(res.snapshot.armed_state, ArmedState.GUIDE)
        self.assertGreater(res.snapshot.core_heartbeat_qpc, 100)
