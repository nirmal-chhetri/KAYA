"""Immutable runtime settings and pinned binary manifest verification (AC-32, AC-39, Layer 7).

Stdlib-only and safe to import under `python -B -S`. Enforces strict 127.0.0.1 loopback
binding, no automatic disk trace flushing, pinned artifact SHA-256/size verification, and
strict isolation of `bin/cpu/` from CUDA runtime libraries, symlinks, and NTFS junctions.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import re
from dataclasses import dataclass

MANIFEST_SCHEMA_VERSION: int = 1
DEFAULT_ARTIFACT_ROOT: str = r"D:\Models\AutoControl"
DEFAULT_BINARY_MANIFEST_PATH: pathlib.Path = (
    pathlib.Path(__file__).resolve().parents[1] / "spec" / "binary_manifest.json"
)
DEFAULT_LOOPBACK_HOST: str = "127.0.0.1"
DEFAULT_HEARTBEAT_INTERVAL_MS: int = 100
DEFAULT_HEARTBEAT_LEASE_MS: int = 300
DEFAULT_MAX_STEP_TRACES: int = 256
MIN_STEP_TRACES: int = 1
MAX_STEP_TRACES: int = 4096
DEFAULT_PROFILE_VERSION: str = "kaya-win-phase1-v1"
STREAM_CHUNK_BYTES: int = 65536  # 64 KiB streaming hash window

_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$", re.ASCII)
_PROFILE_VERSION_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9_-]*(?:\.[0-9][A-Za-z0-9_-]*)*$",
    re.ASCII,
)
_CUDA_DLL_TOKENS: tuple[str, ...] = ("cuda", "cublas", "cudart")
_DOS_RESERVED_NAMES: frozenset[str] = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)
_INVALID_SEGMENT_CHARS: frozenset[str] = frozenset('<>:"|?*')
_REQUIRED_MANIFEST_KEYS: frozenset[str] = frozenset(
    {
        "schema_version",
        "artifact_root",
        "llama_cpp_build",
        "cpu_dir_cuda_dll_count",
        "cpu_dir_cuda_dlls",
        "artifacts",
    }
)
_ALLOWED_MANIFEST_KEYS: frozenset[str] = _REQUIRED_MANIFEST_KEYS | frozenset({"cli_probe"})
_ARTIFACT_ENTRY_KEYS: frozenset[str] = frozenset({"path", "bytes", "sha256"})
_CLI_PROBE_PROFILES: frozenset[str] = frozenset({"cpu", "cuda"})
_CLI_PROBE_ENTRY_KEYS: frozenset[str] = frozenset({"returncode", "present", "absent"})


def _has_control_char(text: str) -> bool:
    return any(ord(ch) <= 0x1F or 0x7F <= ord(ch) <= 0x9F for ch in text)


def _has_surrogate(text: str) -> bool:
    return any(0xD800 <= ord(ch) <= 0xDFFF for ch in text)


def _require_str(value: object, name: str) -> str:
    if type(value) is not str:
        raise TypeError(f"{name} must be a str (got {type(value).__name__})")
    return value


def _require_nonempty_clean_str(value: object, name: str) -> str:
    svalue = _require_str(value, name)
    if not svalue.strip() or svalue != svalue.strip():
        raise ValueError(f"{name} must be a non-empty str without leading/trailing whitespace")
    if _has_control_char(svalue):
        raise ValueError(f"{name} must not contain control characters")
    if _has_surrogate(svalue):
        raise ValueError(f"{name} must not contain lone surrogate code points")
    return svalue


def _require_int(value: object, name: str) -> int:
    if type(value) is not int:
        raise TypeError(f"{name} must be an int (got {type(value).__name__})")
    return value


def _require_pos_int(value: object, name: str) -> int:
    ivalue = _require_int(value, name)
    if ivalue <= 0:
        raise ValueError(f"{name} must be > 0 (got {ivalue})")
    return ivalue


def _require_nonneg_int(value: object, name: str) -> int:
    ivalue = _require_int(value, name)
    if ivalue < 0:
        raise ValueError(f"{name} must be >= 0 (got {ivalue})")
    return ivalue


def _require_bool(value: object, name: str) -> bool:
    if type(value) is not bool:
        raise TypeError(f"{name} must be a bool (got {type(value).__name__})")
    return value


def _validate_sha256(value: object, name: str = "expected_sha256") -> str:
    svalue = _require_str(value, name)
    if len(svalue) != 64 or _SHA256_HEX_RE.fullmatch(svalue) is None:
        raise ValueError(f"{name} must be a 64-char lowercase hex SHA-256 digest")
    return svalue


def _validate_relative_artifact_path(path: object) -> tuple[str, ...]:
    raw = _require_nonempty_clean_str(path, "path")
    if "\\" in raw:
        raise ValueError(f"artifact path must use '/' separators only (got {raw!r})")
    if ":" in raw:
        raise ValueError(f"artifact path must not contain drive letters or ':' (got {raw!r})")
    if raw.startswith("/") or raw.endswith("/"):
        raise ValueError(f"artifact path must be a clean relative path (got {raw!r})")

    posix_path = pathlib.PurePosixPath(raw)
    win_path = pathlib.PureWindowsPath(raw)
    if posix_path.is_absolute() or win_path.is_absolute() or win_path.drive or win_path.root:
        raise ValueError(f"artifact path must not be absolute or UNC (got {raw!r})")

    parts = tuple(raw.split("/"))
    for segment in parts:
        if not segment:
            raise ValueError(f"artifact path must not contain empty segments (got {raw!r})")
        if segment in (".", ".."):
            raise ValueError(f"artifact path must not contain relative traversal (got {raw!r})")
        if segment != segment.strip():
            raise ValueError(
                f"artifact path segment must not have leading/trailing whitespace (got {raw!r})"
            )
        if segment.endswith("."):
            raise ValueError(
                f"artifact path segment must not end with '.' (Windows aliasing risk: {raw!r})"
            )
        if any(ch in _INVALID_SEGMENT_CHARS for ch in segment):
            raise ValueError(
                f"artifact path segment contains illegal character (got {raw!r})"
            )
        stem = segment.split(".", 1)[0].casefold()
        if stem in _DOS_RESERVED_NAMES:
            raise ValueError(
                f"artifact path segment uses reserved Windows device name (got {raw!r})"
            )
    return parts


def _validate_filesystem_path(raw: str, name: str, *, require_absolute: bool) -> None:
    _require_nonempty_clean_str(raw, name)
    win_p = pathlib.PureWindowsPath(raw)
    posix_p = pathlib.PurePosixPath(raw)
    if win_p.drive and not win_p.root:
        raise ValueError(f"{name} must not be a drive-relative Windows path (got {raw!r})")
    if require_absolute and not (posix_p.is_absolute() or win_p.is_absolute()):
        raise ValueError(f"{name} must be an absolute path (got {raw!r})")
    if ".." in win_p.parts or ".." in posix_p.parts:
        raise ValueError(f"{name} must not contain relative traversal '..' (got {raw!r})")

    win_anchor = win_p.anchor
    for seg in win_p.parts:
        if seg == win_anchor:
            continue
        if seg != seg.strip():
            raise ValueError(
                f"{name} segment must not have leading/trailing whitespace (got {raw!r})"
            )
        if seg != "." and seg.endswith("."):
            raise ValueError(f"{name} segment must not end with '.' (got {raw!r})")


def _is_cuda_dll_filename(filename: str) -> bool:
    lowered = filename.casefold()
    return lowered.endswith(".dll") and any(token in lowered for token in _CUDA_DLL_TOKENS)


def _is_under_bin_cpu(parts: tuple[str, ...]) -> bool:
    return len(parts) >= 3 and parts[0].casefold() == "bin" and parts[1].casefold() == "cpu"


def _loads_strict_json(raw: str) -> object:
    def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key!r}")
            result[key] = value
        return result

    def _reject_constant(token: str) -> object:
        raise ValueError(f"non-standard JSON constant is forbidden: {token!r}")

    return json.loads(
        raw,
        object_pairs_hook=_reject_duplicate_keys,
        parse_constant=_reject_constant,
    )


def _validate_cli_probe(raw_probe: object) -> None:
    if not isinstance(raw_probe, dict):
        raise TypeError(f"cli_probe must be a JSON object (got {type(raw_probe).__name__})")
    if not raw_probe:
        raise ValueError("cli_probe must not be empty")
    for profile, details in raw_probe.items():
        profile_name = _require_nonempty_clean_str(profile, "cli_probe key")
        if profile_name not in _CLI_PROBE_PROFILES:
            raise ValueError(
                f"cli_probe profile must be one of {sorted(_CLI_PROBE_PROFILES)} "
                f"(got {profile_name!r})"
            )
        if not isinstance(details, dict):
            raise TypeError(f"cli_probe[{profile_name!r}] must be a JSON object")
        entry_keys = frozenset(details.keys())
        if entry_keys != _CLI_PROBE_ENTRY_KEYS:
            raise ValueError(
                f"cli_probe[{profile_name!r}] keys must be {sorted(_CLI_PROBE_ENTRY_KEYS)} "
                f"(got {sorted(entry_keys)})"
            )
        _require_int(details["returncode"], f"cli_probe[{profile_name!r}].returncode")
        for list_key in ("present", "absent"):
            flags = details[list_key]
            if not isinstance(flags, list):
                raise TypeError(
                    f"cli_probe[{profile_name!r}].{list_key} must be a JSON array "
                    f"(got {type(flags).__name__})"
                )
            for idx, flag in enumerate(flags):
                _require_nonempty_clean_str(
                    flag, f"cli_probe[{profile_name!r}].{list_key}[{idx}]"
                )


def _is_link_or_junction(path: pathlib.Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _has_link_component(root_dir: pathlib.Path, parts: tuple[str, ...]) -> bool:
    current = root_dir
    for part in parts:
        current = current / part
        if _is_link_or_junction(current):
            return True
    return False


@dataclass(frozen=True, slots=True)
class ArtifactEntry:
    """Pinned relative artifact path, exact byte size, and lowercase SHA-256 digest."""

    path: str
    expected_bytes: int
    expected_sha256: str

    def __post_init__(self) -> None:
        _validate_relative_artifact_path(self.path)
        _require_pos_int(self.expected_bytes, "expected_bytes")
        _validate_sha256(self.expected_sha256, "expected_sha256")


@dataclass(frozen=True, slots=True)
class BinaryManifest:
    """Immutable pinned binary and weight manifest with CPU/CUDA isolation invariants."""

    schema_version: int
    artifact_root: str
    llama_cpp_build: str
    cpu_dir_cuda_dll_count: int
    cpu_dir_cuda_dlls: tuple[str, ...]
    artifacts: tuple[ArtifactEntry, ...]

    def __post_init__(self) -> None:
        version = _require_int(self.schema_version, "schema_version")
        if version != MANIFEST_SCHEMA_VERSION:
            raise ValueError(
                f"unsupported binary manifest schema_version: {version!r} "
                f"(expected {MANIFEST_SCHEMA_VERSION})"
            )
        _validate_filesystem_path(self.artifact_root, "artifact_root", require_absolute=True)
        _require_nonempty_clean_str(self.llama_cpp_build, "llama_cpp_build")

        dll_count = _require_int(self.cpu_dir_cuda_dll_count, "cpu_dir_cuda_dll_count")
        if dll_count != 0:
            raise ValueError(f"cpu_dir_cuda_dll_count must be 0 (got {dll_count})")

        if type(self.cpu_dir_cuda_dlls) is not tuple:
            raise TypeError(
                f"cpu_dir_cuda_dlls must be a tuple[str, ...] "
                f"(got {type(self.cpu_dir_cuda_dlls).__name__})"
            )
        for item in self.cpu_dir_cuda_dlls:
            _require_str(item, "cpu_dir_cuda_dlls item")
        if self.cpu_dir_cuda_dlls:
            raise ValueError(
                f"cpu_dir_cuda_dlls must be empty (got {self.cpu_dir_cuda_dlls!r})"
            )

        if type(self.artifacts) is not tuple:
            raise TypeError(
                f"artifacts must be a tuple[ArtifactEntry, ...] "
                f"(got {type(self.artifacts).__name__})"
            )
        if not self.artifacts:
            raise ValueError("artifacts must contain at least one ArtifactEntry")

        seen_paths: set[str] = set()
        for entry in self.artifacts:
            if not isinstance(entry, ArtifactEntry):
                raise TypeError(
                    f"artifacts entries must be ArtifactEntry (got {type(entry).__name__})"
                )
            parts = _validate_relative_artifact_path(entry.path)
            canonical_key = "/".join(parts).casefold()
            if canonical_key in seen_paths:
                raise ValueError(f"duplicate artifact path in manifest: {entry.path!r}")
            seen_paths.add(canonical_key)
            if _is_under_bin_cpu(parts) and _is_cuda_dll_filename(parts[-1]):
                raise ValueError(
                    f"CUDA DLL is forbidden under bin/cpu/: {entry.path!r}"
                )


@dataclass(frozen=True, slots=True)
class KayaSettings:
    """Immutable Layer 7 hardened runtime configuration (AC-32, AC-39)."""

    artifact_root: pathlib.Path = pathlib.Path(DEFAULT_ARTIFACT_ROOT)
    manifest_path: pathlib.Path = DEFAULT_BINARY_MANIFEST_PATH
    loopback_host: str = DEFAULT_LOOPBACK_HOST
    heartbeat_interval_ms: int = DEFAULT_HEARTBEAT_INTERVAL_MS
    heartbeat_lease_ms: int = DEFAULT_HEARTBEAT_LEASE_MS
    max_step_traces: int = DEFAULT_MAX_STEP_TRACES
    allow_auto_disk_flush: bool = False
    profile_version: str = DEFAULT_PROFILE_VERSION

    def __post_init__(self) -> None:
        if not isinstance(self.artifact_root, pathlib.Path):
            raise TypeError(
                f"artifact_root must be a pathlib.Path (got {type(self.artifact_root).__name__})"
            )
        _validate_filesystem_path(
            str(self.artifact_root), "artifact_root", require_absolute=True
        )

        if not isinstance(self.manifest_path, pathlib.Path):
            raise TypeError(
                f"manifest_path must be a pathlib.Path (got {type(self.manifest_path).__name__})"
            )
        _validate_filesystem_path(
            str(self.manifest_path), "manifest_path", require_absolute=False
        )

        host = _require_str(self.loopback_host, "loopback_host")
        if host != DEFAULT_LOOPBACK_HOST:
            raise ValueError(
                f"loopback_host must be strictly {DEFAULT_LOOPBACK_HOST!r} (got {host!r})"
            )

        interval = _require_pos_int(self.heartbeat_interval_ms, "heartbeat_interval_ms")
        lease = _require_pos_int(self.heartbeat_lease_ms, "heartbeat_lease_ms")
        if lease <= interval:
            raise ValueError(
                f"heartbeat_lease_ms ({lease}) must be > heartbeat_interval_ms ({interval})"
            )

        max_traces = _require_int(self.max_step_traces, "max_step_traces")
        if not MIN_STEP_TRACES <= max_traces <= MAX_STEP_TRACES:
            raise ValueError(
                f"max_step_traces must be in {MIN_STEP_TRACES}..{MAX_STEP_TRACES} "
                f"(got {max_traces})"
            )

        auto_flush = _require_bool(self.allow_auto_disk_flush, "allow_auto_disk_flush")
        if auto_flush is not False:
            raise ValueError(
                "allow_auto_disk_flush must be False (Layer 7 forbids automatic disk flush)"
            )

        profile = _require_nonempty_clean_str(self.profile_version, "profile_version")
        if len(profile) > 64 or _PROFILE_VERSION_RE.fullmatch(profile) is None:
            raise ValueError(f"invalid profile_version token: {profile!r}")

    @classmethod
    def from_manifest(
        cls,
        manifest: BinaryManifest,
        *,
        manifest_path: pathlib.Path = DEFAULT_BINARY_MANIFEST_PATH,
    ) -> KayaSettings:
        """Build hardened settings pinned to a loaded BinaryManifest's artifact_root."""
        if not isinstance(manifest, BinaryManifest):
            raise TypeError(
                f"manifest must be a BinaryManifest (got {type(manifest).__name__})"
            )
        return cls(
            artifact_root=pathlib.Path(manifest.artifact_root),
            manifest_path=manifest_path,
        )

    @property
    def cuda_bin_dir(self) -> pathlib.Path:
        return self.artifact_root / "bin" / "cuda"

    @property
    def cpu_bin_dir(self) -> pathlib.Path:
        return self.artifact_root / "bin" / "cpu"

    @property
    def weights_dir(self) -> pathlib.Path:
        return self.artifact_root / "weights"

    @property
    def stt_weights_dir(self) -> pathlib.Path:
        return self.artifact_root / "weights" / "stt"

    @property
    def cuda_server_exe(self) -> pathlib.Path:
        return self.cuda_bin_dir / "llama-server.exe"

    @property
    def cpu_server_exe(self) -> pathlib.Path:
        return self.cpu_bin_dir / "llama-server.exe"


