"""Read-only Windows host/process telemetry adapter and pure Sample conversion.

No NVML, CUDA, DXGI, network, or model imports. A failed OS call returns None;
it never produces a zero-usage reading or promotes admission to FIT.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from enum import StrEnum

from kaya.core.admission import Sample
from kaya.core.schemas import RectPhys

WDA_NONE: int = 0x00000000
WDA_EXCLUDEFROMCAPTURE: int = 0x00000011
DWMWA_EXTENDED_FRAME_BOUNDS: int = 9
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2: int = -4


class PowerSource(StrEnum):
    """Host AC/battery power classification (unknown defaults conservative)."""

    AC = "ac"
    BATTERY = "battery"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class DpiAwarenessResult:
    """Result of establishing per-monitor DPI awareness v2."""

    ok: bool
    per_monitor_v2: bool
    reason: str

    def __post_init__(self) -> None:
        if type(self.ok) is not bool:
            raise TypeError("ok must be a bool")
        if type(self.per_monitor_v2) is not bool:
            raise TypeError("per_monitor_v2 must be a bool")
        if type(self.reason) is not str or not self.reason.strip():
            raise ValueError("reason must be a non-empty str")
        if self.ok and not self.per_monitor_v2:
            raise ValueError("ok=True requires per_monitor_v2=True")


def _sign_extend_16(bits: int) -> int:
    masked = bits & 0xFFFF
    return masked - 0x10000 if masked & 0x8000 else masked


def decode_wm_nchittest_lparam(lparam: int) -> tuple[int, int]:
    """Decode signed 16-bit (x, y) virtual-desktop screen coordinates from WM_NCHITTEST."""
    if type(lparam) is not int:
        raise TypeError(f"lparam must be an int (got {type(lparam).__name__})")
    x = _sign_extend_16(lparam & 0xFFFF)
    y = _sign_extend_16((lparam >> 16) & 0xFFFF)
    return (x, y)


def classify_power_status(ac_line_status: int | None) -> PowerSource:
    """Classify Win32 SYSTEM_POWER_STATUS.ACLineStatus conservatively."""
    if type(ac_line_status) is not int:
        return PowerSource.UNKNOWN
    if ac_line_status == 1:
        return PowerSource.AC
    if ac_line_status == 0:
        return PowerSource.BATTERY
    return PowerSource.UNKNOWN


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

    class SYSTEM_POWER_STATUS(ctypes.Structure):
        _fields_ = [
            ("ACLineStatus", ctypes.c_ubyte),
            ("BatteryFlag", ctypes.c_ubyte),
            ("BatteryLifePercent", ctypes.c_ubyte),
            ("SystemStatusFlag", ctypes.c_ubyte),
            ("BatteryLifeTime", wintypes.DWORD),
            ("BatteryFullLifeTime", wintypes.DWORD),
        ]

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)

    _kernel32.GetSystemPowerStatus.argtypes = [ctypes.POINTER(SYSTEM_POWER_STATUS)]
    _kernel32.GetSystemPowerStatus.restype = wintypes.BOOL

    _user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    _user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL

    _user32.GetThreadDpiAwarenessContext.argtypes = []
    _user32.GetThreadDpiAwarenessContext.restype = ctypes.c_void_p

    _user32.AreDpiAwarenessContextsEqual.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    _user32.AreDpiAwarenessContextsEqual.restype = wintypes.BOOL

    _user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    _user32.SetWindowDisplayAffinity.restype = wintypes.BOOL

    _user32.GetWindowDisplayAffinity.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _user32.GetWindowDisplayAffinity.restype = wintypes.BOOL

    _dwmapi.DwmGetWindowAttribute.argtypes = [
        wintypes.HWND,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    _dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long

    def _is_valid_hwnd(hwnd: object) -> bool:
        return type(hwnd) is int and hwnd > 0

    def enable_per_monitor_dpi_v2() -> DpiAwarenessResult:
        """Enable Per-Monitor DPI Awareness v2 before GUI/toolkit initialization."""
        target = ctypes.c_void_p(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
        if _user32.SetProcessDpiAwarenessContext(target):
            return DpiAwarenessResult(ok=True, per_monitor_v2=True, reason="set_ok")
        current = _user32.GetThreadDpiAwarenessContext()
        if current and _user32.AreDpiAwarenessContextsEqual(current, target):
            return DpiAwarenessResult(ok=True, per_monitor_v2=True, reason="already_pmv2")
        err = ctypes.get_last_error()
        return DpiAwarenessResult(
            ok=False,
            per_monitor_v2=False,
            reason=f"dpi_v2_failed_err_{err}",
        )

    def sample_power_status() -> PowerSource:
        """Read AC/battery power source conservatively; failures return UNKNOWN."""
        status = SYSTEM_POWER_STATUS()
        if not _kernel32.GetSystemPowerStatus(ctypes.byref(status)):
            return PowerSource.UNKNOWN
        return classify_power_status(int(status.ACLineStatus))

    def query_window_dwm_bounds(hwnd: int) -> RectPhys | None:
        """Read DWMWA_EXTENDED_FRAME_BOUNDS physical rect, or None on invalid/failed call."""
        if not _is_valid_hwnd(hwnd):
            return None
        rect = wintypes.RECT()
        hr = _dwmapi.DwmGetWindowAttribute(
            hwnd,
            DWMWA_EXTENDED_FRAME_BOUNDS,
            ctypes.byref(rect),
            ctypes.sizeof(rect),
        )
        if hr != 0:
            return None
        if rect.right <= rect.left or rect.bottom <= rect.top:
            return None
        return RectPhys(
            left=int(rect.left),
            top=int(rect.top),
            right=int(rect.right),
            bottom=int(rect.bottom),
        )

    def query_window_display_affinity(hwnd: int) -> int | None:
        """Read current Win32 display affinity for hwnd, or None on invalid/failed call."""
        if not _is_valid_hwnd(hwnd):
            return None
        value = wintypes.DWORD(0)
        if not _user32.GetWindowDisplayAffinity(hwnd, ctypes.byref(value)):
            return None
        return int(value.value)

    def set_and_verify_display_affinity(
        hwnd: int, affinity: int = WDA_EXCLUDEFROMCAPTURE
    ) -> bool:
        """Apply SetWindowDisplayAffinity and verify via GetWindowDisplayAffinity read-back."""
        if not _is_valid_hwnd(hwnd) or type(affinity) is not int or affinity < 0:
            return False
        if not _user32.SetWindowDisplayAffinity(hwnd, affinity):
            return False
        readback = query_window_display_affinity(hwnd)
        return readback == affinity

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
    def enable_per_monitor_dpi_v2() -> DpiAwarenessResult:
        return DpiAwarenessResult(ok=False, per_monitor_v2=False, reason="non_windows")

    def sample_power_status() -> PowerSource:
        return PowerSource.UNKNOWN

    def query_window_dwm_bounds(hwnd: int) -> RectPhys | None:
        _ = hwnd
        return None

    def query_window_display_affinity(hwnd: int) -> int | None:
        _ = hwnd
        return None

    def set_and_verify_display_affinity(
        hwnd: int, affinity: int = WDA_EXCLUDEFROMCAPTURE
    ) -> bool:
        _ = (hwnd, affinity)
        return False

    def sample_host_memory() -> RawMemoryCounters | None:
        return None

    def sample_process_memory() -> RawProcessMemory | None:
        return None
