from datetime import UTC, datetime, timedelta, timezone as datetime_timezone
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import OperationalError, migrations, models
from django.db.migrations.loader import MigrationLoader
from django.test import SimpleTestCase
from django.utils import timezone

from common.exceptions import InvalidInput
from org.models import LabMembership

from .models import LeaveRequest
from .selectors import has_approved_leave_conflict, has_leave_request_conflict


class LeaveRequestModelTests(SimpleTestCase):
    def test_exact_fields_and_primary_key(self):
        self.assertEqual(
            {field.name for field in LeaveRequest._meta.local_fields},
            {
                "id", "membership", "start_at", "end_at", "effective_end_at", "reason",
                "status", "approval_method", "created_at", "reviewed_by", "reviewed_at",
                "review_reason", "terminated_at", "termination_reason", "lab_name_snapshot",
                "cancelled_reservation_count",
            },
        )
        self.assertIsInstance(LeaveRequest._meta.pk, models.BigAutoField)
        self.assertEqual(LeaveRequest._meta.pk.name, "id")

    def test_time_fields_and_defaults(self):
        for name in (
            "start_at", "end_at", "effective_end_at", "created_at", "reviewed_at", "terminated_at"
        ):
            with self.subTest(field=name):
                field = LeaveRequest._meta.get_field(name)
                self.assertIsInstance(field, models.DateTimeField)
                self.assertEqual(field.null, name in ("reviewed_at", "terminated_at"))
                self.assertFalse(field.has_db_default())
                if name == "created_at":
                    self.assertIs(field.default, timezone.now)
                else:
                    self.assertFalse(field.has_default())
        self.assertIsNone(LeaveRequest().effective_end_at)

    def test_text_fields_validate_required_values_and_length(self):
        for name, field_type, length, optional in (
            ("reason", models.TextField, 500, False),
            ("review_reason", models.TextField, 500, True),
            ("termination_reason", models.CharField, 64, True),
            ("lab_name_snapshot", models.CharField, 100, False),
        ):
            with self.subTest(field=name):
                field = LeaveRequest._meta.get_field(name)
                self.assertIsInstance(field, field_type)
                self.assertEqual(field.max_length, length)
                self.assertFalse(field.null)
                self.assertEqual(field.blank, optional)
                self.assertEqual(field.has_default(), optional)
                self.assertEqual(field.clean("假" * length, None), "假" * length)
                with self.assertRaises(ValidationError):
                    field.clean("假" * (length + 1), None)
                if optional:
                    self.assertEqual(field.default, "")
                else:
                    with self.assertRaises(ValidationError):
                        field.clean("", None)

    def test_status_and_approval_method_choices(self):
        self.assertEqual(
            LeaveRequest.Status.values,
            [
                "PENDING", "APPROVED", "REJECTED", "WITHDRAWN", "CANCELLED", "EXPIRED",
                "COMPLETED", "TERMINATED",
            ],
        )
        self.assertEqual(LeaveRequest.ApprovalMethod.values, ["MANUAL", "SOLE_LEADER"])
        for name, choices in (
            ("status", LeaveRequest.Status.choices),
            ("approval_method", LeaveRequest.ApprovalMethod.choices),
        ):
            with self.subTest(field=name):
                field = LeaveRequest._meta.get_field(name)
                self.assertIsInstance(field, models.CharField)
                self.assertEqual(field.max_length, 16)
                self.assertEqual(field.choices, choices)
                self.assertFalse(field.null)
                self.assertFalse(field.blank)
                self.assertFalse(field.has_db_default())
        status = LeaveRequest._meta.get_field("status")
        approval_method = LeaveRequest._meta.get_field("approval_method")
        self.assertEqual(status.default, LeaveRequest.Status.PENDING)
        self.assertFalse(approval_method.has_default())

    def test_foreign_keys_protect_membership_and_reviewer(self):
        for name, target, nullable in (
            ("membership", LabMembership, False),
            ("reviewed_by", get_user_model(), True),
        ):
            with self.subTest(field=name):
                field = LeaveRequest._meta.get_field(name)
                self.assertIsInstance(field, models.ForeignKey)
                self.assertIs(field.remote_field.model, target)
                self.assertIs(field.remote_field.on_delete, models.PROTECT)
                self.assertEqual(field.null, nullable)
                self.assertTrue(field.db_constraint)

    def test_initial_migration_depends_on_org_and_swappable_user(self):
        loader = MigrationLoader(None)
        key = ("leave", "0001_initial")
        migration = loader.disk_migrations[key]
        self.assertTrue(migration.initial)
        self.assertCountEqual(
            migration.dependencies,
            [("org", "0001_initial"), migrations.swappable_dependency(settings.AUTH_USER_MODEL)],
        )
        self.assertEqual(
            {parent.key for parent in loader.graph.node_map[key].parents},
            {("org", "0001_initial"), ("accounts", "0001_initial")},
        )


