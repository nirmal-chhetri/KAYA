"""Offline tests for BoundedChildSupervisor using a fake ProcessBackend."""

import unittest
from collections.abc import Sequence

from autocontrol.supervisor import BoundedChildSupervisor, ChildHandle, SupervisorState


class _FakeChild:
    def __init__(self, pid: int, *, exit_on_terminate: bool = True) -> None:
        self._pid = pid
        self._exit_on_terminate = exit_on_terminate
        self._exit_code: int | None = None
        self.terminated = False
        self.closed = False

    @property
    def pid(self) -> int:
        return self._pid

    def poll(self) -> int | None:
        return self._exit_code

    def terminate(self) -> None:
        self.terminated = True
        if self._exit_on_terminate:
            self._exit_code = 1

    def force_exit(self, code: int = 9) -> None:
        self._exit_code = code

    def close(self) -> None:
        self.closed = True


class _FakeBackend:
    def __init__(
        self,
        *,
        fail_error: Exception | None = None,
        exit_on_terminate: bool = True,
    ) -> None:
        self.fail_error = fail_error
        self.exit_on_terminate = exit_on_terminate
        self.children: list[_FakeChild] = []
        self.last_memory_limit: int | None = None

    def spawn(
        self,
        args: Sequence[str],
        *,
        memory_limit_bytes: int | None = None,
    ) -> ChildHandle:
        self.last_memory_limit = memory_limit_bytes
        if self.fail_error is not None:
            raise self.fail_error
        child = _FakeChild(1000 + len(self.children), exit_on_terminate=self.exit_on_terminate)
        self.children.append(child)
        return child


class SupervisorTests(unittest.TestCase):
    def test_start_stop_and_monotonic_generation(self) -> None:
        backend = _FakeBackend()
        sup = BoundedChildSupervisor(backend)
        self.assertEqual(sup.state, SupervisorState.STOPPED)

        gen1 = sup.start(["dummy.exe"], memory_limit_bytes=1024)
        self.assertEqual(gen1, 1)
        self.assertEqual(sup.state, SupervisorState.RUNNING)
        self.assertEqual(backend.last_memory_limit, 1024)
        self.assertTrue(sup.stop(timeout_ms=100))
        self.assertEqual(sup.state, SupervisorState.STOPPED)
        self.assertTrue(backend.children[0].terminated)
        self.assertTrue(backend.children[0].closed)

        gen2 = sup.start(["dummy.exe"])
        self.assertEqual(gen2, 2)
        self.assertTrue(sup.stop(timeout_ms=100))

    def test_concurrent_launch_rejected(self) -> None:
        sup = BoundedChildSupervisor(_FakeBackend())
        sup.start(["dummy.exe"])
        with self.assertRaises(RuntimeError):
            sup.start(["dummy.exe"])
        self.assertTrue(sup.stop(timeout_ms=100))

    def test_launch_or_job_assign_failure_quarantines(self) -> None:
        backend = _FakeBackend(fail_error=OSError("AssignProcessToJobObject failed"))
        sup = BoundedChildSupervisor(backend)
        with self.assertRaises(OSError):
            sup.start(["dummy.exe"])
        self.assertEqual(sup.state, SupervisorState.FAILED)
        self.assertIsNone(sup.pid)
        with self.assertRaises(RuntimeError):
            sup.start(["dummy.exe"])

    def test_stop_timeout_quarantines_supervisor(self) -> None:
        backend = _FakeBackend(exit_on_terminate=False)
        sup = BoundedChildSupervisor(backend)
        sup.start(["stubborn.exe"])
        self.assertFalse(sup.stop(timeout_ms=30))
        self.assertEqual(sup.state, SupervisorState.FAILED)
        self.assertTrue(backend.children[0].terminated)
        self.assertFalse(backend.children[0].closed)
        with self.assertRaises(RuntimeError):
            sup.start(["dummy.exe"])

    def test_unexpected_exit_detected_by_refresh(self) -> None:
        backend = _FakeBackend()
        sup = BoundedChildSupervisor(backend)
        sup.start(["dummy.exe"])
        backend.children[0].force_exit(code=2)
        self.assertEqual(sup.refresh(), SupervisorState.STOPPED)
        self.assertTrue(backend.children[0].closed)
        self.assertIsNone(sup.pid)
