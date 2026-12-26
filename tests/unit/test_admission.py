"""Synthetic bytes only. No allocation proportional to the numbers under test."""

import unittest
from dataclasses import replace

from autocontrol.core.admission import Decision, Demand, Profile, Sample, assess

CPU = Profile(Demand(70, 30), Demand(200, 50))
GPU = replace(CPU, gpu=Demand(120, 30), gpu_owner="server:1/adapter:0")
BASE = Sample(90, 100, 1000, 750, 200, 50, "server:1/adapter:0")


def check(sample: Sample | None, profile: Profile = GPU) -> Decision:
    return assess(profile, sample, now_ms=100, max_age_ms=10)


class AdmissionTests(unittest.TestCase):
    def test_exact_boundary_and_one_byte_short(self) -> None:
        self.assertEqual(check(BASE), Decision.FIT)
        self.assertEqual(check(replace(BASE, available_ram=99)), Decision.RAM)
        self.assertEqual(check(replace(BASE, committed=751)), Decision.COMMIT)
        self.assertEqual(check(replace(BASE, gpu_used=51)), Decision.GPU)

    def test_unknown_or_invalid_telemetry_cannot_promote(self) -> None:
        for sample in (
            None, replace(BASE, captured_ms=89), replace(BASE, captured_ms=101),
            replace(BASE, gpu_budget=None), replace(BASE, gpu_used=-1),
            replace(BASE, committed=False), replace(BASE, gpu_owner="coordinator"),
            replace(BASE, gpu_owner="server:2/adapter:0"),
            replace(BASE, gpu_owner="server:1/adapter:1"),
        ):
            with self.subTest(sample=sample):
                self.assertEqual(check(sample), Decision.UNKNOWN)

    def test_cpu_works_without_gpu_readings(self) -> None:
        sample = Sample(100, 100, 1000, 750)
        self.assertEqual(check(sample, CPU), Decision.FIT)
        self.assertEqual(check(sample, GPU), Decision.UNKNOWN)

    def test_missing_profile_limits(self) -> None:
        for profile in (
            replace(CPU, ram=Demand(70, 0)), replace(CPU, commit=Demand(-1, 5)),
            replace(GPU, gpu=None), replace(GPU, gpu_owner=None),
        ):
            self.assertEqual(check(BASE, profile), Decision.UNKNOWN)

    def test_budget_reduction_after_initial_fit(self) -> None:
        self.assertEqual(check(BASE), Decision.FIT)
        self.assertEqual(check(replace(BASE, gpu_budget=49)), Decision.GPU)
        self.assertEqual(check(replace(BASE, commit_limit=740)), Decision.COMMIT)