@dataclass(frozen=True, slots=True)
class ArtifactCheckResult:
    """Verification outcome for a single pinned artifact entry."""

    path: str
    ok: bool
    reason: str
    actual_bytes: int | None
    actual_sha256: str | None

    def __post_init__(self) -> None:
        _require_nonempty_clean_str(self.path, "path")
        ok = _require_bool(self.ok, "ok")
        reason = _require_nonempty_clean_str(self.reason, "reason")
        if self.actual_bytes is not None:
            _require_nonneg_int(self.actual_bytes, "actual_bytes")
        if self.actual_sha256 is not None:
            _validate_sha256(self.actual_sha256, "actual_sha256")
        if ok:
            if reason != "ok":
                raise ValueError(f"ok=True requires reason='ok' (got {reason!r})")
            if self.actual_bytes is None or self.actual_sha256 is None:
                raise ValueError("ok=True requires actual_bytes and actual_sha256")


@dataclass(frozen=True, slots=True)
class ManifestVerificationReport:
    """Aggregate fail-closed verification report for a BinaryManifest."""

    ok: bool
    results: tuple[ArtifactCheckResult, ...]
    cpu_cuda_dlls_found: tuple[str, ...]

    def __post_init__(self) -> None:
        ok = _require_bool(self.ok, "ok")
        if type(self.results) is not tuple:
            raise TypeError(
                f"results must be a tuple[ArtifactCheckResult, ...] "
                f"(got {type(self.results).__name__})"
            )
        for result in self.results:
            if not isinstance(result, ArtifactCheckResult):
                raise TypeError(
                    f"results entries must be ArtifactCheckResult (got {type(result).__name__})"
                )

        if type(self.cpu_cuda_dlls_found) is not tuple:
            raise TypeError(
                f"cpu_cuda_dlls_found must be a tuple[str, ...] "
                f"(got {type(self.cpu_cuda_dlls_found).__name__})"
            )
        for item in self.cpu_cuda_dlls_found:
            _require_nonempty_clean_str(item, "cpu_cuda_dlls_found item")

        if ok and (
            not self.results
            or not all(r.ok for r in self.results)
            or bool(self.cpu_cuda_dlls_found)
        ):
            raise ValueError(
                "ManifestVerificationReport.ok cannot be True when any check failed "
                "or CUDA DLLs were detected in bin/cpu/"
            )


