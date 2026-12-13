from datetime import UTC, datetime, timedelta

from django.test import SimpleTestCase

from common.exceptions import InvalidInput

from .selectors import (
    get_active_usage,
    has_active_usage_for_member,
    has_active_usage_in_lab,
    has_usage_leave_conflict,
)


class UsageSelectorInputTests(SimpleTestCase):
    def test_occupation_queries_reject_invalid_ids(self):
        for selector in (get_active_usage, has_active_usage_for_member, has_active_usage_in_lab):
            for value in (True, "1", 0, -1, 2**63):
                with self.subTest(selector=selector.__name__, value=value), self.assertRaises(InvalidInput):
                    selector(value)

    def test_leave_query_rejects_invalid_id_and_interval_before_querying(self):
        start_at = datetime(2026, 12, 12, 10, tzinfo=UTC)
        valid = {
            "membership_id": 1, "start_at": start_at,
            "end_at": start_at + timedelta(hours=1), "now": start_at,
        }
        for changes in (
            {"membership_id": True},
            {"start_at": start_at.replace(tzinfo=None)},
            {"now": None},
            {"end_at": start_at},
            {"end_at": start_at - timedelta(hours=1)},
        ):
            with self.subTest(changes=changes), self.assertRaises(InvalidInput):
                has_usage_leave_conflict(**(valid | changes))
