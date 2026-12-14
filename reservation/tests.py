from datetime import UTC, datetime, timedelta
from unittest import TestCase
from zoneinfo import ZoneInfo

from common.exceptions import InvalidInput

from .validation import validate_reservation_interval


class ReservationIntervalTests(TestCase):
    now = datetime(2027, 1, 6, 9, tzinfo=UTC)

    def test_validates_inclusive_boundaries(self):
        for start, end in (
            (self.now, self.now + timedelta(minutes=30)),
            (self.now, self.now + timedelta(hours=4)),
            (self.now + timedelta(days=13, hours=23), self.now + timedelta(days=14)),
        ):
            with self.subTest(start=start, end=end):
                validate_reservation_interval(start_at=start, end_at=end, now=self.now)

    def test_rejects_past_start_or_end_outside_the_submission_horizon(self):
        for start, end in (
            (self.now - timedelta(minutes=30), self.now + timedelta(minutes=30)),
            (self.now + timedelta(days=14), self.now + timedelta(days=14, minutes=30)),
        ):
            with self.subTest(start=start, end=end), self.assertRaises(InvalidInput):
                validate_reservation_interval(start_at=start, end_at=end, now=self.now)

    def test_rejects_invalid_duration_alignment_or_naive_times(self):
        end = self.now + timedelta(hours=1)
        for start, finish in (
            (self.now, self.now),
            (self.now, self.now + timedelta(hours=4, minutes=30)),
            (self.now + timedelta(minutes=1), end),
            (self.now, end + timedelta(microseconds=1)),
            (self.now.replace(tzinfo=None), end),
        ):
            with self.subTest(start=start, end=finish), self.assertRaises(InvalidInput):
                validate_reservation_interval(start_at=start, end_at=finish, now=self.now)

    def test_compares_instants_when_a_local_time_repeats(self):
        eastern = ZoneInfo("America/New_York")
        start = datetime(2026, 11, 1, 1, 30, tzinfo=eastern, fold=0)
        end = datetime(2026, 11, 1, 1, 0, tzinfo=eastern, fold=1)

        validate_reservation_interval(start_at=start, end_at=end, now=start)