def load_binary_manifest(path: pathlib.Path | None = None) -> BinaryManifest:
    """Load and strictly validate a pinned KAYA binary manifest JSON file."""
    if path is None:
        manifest_path = DEFAULT_BINARY_MANIFEST_PATH
    elif isinstance(path, pathlib.Path):
        manifest_path = path
    else:
        raise TypeError(f"path must be a pathlib.Path or None (got {type(path).__name__})")

    raw_text = manifest_path.read_text(encoding="utf-8")
    parsed = _loads_strict_json(raw_text)
    if not isinstance(parsed, dict):
        raise TypeError("binary manifest root must be a JSON object")

    keys = frozenset(parsed.keys())
    missing = _REQUIRED_MANIFEST_KEYS - keys
    if missing:
        raise ValueError(f"binary manifest missing required keys: {sorted(missing)}")
    unexpected = keys - _ALLOWED_MANIFEST_KEYS
    if unexpected:
        raise ValueError(f"binary manifest has unexpected keys: {sorted(unexpected)}")

    if "cli_probe" in parsed:
        _validate_cli_probe(parsed["cli_probe"])

    raw_dlls = parsed["cpu_dir_cuda_dlls"]
    if not isinstance(raw_dlls, list):
        raise TypeError(
            f"cpu_dir_cuda_dlls must be a JSON array (got {type(raw_dlls).__name__})"
        )
    dll_tuple = tuple(_require_str(item, "cpu_dir_cuda_dlls item") for item in raw_dlls)

    raw_artifacts = parsed["artifacts"]
    if not isinstance(raw_artifacts, list):
        raise TypeError(
            f"artifacts must be a JSON array (got {type(raw_artifacts).__name__})"
        )

    entries: list[ArtifactEntry] = []
    for idx, item in enumerate(raw_artifacts):
        if not isinstance(item, dict):
            raise TypeError(f"artifacts[{idx}] must be a JSON object")
        item_keys = frozenset(item.keys())
        if item_keys != _ARTIFACT_ENTRY_KEYS:
            raise ValueError(
                f"artifacts[{idx}] keys must be {sorted(_ARTIFACT_ENTRY_KEYS)} "
                f"(got {sorted(item_keys)})"
            )
        entries.append(
            ArtifactEntry(
                path=_require_str(item["path"], f"artifacts[{idx}].path"),
                expected_bytes=_require_pos_int(item["bytes"], f"artifacts[{idx}].bytes"),
                expected_sha256=_validate_sha256(item["sha256"], f"artifacts[{idx}].sha256"),
            )
        )

    return BinaryManifest(
        schema_version=_require_int(parsed["schema_version"], "schema_version"),
        artifact_root=_require_nonempty_clean_str(parsed["artifact_root"], "artifact_root"),
        llama_cpp_build=_require_nonempty_clean_str(parsed["llama_cpp_build"], "llama_cpp_build"),
        cpu_dir_cuda_dll_count=_require_int(
            parsed["cpu_dir_cuda_dll_count"], "cpu_dir_cuda_dll_count"
        ),
        cpu_dir_cuda_dlls=dll_tuple,
        artifacts=tuple(entries),
    )


