"""Offline admission arithmetic. A pass permits no launch or desktop operation."""

from dataclasses import dataclass
from enum import StrEnum


class Decision(StrEnum):
    FIT = "fit"
    UNKNOWN = "unknown"
    RAM = "ram"
    COMMIT = "commit"
    GPU = "gpu"


@dataclass(frozen=True, slots=True)
class Demand:
    """Incremental peak and independently chosen reserve, both in bytes."""

    peak: int
    reserve: int


@dataclass(frozen=True, slots=True)
class Profile:
    ram: Demand
    commit: Demand
    # None means a CPU-only profile. GPU profiles must name the measured owner.
    gpu: Demand | None = None
    gpu_owner: str | None = None


@dataclass(frozen=True, slots=True)
class Sample:
    captured_ms: int
    available_ram: int
    commit_limit: int
    committed: int
    gpu_budget: int | None = None
    gpu_used: int | None = None
    gpu_owner: str | None = None


def _count(value: object) -> bool:
    # bool is an int subclass. Reject it along with nonintegral/unknown readings.
    return type(value) is int and value >= 0


def _valid(demand: Demand) -> bool:
    return (
        isinstance(demand, Demand)
        and _count(demand.peak)
        and demand.peak > 0
        and _count(demand.reserve)
        and demand.reserve > 0
    )


def assess(
    profile: Profile, sample: Sample | None, *, now_ms: int, max_age_ms: int
) -> Decision:
    """Compare one coherent sample with a profile. Call again before each stage."""
    if sample is None or not all(
        _count(v)
        for v in (now_ms, max_age_ms, sample.captured_ms, sample.available_ram,
                  sample.commit_limit, sample.committed)
    ):
        return Decision.UNKNOWN
    if not 0 <= now_ms - sample.captured_ms <= max_age_ms:
        return Decision.UNKNOWN
    if not _valid(profile.ram) or not _valid(profile.commit):
        return Decision.UNKNOWN
    if sample.available_ram < profile.ram.peak + profile.ram.reserve:
        return Decision.RAM
    if sample.commit_limit - sample.committed < profile.commit.peak + profile.commit.reserve:
        return Decision.COMMIT
    if profile.gpu is None:
        return Decision.FIT if profile.gpu_owner is None else Decision.UNKNOWN
    budget, used = sample.gpu_budget, sample.gpu_used
    if (
        not _valid(profile.gpu)
        or not isinstance(profile.gpu_owner, str)
        or not profile.gpu_owner.strip()
        or sample.gpu_owner != profile.gpu_owner
        or budget is None or used is None
        or not _count(budget) or not _count(used)
    ):
        return Decision.UNKNOWN
    if budget - used < profile.gpu.peak + profile.gpu.reserve:
        return Decision.GPU
    return Decision.FIT
