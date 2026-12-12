from datetime import UTC, datetime, timedelta

from django.contrib.auth import get_user_model
from django.db import IntegrityError, connection, transaction
from django.db.models.deletion import ProtectedError
from django.test.utils import CaptureQueriesContext

from org.models import Lab, LabMembership
from tests.mysql import MySQLTransactionTestCase

from .models import LeaveRequest
from .selectors import has_approved_leave_conflict, has_leave_request_conflict


class LeaveMySQLTests(MySQLTransactionTestCase):
    def setUp(self):
        super().setUp()
        self.now = datetime(2030, 6, 10, 12, tzinfo=UTC)
        self.member = get_user_model().objects.create_user(username="member")
        self.reviewer = get_user_model().objects.create_user(username="reviewer")
        self.lab = Lab.objects.create(name="Materials", created_by=self.member)
        self.membership = LabMembership.objects.create(
            user=self.member, lab=self.lab, joined_at=self.at(-120)
        )

    def at(self, minutes):
        return self.now + timedelta(minutes=minutes)

    def create_leave(self, start, end, *, status=LeaveRequest.Status.APPROVED, **overrides):
        fields = {
            "membership": self.membership,
            "start_at": self.at(start),
            "end_at": self.at(end),
            "effective_end_at": self.at(end),
            "status": status,
            "approval_method": LeaveRequest.ApprovalMethod.MANUAL,
            "reason": "请假原因",
            "lab_name_snapshot": self.lab.name,
        }
        return LeaveRequest.objects.create(**(fields | overrides))

    def target(self, start, end, *, membership=None):
        return {
            "membership_id": (membership or self.membership).pk,
            "start_at": self.at(start),
            "end_at": self.at(end),
            "now": self.now,
        }

    def test_leave_table_uses_innodb(self):
        self.assert_innodb_tables(LeaveRequest)

    def test_historical_membership_and_reviewer_are_protected_in_django_and_mysql(self):
        leave = self.create_leave(
            -60, -30, status=LeaveRequest.Status.COMPLETED, reviewed_by=self.reviewer
        )
        for parent, delete_sql in (
            (self.membership, "DELETE FROM org_labmembership WHERE id = %s"),
            (self.reviewer, "DELETE FROM accounts_user WHERE id = %s"),
        ):
            with self.subTest(parent=parent._meta.label):
                with self.assertRaises(ProtectedError) as protected:
                    parent.delete()
                self.assertIn(leave, protected.exception.protected_objects)

                with connection.cursor() as cursor:
                    with self.assertRaises(IntegrityError) as foreign_key_error:
                        cursor.execute(delete_sql, [parent.pk])
                self.assertIn(foreign_key_error.exception.args[0], (1217, 1451))
        leave.refresh_from_db()
        self.assertEqual(leave.membership_id, self.membership.pk)
        self.assertEqual(leave.reviewed_by_id, self.reviewer.pk)

    def test_time_constraints_reject_invalid_rows(self):
        for start, end, effective_end, status in (
            (30, 30, 30, "CANCELLED"),
            (30, 29, 29, "TERMINATED"),
            (30, 60, 61, "COMPLETED"),
            (30, 60, 29, "APPROVED"),
            (30, 60, 30, "APPROVED"),
            (30, 60, 29, "PENDING"),
            (30, 60, 30, "PENDING"),
        ):
            with self.subTest(start=start, end=end, effective_end=effective_end, status=status):
                with self.assertRaises(IntegrityError) as caught, transaction.atomic():
                    self.create_leave(
                        start, end, status=status, effective_end_at=self.at(effective_end)
                    )
                self.assertEqual(caught.exception.args[0], 3819)
        self.assertEqual(LeaveRequest.objects.count(), 0)

    def test_terminal_records_can_represent_no_effective_interval(self):
        for status, cutoff in (("CANCELLED", 0), ("TERMINATED", 10), ("COMPLETED", 30)):
            with self.subTest(status=status):
                leave = self.create_leave(
                    30, 60, status=status, effective_end_at=self.at(cutoff),
                    terminated_at=self.at(cutoff),
                )
                leave.refresh_from_db()
                self.assertEqual(leave.start_at, self.at(30))
                self.assertEqual(leave.end_at, self.at(60))
                self.assertEqual(leave.effective_end_at, self.at(cutoff))
                self.assertEqual(leave.terminated_at, self.at(cutoff))

    def test_future_approved_leave_conflicts(self):
        self.create_leave(30, 60)
        self.assertTrue(has_approved_leave_conflict(**self.target(30, 60)))

    def test_leave_start_includes_now(self):
        self.create_leave(0, 60)
        self.assertTrue(has_approved_leave_conflict(**self.target(0, 15)))

    def test_pending_leave_only_conflicts_with_leave_requests(self):
        self.create_leave(30, 60, status=LeaveRequest.Status.PENDING)
        target = self.target(45, 75)
        self.assertFalse(has_approved_leave_conflict(**target))
        self.assertTrue(has_leave_request_conflict(**target))

    def test_unsynchronized_approved_leave_at_or_past_cutoff_does_not_conflict(self):
        self.create_leave(-60, 0)
        self.create_leave(-60, -30)
        for target in (self.target(-55, 10), self.target(-45, -15), self.target(0, 30)):
            with self.subTest(target=target):
                self.assertFalse(has_approved_leave_conflict(**target))
                self.assertFalse(has_leave_request_conflict(**target))

    def test_pending_leave_at_or_past_start_no_longer_conflicts(self):
        self.create_leave(0, 60, status=LeaveRequest.Status.PENDING)
        self.create_leave(-30, 60, status=LeaveRequest.Status.PENDING)
        self.assertFalse(has_leave_request_conflict(**self.target(10, 40)))

    def test_every_terminal_state_is_ignored(self):
        for status in ("REJECTED", "WITHDRAWN", "CANCELLED", "EXPIRED", "COMPLETED", "TERMINATED"):
            with self.subTest(status=status):
                self.create_leave(30, 60, status=status)
                self.assertFalse(has_approved_leave_conflict(**self.target(35, 45)))
                self.assertFalse(has_leave_request_conflict(**self.target(35, 45)))

    def test_adjacent_and_disjoint_intervals_do_not_conflict(self):
        self.create_leave(30, 60)
        for start, end in ((5, 15), (5, 30), (60, 75), (70, 100)):
            with self.subTest(start=start, end=end):
                self.assertFalse(has_approved_leave_conflict(**self.target(start, end)))
                self.assertFalse(has_leave_request_conflict(**self.target(start, end)))

    def test_partial_overlap_and_containment_in_both_directions(self):
        self.create_leave(30, 60)
        for start, end in ((20, 40), (50, 70), (20, 70), (40, 50)):
            with self.subTest(start=start, end=end):
                self.assertTrue(has_approved_leave_conflict(**self.target(start, end)))
                self.assertTrue(has_leave_request_conflict(**self.target(start, end)))

    def test_shortened_effective_cutoff_applies_even_if_approved_remains(self):
        leave = self.create_leave(-30, 60, effective_end_at=self.at(15))
        for selector in (has_approved_leave_conflict, has_leave_request_conflict):
            with self.subTest(selector=selector.__name__):
                self.assertTrue(selector(**self.target(10, 25)))
                self.assertFalse(selector(**self.target(15, 25)))
                self.assertFalse(selector(**(self.target(-15, 25) | {"now": self.at(15)})))
        leave.refresh_from_db()
        self.assertEqual(leave.start_at, self.at(-30))
        self.assertEqual(leave.end_at, self.at(60))
        self.assertEqual(leave.effective_end_at, self.at(15))

    def test_same_user_other_lab_has_independent_leave(self):
        other_lab = Lab.objects.create(name="Optics", created_by=self.reviewer)
        other_membership = LabMembership.objects.create(user=self.member, lab=other_lab)
        self.create_leave(30, 60)
        self.create_leave(60, 90, status=LeaveRequest.Status.PENDING)
        for selector in (has_approved_leave_conflict, has_leave_request_conflict):
            with self.subTest(selector=selector.__name__):
                self.assertTrue(selector(**self.target(30, 60)))
                self.assertFalse(selector(**self.target(30, 90, membership=other_membership)))

    def test_rejoining_creates_independent_membership_history(self):
        old_leave = self.create_leave(
            30, 60, status=LeaveRequest.Status.TERMINATED, terminated_at=self.now
        )
        self.membership.status = LabMembership.Status.ENDED
        self.membership.active_marker = None
        self.membership.ended_at = self.now
        self.membership.save(update_fields=["status", "active_marker", "ended_at"])
        new_membership = LabMembership.objects.create(
            user=self.member, lab=self.lab, joined_at=self.now
        )
        new_target = self.target(30, 60, membership=new_membership)
        for selector in (has_approved_leave_conflict, has_leave_request_conflict):
            self.assertFalse(selector(**new_target))

        self.create_leave(30, 60, membership=new_membership)
        for selector in (has_approved_leave_conflict, has_leave_request_conflict):
            with self.subTest(selector=selector.__name__):
                self.assertFalse(selector(**self.target(30, 60)))
                self.assertTrue(selector(**new_target))
        old_leave.refresh_from_db()
        self.assertEqual(old_leave.membership, self.membership)
        self.assertEqual(old_leave.status, LeaveRequest.Status.TERMINATED)

    def test_excluding_current_pending_request_preserves_other_conflicts(self):
        current = self.create_leave(30, 60, status=LeaveRequest.Status.PENDING)
        target = self.target(30, 60)
        self.assertTrue(has_leave_request_conflict(**target))
        self.assertFalse(has_leave_request_conflict(**target, exclude_request_id=current.pk))
        self.create_leave(45, 75)
        self.assertTrue(has_leave_request_conflict(**target, exclude_request_id=current.pk))

    def test_queries_neither_write_nor_synchronize_due_statuses(self):
        self.create_leave(-30, 30, status=LeaveRequest.Status.PENDING)
        self.create_leave(-60, -10)
        self.create_leave(30, 60)
        before = list(LeaveRequest.objects.order_by("pk").values())
        with CaptureQueriesContext(connection) as queries:
            for selector in (has_approved_leave_conflict, has_leave_request_conflict):
                self.assertFalse(selector(**self.target(0, 15)))
                self.assertTrue(selector(**self.target(30, 45)))
        self.assertEqual(len(queries), 4)
        self.assertTrue(
            all(query["sql"].lstrip().upper().startswith("SELECT ") for query in queries)
        )
        self.assertEqual(list(LeaveRequest.objects.order_by("pk").values()), before)

    def test_started_target_conflicts_where_its_remaining_interval_overlaps(self):
        self.create_leave(-30, 15)
        self.create_leave(20, 60)
        self.assertTrue(has_approved_leave_conflict(**self.target(-10, 10)))
        self.assertFalse(has_approved_leave_conflict(**self.target(-10, 0)))
        remaining_target = self.target(-45, 25) | {"now": self.at(15)}
        self.assertTrue(has_approved_leave_conflict(**remaining_target))

    def test_disabled_account_does_not_remove_approved_leave(self):
        self.create_leave(30, 60)
        self.member.is_active = False
        self.member.save(update_fields=["is_active"])
        self.assertTrue(has_approved_leave_conflict(**self.target(30, 60)))
