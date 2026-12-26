"""Read-only Windows host/process telemetry adapter and pure Sample conversion.

No NVML, CUDA, DXGI, network, or model imports. A failed OS call returns None;
it never produces a zero-usage reading or promotes admission to FIT.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass

from autocontrol.core.admission import Sample


@dataclass(frozen=True, slots=True)
class RawMemoryCounters:
    """Raw host memory counters prior to byte conversion."""

    available_ram: int
    commit_limit_pages: int
    committed_pages: int
    page_size: int


@dataclass(frozen=True, slots=True)
class RawProcessMemory:
    """Current process memory counters in bytes."""

    working_set_bytes: int
    private_commit_bytes: int


@dataclass(frozen=True, slots=True)
class GpuMemoryReading:
    """Process-attributed GPU memory reading for one adapter/owner."""

    budget_bytes: int
    used_bytes: int
    owner: str


def _is_nonneg_int(value: object) -> bool:
    return type(value) is int and value >= 0


def build_sample(
    captured_ms: int,
    raw: RawMemoryCounters | None,
    gpu: GpuMemoryReading | None = None,
) -> Sample | None:
    """Convert raw counters into a validated admission Sample, or None if invalid."""
    if raw is None or not _is_nonneg_int(captured_ms):
        return None
    if not (
        _is_nonneg_int(raw.available_ram)
        and _is_nonneg_int(raw.commit_limit_pages)
        and _is_nonneg_int(raw.committed_pages)
        and type(raw.page_size) is int
        and raw.page_size > 0
    ):
        return None
    if gpu is not None:
        if (
            not isinstance(gpu.owner, str)
            or not gpu.owner.strip()
            or not _is_nonneg_int(gpu.budget_bytes)
            or not _is_nonneg_int(gpu.used_bytes)
        ):
            return None
        return Sample(
            captured_ms=captured_ms,
            available_ram=raw.available_ram,
            commit_limit=raw.commit_limit_pages * raw.page_size,
            committed=raw.committed_pages * raw.page_size,
            gpu_budget=gpu.budget_bytes,
            gpu_used=gpu.used_bytes,
            gpu_owner=gpu.owner,
        )
    return Sample(
        captured_ms=captured_ms,
        available_ram=raw.available_ram,
        commit_limit=raw.commit_limit_pages * raw.page_size,
        committed=raw.committed_pages * raw.page_size,
    )


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", wintypes.DWORD),
            ("dwMemoryLoad", wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_uint64),
            ("ullAvailPhys", ctypes.c_uint64),
            ("ullTotalPageFile", ctypes.c_uint64),
            ("ullAvailPageFile", ctypes.c_uint64),
            ("ullTotalVirtual", ctypes.c_uint64),
            ("ullAvailVirtual", ctypes.c_uint64),
            ("ullAvailExtendedVirtual", ctypes.c_uint64),
        ]

    class PERFORMANCE_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("CommitTotal", ctypes.c_size_t),
            ("CommitLimit", ctypes.c_size_t),
            ("CommitPeak", ctypes.c_size_t),
            ("PhysicalTotal", ctypes.c_size_t),
            ("PhysicalAvailable", ctypes.c_size_t),
            ("SystemCache", ctypes.c_size_t),
            ("KernelTotal", ctypes.c_size_t),
            ("KernelPaged", ctypes.c_size_t),
            ("KernelNonpaged", ctypes.c_size_t),
            ("PageSize", ctypes.c_size_t),
            ("HandleCount", wintypes.DWORD),
            ("ProcessCount", wintypes.DWORD),
            ("ThreadCount", wintypes.DWORD),
        ]

    class PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
            ("PrivateUsage", ctypes.c_size_t),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _psapi = ctypes.WinDLL("psapi", use_last_error=True)

    _kernel32.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(MEMORYSTATUSEX)]
    _kernel32.GlobalMemoryStatusEx.restype = wintypes.BOOL

    _kernel32.GetCurrentProcess.argtypes = []
    _kernel32.GetCurrentProcess.restype = wintypes.HANDLE

    _psapi.GetPerformanceInfo.argtypes = [
        ctypes.POINTER(PERFORMANCE_INFORMATION),
        wintypes.DWORD,
    ]
    _psapi.GetPerformanceInfo.restype = wintypes.BOOL

    _psapi.GetProcessMemoryInfo.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(PROCESS_MEMORY_COUNTERS_EX),
        wintypes.DWORD,
    ]
    _psapi.GetProcessMemoryInfo.restype = wintypes.BOOL

    def sample_host_memory() -> RawMemoryCounters | None:
        """Read host physical RAM and commit page counters. Returns None on failure."""
        mem = MEMORYSTATUSEX()
        mem.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if not _kernel32.GlobalMemoryStatusEx(ctypes.byref(mem)):
            return None
        perf = PERFORMANCE_INFORMATION()
        perf.cb = ctypes.sizeof(PERFORMANCE_INFORMATION)
        if not _psapi.GetPerformanceInfo(ctypes.byref(perf), perf.cb):
            return None
        page_size = int(perf.PageSize)
        if page_size <= 0:
            return None
        return RawMemoryCounters(
            available_ram=int(mem.ullAvailPhys),
            commit_limit_pages=int(perf.CommitLimit),
            committed_pages=int(perf.CommitTotal),
            page_size=page_size,
        )

    def sample_process_memory() -> RawProcessMemory | None:
        """Read current process working set and private commit bytes. Returns None on failure."""
        counters = PROCESS_MEMORY_COUNTERS_EX()
        counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS_EX)
        proc = _kernel32.GetCurrentProcess()
        if not _psapi.GetProcessMemoryInfo(proc, ctypes.byref(counters), counters.cb):
            return None
        return RawProcessMemory(
            working_set_bytes=int(counters.WorkingSetSize),
            private_commit_bytes=int(counters.PrivateUsage),
        )
else:
    def sample_host_memory() -> RawMemoryCounters | None:
        return None

    def sample_process_memory() -> RawProcessMemory | None:
        return None
