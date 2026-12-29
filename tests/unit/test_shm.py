"""Synthetic offline unit tests for kaya.watchdog.shm."""

from __future__ import annotations

import ctypes
import os
import pathlib
import secrets
import struct
import subprocess
import sys
import textwrap
import threading
import unittest

from kaya.watchdog.shm import (
    INT32_MAX,
    INT32_MIN,
    MAX_SEQLOCK_RETRIES,
    OFFSET_CORE_SEQ,
    OFFSET_LAYOUT_SIZE,
    OFFSET_LAYOUT_VERSION,
    OFFSET_SESSION_ID,
    OFFSET_WATCHDOG_SEQ,
    SHM_BASE_SIZE,
    SHM_LAYOUT_VERSION,
    SHM_MAGIC,
    SHM_MAGIC_BYTES,
    SHM_TOTAL_SIZE,
    UINT32_MAX,
    ArmedState,
    CoreLineWrite,
    HaltReason,
    ReadPhase,
    ShmReadStatus,
    WatchdogLineWrite,
    WatchdogShmLayout,
    init_shm_buffer,
    pack_signed_xy,
    read_core_line,
    read_watchdog_line,
    unpack_signed_xy,
    validate_session_object_name,
    write_core_line,
    write_watchdog_line,
)

if sys.platform == "win32":
    from kaya.watchdog.shm import HaltWaitHandle, WatchdogShm, Win32Event

SESSION_ID = bytes(range(1, 17))
OTHER_SESSION_ID = bytes(range(17, 33))


def _sample_core() -> CoreLineWrite:
    return CoreLineWrite(
        armed_state=ArmedState.EXECUTING,
        core_epoch=42,
        inject_active_until_qpc=123_456_789,
        expected_cursor_xy=(-1920, -1080),
        esc_allow_until_qpc=0,
        core_heartbeat_qpc=987_654_321,
        active_modifiers_mask=0x05,
        halt_ack_epoch=7,
    )


def _sample_watchdog() -> WatchdogLineWrite:
    return WatchdogLineWrite(
        watchdog_epoch=9,
        halt_reason=HaltReason.ESC_DOUBLE,
        ptt_held=True,
        ptt_press_seq=11,
        last_hw_left_down_qpc=555_666,
        hw_approve_seq=13,
        last_guide_click_xy=(-320, 1079),
        guide_click_seq=15,
        watchdog_heartbeat_qpc=777_888,
    )


