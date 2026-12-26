"""Pure synthetic tests for Windows telemetry conversion and admission fail-closed behavior."""

import unittest
from dataclasses import replace

from autocontrol.core.admission import Decision, Demand, Profile, assess
from autocontrol.platform_win32 import (
    GpuMemoryReading,
    RawMemoryCounters,
    build_sample,
)

CPU_PROFILE = Profile(Demand(100, 50), Demand(4096, 4096))
GPU_PROFILE = replace(CPU_PROFILE, gpu=Demand(512, 128), gpu_owner="server:1/adapter:0")

VALID_RAW = RawMemoryCounters(
    available_ram=150,
    commit_limit_pages=10,
    committed_pages=8,
    page_size=4096,
)
VALID_GPU = GpuMemoryReading(budget_bytes=1024, used_bytes=384, owner="server:1/adapter:0")


class TelemetryTests(unittest.TestCase):
    def test_valid_page_conversion_fits_exact_boundary(self) -> None:
        sample = build_sample(90, VALID_RAW, VALID_GPU)
        self.assertIsNotNone(sample)
        assert sample is not None
        self.assertEqual(sample.commit_limit, 40960)
        self.assertEqual(sample.committed, 32768)
        self.assertEqual(assess(GPU_PROFILE, sample, now_ms=100, max_age_ms=10), Decision.FIT)

    def test_failed_bool_call_none_never_promotes(self) -> None:
        sample = build_sample(100, None)
        self.assertIsNone(sample)
        self.assertEqual(assess(CPU_PROFILE, sample, now_ms=100, max_age_ms=10), Decision.UNKNOWN)

    def test_invalid_raw_counts_and_page_size_rejected(self) -> None:
        for bad in (
            replace(VALID_RAW, page_size=0),
            replace(VALID_RAW, page_size=-4096),
            replace(VALID_RAW, page_size=True),
            replace(VALID_RAW, available_ram=-1),
            replace(VALID_RAW, commit_limit_pages=False),
            replace(VALID_RAW, committed_pages=-1),
        ):
            with self.subTest(bad=bad):
                sample = build_sample(100, bad)
                self.assertIsNone(sample)
                self.assertEqual(
                    assess(CPU_PROFILE, sample, now_ms=100, max_age_ms=10), Decision.UNKNOWN
                )

    def test_stale_clock_and_wrong_gpu_owner_blocked(self) -> None:
        stale = build_sample(80, VALID_RAW, VALID_GPU)
        self.assertEqual(assess(GPU_PROFILE, stale, now_ms=100, max_age_ms=10), Decision.UNKNOWN)

        for owner in ("server:2/adapter:0", "server:1/adapter:1", "coordinator"):
            with self.subTest(owner=owner):
                sample = build_sample(100, VALID_RAW, replace(VALID_GPU, owner=owner))
                self.assertEqual(
                    assess(GPU_PROFILE, sample, now_ms=100, max_age_ms=10), Decision.UNKNOWN
                )

    def test_invalid_gpu_reading_returns_none(self) -> None:
        for bad_gpu in (
            replace(VALID_GPU, owner=""),
            replace(VALID_GPU, owner="   "),
            replace(VALID_GPU, budget_bytes=-1),
            replace(VALID_GPU, used_bytes=True),
        ):
            with self.subTest(bad_gpu=bad_gpu):
                self.assertIsNone(build_sample(100, VALID_RAW, bad_gpu))
