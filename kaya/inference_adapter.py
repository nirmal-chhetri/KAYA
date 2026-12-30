"""Concrete loopback HTTP transport, supervised llama-server launcher, and lookup URL guard.

Lives outside kaya/brain/ so kaya/brain/ remains 100% stdlib-only per test_boundaries.py.
Enforces Layer 7 loopback security (127.0.0.1 only, trust_env=False, follow_redirects=False,
Bearer token verification, response byte ceiling) and mandatory BinaryManifest verification
(including bin/cpu CUDA DLL isolation) before spawning llama-server in a Win32 Job Object.
"""

from __future__ import annotations

import ipaddress
import json
import pathlib
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlsplit

_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$", re.ASCII)
_ALPHA_TLD_RE = re.compile(r"^(?:[a-z]{2,63}|xn--[a-z0-9]{2,59})$", re.ASCII)

from kaya.brain.client import (
    InferenceProtocolError,
    InferenceSecurityError,
    validate_loopback_endpoint,
)
from kaya.brain.server_manager import LaunchSpec
from kaya.config import BinaryManifest, verify_manifest_files
from kaya.supervisor import BoundedChildSupervisor, SupervisorState

MAX_RESPONSE_BYTES: int = 2_097_152  # 2 MiB ceiling on local server JSON replies


class LookupPolicyError(PermissionError):
    """Raised when an opt-in read-only background lookup URL violates SSRF/scheme rules."""


class _HttpResponseProto(Protocol):
    @property
    def status_code(self) -> int: ...

    @property
    def body(self) -> bytes: ...

    @property
    def headers(self) -> Mapping[str, str]: ...


class HttpSessionProtocol(Protocol):
    """Minimal synchronous HTTP client interface (fakeable in -S tests, backed by httpx live)."""

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        content: bytes | None = None,
        timeout: float = 10.0,
    ) -> _HttpResponseProto: ...

    def close(self) -> None: ...


@dataclass(frozen=True, slots=True)
class _RawHttpReply:
    status_code: int
    body: bytes
    headers: Mapping[str, str]


def read_bounded_chunks(chunks: Iterable[bytes], *, max_bytes: int) -> bytes:
    """Assemble streamed response chunks up to max_bytes, aborting immediately on overflow."""
    if type(max_bytes) is not int or max_bytes <= 0:
        raise ValueError("max_bytes must be a positive int")
    buf = bytearray()
    for chunk in chunks:
        if len(buf) + len(chunk) > max_bytes:
            raise InferenceProtocolError(
                f"streamed response exceeded max_response_bytes ({max_bytes})"
            )
        buf.extend(chunk)
    return bytes(buf)


class _HttpxSessionAdapter:
    """Lazy httpx.Client wrapper configured with trust_env=False and follow_redirects=False."""

    def __init__(self, *, max_response_bytes: int = MAX_RESPONSE_BYTES) -> None:
        import httpx

        self._max_response_bytes = max_response_bytes
        self._client = httpx.Client(
            trust_env=False,
            follow_redirects=False,
            http2=False,
        )

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        content: bytes | None = None,
        timeout: float = 10.0,
    ) -> _HttpResponseProto:
        with self._client.stream(
            method,
            url,
            headers=dict(headers),
            content=content,
            timeout=timeout,
        ) as resp:
            status = int(resp.status_code)
            resp_headers = dict(resp.headers)
            body = read_bounded_chunks(
                resp.iter_bytes(), max_bytes=self._max_response_bytes
            )
            return _RawHttpReply(status_code=status, body=body, headers=resp_headers)

    def close(self) -> None:
        self._client.close()


