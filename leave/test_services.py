from datetime import UTC, datetime, timedelta, timezone

from django.db.transaction import TransactionManagementError
from django.test import SimpleTestCase

from common.exceptions import InvalidInput, StateConflict

from . import lifecycle
from . import services
from .models import LeaveRequest


class LeaveServiceRules(SimpleTestCase):
    now = datetime(2030, 6, 10, 12, tzinfo=UTC)

    def test_absolute_minute(self):
        local = self.now.astimezone(timezone(timedelta(hours=8)))
        self.assertEqual(services._minute(local), self.now)
        for value in (None, "12:00", local.replace(tzinfo=None),
                      local.replace(second=1), local.replace(microsecond=1)):
            with self.subTest(value=value), self.assertRaises(InvalidInput):
                services._minute(value)

    def test_whitelist_text_and_ids(self):
        for field in ("reason", "review_reason"):
            self.assertEqual(services._text(field, " a "), "a")
            self.assertEqual(len(services._text(field, "字" * 500)), 500)
            for value in (" ", None, "字" * 501):
                with self.assertRaises(InvalidInput):
                    services._text(field, value)
        for value in (True, -1, 0, "1", 2**63):
            with self.assertRaises(InvalidInput):
                services._id(value)

    def test_pending_boundary_and_method(self):
        row = LeaveRequest(start_at=self.now, approval_method="MANUAL")
        before = self.now - timedelta(microseconds=1)
        services._pending(row, before)
        with self.assertRaises(StateConflict):
            services._pending(row, self.now)
        for status in LeaveRequest.Status:
            if status != LeaveRequest.Status.PENDING:
                row.status = status
                with self.assertRaises(StateConflict):
                    services._pending(row, before)
        row.status = LeaveRequest.Status.PENDING
        row.approval_method = "SOLE_LEADER"
        with self.assertRaises(StateConflict):
            services._pending(row, before)

    def test_due_boundaries(self):
        row = LeaveRequest(start_at=self.now, effective_end_at=self.now + timedelta(minutes=1))
        tick = timedelta(microseconds=1)
        self.assertIsNone(services._due_status(row, self.now - tick))
        self.assertEqual(services._due_status(row, self.now), "EXPIRED")
        row.status = "APPROVED"
        self.assertIsNone(services._due_status(row, row.effective_end_at - tick))
        self.assertEqual(services._due_status(row, row.effective_end_at), "COMPLETED")
        for status in LeaveRequest.Status:
            if status not in ("APPROVED", "PENDING"):
                row.status = status
                self.assertIsNone(services._due_status(row, row.effective_end_at))

    def test_empty_interval_and_active_cutoff(self):
        row = LeaveRequest(start_at=self.now)
        for minutes in (-1, 0, 1):
            when = self.now + timedelta(minutes=minutes)
            self.assertEqual(lifecycle._stop_fields(row, when, "MEMBER_EXIT"), {
                "effective_end_at": self.now if minutes < 0 else when,
                "terminated_at": when, "termination_reason": "MEMBER_EXIT",
            })

    def test_history_rejects_external_actor_selection(self):
        from .selectors import list_my_leave_history

        with self.assertRaises(InvalidInput):
            list_my_leave_history(ctx={"actor_id": 1})
        with self.assertRaises(TypeError):
            list_my_leave_history(ctx=None, user_id=1)

    def test_all_entries_require_common_lock(self):
        calls = (
            (services.submit_manual_leave, dict(lab_id=1, membership_id=1, start_at=self.now,
                                                end_at=self.now, reason="x")),
            (services.reject_leave, dict(lab_id=1, leave_id=1, review_reason="x")),
            (services.withdraw_leave, dict(lab_id=1, leave_id=1)),
            (services.end_leave_early, dict(lab_id=1, leave_id=1)),
            (services.synchronize_due_leaves, dict(leave_ids=[])),
            (lifecycle.cancel_future_leave, dict(lab_id=1, leave_id=1)),
            (lifecycle.cancel_disabled_user_pending, dict(user_id=1)),
            (lifecycle.terminate_membership_leaves, dict(membership_id=1)),
            (lifecycle.terminate_lab_leaves, dict(lab_id=1)),
        )
        for service, args in calls:
            with self.subTest(service=service), self.assertRaises(TransactionManagementError):
                service(ctx=None, **args)
