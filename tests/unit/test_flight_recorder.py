"""Synthetic offline unit tests for kaya.memory.flight_recorder (AC-22, T12)."""

from __future__ import annotations

import ast
import builtins
import gc
import json
import os
import pathlib
import tempfile
import unittest
from dataclasses import FrozenInstanceError
from typing import Any, cast
from unittest import mock

from kaya.core.schemas import ExecutionMode, RuntimeState
from kaya.memory import (
    DEFAULT_MAX_ENTRIES,
    EXPORTED_TRACE_KEYS,
    MAX_MAX_ENTRIES,
    MIN_MAX_ENTRIES,
    SCHEMA_VERSION,
    FlightRecorder,
    StepTrace,
)

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
FLIGHT_RECORDER_PATH = REPO_ROOT / "kaya" / "memory" / "flight_recorder.py"


def _make_trace(
    *,
    step_id: str = "step-1",
    session_id: str = "sess-1",
    task_id: str = "task-1",
    timestamp_ms: int = 1000,
    epoch_pair: tuple[int, int] = (1, 2),
    turn_gen: int = 3,
    profile_version: str = "kaya-win-phase1-v1.0",
    policy_version: str = "policy-v1",
    mode: ExecutionMode = ExecutionMode.GUIDE,
    state: RuntimeState = RuntimeState.OBSERVING,
    verb: str = "mark",
    classification: str = "ALLOW",
    reason_code: str = "ok",
    receipt_id: str | None = "rcpt-1",
    duration_ms: int = 25,
    obs_ms: int = 10,
    infer_ms: int = 8,
    policy_ms: int = 4,
    dispatch_ms: int = 3,
    schema_version: int = SCHEMA_VERSION,
) -> StepTrace:
    return StepTrace(
        step_id=step_id,
        session_id=session_id,
        task_id=task_id,
        timestamp_ms=timestamp_ms,
        epoch_pair=epoch_pair,
        turn_gen=turn_gen,
        profile_version=profile_version,
        policy_version=policy_version,
        mode=mode,
        state=state,
        verb=verb,
        classification=classification,
        reason_code=reason_code,
        receipt_id=receipt_id,
        duration_ms=duration_ms,
        obs_ms=obs_ms,
        infer_ms=infer_ms,
        policy_ms=policy_ms,
        dispatch_ms=dispatch_ms,
        schema_version=schema_version,
    )


class StepTraceValidationTests(unittest.TestCase):
    def test_valid_trace_defaults_and_immutability(self) -> None:
        trace = StepTrace(
            step_id="step-001",
            session_id="sess-001",
            task_id="task-001",
            timestamp_ms=5000,
            epoch_pair=(0, 1),
            turn_gen=0,
            profile_version="v1.2.3-rc1",
            policy_version="2026.12.29",
            mode=ExecutionMode.GUIDE,
            state=RuntimeState.GUIDE_WAIT_CLICK,
            verb="mark",
            classification="PURE_READ",
            reason_code="guide_highlight_only",
            receipt_id=None,
            duration_ms=12,
        )
        self.assertEqual(trace.schema_version, 1)
        self.assertEqual(trace.obs_ms, 0)
        self.assertEqual(trace.infer_ms, 0)
        self.assertEqual(trace.policy_ms, 0)
        self.assertEqual(trace.dispatch_ms, 0)
        with self.assertRaises(FrozenInstanceError):
            cast(Any, trace).reason_code = "mutated"

    def test_rejects_raw_content_paths_urls_and_multiline_strings(self) -> None:
        bad_metadata_values = (
            "",
            "   ",
            "Click Send to Alice",
            "Inbox - alice@example.com",
            "https://bank.example/login?otp=123456",
            "http://127.0.0.1:8080/v1/chat",
            "file:///C:/Users/alice/secrets.txt",
            "about:logins",
            r"C:\Users\alice\.ssh\id_rsa",
            "/etc/passwd",
            r"\\fileserver\share\payroll.xlsx",
            "../relative/escape",
            "line1\nline2",
            "line1\r\nline2",
            "line1\u2028line2",
            "line1\u2029line2",
            "bad\x00nul",
            "bad\u202ebidi",
            "<|im_start|>user",
            "a" * 65,
        )
        text_fields = (
            "step_id",
            "session_id",
            "task_id",
            "profile_version",
            "policy_version",
            "verb",
            "classification",
            "reason_code",
            "receipt_id",
        )
        for field_name in text_fields:
            for bad in bad_metadata_values:
                with self.subTest(field=field_name, value=bad):
                    kwargs: dict[str, Any] = {field_name: bad}
                    with self.assertRaises(ValueError):
                        _make_trace(**kwargs)

    def test_version_fields_reject_domains_and_filenames(self) -> None:
        for field_name in ("profile_version", "policy_version"):
            for bad in ("example.com", "secret.txt", "foo..1", "v1.", ".1"):
                with self.subTest(field=field_name, value=bad):
                    kwargs: dict[str, Any] = {field_name: bad}
                    with self.assertRaises(ValueError):
                        _make_trace(**kwargs)

    def test_rejects_invalid_schema_version_enums_and_numeric_bounds(self) -> None:
        with self.assertRaises(ValueError):
            _make_trace(schema_version=2)
        with self.assertRaises(TypeError):
            _make_trace(schema_version=cast(Any, True))
        with self.assertRaises(TypeError):
            _make_trace(mode=cast(Any, "GUIDE"))
        with self.assertRaises(TypeError):
            _make_trace(state=cast(Any, "IDLE"))
        with self.assertRaises(ValueError):
            _make_trace(timestamp_ms=-1)
        with self.assertRaises(ValueError):
            _make_trace(epoch_pair=(-1, 0))
        with self.assertRaises(TypeError):
            _make_trace(epoch_pair=cast(Any, [1, 2]))
        with self.assertRaises(ValueError):
            _make_trace(turn_gen=-1)
        with self.assertRaises(ValueError):
            _make_trace(duration_ms=-1)
        with self.assertRaises(ValueError):
            _make_trace(obs_ms=-1)
        with self.assertRaises(ValueError):
            _make_trace(infer_ms=-1)
        with self.assertRaises(ValueError):
            _make_trace(policy_ms=-1)
        with self.assertRaises(ValueError):
            _make_trace(dispatch_ms=-1)
        with self.assertRaises(TypeError):
            _make_trace(duration_ms=cast(Any, True))