class HttpxLoopbackTransport:
    """Hardened 127.0.0.1 loopback JSON transport implementing InferenceTransport."""

    def __init__(
        self,
        *,
        host: str,
        port: int,
        api_key: str,
        session: HttpSessionProtocol | None = None,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
    ) -> None:
        self._base_url = validate_loopback_endpoint(host, port, api_key)
        self._expected_host = f"{host}:{port}"
        self._expected_auth = f"Bearer {api_key}"
        if type(max_response_bytes) is not int or max_response_bytes <= 0:
            raise ValueError("max_response_bytes must be a positive int")
        self._max_response_bytes = max_response_bytes
        self._session: HttpSessionProtocol | None = session

    def _get_session(self) -> HttpSessionProtocol:
        if self._session is None:
            self._session = _HttpxSessionAdapter(
                max_response_bytes=self._max_response_bytes
            )
        return self._session

    def _validate_request(self, path: str, headers: Mapping[str, str]) -> str:
        if type(path) is not str or not path.startswith("/") or "://" in path or ".." in path:
            raise InferenceSecurityError(f"invalid loopback endpoint path: {path!r}")
        lowered = {k.lower(): v for k, v in headers.items()}
        if lowered.get("authorization") != self._expected_auth:
            raise InferenceSecurityError("missing or mismatched session Bearer Authorization header")
        req_host = lowered.get("host")
        if req_host is not None and req_host != self._expected_host:
            raise InferenceSecurityError(
                f"Host header mismatch: expected {self._expected_host!r}, got {req_host!r}"
            )
        if "origin" in lowered:
            raise InferenceSecurityError("browser Origin header is forbidden on local inference")
        return f"{self._base_url}{path}"

    def _parse_reply(self, reply: _HttpResponseProto) -> Mapping[str, object]:
        if 300 <= reply.status_code < 400:
            raise InferenceSecurityError(
                f"redirects are forbidden on local inference (HTTP {reply.status_code})"
            )
        if reply.status_code != 200:
            raise InferenceProtocolError(f"local inference HTTP error: {reply.status_code}")
        if len(reply.body) > self._max_response_bytes:
            raise InferenceProtocolError(
                f"response size {len(reply.body)} exceeds max_response_bytes "
                f"({self._max_response_bytes})"
            )
        try:
            parsed = json.loads(reply.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise InferenceProtocolError(f"invalid JSON from llama-server: {exc}") from exc
        if not isinstance(parsed, dict):
            raise InferenceProtocolError("llama-server JSON response must be an object")
        return parsed

    def get_json(
        self, path: str, *, headers: Mapping[str, str], timeout_s: float
    ) -> Mapping[str, object]:
        url = self._validate_request(path, headers)
        reply = self._get_session().request("GET", url, headers=headers, timeout=timeout_s)
        return self._parse_reply(reply)

    def post_json(
        self,
        path: str,
        *,
        payload: Mapping[str, object],
        headers: Mapping[str, str],
        timeout_s: float,
    ) -> Mapping[str, object]:
        url = self._validate_request(path, headers)
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        reply = self._get_session().request(
            "POST", url, headers=headers, content=body, timeout=timeout_s
        )
        return self._parse_reply(reply)

    def close(self) -> None:
        if self._session is not None:
            self._session.close()


def redact_launch_args(args: Sequence[str]) -> tuple[str, ...]:
    """Return launch arguments with --api-key value replaced by <REDACTED>."""
    out: list[str] = []
    hide_next = False
    for arg in args:
        if hide_next:
            out.append("<REDACTED>")
            hide_next = False
            continue
        if arg == "--api-key":
            out.append(arg)
            hide_next = True
        elif arg.startswith("--api-key="):
            out.append("--api-key=<REDACTED>")
        else:
            out.append(arg)
    return tuple(out)


class SupervisedLlamaLauncher:
    """Manifest-verified ServerProcessLauncher delegating to BoundedChildSupervisor."""

    def __init__(
        self,
        *,
        supervisor: BoundedChildSupervisor,
        manifest: BinaryManifest,
        root_dir: pathlib.Path | None = None,
    ) -> None:
        if not isinstance(supervisor, BoundedChildSupervisor):
            raise TypeError("supervisor must be a BoundedChildSupervisor")
        if not isinstance(manifest, BinaryManifest):
            raise TypeError("manifest must be a BinaryManifest")
        self._supervisor = supervisor
        self._manifest = manifest
        self._root_dir = root_dir
        self._last_redacted_args: tuple[str, ...] = ()

    @property
    def last_redacted_args(self) -> tuple[str, ...]:
        return self._last_redacted_args

    def start(self, spec: LaunchSpec) -> int:
        report = verify_manifest_files(self._manifest, root_dir=self._root_dir)
        if not report.ok:
            failed = [r.path for r in report.results if not r.ok]
            raise InferenceSecurityError(
                f"manifest verification failed before llama-server launch: "
                f"failed_artifacts={failed}, cpu_cuda_dlls={report.cpu_cuda_dlls_found}"
            )
        self._last_redacted_args = redact_launch_args(spec.args)
        return self._supervisor.start(
            spec.args,
            memory_limit_bytes=spec.memory_limit_bytes,
        )

    def stop(self, *, timeout_ms: int = 2000) -> bool:
        return self._supervisor.stop(timeout_ms=timeout_ms)

    def is_running(self) -> bool:
        return self._supervisor.refresh() is SupervisorState.RUNNING


def validate_public_lookup_url(url: str) -> str:
    """Validate an opt-in read-only HTTPS lookup URL, blocking SSRF and private/local targets."""
    if type(url) is not str or not url.strip():
        raise LookupPolicyError("lookup URL must be a non-empty string")
    if any(ord(ch) <= 0x1F or ord(ch) == 0x7F for ch in url):
        raise LookupPolicyError("lookup URL contains control characters")
    parsed = urlsplit(url)
    if parsed.scheme.lower() != "https":
        raise LookupPolicyError(f"only https:// is permitted for lookup (got {parsed.scheme!r})")
    if parsed.username is not None or parsed.password is not None:
        raise LookupPolicyError("credentials in lookup URL are forbidden")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise LookupPolicyError("lookup URL missing hostname")
    try:
        port = parsed.port
    except ValueError as exc:
        raise LookupPolicyError(f"malformed port in lookup URL: {exc}") from exc
    if port is not None and port != 443:
        raise LookupPolicyError(f"non-standard port {port} is forbidden for lookup")
    if host in ("localhost", "localhost.localdomain") or host.endswith((".local", ".internal")):
        raise LookupPolicyError(f"local hostname forbidden for lookup: {host!r}")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        if (
            ip.is_loopback
            or ip.is_private
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            raise LookupPolicyError(f"non-public IP address forbidden for lookup: {host!r}")
        return url
    labels = host.split(".")
    if len(labels) < 2 or not all(_DNS_LABEL_RE.fullmatch(lbl) for lbl in labels):
        raise LookupPolicyError(f"invalid hostname for lookup: {host!r}")
    if _ALPHA_TLD_RE.fullmatch(labels[-1]) is None:
        raise LookupPolicyError(f"non-public or shorthand numeric host forbidden: {host!r}")
    return url


def sample_gpu_memory_nvml(*, owner: str = "llama-server") -> object | None:
    """Read-only NVML GPU memory probe returning GpuMemoryReading or None on failure.

    Only call on AC power when evaluating CUDA admission; never call on BATTERY or
    CPU-only runs so the discrete GPU is not woken unnecessarily.
    """
    from kaya.platform_win32 import GpuMemoryReading

    try:
        import pynvml  # type: ignore[import-untyped]
    except Exception:  # noqa: BLE001
        return None

    initialized = False
    try:
        pynvml.nvmlInit()
        initialized = True
        handle = pynvml.nvmlDeviceGetHandleByIndex(0)
        info = pynvml.nvmlDeviceGetMemoryInfo(handle)
        total = int(info.total)
        used = int(info.used)
        free = int(info.free)
        # Budget represents total usable pool such that budget - used == free.
        budget = max(used + free, total)
        if free < 0 or used < 0 or budget < used:
            return None
        return GpuMemoryReading(budget_bytes=used + free, used_bytes=used, owner=owner)
    except Exception:  # noqa: BLE001
        return None
    finally:
        if initialized:
            from contextlib import suppress

            with suppress(Exception):
                pynvml.nvmlShutdown()