class ShmTests(unittest.TestCase):
    def test_abi_offsets_and_magic_bytes(self) -> None:
        self.assertEqual(SHM_BASE_SIZE, 128)
        self.assertEqual(SHM_TOTAL_SIZE, 192)
        self.assertEqual(ctypes.sizeof(WatchdogShmLayout), SHM_TOTAL_SIZE)

        expected_offsets = {
            "magic": 0,
            "armed_state": 4,
            "core_epoch": 8,
            "inject_active_until_qpc": 16,
            "expected_cursor_xy": 24,
            "esc_allow_until_qpc": 32,
            "core_heartbeat_qpc": 40,
            "active_modifiers_mask": 48,
            "core_seq": 52,
            "halt_ack_epoch": 56,
            "watchdog_epoch": 64,
            "halt_reason": 72,
            "ptt_held": 76,
            "ptt_press_seq": 80,
            "last_hw_left_down_qpc": 88,
            "hw_approve_seq": 96,
            "last_guide_click_xy": 104,
            "guide_click_seq": 112,
            "watchdog_heartbeat_qpc": 120,
            "watchdog_seq": 128,
            "layout_version": 132,
            "layout_size": 136,
            "session_id": 144,
        }
        self.assertEqual(len([k for k, v in expected_offsets.items() if v < 128]), 19)
        for name, offset in expected_offsets.items():
            with self.subTest(field=name):
                self.assertEqual(getattr(WatchdogShmLayout, name).offset, offset)

        buf = bytearray(SHM_TOTAL_SIZE)
        init_shm_buffer(buf, session_id=SESSION_ID)
        self.assertEqual(bytes(buf[0:4]), SHM_MAGIC_BYTES)
        self.assertEqual(struct.unpack_from("<I", buf, 0)[0], SHM_MAGIC)

    def test_signed_xy_packing_and_errors(self) -> None:
        for pair in ((0, 0), (-1920, -1080), (-1, -1), (INT32_MIN, INT32_MAX), (INT32_MAX, INT32_MIN)):
            with self.subTest(pair=pair):
                self.assertEqual(unpack_signed_xy(pack_signed_xy(*pair)), pair)

        for bad_x, bad_y in (
            (INT32_MIN - 1, 0),
            (INT32_MAX + 1, 0),
            (0, INT32_MIN - 1),
            (0, INT32_MAX + 1),
            (True, 0),
            (0, 1.5),
        ):
            with self.subTest(bad_x=bad_x, bad_y=bad_y), self.assertRaises(ValueError):
                pack_signed_xy(bad_x, bad_y)  # type: ignore[arg-type]

        for bad_packed in (-1, 1 << 64, True, "0"):
            with self.subTest(bad_packed=bad_packed), self.assertRaises(ValueError):
                unpack_signed_xy(bad_packed)  # type: ignore[arg-type]

    def test_round_trip_single_writer_isolation_and_ctypes_agreement(self) -> None:
        buf = bytearray(SHM_TOTAL_SIZE)
        init_shm_buffer(buf, session_id=SESSION_ID)

        before_core = bytes(buf)
        core_seq = write_core_line(buf, _sample_core())
        self.assertEqual(core_seq, 2)
        self.assertEqual(bytes(buf[64:SHM_TOTAL_SIZE]), before_core[64:SHM_TOTAL_SIZE])

        before_watchdog = bytes(buf)
        wd_seq = write_watchdog_line(buf, _sample_watchdog())
        self.assertEqual(wd_seq, 2)
        self.assertEqual(bytes(buf[0:64]), before_watchdog[0:64])
        self.assertEqual(bytes(buf[132:SHM_TOTAL_SIZE]), before_watchdog[132:SHM_TOTAL_SIZE])

        core_res = read_core_line(buf, expected_session_id=SESSION_ID)
        self.assertEqual(core_res.status, ShmReadStatus.OK)
        self.assertEqual(core_res.attempts, 1)
        assert core_res.snapshot is not None
        self.assertEqual(core_res.snapshot.armed_state, ArmedState.EXECUTING)
        self.assertEqual(core_res.snapshot.core_epoch, 42)
        self.assertEqual(core_res.snapshot.inject_active_until_qpc, 123_456_789)
        self.assertEqual(core_res.snapshot.expected_cursor_xy, (-1920, -1080))
        self.assertEqual(core_res.snapshot.esc_allow_until_qpc, 0)
        self.assertEqual(core_res.snapshot.core_heartbeat_qpc, 987_654_321)
        self.assertEqual(core_res.snapshot.active_modifiers_mask, 0x05)
        self.assertEqual(core_res.snapshot.core_seq, 2)
        self.assertEqual(core_res.snapshot.halt_ack_epoch, 7)

        wd_res = read_watchdog_line(buf, expected_session_id=SESSION_ID)
        self.assertEqual(wd_res.status, ShmReadStatus.OK)
        self.assertEqual(wd_res.attempts, 1)
        assert wd_res.snapshot is not None
        self.assertEqual(wd_res.snapshot.watchdog_epoch, 9)
        self.assertEqual(wd_res.snapshot.halt_reason, HaltReason.ESC_DOUBLE)
        self.assertTrue(wd_res.snapshot.ptt_held)
        self.assertEqual(wd_res.snapshot.ptt_press_seq, 11)
        self.assertEqual(wd_res.snapshot.last_hw_left_down_qpc, 555_666)
        self.assertEqual(wd_res.snapshot.hw_approve_seq, 13)
        self.assertEqual(wd_res.snapshot.last_guide_click_xy, (-320, 1079))
        self.assertEqual(wd_res.snapshot.guide_click_seq, 15)
        self.assertEqual(wd_res.snapshot.watchdog_heartbeat_qpc, 777_888)
        self.assertEqual(wd_res.snapshot.watchdog_seq, 2)

        view = WatchdogShmLayout.from_buffer(buf)
        self.assertEqual(view.core_seq, 2)
        self.assertEqual(view.watchdog_seq, 2)
        self.assertEqual(view.layout_version, SHM_LAYOUT_VERSION)
        self.assertEqual(view.layout_size, SHM_TOTAL_SIZE)
        self.assertEqual(bytes(view.session_id), SESSION_ID)

    def test_seqlock_wraparound(self) -> None:
        buf = bytearray(SHM_TOTAL_SIZE)
        init_shm_buffer(buf, session_id=SESSION_ID)
        struct.pack_into("<I", buf, OFFSET_CORE_SEQ, UINT32_MAX - 1)
        struct.pack_into("<I", buf, OFFSET_WATCHDOG_SEQ, UINT32_MAX - 1)

        self.assertEqual(write_core_line(buf, _sample_core()), 0)
        self.assertEqual(write_watchdog_line(buf, _sample_watchdog()), 0)
        self.assertEqual(read_core_line(buf, expected_session_id=SESSION_ID).status, ShmReadStatus.OK)
        self.assertEqual(
            read_watchdog_line(buf, expected_session_id=SESSION_ID).status, ShmReadStatus.OK
        )

    def test_torn_read_retries_and_bounded_fail_closed(self) -> None:
        buf = bytearray(SHM_TOTAL_SIZE)
        init_shm_buffer(buf, session_id=SESSION_ID)
        write_core_line(buf, _sample_core())
        write_watchdog_line(buf, _sample_watchdog())

        # Transient concurrent writes on attempts 1..3 succeed on attempt 4.
        def transient_core_writer(attempt: int, phase: ReadPhase) -> None:
            if phase == "after_copy" and attempt <= 3:
                cur = struct.unpack_from("<I", buf, OFFSET_CORE_SEQ)[0]
                struct.pack_into("<I", buf, OFFSET_CORE_SEQ, (cur + 2) & UINT32_MAX)

        res = read_core_line(
            buf,
            expected_session_id=SESSION_ID,
            on_read_phase=transient_core_writer,
        )
        self.assertEqual(res.status, ShmReadStatus.OK)
        self.assertEqual(res.attempts, 4)

        # Persistent odd seq fails closed after exactly MAX_SEQLOCK_RETRIES (16).
        struct.pack_into("<I", buf, OFFSET_CORE_SEQ, 3)
        odd_res = read_core_line(buf, expected_session_id=SESSION_ID)
        self.assertEqual(odd_res.status, ShmReadStatus.TORN_READ)
        self.assertIsNone(odd_res.snapshot)
        self.assertEqual(odd_res.attempts, MAX_SEQLOCK_RETRIES)

        # Persistent concurrent writer on watchdog line fails closed at bound.
        def persistent_wd_writer(attempt: int, phase: ReadPhase) -> None:
            _ = attempt
            if phase == "after_copy":
                cur = struct.unpack_from("<I", buf, OFFSET_WATCHDOG_SEQ)[0]
                struct.pack_into("<I", buf, OFFSET_WATCHDOG_SEQ, (cur + 2) & UINT32_MAX)

        torn_wd = read_watchdog_line(
            buf,
            expected_session_id=SESSION_ID,
            on_read_phase=persistent_wd_writer,
        )
        self.assertEqual(torn_wd.status, ShmReadStatus.TORN_READ)
        self.assertIsNone(torn_wd.snapshot)
        self.assertEqual(torn_wd.attempts, MAX_SEQLOCK_RETRIES)

        for bad_retries in (0, -1, MAX_SEQLOCK_RETRIES + 1, True):
            with self.subTest(bad_retries=bad_retries), self.assertRaises(ValueError):
                read_core_line(
                    buf, expected_session_id=SESSION_ID, max_retries=bad_retries
                )

    def test_fail_closed_header_and_field_validation(self) -> None:
        buf = bytearray(SHM_TOTAL_SIZE)
        init_shm_buffer(buf, session_id=SESSION_ID)

        # Truncated buffer
        self.assertEqual(
            read_core_line(bytearray(SHM_BASE_SIZE), expected_session_id=SESSION_ID).status,
            ShmReadStatus.BUFFER_TOO_SMALL,
        )

        # Wrong magic
        bad_magic = bytearray(buf)
        struct.pack_into("<I", bad_magic, 0, 0xDEADBEEF)
        self.assertEqual(
            read_core_line(bad_magic, expected_session_id=SESSION_ID).status,
            ShmReadStatus.INVALID_MAGIC,
        )

        # Wrong version
        bad_ver = bytearray(buf)
        struct.pack_into("<I", bad_ver, OFFSET_LAYOUT_VERSION, 1)
        self.assertEqual(
            read_core_line(bad_ver, expected_session_id=SESSION_ID).status,
            ShmReadStatus.INVALID_VERSION,
        )

        # Wrong size
        bad_size = bytearray(buf)
        struct.pack_into("<I", bad_size, OFFSET_LAYOUT_SIZE, SHM_BASE_SIZE)
        self.assertEqual(
            read_core_line(bad_size, expected_session_id=SESSION_ID).status,
            ShmReadStatus.INVALID_SIZE,
        )

        # Wrong session ID
        self.assertEqual(
            read_core_line(buf, expected_session_id=OTHER_SESSION_ID).status,
            ShmReadStatus.SESSION_MISMATCH,
        )
        bad_sid = bytearray(buf)
        bad_sid[OFFSET_SESSION_ID] ^= 0xFF
        self.assertEqual(
            read_watchdog_line(bad_sid, expected_session_id=SESSION_ID).status,
            ShmReadStatus.SESSION_MISMATCH,
        )

        # Invalid core fields (armed_state, non-zero esc_allow_until_qpc)
        bad_core = bytearray(buf)
        struct.pack_into("<I", bad_core, 4, 99)
        self.assertEqual(
            read_core_line(bad_core, expected_session_id=SESSION_ID).status,
            ShmReadStatus.INVALID_FIELD,
        )
        bad_esc = bytearray(buf)
        struct.pack_into("<q", bad_esc, 32, 123)
        self.assertEqual(
            read_core_line(bad_esc, expected_session_id=SESSION_ID).status,
            ShmReadStatus.INVALID_FIELD,
        )

        # Invalid watchdog fields (halt_reason, ptt_held)
        bad_wd = bytearray(buf)
        struct.pack_into("<I", bad_wd, 72, 99)
        self.assertEqual(
            read_watchdog_line(bad_wd, expected_session_id=SESSION_ID).status,
            ShmReadStatus.INVALID_FIELD,
        )
        bad_ptt = bytearray(buf)
        struct.pack_into("<I", bad_ptt, 76, 2)
        self.assertEqual(
            read_watchdog_line(bad_ptt, expected_session_id=SESSION_ID).status,
            ShmReadStatus.INVALID_FIELD,
        )

        # Bad write leaves buffer and seq untouched
        write_core_line(buf, _sample_core())
        before = bytes(buf)
        bad_write = CoreLineWrite(
            armed_state=ArmedState.GUIDE,
            core_epoch=1,
            inject_active_until_qpc=0,
            expected_cursor_xy=(INT32_MAX + 1, 0),
            esc_allow_until_qpc=0,
            core_heartbeat_qpc=0,
            active_modifiers_mask=0,
            halt_ack_epoch=0,
        )
        with self.assertRaises(ValueError):
            write_core_line(buf, bad_write)
        self.assertEqual(bytes(buf), before)

        # Odd writer seq refused
        struct.pack_into("<I", buf, OFFSET_CORE_SEQ, 5)
        with self.assertRaises(ValueError):
            write_core_line(buf, _sample_core())

    def test_session_object_name_validation(self) -> None:
        self.assertEqual(validate_session_object_name("Local\\kaya_test_1"), "Local\\kaya_test_1")
        for bad_name in (
            "Global\\kaya_test",
            "kaya_test",
            "Local\\",
            "Local\\nested\\name",
            "Local\\bad\x00name",
            "Local\\" + ("a" * 240),
        ):
            with self.subTest(bad_name=bad_name), self.assertRaises(ValueError):
                validate_session_object_name(bad_name)
        with self.assertRaises(TypeError):
            validate_session_object_name(123)  # type: ignore[arg-type]