class FlightRecorderTests(unittest.TestCase):
    def test_ring_bounds_and_fifo_eviction(self) -> None:
        default_rec = FlightRecorder()
        self.assertEqual(default_rec.max_entries, DEFAULT_MAX_ENTRIES)
        self.assertEqual(len(default_rec), 0)
        self.assertEqual(default_rec.evicted_count, 0)

        for bad in (MIN_MAX_ENTRIES - 1, -10, MAX_MAX_ENTRIES + 1):
            with self.assertRaises(ValueError):
                FlightRecorder(max_entries=bad)
        for bad_type in (True, "256", 256.0):
            with self.assertRaises(TypeError):
                FlightRecorder(max_entries=cast(Any, bad_type))

        rec = FlightRecorder(max_entries=3)
        for idx in range(1, 6):
            rec.record(_make_trace(step_id=f"step-{idx}", timestamp_ms=idx * 100, turn_gen=idx))

        self.assertEqual(len(rec), 3)
        self.assertEqual(rec.evicted_count, 2)
        exported = rec.export_redacted()
        self.assertEqual([row["timestamp_ms"] for row in exported], [300, 400, 500])
        self.assertEqual([row["turn_gen"] for row in exported], [3, 4, 5])

    def test_rejects_invalid_trace_types_including_subclasses(self) -> None:
        class _SmuggledTrace(StepTrace):
            pass

        rec = FlightRecorder()
        invalid_items: tuple[object, ...] = (None, {}, "step-1", 123)
        for invalid in invalid_items:
            with self.assertRaises(TypeError):
                rec.record(cast(Any, invalid))

        smuggled = _SmuggledTrace(
            step_id="step-1",
            session_id="sess-1",
            task_id="task-1",
            timestamp_ms=100,
            epoch_pair=(1, 1),
            turn_gen=1,
            profile_version="v1",
            policy_version="v1",
            mode=ExecutionMode.GUIDE,
            state=RuntimeState.IDLE,
            verb="none",
            classification="ALLOW",
            reason_code="ok",
            receipt_id=None,
            duration_ms=1,
        )
        with self.assertRaises(TypeError):
            rec.record(smuggled)

    def test_zero_files_written_to_disk_on_record_halt_error_eviction_and_gc(self) -> None:
        # Structural check: flight_recorder.py imports no filesystem/DB modules.
        tree = ast.parse(
            FLIGHT_RECORDER_PATH.read_text(encoding="utf-8"),
            filename=str(FLIGHT_RECORDER_PATH),
        )
        forbidden_fs_roots = frozenset({"io", "os", "pathlib", "shutil", "sqlite3", "tempfile"})
        imported_roots: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported_roots.add(alias.name.split(".", 1)[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_roots.add(node.module.split(".", 1)[0])
        self.assertEqual(imported_roots & forbidden_fs_roots, set())

        # Runtime check: zero files created and zero builtins.open() calls across lifecycle.
        with tempfile.TemporaryDirectory() as tmp:
            original_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                with mock.patch.object(
                    builtins,
                    "open",
                    side_effect=AssertionError("FlightRecorder must never open files on disk"),
                ):
                    rec = FlightRecorder(max_entries=2)
                    rec.record(
                        _make_trace(
                            step_id="step-ok",
                            timestamp_ms=100,
                            state=RuntimeState.SETTLE_VERIFY,
                            classification="ALLOW",
                            reason_code="ok",
                        )
                    )
                    rec.record(
                        _make_trace(
                            step_id="step-halt",
                            timestamp_ms=200,
                            state=RuntimeState.HALTED,
                            verb="halt",
                            classification="DENY",
                            reason_code="watchdog_halt",
                        )
                    )
                    rec.record(
                        _make_trace(
                            step_id="step-err",
                            timestamp_ms=300,
                            state=RuntimeState.RECONCILING,
                            verb="none",
                            classification="ERROR",
                            reason_code="dispatch_timeout",
                        )
                    )
                    _ = rec.export_redacted()
                    _ = rec.prune_before(250)
                    _ = rec.delete_session("sess-1")
                    _ = rec.clear()
                    del rec
                    gc.collect()

                self.assertEqual(list(pathlib.Path(tmp).rglob("*")), [])
            finally:
                os.chdir(original_cwd)

    def test_export_redacted_prevents_canary_leakage_and_enforces_whitelist(self) -> None:
        rec = FlightRecorder()
        rec.record(
            _make_trace(
                step_id="step-CANARY_STEP_101",
                session_id="sess-CANARY_SESS_202",
                task_id="task-CANARY_TASK_303",
                receipt_id="rcpt-CANARY_RCPT_404",
                timestamp_ms=1000,
            )
        )
        rec.record(
            _make_trace(
                step_id="step-CANARY_STEP_102",
                session_id="sess-CANARY_SESS_202",
                task_id="task-CANARY_TASK_304",
                receipt_id=None,
                timestamp_ms=2000,
            )
        )
        rec.record(
            _make_trace(
                step_id="step-CANARY_STEP_103",
                session_id="sess-CANARY_SESS_999",
                task_id="task-CANARY_TASK_305",
                receipt_id="rcpt-CANARY_RCPT_505",
                timestamp_ms=3000,
            )
        )

        exported = rec.export_redacted()
        self.assertEqual(len(exported), 3)
        for row in exported:
            self.assertEqual(frozenset(row.keys()), EXPORTED_TRACE_KEYS)
            self.assertTrue(str(row["step_id"]).startswith("redacted:"))
            self.assertTrue(str(row["session_id"]).startswith("redacted:"))
            self.assertTrue(str(row["task_id"]).startswith("redacted:"))

        # Same session correlates within an export; different sessions stay distinct.
        self.assertEqual(exported[0]["session_id"], exported[1]["session_id"])
        self.assertNotEqual(exported[0]["session_id"], exported[2]["session_id"])
        self.assertIsNone(exported[1]["receipt_id"])
        self.assertTrue(str(exported[0]["receipt_id"]).startswith("redacted:"))

        # Zero canary substrings may appear anywhere in serialized export output.
        serialized = json.dumps(exported)
        for canary in (
            "CANARY",
            "STEP_101",
            "SESS_202",
            "TASK_303",
            "RCPT_404",
            "SESS_999",
            "RCPT_505",
        ):
            self.assertNotIn(canary, serialized)

        # Filtering by since_ms is inclusive and rejects invalid bounds.
        filtered = rec.export_redacted(since_ms=2000)
        self.assertEqual([row["timestamp_ms"] for row in filtered], [2000, 3000])
        with self.assertRaises(ValueError):
            rec.export_redacted(since_ms=-1)
        with self.assertRaises(TypeError):
            rec.export_redacted(since_ms=cast(Any, True))

        # Mutating returned dicts does not mutate internal state.
        exported[0]["reason_code"] = "tampered"
        fresh = rec.export_redacted()
        self.assertEqual(fresh[0]["reason_code"], "ok")

    def test_retention_and_deletion_controls(self) -> None:
        rec = FlightRecorder()
        rec.record(_make_trace(step_id="s1", session_id="alpha", timestamp_ms=100))
        rec.record(_make_trace(step_id="s2", session_id="beta", timestamp_ms=200))
        rec.record(_make_trace(step_id="s3", session_id="alpha", timestamp_ms=300))
        rec.record(_make_trace(step_id="s4", session_id="gamma", timestamp_ms=400))

        # prune_before removes strictly timestamp_ms < cutoff_ms.
        self.assertEqual(rec.prune_before(200), 1)
        self.assertEqual([r["timestamp_ms"] for r in rec.export_redacted()], [200, 300, 400])
        self.assertEqual(rec.prune_before(200), 0)
        with self.assertRaises(ValueError):
            rec.prune_before(-5)

        # delete_session removes only the targeted session.
        self.assertEqual(rec.delete_session("alpha"), 1)
        self.assertEqual([r["timestamp_ms"] for r in rec.export_redacted()], [200, 400])
        self.assertEqual(rec.delete_session("missing"), 0)
        with self.assertRaises(ValueError):
            rec.delete_session("   ")
        with self.assertRaises(TypeError):
            rec.delete_session(cast(Any, None))

        # clear() empties the ring and rotates the export salt.
        before_clear = rec.export_redacted()
        beta_token_before = before_clear[0]["session_id"]
        self.assertEqual(rec.clear(), 2)
        self.assertEqual(len(rec), 0)
        self.assertEqual(rec.clear(), 0)

        rec.record(_make_trace(step_id="s5", session_id="beta", timestamp_ms=500))
        beta_token_after = rec.export_redacted()[0]["session_id"]
        self.assertNotEqual(beta_token_before, beta_token_after)


if __name__ == "__main__":
    unittest.main()
