"""Unit tests for loopback HTTP transport, supervised llama launcher, and lookup URL guard."""

from __future__ import annotations

import hashlib
import pathlib
import tempfile
import unittest
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from kaya.brain.client import InferenceProtocolError, InferenceSecurityError
from kaya.brain.server_manager import ModelProfileKind, build_llama_server_args
from kaya.config import ArtifactEntry, BinaryManifest, KayaSettings
from kaya.inference_adapter import (
    HttpxLoopbackTransport,
    LookupPolicyError,
    SupervisedLlamaLauncher,
    redact_launch_args,
    validate_public_lookup_url,
)
from kaya.supervisor import BoundedChildSupervisor, ChildHandle


@dataclass(frozen=True)
class _FakeResponse:
    status_code: int
    body: bytes
    headers: Mapping[str, str]


class _FakeHttpSession:
    def __init__(self, response: _FakeResponse) -> None:
        self.response = response
        self.calls: list[tuple[str, str, Mapping[str, str]]] = []
        self.closed = False

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        content: bytes | None = None,
        timeout: float = 10.0,
    ) -> _FakeResponse:
        _ = (content, timeout)
        self.calls.append((method, url, dict(headers)))
        return self.response

    def close(self) -> None:
        self.closed = True


class _FakeChild:
    def __init__(self, pid: int = 5000) -> None:
        self._pid = pid
        self._rc: int | None = None
        self.closed = False

    @property
    def pid(self) -> int:
        return self._pid

    def poll(self) -> int | None:
        return self._rc

    def terminate(self) -> None:
        self._rc = 0

    def close(self) -> None:
        self.closed = True


class _FakeProcessBackend:
    def __init__(self) -> None:
        self.spawned: list[tuple[str, ...]] = []

    def spawn(
        self,
        args: Sequence[str],
        *,
        memory_limit_bytes: int | None = None,
    ) -> ChildHandle:
        _ = memory_limit_bytes
        self.spawned.append(tuple(args))
        return _FakeChild(pid=5000 + len(self.spawned))


