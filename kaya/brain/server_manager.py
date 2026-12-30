"""Pure power-aware llama-server profile selector and CLI builder (AC-16, AC-21).

Stdlib-only plus kaya.config, kaya.core.admission, and kaya.brain.client.
Process spawning lives in kaya/inference_adapter.py behind ServerProcessLauncher.
"""

from __future__ import annotations

import pathlib
import secrets
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from kaya.brain.client import validate_loopback_endpoint
from kaya.config import DEFAULT_LOOPBACK_HOST, BinaryManifest, KayaSettings
from kaya.core.admission import Decision, Demand, Profile, Sample, assess

AC_4B_CTX: int = 8192
BATTERY_0_8B_CTX: int = 4096
DEFAULT_CPU_THREADS: int = 6
DEFAULT_COOLDOWN_MS: int = 10_000
DEFAULT_SAMPLE_MAX_AGE_MS: int = 5_000

# Conservative default resource admission profiles (bytes).
# AC 4B CUDA + BF16 mmproj measured on Windows 11 WDDM: WorkingSet ~3.32 GB,
# PrivateMemorySize64 ~5.14 GB at -c 8192; 6.0 GB commit cap adds visual-prefill headroom.
DEFAULT_AC_4B_PROFILE = Profile(
    ram=Demand(peak=3_400_000_000, reserve=512_000_000),
    commit=Demand(peak=6_000_000_000, reserve=1_000_000_000),
    gpu=Demand(peak=4_100_000_000, reserve=512_000_000),
    gpu_owner="llama-server",
)
DEFAULT_BATTERY_0_8B_PROFILE = Profile(
    ram=Demand(peak=900_000_000, reserve=512_000_000),
    commit=Demand(peak=1_200_000_000, reserve=512_000_000),
)

_QUANTIZED_KV_TYPES: frozenset[str] = frozenset({"q8_0", "q4_0", "q4_1", "q5_0", "q5_1"})
_ALLOWED_KV_TYPES: frozenset[str] = _QUANTIZED_KV_TYPES | frozenset({"f16"})


class PowerKind(StrEnum):
    """Platform-independent power state passed into ServerManager."""

    AC = "ac"
    BATTERY = "battery"
    UNKNOWN = "unknown"


class ModelProfileKind(StrEnum):
    AC_4B_CUDA = "ac_4b_cuda"
    BATTERY_0_8B_CPU = "battery_0_8b_cpu"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class LaunchSpec:
    """Validated llama-server launch arguments bound to an isolated CPU or CUDA directory."""

    profile: ModelProfileKind
    executable: pathlib.Path
    args: tuple[str, ...]
    port: int
    api_key: str
    n_ctx: int
    vision_enabled: bool
    memory_limit_bytes: int


class ServerProcessLauncher(Protocol):
    """Dependency-inverted process supervisor interface."""

    def start(self, spec: LaunchSpec) -> int: ...

    def stop(self, *, timeout_ms: int = 2000) -> bool: ...

    def is_running(self) -> bool: ...


