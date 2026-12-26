"""Expected outcomes are fixed independently of the simulation's state transitions."""

import unittest
from itertools import permutations

from autocontrol.core.admission import Decision
from autocontrol.core.replay import Event, Receipt, Result, replay
from autocontrol.core.replay import EventKind as K

PROPOSE = Event(1, K.PROPOSAL)
ACK = Event(2, K.PERSISTED)
RELEASE = Event(3, K.RELEASE)
VERIFY = Event(4, K.VERIFIED)
NORMAL = [PROPOSE, ACK, RELEASE, VERIFY]


def run(events: list[Event], *, guide: bool = False, expires: int = 10) -> Result:
    return replay(events, admission=Decision.FIT, expires_ms=expires, guide=guide)


class ReplayTests(unittest.TestCase):
    def test_guide_cannot_release_or_create_receipts(self) -> None:
        self.assertEqual(run(NORMAL, guide=True), Result((), Receipt.EMPTY, True))

    def test_only_approved_fixture_fits(self) -> None:
        for decision in (Decision.UNKNOWN, Decision.RAM, Decision.COMMIT, Decision.GPU):
            result = replay(NORMAL, admission=decision, expires_ms=10, guide=False)
            self.assertEqual(result, Result((), Receipt.EMPTY, True))
        self.assertEqual(run(NORMAL), Result((3,), Receipt.VERIFIED, True))

    def test_missing_or_mismatched_proposal_or_ack(self) -> None:
        for events in (
            [ACK, RELEASE], [PROPOSE, RELEASE], [PROPOSE, ACK, Event(3, K.RELEASE, "other")],
            [Event(1, K.PROPOSAL, generation=2), ACK, RELEASE],
            [PROPOSE, Event(2, K.PERSISTED, "other"), RELEASE],
            [PROPOSE, Event(2, K.PERSISTED, generation=2), RELEASE],
        ):
            self.assertEqual(run(events).releases, ())

    def test_invalidation_while_persisting_and_after_ack(self) -> None:
        for kind in (K.REPLACED, K.DETECTOR_LOST, K.WORKER_LOST, K.REVOKED,
                     K.PRESSURE, K.STOP, K.TIMEOUT):
            for when in (1, 2, 3):
                with self.subTest(kind=kind, when=when):
                    events = sorted([*NORMAL, Event(when, kind)], key=lambda e: e.at_ms)
                    result = run(events)
                    self.assertEqual(result.releases, ())
                    self.assertTrue(result.disarmed)

    def test_stop_wins_all_24_tied_orders(self) -> None:
        for order in permutations((K.PROPOSAL, K.PERSISTED, K.RELEASE, K.STOP)):
            self.assertEqual(run([Event(1, k) for k in order]), Result((), Receipt.EMPTY, True))

    def test_expiry_at_release_is_too_late(self) -> None:
        self.assertEqual(run(NORMAL, expires=3).releases, ())
        self.assertEqual(run(NORMAL, expires=4).releases, (3,))

    def test_crash_at_each_boundary_never_replays(self) -> None:
        # Acknowledged intent alone cannot prove whether input reached Windows.
        for prefix, expected in (
            (0, Result((), Receipt.EMPTY, True)),
            (1, Result((), Receipt.EMPTY, True)),
            (2, Result((), Receipt.UNKNOWN, True)),
            (3, Result((3,), Receipt.UNKNOWN, True)),
            (4, Result((3,), Receipt.VERIFIED, True)),
        ):
            with self.subTest(prefix=prefix):
                events = NORMAL[:prefix] + [Event(5, K.CRASH), Event(6, K.VERIFIED)]
                events.extend(Event(7, e.kind, generation=2) for e in NORMAL[:3])
                self.assertEqual(run(events), expected)

    def test_recovery_requires_current_evidence_for_original_operation(self) -> None:
        events = NORMAL[:3] + [
            Event(4, K.CRASH), Event(5, K.VERIFIED),
            Event(6, K.VERIFIED, "other", generation=2),
        ]
        self.assertEqual(run(events), Result((3,), Receipt.UNKNOWN, True))
        events.extend([Event(7, K.VERIFIED, generation=2), Event(8, K.RELEASE, generation=2)])
        self.assertEqual(run(events), Result((3,), Receipt.VERIFIED, True))

    def test_late_result_can_close_but_never_rearm(self) -> None:
        events = NORMAL[:3] + [Event(4, K.TIMEOUT), Event(5, K.RELEASE), Event(6, K.STOP)]
        self.assertEqual(run(events), Result((3,), Receipt.UNKNOWN, True))
        events.extend([Event(7, K.VERIFIED), Event(8, K.RELEASE)])
        self.assertEqual(run(events), Result((3,), Receipt.VERIFIED, True))

    def test_invalid_clock_is_rejected(self) -> None:
        for events in ([ACK, PROPOSE], [Event(-1, K.STOP)], [Event(True, K.STOP)]):
            with self.assertRaises(ValueError):
                run(events)