class InferenceAdapterTests(unittest.TestCase):
    def test_loopback_transport_enforces_host_auth_no_redirects_and_size_cap(self) -> None:
        session = _FakeHttpSession(
            _FakeResponse(status_code=200, body=b'{"ok":true}', headers={"content-type": "application/json"})
        )
        transport = HttpxLoopbackTransport(
            host="127.0.0.1",
            port=8081,
            api_key="tok-123",
            session=session,
        )
        res = transport.get_json(
            "/props",
            headers={"Authorization": "Bearer tok-123", "Host": "127.0.0.1:8081"},
            timeout_s=5.0,
        )
        self.assertEqual(res, {"ok": True})
        self.assertEqual(session.calls[0][1], "http://127.0.0.1:8081/props")

        # Rejects wrong Authorization header, relative path, non-loopback host
        with self.assertRaises(InferenceSecurityError):
            transport.get_json(
                "/props",
                headers={"Authorization": "Bearer wrong", "Host": "127.0.0.1:8081"},
                timeout_s=5.0,
            )
        with self.assertRaises(InferenceSecurityError):
            transport.get_json(
                "props",
                headers={"Authorization": "Bearer tok-123", "Host": "127.0.0.1:8081"},
                timeout_s=5.0,
            )
        with self.assertRaises(InferenceSecurityError):
            HttpxLoopbackTransport(host="0.0.0.0", port=8081, api_key="tok-123", session=session)
        # I7: Case-insensitive Origin and Host header enforcement
        with self.assertRaises(InferenceSecurityError):
            transport.get_json(
                "/props",
                headers={"authorization": "Bearer tok-123", "origin": "https://evil.example"},
                timeout_s=5.0,
            )
        with self.assertRaises(InferenceSecurityError):
            transport.get_json(
                "/props",
                headers={"authorization": "Bearer tok-123", "host": "evil.example:8081"},
                timeout_s=5.0,
            )

        # Rejects 302 redirect and oversized body
        redir_t = HttpxLoopbackTransport(
            host="127.0.0.1",
            port=8081,
            api_key="tok-123",
            session=_FakeHttpSession(_FakeResponse(302, b"{}", {"location": "http://evil"})),
        )
        with self.assertRaises(InferenceSecurityError):
            redir_t.get_json(
                "/props",
                headers={"Authorization": "Bearer tok-123", "Host": "127.0.0.1:8081"},
                timeout_s=5.0,
            )

        big_t = HttpxLoopbackTransport(
            host="127.0.0.1",
            port=8081,
            api_key="tok-123",
            session=_FakeHttpSession(_FakeResponse(200, b"x" * 256, {})),
            max_response_bytes=64,
        )
        with self.assertRaises(InferenceProtocolError):
            big_t.get_json(
                "/props",
                headers={"Authorization": "Bearer tok-123", "Host": "127.0.0.1:8081"},
                timeout_s=5.0,
            )
        # Minor 4: Streaming byte-cap helper aborts before buffering unbounded chunks
        from kaya.inference_adapter import read_bounded_chunks

        self.assertEqual(read_bounded_chunks([b"ab", b"cd"], max_bytes=4), b"abcd")
        with self.assertRaises(InferenceProtocolError):
            read_bounded_chunks([b"1234", b"5678"], max_bytes=6)
        transport.close()
        self.assertTrue(session.closed)

    def test_supervised_launcher_verifies_manifest_and_redacts_api_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            cpu_exe = root / "bin" / "cpu" / "llama-server.exe"
            cpu_exe.parent.mkdir(parents=True)
            payload = b"fake-llama-cpu-binary"
            cpu_exe.write_bytes(payload)
            digest = hashlib.sha256(payload).hexdigest()

            weight = root / "weights" / "Qwen3.5-0.8B-Q4_K_M.gguf"
            weight.parent.mkdir(parents=True)
            w_payload = b"fake-0.8b-weights"
            weight.write_bytes(w_payload)
            w_digest = hashlib.sha256(w_payload).hexdigest()

            manifest = BinaryManifest(
                schema_version=1,
                artifact_root=str(root),
                llama_cpp_build="b13721",
                cpu_dir_cuda_dll_count=0,
                cpu_dir_cuda_dlls=(),
                artifacts=(
                    ArtifactEntry(
                        path="bin/cpu/llama-server.exe",
                        expected_bytes=len(payload),
                        expected_sha256=digest,
                    ),
                    ArtifactEntry(
                        path="weights/Qwen3.5-0.8B-Q4_K_M.gguf",
                        expected_bytes=len(w_payload),
                        expected_sha256=w_digest,
                    ),
                ),
            )
            settings = KayaSettings.from_manifest(manifest)
            spec = build_llama_server_args(
                settings=settings,
                manifest=manifest,
                profile=ModelProfileKind.BATTERY_0_8B_CPU,
                port=8082,
                api_key="super-secret-bearer",
            )
            redacted = redact_launch_args(spec.args)
            self.assertNotIn("super-secret-bearer", redacted)
            self.assertIn("<REDACTED>", redacted)

            backend = _FakeProcessBackend()
            sup = BoundedChildSupervisor(backend)
            launcher = SupervisedLlamaLauncher(supervisor=sup, manifest=manifest, root_dir=root)
            gen = launcher.start(spec)
            self.assertEqual(gen, 1)
            self.assertTrue(launcher.is_running())
            self.assertEqual(len(backend.spawned), 1)
            self.assertTrue(launcher.stop())

            # Injecting a CUDA DLL into bin/cpu/ fails closed before spawn!
            (root / "bin" / "cpu" / "ggml-cuda.dll").write_bytes(b"bad")
            with self.assertRaises(InferenceSecurityError):
                launcher.start(spec)
            self.assertEqual(len(backend.spawned), 1)

    def test_validate_public_lookup_url_blocks_ssrf_and_non_https(self) -> None:
        self.assertEqual(
            validate_public_lookup_url("https://docs.python.org/3/library/"),
            "https://docs.python.org/3/library/",
        )
        for bad in (
            "http://example.org/",
            "file:///C:/Windows/win.ini",
            "https://127.0.0.1/admin",
            "https://localhost/secret",
            "https://169.254.169.254/latest/meta-data/",
            "https://10.0.0.1/internal",
            "https://[::1]/loopback",
            "https://user:pass@example.org/",
            "https://example.org:8443/nonstandard",
            "https://127.1/shorthand-loopback",
            "https://0177.0.0.1/octal-loopback",
            "https://localhost./trailing-dot",
            "https://example.org:99999/bad-port",
        ):
            with self.assertRaises(LookupPolicyError, msg=f"should reject {bad}"):
                validate_public_lookup_url(bad)