if sys.platform == "win32":

    class Win32ShmAndHaltWaitTests(unittest.TestCase):
        def _unique_name(self, prefix: str) -> str:
            return f"Local\\kaya_ut_{prefix}_{os.getpid()}_{secrets.token_hex(6)}"

        def test_named_shm_collision_handshake_and_close_guards(self) -> None:
            name = self._unique_name("shm")
            with WatchdogShm.create(name=name, session_id=SESSION_ID) as owner:
                with self.assertRaises(FileExistsError):
                    WatchdogShm.create(name=name, session_id=SESSION_ID)
                with self.assertRaises(ValueError):
                    WatchdogShm.open(name=name, expected_session_id=OTHER_SESSION_ID)

                owner.write_core(_sample_core())
                with WatchdogShm.open(name=name, expected_session_id=SESSION_ID) as peer:
                    res = peer.read_core()
                    self.assertEqual(res.status, ShmReadStatus.OK)
                    assert res.snapshot is not None
                    self.assertEqual(res.snapshot.expected_cursor_xy, (-1920, -1080))
                    peer.write_watchdog(_sample_watchdog())

                wd_res = owner.read_watchdog()
                self.assertEqual(wd_res.status, ShmReadStatus.OK)
                assert wd_res.snapshot is not None
                self.assertEqual(wd_res.snapshot.last_guide_click_xy, (-320, 1079))

            self.assertTrue(owner.is_closed)
            with self.assertRaises(ValueError):
                owner.read_core()
            with self.assertRaises(ValueError):
                owner.write_core(_sample_core())

        def test_halt_wait_handle_one_shot_and_rearm_boundaries(self) -> None:
            evt_name = self._unique_name("halt")
            fired_1 = threading.Event()
            fired_2 = threading.Event()
            callbacks = 0
            cb_lock = threading.Lock()

            def on_halt() -> None:
                nonlocal callbacks
                with cb_lock:
                    callbacks += 1
                    count = callbacks
                if count == 1:
                    fired_1.set()
                elif count == 2:
                    fired_2.set()

            with Win32Event.create(name=evt_name, manual_reset=True) as evt:
                with self.assertRaises(FileExistsError):
                    Win32Event.create(name=evt_name, manual_reset=True)
                with HaltWaitHandle(evt, on_halt) as wait_handle:
                    self.assertFalse(wait_handle.is_halted)

                    # First STOP fires WT_EXECUTEONLYONCE callback once.
                    evt.set()
                    self.assertTrue(fired_1.wait(2.0))
                    self.assertTrue(wait_handle.is_halted)
                    self.assertEqual(wait_handle.callback_count, 1)

                    # Rearm while still signaled fails closed without duplicate callback.
                    self.assertFalse(
                        wait_handle.rearm(
                            expected_watchdog_epoch=1,
                            read_watchdog_epoch=lambda: 1,
                        )
                    )
                    self.assertTrue(wait_handle.is_halted)
                    self.assertEqual(wait_handle.callback_count, 1)

                    # Reset event, but epoch drifted -> fails closed.
                    evt.reset()
                    self.assertFalse(
                        wait_handle.rearm(
                            expected_watchdog_epoch=1,
                            read_watchdog_epoch=lambda: 2,
                        )
                    )
                    self.assertTrue(wait_handle.is_halted)

                    # Reset event, but SHM unreadable (None) -> fails closed.
                    self.assertFalse(
                        wait_handle.rearm(
                            expected_watchdog_epoch=2,
                            read_watchdog_epoch=lambda: None,
                        )
                    )
                    self.assertTrue(wait_handle.is_halted)

                    # Clean rearm keeps is_halted True until epoch check completes.
                    halted_during_check: list[bool] = []

                    def read_epoch_verified() -> int:
                        halted_during_check.append(wait_handle.is_halted)
                        return 2

                    self.assertTrue(
                        wait_handle.rearm(
                            expected_watchdog_epoch=2,
                            read_watchdog_epoch=read_epoch_verified,
                        )
                    )
                    self.assertEqual(halted_during_check, [True])
                    self.assertFalse(wait_handle.is_halted)

                    evt.set()
                    self.assertTrue(fired_2.wait(2.0))
                    self.assertTrue(wait_handle.is_halted)
                    self.assertEqual(wait_handle.callback_count, 2)

        def test_cross_process_named_shm_and_halt_event_coherence(self) -> None:
            shm_name = self._unique_name("xproc_shm")
            evt_name = self._unique_name("xproc_halt")
            sid = secrets.token_bytes(16)
            halt_fired = threading.Event()

            child_code = textwrap.dedent(
                """
                import sys
                from kaya.watchdog.shm import (
                    ArmedState,
                    HaltReason,
                    ShmReadStatus,
                    WatchdogLineWrite,
                    WatchdogShm,
                    Win32Event,
                )

                shm_name, evt_name, sid_hex = sys.argv[1:4]
                sid = bytes.fromhex(sid_hex)
                with (
                    WatchdogShm.open(name=shm_name, expected_session_id=sid) as shm,
                    Win32Event.open(name=evt_name, modify_state=True) as evt,
                ):
                    core = shm.read_core()
                    assert core.status is ShmReadStatus.OK and core.snapshot is not None
                    assert core.snapshot.armed_state is ArmedState.EXECUTING
                    assert core.snapshot.expected_cursor_xy == (-1920, -1080)
                    for i in range(1, 201):
                        shm.write_watchdog(
                            WatchdogLineWrite(
                                watchdog_epoch=0,
                                halt_reason=HaltReason.NONE,
                                ptt_held=False,
                                ptt_press_seq=0,
                                last_hw_left_down_qpc=0,
                                hw_approve_seq=0,
                                last_guide_click_xy=(-i, i),
                                guide_click_seq=i,
                                watchdog_heartbeat_qpc=i,
                            )
                        )
                    shm.write_watchdog(
                        WatchdogLineWrite(
                            watchdog_epoch=1,
                            halt_reason=HaltReason.HOTKEY,
                            ptt_held=False,
                            ptt_press_seq=0,
                            last_hw_left_down_qpc=0,
                            hw_approve_seq=0,
                            last_guide_click_xy=(-999, 999),
                            guide_click_seq=999,
                            watchdog_heartbeat_qpc=999,
                        )
                    )
                    evt.set()
                """
            )
            repo_root = pathlib.Path(__file__).resolve().parents[2]

            with (
                WatchdogShm.create(name=shm_name, session_id=sid) as shm,
                Win32Event.create(name=evt_name, manual_reset=True) as halt_evt,
                HaltWaitHandle(halt_evt, halt_fired.set) as wait_handle,
            ):
                shm.write_core(_sample_core())
                proc = subprocess.Popen(
                    [sys.executable, "-B", "-S", "-c", child_code, shm_name, evt_name, sid.hex()],
                    cwd=str(repo_root),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                try:
                    ok_reads = 0
                    while proc.poll() is None and not halt_fired.is_set():
                        snap_res = shm.read_watchdog()
                        if snap_res.status is ShmReadStatus.OK:
                            assert snap_res.snapshot is not None
                            ok_reads += 1
                            seq = snap_res.snapshot.guide_click_seq
                            self.assertEqual(snap_res.snapshot.watchdog_heartbeat_qpc, seq)
                            self.assertEqual(snap_res.snapshot.last_guide_click_xy, (-seq, seq))
                        else:
                            self.assertEqual(snap_res.status, ShmReadStatus.TORN_READ)
                    stdout, stderr = proc.communicate(timeout=10.0)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait(timeout=5.0)

                self.assertEqual(proc.returncode, 0, f"child failed: {stdout} {stderr}")
                self.assertTrue(halt_fired.wait(2.0))
                self.assertTrue(wait_handle.is_halted)

                final = shm.read_watchdog()
                self.assertEqual(final.status, ShmReadStatus.OK)
                assert final.snapshot is not None
                self.assertEqual(final.snapshot.watchdog_epoch, 1)
                self.assertEqual(final.snapshot.halt_reason, HaltReason.HOTKEY)
                self.assertEqual(final.snapshot.last_guide_click_xy, (-999, 999))
                self.assertGreaterEqual(ok_reads, 0)