class LeaveConflictInputTests(SimpleTestCase):
    selectors = (has_approved_leave_conflict, has_leave_request_conflict)

    def setUp(self):
        self.now = datetime(2030, 6, 10, 12, tzinfo=UTC)
        self.target = {
            "membership_id": 1,
            "start_at": self.now + timedelta(minutes=30),
            "end_at": self.now + timedelta(hours=1),
            "now": self.now,
        }

    def assert_invalid_input(self, selector, **fields):
        with patch.object(LeaveRequest.objects, "filter") as query:
            with self.assertRaises(InvalidInput):
                selector(**(self.target | fields))
            query.assert_not_called()

    def test_membership_id_must_be_a_positive_signed_bigint(self):
        for selector in self.selectors:
            for value in (None, False, True, 0, -1, 1.0, "1", 2**63):
                with self.subTest(selector=selector.__name__, value=value):
                    self.assert_invalid_input(selector, membership_id=value)

    def test_exclusion_id_must_be_a_positive_signed_bigint_or_none(self):
        for value in (False, True, 0, -1, 1.0, "1", 2**63):
            with self.subTest(value=value):
                self.assert_invalid_input(has_leave_request_conflict, exclude_request_id=value)

    def test_times_must_be_aware_datetimes(self):
        for selector in self.selectors:
            for field in ("start_at", "end_at", "now"):
                for value in (None, self.now.date(), str(self.now), self.now.replace(tzinfo=None)):
                    with self.subTest(selector=selector.__name__, field=field, value=value):
                        self.assert_invalid_input(selector, **{field: value})

    def test_interval_must_increase_in_absolute_time(self):
        other_zone = datetime_timezone(timedelta(hours=8))
        start_at = self.target["start_at"]
        for selector in self.selectors:
            for end_at in (
                start_at, start_at.astimezone(other_zone), self.now.astimezone(other_zone)
            ):
                with self.subTest(selector=selector.__name__, end_at=end_at):
                    self.assert_invalid_input(selector, end_at=end_at)

    def test_valid_repeated_local_time_uses_absolute_order(self):
        zone = ZoneInfo("America/New_York")
        start_at = datetime(2026, 11, 1, 1, 45, 30, tzinfo=zone, fold=0)
        end_at = datetime(2026, 11, 1, 1, 15, 14, tzinfo=zone, fold=1)
        for selector in self.selectors:
            with self.subTest(selector=selector.__name__):
                with patch.object(LeaveRequest.objects, "filter") as query:
                    query.return_value.exists.return_value = True
                    self.assertTrue(
                        selector(
                            membership_id=2**63 - 1, start_at=start_at, end_at=end_at, now=start_at
                        )
                    )
                    query.assert_called_once()

    def test_target_ending_at_or_before_now_has_no_remaining_conflict(self):
        for selector in self.selectors:
            for end_at in (self.now - timedelta(seconds=1), self.now):
                with self.subTest(selector=selector.__name__, end_at=end_at):
                    self.assertFalse(
                        selector(
                            membership_id=1,
                            start_at=self.now - timedelta(minutes=1),
                            end_at=end_at,
                            now=self.now,
                        )
                    )

    def test_database_failure_propagates_unchanged(self):
        for selector in self.selectors:
            with self.subTest(selector=selector.__name__):
                failure = OperationalError("simulated query failure")
                with patch.object(LeaveRequest.objects, "filter") as query:
                    query.return_value.exists.side_effect = failure
                    with self.assertRaises(OperationalError) as caught:
                        selector(**self.target)
                    self.assertIs(caught.exception, failure)