def _check_single_artifact(
    entry: ArtifactEntry,
    *,
    effective_root: pathlib.Path,
    resolved_root: pathlib.Path,
) -> ArtifactCheckResult:
    parts = _validate_relative_artifact_path(entry.path)
    try:
        has_link = _has_link_component(effective_root, parts)
    except OSError:
        return ArtifactCheckResult(
            path=entry.path,
            ok=False,
            reason="io_error",
            actual_bytes=None,
            actual_sha256=None,
        )

    if has_link:
        return ArtifactCheckResult(
            path=entry.path,
            ok=False,
            reason="symlink_rejected",
            actual_bytes=None,
            actual_sha256=None,
        )

    candidate = effective_root.joinpath(*parts)
    if not candidate.exists():
        return ArtifactCheckResult(
            path=entry.path,
            ok=False,
            reason="missing_file",
            actual_bytes=None,
            actual_sha256=None,
        )
    if not candidate.is_file():
        return ArtifactCheckResult(
            path=entry.path,
            ok=False,
            reason="not_a_file",
            actual_bytes=None,
            actual_sha256=None,
        )

    try:
        resolved_candidate = candidate.resolve(strict=True)
    except OSError:
        return ArtifactCheckResult(
            path=entry.path,
            ok=False,
            reason="io_error",
            actual_bytes=None,
            actual_sha256=None,
        )

    if not resolved_candidate.is_relative_to(resolved_root):
        return ArtifactCheckResult(
            path=entry.path,
            ok=False,
            reason="path_escape",
            actual_bytes=None,
            actual_sha256=None,
        )

    hasher = hashlib.sha256()
    total_bytes = 0
    try:
        with candidate.open("rb") as fh:
            while True:
                chunk = fh.read(STREAM_CHUNK_BYTES)
                if not chunk:
                    break
                total_bytes += len(chunk)
                hasher.update(chunk)
    except OSError:
        return ArtifactCheckResult(
            path=entry.path,
            ok=False,
            reason="io_error",
            actual_bytes=None,
            actual_sha256=None,
        )

    actual_sha256 = hasher.hexdigest()
    if total_bytes != entry.expected_bytes:
        return ArtifactCheckResult(
            path=entry.path,
            ok=False,
            reason="size_mismatch",
            actual_bytes=total_bytes,
            actual_sha256=actual_sha256,
        )
    if actual_sha256 != entry.expected_sha256:
        return ArtifactCheckResult(
            path=entry.path,
            ok=False,
            reason="sha256_mismatch",
            actual_bytes=total_bytes,
            actual_sha256=actual_sha256,
        )
    return ArtifactCheckResult(
        path=entry.path,
        ok=True,
        reason="ok",
        actual_bytes=total_bytes,
        actual_sha256=actual_sha256,
    )


