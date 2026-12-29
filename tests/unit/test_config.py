"""Synthetic offline unit tests for kaya.config (AC-32, AC-39, Layer 7).

NEVER reads D:\\Models\\AutoControl; all file verification tests run exclusively
against tiny synthetic files inside tempfile.TemporaryDirectory.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import sys
import tempfile
import unittest
from dataclasses import FrozenInstanceError
from typing import Any, cast
from unittest import mock

from kaya.config import (
    DEFAULT_ARTIFACT_ROOT,
    DEFAULT_HEARTBEAT_INTERVAL_MS,
    DEFAULT_HEARTBEAT_LEASE_MS,
    DEFAULT_LOOPBACK_HOST,
    DEFAULT_MAX_STEP_TRACES,
    MANIFEST_SCHEMA_VERSION,
    STREAM_CHUNK_BYTES,
    ArtifactCheckResult,
    ArtifactEntry,
    BinaryManifest,
    KayaSettings,
    ManifestVerificationReport,
    load_binary_manifest,
    verify_manifest_files,
)

VALID_SHA256 = hashlib.sha256(b"kaya-synthetic").hexdigest()


def _write_synthetic_file(root: pathlib.Path, rel_path: str, payload: bytes) -> ArtifactEntry:
    target = root.joinpath(*rel_path.split("/"))
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)
    return ArtifactEntry(
        path=rel_path,
        expected_bytes=len(payload),
        expected_sha256=hashlib.sha256(payload).hexdigest(),
    )


def _make_manifest(
    artifacts: tuple[ArtifactEntry, ...],
    *,
    artifact_root: str = r"D:\Synthetic\Root",
) -> BinaryManifest:
    return BinaryManifest(
        schema_version=MANIFEST_SCHEMA_VERSION,
        artifact_root=artifact_root,
        llama_cpp_build="b13721",
        cpu_dir_cuda_dll_count=0,
        cpu_dir_cuda_dlls=(),
        artifacts=artifacts,
    )


class ArtifactEntryTests(unittest.TestCase):
    def test_valid_entry_is_frozen(self) -> None:
        entry = ArtifactEntry(
            path="bin/cpu/llama-server.exe",
            expected_bytes=128,
            expected_sha256=VALID_SHA256,
        )
        self.assertEqual(entry.path, "bin/cpu/llama-server.exe")
        self.assertEqual(entry.expected_bytes, 128)
        self.assertEqual(entry.expected_sha256, VALID_SHA256)
        with self.assertRaises(FrozenInstanceError):
            cast(Any, entry).expected_bytes = 256

    def test_rejects_traversal_absolute_unc_aliasing_backslashes_and_surrogates(self) -> None:
        bad_paths = (
            "",
            "   ",
            "..",
            "../secret.bin",
            "bin/../etc/passwd",
            r"bin\..\secret.bin",
            r"bin\cpu\ggml.dll",
            "./bin/cpu/a.dll",
            "bin/./cpu/a.dll",
            "/etc/passwd",
            r"\Windows\System32\cmd.exe",
            r"C:\Models\llama.exe",
            "C:/Models/llama.exe",
            "C:relative.bin",
            r"\\server\share\file.dll",
            "//server/share/file.dll",
            r"\\?\C:\Windows\cmd.exe",
            "bin/cpu/file.dll:ads",
            "bin//cpu/file.dll",
            "bin/cpu/",
            "bin/cpu/file.dll\x00",
            "bin/cpu/file.dll\n",
            # Windows CreateFile trailing dot/space path aliasing bypass attempts (P0 #2)
            "bin/cpu/ggml-cuda.dll.",
            "bin/cpu/ggml-cuda.dll ",
            "bin/cpu./ggml-cuda.dll",
            "bin/cpu /ggml-cuda.dll",
            "bin/ cpu/ggml.dll",
            "bin/cpu/ ggml.dll",
            "bin/cpu/ggml.dll...",
            # Lone surrogates, illegal chars, and DOS reserved names
            "bin/cpu/ggml\ud800.dll",
            "bin/cpu/ggml\udfff.dll",
            "bin/cpu/bad<name>.dll",
            "bin/cpu/nul.dll",
            "bin/cpu/CON",
        )
        for bad in bad_paths:
            with self.subTest(path=bad), self.assertRaises(ValueError):
                ArtifactEntry(
                    path=bad,
                    expected_bytes=16,
                    expected_sha256=VALID_SHA256,
                )

    def test_rejects_invalid_sha256_and_non_positive_bytes(self) -> None:
        bad_hashes = (
            "",
            "a" * 63,
            "a" * 65,
            VALID_SHA256.upper(),
            "g" * 64,
            f"{VALID_SHA256}\n",
            f" {VALID_SHA256}",
        )
        for bad_hash in bad_hashes:
            with self.subTest(sha256=bad_hash), self.assertRaises(ValueError):
                ArtifactEntry(
                    path="bin/cpu/ggml.dll",
                    expected_bytes=16,
                    expected_sha256=bad_hash,
                )

        for bad_bytes in (0, -1, -1024):
            with self.subTest(expected_bytes=bad_bytes), self.assertRaises(ValueError):
                ArtifactEntry(
                    path="bin/cpu/ggml.dll",
                    expected_bytes=bad_bytes,
                    expected_sha256=VALID_SHA256,
                )

        for wrong_type in (True, False, "16", 16.0):
            with self.subTest(expected_bytes=wrong_type), self.assertRaises(TypeError):
                ArtifactEntry(
                    path="bin/cpu/ggml.dll",
                    expected_bytes=cast(Any, wrong_type),
                    expected_sha256=VALID_SHA256,
                )


class BinaryManifestTests(unittest.TestCase):
    def test_loads_repo_binary_manifest_successfully(self) -> None:
        manifest = load_binary_manifest()
        self.assertEqual(manifest.schema_version, 1)
        self.assertEqual(manifest.artifact_root, DEFAULT_ARTIFACT_ROOT)
        self.assertEqual(manifest.llama_cpp_build, "b13721")
        self.assertEqual(manifest.cpu_dir_cuda_dll_count, 0)
        self.assertEqual(manifest.cpu_dir_cuda_dlls, ())
        self.assertGreaterEqual(len(manifest.artifacts), 1)
        paths = {entry.path for entry in manifest.artifacts}
        self.assertIn("bin/cuda/ggml-cuda.dll", paths)
        self.assertIn("bin/cpu/llama-server.exe", paths)

    def test_rejects_invalid_manifest_invariants_and_roots(self) -> None:
        valid_entry = ArtifactEntry("bin/cpu/ggml.dll", 12, VALID_SHA256)

        with self.assertRaises(ValueError):
            BinaryManifest(
                schema_version=2,
                artifact_root=r"D:\Synthetic",
                llama_cpp_build="b13721",
                cpu_dir_cuda_dll_count=0,
                cpu_dir_cuda_dlls=(),
                artifacts=(valid_entry,),
            )

        with self.assertRaises(TypeError):
            BinaryManifest(
                schema_version=cast(Any, True),
                artifact_root=r"D:\Synthetic",
                llama_cpp_build="b13721",
                cpu_dir_cuda_dll_count=0,
                cpu_dir_cuda_dlls=(),
                artifacts=(valid_entry,),
            )

        with self.assertRaises(TypeError):
            BinaryManifest(
                schema_version=1,
                artifact_root=r"D:\Synthetic",
                llama_cpp_build="b13721",
                cpu_dir_cuda_dll_count=cast(Any, False),
                cpu_dir_cuda_dlls=(),
                artifacts=(valid_entry,),
            )

        with self.assertRaises(ValueError):
            BinaryManifest(
                schema_version=1,
                artifact_root=r"D:\Synthetic",
                llama_cpp_build="b13721",
                cpu_dir_cuda_dll_count=1,
                cpu_dir_cuda_dlls=(),
                artifacts=(valid_entry,),
            )

        with self.assertRaises(ValueError):
            BinaryManifest(
                schema_version=1,
                artifact_root=r"D:\Synthetic",
                llama_cpp_build="b13721",
                cpu_dir_cuda_dll_count=0,
                cpu_dir_cuda_dlls=("ggml-cuda.dll",),
                artifacts=(valid_entry,),
            )

        with self.assertRaises(ValueError):
            BinaryManifest(
                schema_version=1,
                artifact_root=r"D:\Synthetic",
                llama_cpp_build="b13721",
                cpu_dir_cuda_dll_count=0,
                cpu_dir_cuda_dlls=(),
                artifacts=(),
            )

        bad_roots = (
            r"D:\Synthetic\..\Escape",
            "C:relative",
            r"\drive_root_relative",
            "relative/path",
            r" D:\Synthetic",
            r"D:\Synthetic.",
            "D:\\Synthetic\\\ud800",
        )
        for bad_root in bad_roots:
            with self.subTest(artifact_root=bad_root), self.assertRaises(ValueError):
                _make_manifest((valid_entry,), artifact_root=bad_root)

        for leaked_name in (
            "bin/cpu/ggml-cuda.dll",
            "bin/cpu/cudart64_12.dll",
            "bin/cpu/cublas64_12.dll",
            "bin/cpu/sub/CUBLASLT64_12.DLL",
        ):
            with self.subTest(leaked_name=leaked_name), self.assertRaises(ValueError):
                _make_manifest((ArtifactEntry(leaked_name, 12, VALID_SHA256),))

        with self.assertRaises(ValueError):
            _make_manifest(
                (
                    ArtifactEntry("bin/cpu/ggml.dll", 12, VALID_SHA256),
                    ArtifactEntry("bin/cpu/GGML.DLL", 12, VALID_SHA256),
                )
            )

    def test_load_binary_manifest_rejects_bad_json_nan_and_cli_probe(self) -> None:
        base_doc: dict[str, Any] = {
            "schema_version": 1,
            "artifact_root": r"D:\Synthetic",
            "llama_cpp_build": "b13721",
            "cpu_dir_cuda_dll_count": 0,
            "cpu_dir_cuda_dlls": [],
            "artifacts": [
                {
                    "path": "bin/cpu/ggml.dll",
                    "bytes": 16,
                    "sha256": VALID_SHA256,
                }
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)

            # Non-object JSON root rejected with TypeError.
            list_json = tmp_path / "list.json"
            list_json.write_text("[]", encoding="utf-8")
            with self.assertRaises(TypeError):
                load_binary_manifest(list_json)

            # Duplicate JSON key rejected.
            dup_json = tmp_path / "dup.json"
            dup_json.write_text(
                '{"schema_version": 1, "schema_version": 1}',
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                load_binary_manifest(dup_json)

            # Non-standard JSON constants (NaN / Infinity / -Infinity) rejected (P2 #8).
            for constant in ("NaN", "Infinity", "-Infinity"):
                bad_const = tmp_path / f"const_{constant}.json"
                raw = json.dumps(base_doc)[:-1] + f', "cli_probe": {constant}}}'
                bad_const.write_text(raw, encoding="utf-8")
                with self.subTest(constant=constant), self.assertRaises(ValueError):
                    load_binary_manifest(bad_const)

            # Malformed cli_probe payloads rejected (P2 #8).
            bad_probes: tuple[tuple[object, type[Exception]], ...] = (
                ("not-a-dict", TypeError),
                ([], TypeError),
                ({}, ValueError),
                ({"gpu": {"returncode": 0, "present": [], "absent": []}}, ValueError),
                ({"cpu": "bad"}, TypeError),
                ({"cpu": {"returncode": 0, "present": []}}, ValueError),
                ({"cpu": {"returncode": True, "present": [], "absent": []}}, TypeError),
                ({"cpu": {"returncode": 0, "present": "--host", "absent": []}}, TypeError),
                ({"cpu": {"returncode": 0, "present": [""], "absent": []}}, ValueError),
            )
            for idx, (probe_val, exc_type) in enumerate(bad_probes):
                probe_path = tmp_path / f"probe_{idx}.json"
                doc = dict(base_doc, cli_probe=probe_val)
                probe_path.write_text(json.dumps(doc), encoding="utf-8")
                with self.subTest(cli_probe=probe_val), self.assertRaises(exc_type):
                    load_binary_manifest(probe_path)

            # CUDA DLL declared inside bin/cpu/ rejected.
            cuda_in_cpu = tmp_path / "cuda_in_cpu.json"
            cuda_in_cpu.write_text(
                json.dumps(
                    dict(
                        base_doc,
                        artifacts=[
                            {
                                "path": "bin/cpu/cudart64_12.dll",
                                "bytes": 16,
                                "sha256": VALID_SHA256,
                            }
                        ],
                    )
                ),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                load_binary_manifest(cuda_in_cpu)

            # Non-zero cpu_dir_cuda_dll_count rejected.
            nonzero_count = tmp_path / "nonzero.json"
            nonzero_count.write_text(
                json.dumps(
                    dict(
                        base_doc,
                        cpu_dir_cuda_dll_count=1,
                        cpu_dir_cuda_dlls=["ggml-cuda.dll"],
                    )
                ),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                load_binary_manifest(nonzero_count)

            # Wrong schema_version rejected.
            bad_schema = tmp_path / "bad_schema.json"
            bad_schema.write_text(
                json.dumps(dict(base_doc, schema_version=99)),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                load_binary_manifest(bad_schema)


class KayaSettingsTests(unittest.TestCase):
    def test_defaults_and_derived_paths_are_immutable(self) -> None:
        settings = KayaSettings()
        self.assertEqual(settings.artifact_root, pathlib.Path(DEFAULT_ARTIFACT_ROOT))
        self.assertEqual(settings.loopback_host, DEFAULT_LOOPBACK_HOST)
        self.assertEqual(settings.heartbeat_interval_ms, DEFAULT_HEARTBEAT_INTERVAL_MS)
        self.assertEqual(settings.heartbeat_lease_ms, DEFAULT_HEARTBEAT_LEASE_MS)
        self.assertEqual(settings.max_step_traces, DEFAULT_MAX_STEP_TRACES)
        self.assertFalse(settings.allow_auto_disk_flush)

        self.assertEqual(settings.cuda_bin_dir, settings.artifact_root / "bin" / "cuda")
        self.assertEqual(settings.cpu_bin_dir, settings.artifact_root / "bin" / "cpu")
        self.assertEqual(settings.weights_dir, settings.artifact_root / "weights")
        self.assertEqual(settings.stt_weights_dir, settings.artifact_root / "weights" / "stt")
        self.assertEqual(
            settings.cuda_server_exe,
            settings.artifact_root / "bin" / "cuda" / "llama-server.exe",
        )
        self.assertEqual(
            settings.cpu_server_exe,
            settings.artifact_root / "bin" / "cpu" / "llama-server.exe",
        )

        with self.assertRaises(FrozenInstanceError):
            cast(Any, settings).loopback_host = "0.0.0.0"

    def test_from_manifest_derives_root(self) -> None:
        manifest = _make_manifest(
            (ArtifactEntry("bin/cpu/ggml.dll", 10, VALID_SHA256),),
            artifact_root=r"D:\Custom\KayaRoot",
        )
        settings = KayaSettings.from_manifest(manifest)
        self.assertEqual(settings.artifact_root, pathlib.Path(r"D:\Custom\KayaRoot"))
        self.assertEqual(settings.cpu_bin_dir, pathlib.Path(r"D:\Custom\KayaRoot\bin\cpu"))

    def test_rejects_non_loopback_hosts(self) -> None:
        bad_hosts = (
            "0.0.0.0",
            "::",
            "::1",
            "localhost",
            "192.168.1.10",
            "10.0.0.1",
            "127.0.0.2",
            "127.1",
            "127.0.0.1:8080",
            " 127.0.0.1",
            "127.0.0.1 ",
            "",
        )
        for host in bad_hosts:
            with self.subTest(loopback_host=host), self.assertRaises(ValueError):
                KayaSettings(loopback_host=host)

    def test_rejects_auto_disk_flush_invalid_bounds_and_hardened_paths(self) -> None:
        with self.assertRaises(ValueError):
            KayaSettings(allow_auto_disk_flush=True)

        with self.assertRaises(TypeError):
            KayaSettings(allow_auto_disk_flush=cast(Any, 0))

        with self.assertRaises(ValueError):
            KayaSettings(heartbeat_interval_ms=300, heartbeat_lease_ms=300)

        with self.assertRaises(ValueError):
            KayaSettings(heartbeat_interval_ms=300, heartbeat_lease_ms=100)

        with self.assertRaises(TypeError):
            KayaSettings(heartbeat_interval_ms=cast(Any, True))

        with self.assertRaises(ValueError):
            KayaSettings(max_step_traces=0)

        with self.assertRaises(ValueError):
            KayaSettings(max_step_traces=4097)

        # P2 #8 path hardening for artifact_root and manifest_path.
        bad_artifact_roots = (
            pathlib.Path("C:relative"),
            pathlib.Path(r"\drive_root_relative"),
            pathlib.Path("relative/root"),
            pathlib.Path(r"D:\Models\..\Escape"),
            pathlib.Path(r" D:\Models\AutoControl"),
            pathlib.Path(r"D:\Models\AutoControl "),
            pathlib.Path(r"D:\Models\AutoControl."),
            pathlib.Path("D:\\Models\\\ud800"),
        )
        for bad_root in bad_artifact_roots:
            with self.subTest(artifact_root=bad_root), self.assertRaises(ValueError):
                KayaSettings(artifact_root=bad_root)

        bad_manifest_paths = (
            pathlib.Path("spec/../binary_manifest.json"),
            pathlib.Path("C:spec/binary_manifest.json"),
            pathlib.Path(" spec/binary_manifest.json"),
            pathlib.Path("spec/binary_manifest.json "),
            pathlib.Path("spec/binary_manifest.json."),
            pathlib.Path("spec/bad\ud800.json"),
        )
        for bad_manifest in bad_manifest_paths:
            with self.subTest(manifest_path=bad_manifest), self.assertRaises(ValueError):
                KayaSettings(manifest_path=bad_manifest)


class VerifyManifestFilesTests(unittest.TestCase):
    def test_valid_manifest_including_multichunk_streaming(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            large_payload = b"KAYA_STREAM_CHUNK_" * ((STREAM_CHUNK_BYTES // 18) + 200)
            self.assertGreater(len(large_payload), STREAM_CHUNK_BYTES)

            e_cpu = _write_synthetic_file(root, "bin/cpu/llama-server.exe", b"cpu-server-bin")
            e_cpu_dll = _write_synthetic_file(root, "bin/cpu/ggml-base.dll", b"cpu-ggml-base")
            e_cuda = _write_synthetic_file(root, "bin/cuda/ggml-cuda.dll", large_payload)
            e_weight = _write_synthetic_file(root, "weights/model.gguf", b"synthetic-gguf-hdr")

            manifest = _make_manifest((e_cpu, e_cpu_dll, e_cuda, e_weight))
            report = verify_manifest_files(manifest, root_dir=root)

            self.assertTrue(report.ok)
            self.assertEqual(report.cpu_cuda_dlls_found, ())
            self.assertEqual(len(report.results), 4)
            for entry, result in zip(manifest.artifacts, report.results, strict=True):
                self.assertTrue(result.ok)
                self.assertEqual(result.reason, "ok")
                self.assertEqual(result.path, entry.path)
                self.assertEqual(result.actual_bytes, entry.expected_bytes)
                self.assertEqual(result.actual_sha256, entry.expected_sha256)

    def test_detects_hash_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            entry = _write_synthetic_file(root, "bin/cpu/ggml.dll", b"abcdef0123456789")
            (root / "bin" / "cpu" / "ggml.dll").write_bytes(b"Xbcdef0123456789")

            report = verify_manifest_files(_make_manifest((entry,)), root_dir=root)
            self.assertFalse(report.ok)
            self.assertEqual(len(report.results), 1)
            res = report.results[0]
            self.assertFalse(res.ok)
            self.assertEqual(res.reason, "sha256_mismatch")
            self.assertEqual(res.actual_bytes, 16)
            self.assertNotEqual(res.actual_sha256, entry.expected_sha256)

    def test_detects_size_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            entry = _write_synthetic_file(root, "weights/tokens.txt", b"short")
            (root / "weights" / "tokens.txt").write_bytes(b"much-longer-payload")

            report = verify_manifest_files(_make_manifest((entry,)), root_dir=root)
            self.assertFalse(report.ok)
            res = report.results[0]
            self.assertFalse(res.ok)
            self.assertEqual(res.reason, "size_mismatch")
            self.assertEqual(res.actual_bytes, len(b"much-longer-payload"))

    def test_detects_missing_file_and_missing_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            present = _write_synthetic_file(root, "bin/cpu/ggml.dll", b"present")
            missing = ArtifactEntry("weights/missing.gguf", 42, VALID_SHA256)

            report = verify_manifest_files(_make_manifest((present, missing)), root_dir=root)
            self.assertFalse(report.ok)
            self.assertTrue(report.results[0].ok)
            self.assertFalse(report.results[1].ok)
            self.assertEqual(report.results[1].reason, "missing_file")
            self.assertIsNone(report.results[1].actual_bytes)
            self.assertIsNone(report.results[1].actual_sha256)

            missing_root_report = verify_manifest_files(
                _make_manifest((present,)),
                root_dir=root / "does_not_exist",
            )
            self.assertFalse(missing_root_report.ok)
            self.assertEqual(missing_root_report.results[0].reason, "missing_file")

    def test_detects_cuda_dll_leakage_in_bin_cpu(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            e_cpu = _write_synthetic_file(root, "bin/cpu/llama-server.exe", b"cpu-exe")
            (root / "bin" / "cpu" / "ggml-cuda.dll").write_bytes(b"leaked")
            (root / "bin" / "cpu" / "cublas64_12.dll").write_bytes(b"leaked")
            (root / "bin" / "cpu" / "CUDART64_12.DLL").write_bytes(b"leaked")
            nested = root / "bin" / "cpu" / "sub"
            nested.mkdir(parents=True, exist_ok=True)
            (nested / "cublasLt64_12.dll").write_bytes(b"leaked")

            report = verify_manifest_files(_make_manifest((e_cpu,)), root_dir=root)
            self.assertFalse(report.ok)
            self.assertTrue(report.results[0].ok)
            self.assertEqual(
                report.cpu_cuda_dlls_found,
                (
                    "bin/cpu/CUDART64_12.DLL",
                    "bin/cpu/cublas64_12.dll",
                    "bin/cpu/ggml-cuda.dll",
                    "bin/cpu/sub/cublasLt64_12.dll",
                ),
            )

    def test_rejects_real_ntfs_junctions_on_windows_inside_tempdir(self) -> None:
        if sys.platform != "win32":
            self.skipTest("Real NTFS junction test requires Windows")
        import _winapi

        # Case 1: Intra-root NTFS junction root/bin/cpu -> root/bin/cuda (P0 #2)
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            cuda_dir = root / "bin" / "cuda"
            cuda_dir.mkdir(parents=True, exist_ok=True)
            payload = b"cpu-or-cuda-bin"
            (cuda_dir / "llama-server.exe").write_bytes(payload)
            cpu_junction = root / "bin" / "cpu"
            _winapi.CreateJunction(str(cuda_dir), str(cpu_junction))
            try:
                entry = ArtifactEntry(
                    path="bin/cpu/llama-server.exe",
                    expected_bytes=len(payload),
                    expected_sha256=hashlib.sha256(payload).hexdigest(),
                )
                report = verify_manifest_files(_make_manifest((entry,)), root_dir=root)
                self.assertFalse(report.ok)
                self.assertEqual(report.results[0].reason, "symlink_rejected")
                self.assertIn("bin/cpu:link_rejected", report.cpu_cuda_dlls_found)
            finally:
                cpu_junction.rmdir()

        # Case 2: Outside NTFS junction root/bin/cpu -> outside_dir
        with (
            tempfile.TemporaryDirectory() as tmp_root,
            tempfile.TemporaryDirectory() as tmp_outside,
        ):
            root = pathlib.Path(tmp_root)
            outside = pathlib.Path(tmp_outside)
            (outside / "ggml-base.dll").write_bytes(b"outside-payload")
            e_weight = _write_synthetic_file(root, "weights/model.gguf", b"valid-weight")
            (root / "bin").mkdir(parents=True, exist_ok=True)
            cpu_junction = root / "bin" / "cpu"
            _winapi.CreateJunction(str(outside), str(cpu_junction))
            try:
                report = verify_manifest_files(_make_manifest((e_weight,)), root_dir=root)
                self.assertFalse(report.ok)
                self.assertTrue(report.results[0].ok)
                self.assertEqual(report.cpu_cuda_dlls_found, ("bin/cpu:link_rejected",))
            finally:
                cpu_junction.rmdir()

        # Case 3: Nested NTFS junction root/bin/cpu/sub -> root/bin/cuda hiding CUDA DLL
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            e_cpu = _write_synthetic_file(root, "bin/cpu/ggml.dll", b"clean-cpu")
            cuda_dir = root / "bin" / "cuda"
            cuda_dir.mkdir(parents=True, exist_ok=True)
            (cuda_dir / "ggml-cuda.dll").write_bytes(b"hidden-cuda")
            nested_junction = root / "bin" / "cpu" / "sub"
            _winapi.CreateJunction(str(cuda_dir), str(nested_junction))
            try:
                report = verify_manifest_files(_make_manifest((e_cpu,)), root_dir=root)
                self.assertFalse(report.ok)
                self.assertTrue(report.results[0].ok)
                self.assertEqual(report.cpu_cuda_dlls_found, ("bin/cpu/sub:link_rejected",))
            finally:
                nested_junction.rmdir()

    def test_simulated_links_scan_oserror_and_cpu_dir_escape_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            e_cpu = _write_synthetic_file(root, "bin/cpu/ggml.dll", b"clean-cpu")
            nested_file = root / "bin" / "cpu" / "sub" / "extra.dll"
            nested_file.parent.mkdir(parents=True, exist_ok=True)
            nested_file.write_bytes(b"nested")
            manifest = _make_manifest((e_cpu,))

            # Simulated nested symlink inside bin/cpu/ fails closed.
            orig_is_symlink = pathlib.Path.is_symlink

            def _fake_nested_symlink(path_self: pathlib.Path) -> bool:
                if path_self == nested_file.parent:
                    return True
                return orig_is_symlink(path_self)

            with mock.patch.object(pathlib.Path, "is_symlink", _fake_nested_symlink):
                report = verify_manifest_files(manifest, root_dir=root)
            self.assertFalse(report.ok)
            self.assertEqual(report.cpu_cuda_dlls_found, ("bin/cpu/sub:link_rejected",))

            # Simulated OSError during bin/cpu/ directory scan fails closed.
            orig_iterdir = pathlib.Path.iterdir

            def _failing_iterdir(path_self: pathlib.Path) -> Any:
                if path_self == root / "bin" / "cpu":
                    raise PermissionError("access denied")
                return orig_iterdir(path_self)

            with mock.patch.object(pathlib.Path, "iterdir", _failing_iterdir):
                report_err = verify_manifest_files(manifest, root_dir=root)
            self.assertFalse(report_err.ok)
            self.assertEqual(report_err.cpu_cuda_dlls_found, ("bin/cpu:scan_error",))

            # Simulated cpu_dir resolving outside resolved_root fails closed.
            orig_resolve = pathlib.Path.resolve

            def _escaping_resolve(path_self: pathlib.Path, strict: bool = False) -> pathlib.Path:
                if path_self == root / "bin" / "cpu":
                    return root.parent / "escaped_outside_cpu"
                return orig_resolve(path_self, strict=strict)

            with mock.patch.object(pathlib.Path, "resolve", _escaping_resolve):
                report_esc = verify_manifest_files(manifest, root_dir=root)
            self.assertFalse(report_esc.ok)
            self.assertEqual(report_esc.cpu_cuda_dlls_found, ("bin/cpu:path_escape",))

    def test_rejects_directory_in_place_of_artifact_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "bin" / "cpu" / "ggml.dll").mkdir(parents=True, exist_ok=True)
            entry = ArtifactEntry("bin/cpu/ggml.dll", 10, VALID_SHA256)

            report = verify_manifest_files(_make_manifest((entry,)), root_dir=root)
            self.assertFalse(report.ok)
            self.assertEqual(report.results[0].reason, "not_a_file")

    def test_report_enforces_fail_closed_invariant(self) -> None:
        failed = ArtifactCheckResult("bin/cpu/ggml.dll", False, "missing_file", None, None)
        passed = ArtifactCheckResult("bin/cpu/ggml.dll", True, "ok", 10, VALID_SHA256)

        with self.assertRaises(ValueError):
            ManifestVerificationReport(ok=True, results=(failed,), cpu_cuda_dlls_found=())

        with self.assertRaises(ValueError):
            ManifestVerificationReport(
                ok=True,
                results=(passed,),
                cpu_cuda_dlls_found=("bin/cpu/ggml-cuda.dll",),
            )


if __name__ == "__main__":
    unittest.main()
