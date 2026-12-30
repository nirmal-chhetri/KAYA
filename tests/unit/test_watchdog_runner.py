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