def _scan_cpu_dir_for_cuda_dlls(
    effective_root: pathlib.Path,
    *,
    resolved_root: pathlib.Path,
) -> tuple[str, ...]:
    try:
        if _has_link_component(effective_root, ("bin", "cpu")):
            return ("bin/cpu:link_rejected",)
        cpu_dir = effective_root / "bin" / "cpu"
        if not cpu_dir.exists():
            return ()
        if not cpu_dir.is_dir():
            return ("bin/cpu:not_a_directory",)
        resolved_cpu_dir = cpu_dir.resolve(strict=True)
        if not resolved_cpu_dir.is_relative_to(resolved_root):
            return ("bin/cpu:path_escape",)

        found: list[str] = []
        stack: list[pathlib.Path] = [cpu_dir]
        while stack:
            current_dir = stack.pop()
            for item in current_dir.iterdir():
                rel = item.relative_to(effective_root).as_posix()
                if _is_link_or_junction(item):
                    found.append(f"{rel}:link_rejected")
                    continue
                if item.is_dir():
                    resolved_sub = item.resolve(strict=True)
                    if not resolved_sub.is_relative_to(resolved_cpu_dir):
                        found.append(f"{rel}:path_escape")
                        continue
                    stack.append(item)
                    continue
                if _is_cuda_dll_filename(item.name):
                    found.append(rel)
    except OSError:
        return ("bin/cpu:scan_error",)

    found.sort()
    return tuple(found)