def build_llama_server_args(
    *,
    settings: KayaSettings,
    manifest: BinaryManifest,
    profile: ModelProfileKind,
    port: int,
    api_key: str,
    flash_attn: bool = True,
    cache_type_k: str = "q8_0",
    cache_type_v: str = "q8_0",
    cpu_threads: int = DEFAULT_CPU_THREADS,
) -> LaunchSpec:
    """Construct verified CLI arguments for isolated CUDA 4B or CPU 0.8B llama-server."""
    if not isinstance(settings, KayaSettings):
        raise TypeError("settings must be a KayaSettings")
    if not isinstance(manifest, BinaryManifest):
        raise TypeError("manifest must be a BinaryManifest")
    if not isinstance(profile, ModelProfileKind) or profile is ModelProfileKind.UNAVAILABLE:
        raise ValueError("profile must be AC_4B_CUDA or BATTERY_0_8B_CPU")
    if type(flash_attn) is not bool:
        raise TypeError("flash_attn must be a bool")
    if cache_type_k not in _ALLOWED_KV_TYPES or cache_type_v not in _ALLOWED_KV_TYPES:
        raise ValueError(f"unsupported KV cache types: ctk={cache_type_k!r}, ctv={cache_type_v!r}")
    if not flash_attn and cache_type_v in _QUANTIZED_KV_TYPES:
        raise ValueError(
            "incompatible llama.cpp configuration: -fa off cannot be combined with quantized V cache"
        )
    if type(cpu_threads) is not int or cpu_threads <= 0:
        raise ValueError("cpu_threads must be a positive int")

    validate_loopback_endpoint(settings.loopback_host, port, api_key)
    manifest_paths = {entry.path.casefold() for entry in manifest.artifacts}

    if profile is ModelProfileKind.AC_4B_CUDA:
        required = (
            "bin/cuda/llama-server.exe",
            "weights/Qwen3.5-4B-Q4_K_M.gguf",
            "weights/mmproj-Qwen3.5-4B-BF16.gguf",
        )
        missing = [p for p in required if p.casefold() not in manifest_paths]
        if missing:
            raise ValueError(f"manifest missing required AC_4B_CUDA artifacts: {missing}")
        exe = settings.cuda_server_exe
        model_path = settings.weights_dir / "Qwen3.5-4B-Q4_K_M.gguf"
        mmproj_path = settings.weights_dir / "mmproj-Qwen3.5-4B-BF16.gguf"
        args: tuple[str, ...] = (
            str(exe),
            "--host",
            DEFAULT_LOOPBACK_HOST,
            "--port",
            str(port),
            "--api-key",
            api_key,
            "-m",
            str(model_path),
            "--mmproj",
            str(mmproj_path),
            "-ngl",
            "99",
            "-c",
            str(AC_4B_CTX),
            "-np",
            "1",
            "-fa",
            "on" if flash_attn else "off",
            "-ctk",
            cache_type_k,
            "-ctv",
            cache_type_v,
            "--cache-ram",
            "512",
        )
        return LaunchSpec(
            profile=profile,
            executable=exe,
            args=args,
            port=port,
            api_key=api_key,
            n_ctx=AC_4B_CTX,
            vision_enabled=True,
            memory_limit_bytes=DEFAULT_AC_4B_PROFILE.commit.peak,
        )

    # BATTERY_0_8B_CPU: strictly isolated bin/cpu/ without projector or CUDA libraries.
    required_cpu = (
        "bin/cpu/llama-server.exe",
        "weights/Qwen3.5-0.8B-Q4_K_M.gguf",
    )
    missing_cpu = [p for p in required_cpu if p.casefold() not in manifest_paths]
    if missing_cpu:
        raise ValueError(f"manifest missing required BATTERY_0_8B_CPU artifacts: {missing_cpu}")
    exe = settings.cpu_server_exe
    model_path = settings.weights_dir / "Qwen3.5-0.8B-Q4_K_M.gguf"
    args = (
        str(exe),
        "--host",
        DEFAULT_LOOPBACK_HOST,
        "--port",
        str(port),
        "--api-key",
        api_key,
        "-m",
        str(model_path),
        "-ngl",
        "0",
        "-t",
        str(cpu_threads),
        "-c",
        str(BATTERY_0_8B_CTX),
        "-np",
        "1",
    )
    return LaunchSpec(
        profile=profile,
        executable=exe,
        args=args,
        port=port,
        api_key=api_key,
        n_ctx=BATTERY_0_8B_CTX,
        vision_enabled=False,
        memory_limit_bytes=DEFAULT_BATTERY_0_8B_PROFILE.commit.peak,
    )


