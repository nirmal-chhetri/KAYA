"""One synthetic operation, a virtual clock and an in-memory receipt.

Events model the boundaries of a future adapter. There is no OS input, model,
persistence or authorization API here. A fresh scenario needs a fresh fixture.
"""

from dataclasses import dataclass
from enum import StrEnum
from itertools import groupby

from .admission import Decision


class EventKind(StrEnum):
    PROPOSAL = "proposal"  # Fake inference result for this fixture's approved toggle
    PERSISTED = "persisted"  # Simulated acknowledgement of a durable intent
    RELEASE = "release"  # Fake adapter entry
    TIMEOUT = "timeout"
    VERIFIED = "verified"  # Independent fixture reports the intended change
    REPLACED = "replaced"  # Same process, different target
    REVOKED = "revoked"
    DETECTOR_LOST = "detector_lost"
    WORKER_LOST = "worker_lost"
    PRESSURE = "pressure"
    STOP = "stop"
    CRASH = "crash"  # Reconstruct only the protected receipt, restart disarmed


class Receipt(StrEnum):
    EMPTY = "empty"
    PENDING = "pending"
    UNKNOWN = "unknown"
    VERIFIED = "verified"


@dataclass(frozen=True, slots=True)
class Event:
    at_ms: int
    kind: EventKind
    operation: str = "toggle-1"
    generation: int = 1


@dataclass(frozen=True, slots=True)
class Result:
    releases: tuple[int, ...]
    receipt: Receipt
    disarmed: bool


_INVALIDATE = {
    EventKind.REPLACED, EventKind.REVOKED, EventKind.DETECTOR_LOST,
    EventKind.PRESSURE, EventKind.STOP, EventKind.CRASH, EventKind.WORKER_LOST,
}


def replay(
    events: list[Event], *, admission: Decision, expires_ms: int, guide: bool
) -> Result:
    """Replay a pre-authorized test fixture. Expiry is exclusive.

    Invalidation wins equal-time races. Other events retain source order.
    Once invalidated this fixture cannot rearm, even on a late verification.
    """
    if type(expires_ms) is not int or expires_ms <= 0 or type(guide) is not bool:
        raise ValueError("invalid fixture")
    previous = -1
    for event in events:
        if (
            type(event.at_ms) is not int or event.at_ms < 0 or event.at_ms < previous
            or not isinstance(event.kind, EventKind)
            or type(event.generation) is not int or event.generation < 1
            or not isinstance(event.operation, str) or not event.operation.strip()
        ):
            raise ValueError("invalid event or clock order")
        previous = event.at_ms

    disarmed = guide or admission is not Decision.FIT
    proposed = False
    receipt = Receipt.EMPTY
    releases: list[int] = []  # Outside the simulated process, for test assertions only
    generation = 1
    for now, group in groupby(events, key=lambda event: event.at_ms):
        batch = list(group)
        if now >= expires_ms or any(
            e.kind in _INVALIDATE or (
                e.kind is EventKind.TIMEOUT
                and e.operation == "toggle-1" and e.generation == generation
            )
            for e in batch
        ):
            disarmed = True
        if any(e.kind is EventKind.CRASH for e in batch):
            generation += 1
            proposed = False
            if receipt is Receipt.PENDING:
                receipt = Receipt.UNKNOWN
        for event in batch:
            if event.operation != "toggle-1" or event.generation != generation:
                continue
            if event.kind is EventKind.VERIFIED and receipt is Receipt.UNKNOWN:
                receipt = Receipt.VERIFIED
                continue
            if disarmed:
                continue
            if event.kind is EventKind.PROPOSAL and receipt is Receipt.EMPTY:
                proposed = True
            elif event.kind is EventKind.PERSISTED and proposed and receipt is Receipt.EMPTY:
                receipt = Receipt.PENDING
            elif event.kind is EventKind.RELEASE and receipt is Receipt.PENDING:
                # Cross the uncertainty boundary before handing off to the fake device.
                receipt = Receipt.UNKNOWN
                disarmed = True
                releases.append(now)
    return Result(tuple(releases), receipt, disarmed)