def verify_manifest_files(
    manifest: BinaryManifest,
    *,
    root_dir: pathlib.Path | None = None,
) -> ManifestVerificationReport:
    """Verify pinned artifact sizes, streaming SHA-256 digests, and bin/cpu CUDA isolation.

    Fails closed on missing root/files, symlinks, NTFS junctions, path escapes, I/O errors,
    byte-size or SHA-256 mismatch, or any `*cuda*` / `*cublas*` / `*cudart*` DLL found
    under `root_dir / "bin/cpu"`.
    """
    if not isinstance(manifest, BinaryManifest):
        raise TypeError(f"manifest must be a BinaryManifest (got {type(manifest).__name__})")

    if root_dir is None:
        effective_root = pathlib.Path(manifest.artifact_root)
    elif isinstance(root_dir, pathlib.Path):
        effective_root = root_dir
    else:
        raise TypeError(f"root_dir must be a pathlib.Path or None (got {type(root_dir).__name__})")

    if not effective_root.exists() or not effective_root.is_dir():
        missing_results = tuple(
            ArtifactCheckResult(
                path=entry.path,
                ok=False,
                reason="missing_file",
                actual_bytes=None,
                actual_sha256=None,
            )
            for entry in manifest.artifacts
        )
        return ManifestVerificationReport(
            ok=False,
            results=missing_results,
            cpu_cuda_dlls_found=(),
        )

    try:
        resolved_root = effective_root.resolve(strict=True)
    except OSError:
        io_results = tuple(
            ArtifactCheckResult(
                path=entry.path,
                ok=False,
                reason="io_error",
                actual_bytes=None,
                actual_sha256=None,
            )
            for entry in manifest.artifacts
        )
        return ManifestVerificationReport(
            ok=False,
            results=io_results,
            cpu_cuda_dlls_found=("bin/cpu:scan_error",),
        )

    results = tuple(
        _check_single_artifact(
            entry,
            effective_root=effective_root,
            resolved_root=resolved_root,
        )
        for entry in manifest.artifacts
    )
    cpu_cuda_dlls_found = _scan_cpu_dir_for_cuda_dlls(
        effective_root,
        resolved_root=resolved_root,
    )
    overall_ok = bool(results) and all(r.ok for r in results) and not cpu_cuda_dlls_found
    return ManifestVerificationReport(
        ok=overall_ok,
        results=results,
        cpu_cuda_dlls_found=cpu_cuda_dlls_found,
    )