class ServerManager:
    """Power-aware server supervisor with admission, hysteresis, and terminal unavailable state."""

    def __init__(
        self,
        *,
        settings: KayaSettings,
        manifest: BinaryManifest,
        launcher: ServerProcessLauncher,
        ac_profile: Profile = DEFAULT_AC_4B_PROFILE,
        battery_profile: Profile = DEFAULT_BATTERY_0_8B_PROFILE,
        cooldown_ms: int = DEFAULT_COOLDOWN_MS,
    ) -> None:
        self._settings = settings
        self._manifest = manifest
        self._launcher = launcher
        self._ac_profile = ac_profile
        self._battery_profile = battery_profile
        self._cooldown_ms = cooldown_ms
        self._active_profile: ModelProfileKind = ModelProfileKind.UNAVAILABLE
        self._active_spec: LaunchSpec | None = None
        self._last_switch_ms: int | None = None
        self._terminal_unavailable: bool = False

    @property
    def active_profile(self) -> ModelProfileKind:
        return self._active_profile

    @property
    def state(self) -> str:
        if self._terminal_unavailable:
            return "terminal_unavailable"
        if self._active_profile is ModelProfileKind.UNAVAILABLE:
            return "stopped"
        return "running"

    def select_profile(
        self,
        *,
        power: PowerKind,
        sample: Sample | None,
        now_ms: int,
    ) -> ModelProfileKind:
        """Select highest admitted profile for the current power source (UNKNOWN -> CPU)."""
        if self._terminal_unavailable or sample is None:
            return ModelProfileKind.UNAVAILABLE
        if power is PowerKind.AC and (
            assess(
                self._ac_profile,
                sample,
                now_ms=now_ms,
                max_age_ms=DEFAULT_SAMPLE_MAX_AGE_MS,
            )
            is Decision.FIT
        ):
            return ModelProfileKind.AC_4B_CUDA
        if (
            assess(
                self._battery_profile,
                sample,
                now_ms=now_ms,
                max_age_ms=DEFAULT_SAMPLE_MAX_AGE_MS,
            )
            is Decision.FIT
        ):
            return ModelProfileKind.BATTERY_0_8B_CPU
        return ModelProfileKind.UNAVAILABLE

    def ensure_profile(
        self,
        *,
        power: PowerKind,
        sample: Sample | None,
        now_ms: int,
        port: int,
        api_key: str | None = None,
    ) -> LaunchSpec | None:
        """Ensure the admitted profile is running; stop old model BEFORE launching a new one."""
        if self._terminal_unavailable:
            return None

        desired = self.select_profile(power=power, sample=sample, now_ms=now_ms)
        if desired is self._active_profile and self._launcher.is_running():
            return self._active_spec

        # Apply upgrade hysteresis (prevent rapid oscillation on AC flap),
        # while always allowing immediate safety downgrades or shutdown.
        is_upgrade = (
            self._active_profile is ModelProfileKind.BATTERY_0_8B_CPU
            and desired is ModelProfileKind.AC_4B_CUDA
        )
        if (
            is_upgrade
            and self._last_switch_ms is not None
            and (now_ms - self._last_switch_ms) < self._cooldown_ms
            and self._launcher.is_running()
        ):
            return self._active_spec

        if self._launcher.is_running():
            stopped = self._launcher.stop()
            self._active_profile = ModelProfileKind.UNAVAILABLE
            self._active_spec = None
            if not stopped:
                self._terminal_unavailable = True
                return None

        if desired is ModelProfileKind.UNAVAILABLE:
            self._active_profile = ModelProfileKind.UNAVAILABLE
            self._active_spec = None
            return None

        token = secrets.token_hex(24) if api_key is None else api_key
        spec = build_llama_server_args(
            settings=self._settings,
            manifest=self._manifest,
            profile=desired,
            port=port,
            api_key=token,
        )
        self._launcher.start(spec)
        self._active_profile = desired
        self._active_spec = spec
        self._last_switch_ms = now_ms
        return spec

    def shutdown(self) -> bool:
        stopped = self._launcher.stop()
        self._active_profile = ModelProfileKind.UNAVAILABLE
        self._active_spec = None
        if not stopped:
            self._terminal_unavailable = True
        return stopped
