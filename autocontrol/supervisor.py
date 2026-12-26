"""Bounded child process supervisor with Win32 Job Object containment."""

from __future__ import annotations

import subprocess
import sys
import time
from collections.abc import Sequence
from enum import StrEnum
from typing import Protocol


class SupervisorState(StrEnum):
    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"
    FAILED = "failed"


class ChildHandle(Protocol):
    """Minimal handle interface for an owned child process."""

    @property
    def pid(self) -> int: ...

    def poll(self) -> int | None: ...

    def terminate(self) -> None: ...

    def close(self) -> None: ...


class ProcessBackend(Protocol):
    """Backend used by BoundedChildSupervisor to launch and contain a child."""

    def spawn(
        self,
        args: Sequence[str],
        *,
        memory_limit_bytes: int | None = None,
    ) -> ChildHandle: ...


class BoundedChildSupervisor:
    """Owns at most one child process with strict generation tracking and quarantine."""

    def __init__(self, backend: ProcessBackend) -> None:
        self._backend = backend
        self._state: SupervisorState = SupervisorState.STOPPED
        self._worker_gen: int = 0
        self._child: ChildHandle | None = None

    @property
    def state(self) -> SupervisorState:
        return self._state

    @property
    def worker_gen(self) -> int:
        return self._worker_gen

    @property
    def pid(self) -> int | None:
        return None if self._child is None else self._child.pid

    def refresh(self) -> SupervisorState:
        """Detect unexpected exit of the active child."""
        if (
            self._state is SupervisorState.RUNNING
            and self._child is not None
            and self._child.poll() is not None
        ):
                self._child.close()
                self._child = None
                self._state = SupervisorState.STOPPED
        return self._state

    def start(
        self,
        args: Sequence[str],
        *,
        memory_limit_bytes: int | None = None,
    ) -> int:
        """Launch a new child process and return its monotonic worker generation."""
        self.refresh()
        if self._state is not SupervisorState.STOPPED:
            raise RuntimeError(f"cannot start child in state {self._state}")
        if not args:
            raise ValueError("args must not be empty")
        if memory_limit_bytes is not None and (
            type(memory_limit_bytes) is not int or memory_limit_bytes <= 0
        ):
            raise ValueError("memory_limit_bytes must be a positive int")

        self._worker_gen += 1
        self._state = SupervisorState.STARTING
        try:
            child = self._backend.spawn(args, memory_limit_bytes=memory_limit_bytes)
        except Exception:
            self._child = None
            self._state = SupervisorState.FAILED
            raise

        self._child = child
        self._state = SupervisorState.RUNNING
        return self._worker_gen

    def stop(self, *, timeout_ms: int = 2000) -> bool:
        """Terminate the owned child and confirm exit within timeout_ms.

        Returns True when confirmed stopped, False if quarantined in FAILED state.
        """
        if type(timeout_ms) is not int or timeout_ms <= 0:
            raise ValueError("timeout_ms must be a positive int")
        if self._child is None:
            return self._state is SupervisorState.STOPPED

        self._state = SupervisorState.STOPPING
        child = self._child
        if child.poll() is None:
            child.terminate()

        deadline = time.monotonic() + (timeout_ms / 1000.0)
        while child.poll() is None:
            if time.monotonic() >= deadline:
                self._state = SupervisorState.FAILED
                return False
            time.sleep(0.01)

        child.close()
        self._child = None
        self._state = SupervisorState.STOPPED
        return True


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    _JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
    _PROCESS_SET_QUOTA = 0x0100
    _PROCESS_TERMINATE = 0x0001
    _SYNCHRONIZE = 0x00100000

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE

    _kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    _kernel32.SetInformationJobObject.restype = wintypes.BOOL

    _kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _kernel32.AssignProcessToJobObject.restype = wintypes.BOOL

    _kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.TerminateJobObject.restype = wintypes.BOOL

    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE

    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL

    class _Win32JobChild:
        def __init__(self, proc: subprocess.Popen[bytes], job_handle: int) -> None:
            self._proc = proc
            self._job_handle: int | None = job_handle

        @property
        def pid(self) -> int:
            return self._proc.pid

        def poll(self) -> int | None:
            return self._proc.poll()

        def terminate(self) -> None:
            if self._job_handle is not None:
                _kernel32.TerminateJobObject(self._job_handle, 1)
            if self._proc.poll() is None:
                self._proc.terminate()

        def close(self) -> None:
            if self._job_handle is not None:
                _kernel32.CloseHandle(self._job_handle)
                self._job_handle = None

    class Win32JobBackend:
        """Spawns a child assigned to an anonymous kill-on-close Win32 Job Object."""

        def spawn(
            self,
            args: Sequence[str],
            *,
            memory_limit_bytes: int | None = None,
        ) -> ChildHandle:
            job = _kernel32.CreateJobObjectW(None, None)
            if not job:
                err = ctypes.get_last_error()
                raise OSError(err, "CreateJobObjectW failed")

            info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            flags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if memory_limit_bytes is not None:
                flags |= _JOB_OBJECT_LIMIT_JOB_MEMORY
                info.JobMemoryLimit = memory_limit_bytes
            info.BasicLimitInformation.LimitFlags = flags

            if not _kernel32.SetInformationJobObject(
                job,
                _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(info),
                ctypes.sizeof(info),
            ):
                err = ctypes.get_last_error()
                _kernel32.CloseHandle(job)
                raise OSError(err, "SetInformationJobObject failed")

            proc: subprocess.Popen[bytes] | None = None
            proc_handle: int | None = None
            try:
                proc = subprocess.Popen(list(args), close_fds=True)
                proc_handle = _kernel32.OpenProcess(
                    _PROCESS_SET_QUOTA | _PROCESS_TERMINATE | _SYNCHRONIZE,
                    False,
                    proc.pid,
                )
                if not proc_handle:
                    err = ctypes.get_last_error()
                    raise OSError(err, "OpenProcess failed")
                if not _kernel32.AssignProcessToJobObject(job, proc_handle):
                    err = ctypes.get_last_error()
                    raise OSError(err, "AssignProcessToJobObject failed")
            except Exception:
                if proc is not None and proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=2.0)
                if proc_handle:
                    _kernel32.CloseHandle(proc_handle)
                _kernel32.CloseHandle(job)
                raise

            _kernel32.CloseHandle(proc_handle)
            return _Win32JobChild(proc, int(job))
