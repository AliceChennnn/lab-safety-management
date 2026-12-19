from datetime import timedelta
from io import StringIO
from unittest.mock import call, patch

from django.core.management import call_command
from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog
from common.exceptions import CommitOutcomeUnknown, PostCommitError
from equipment.models import Equipment, EquipmentCategory
from leave.models import LeaveRequest
from leave.selectors import list_due_leave_ids
from notice.models import Notification
from org.models import Lab, LabMembership
from reservation.models import Reservation
from tests.mysql import BusinessMySQLTestCase
from usage.models import ActiveUsage, UsageAnomaly, UsageRecord
from workflows.leave import process_due_leaves


_COMMAND = "common.management.commands.process_due_events"


class DueLeaveCommandMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(LeaveRequest, AuditLog, Notification)
        self.when = timezone.now()
        first_user = User.objects.create_user(username="first")
        second_user = User.objects.create_user(username="second", is_active=False)
        first_lab = Lab.objects.create(name="First lab", created_by=first_user)
        second_lab = Lab.objects.create(
            name="Archived lab", created_by=first_user, status=Lab.Status.ARCHIVED,
            archived_at=self.when - timedelta(minutes=10),
        )
        self.first = LabMembership.objects.create(user=first_user, lab=first_lab)
        self.second = LabMembership.objects.create(
            user=second_user, lab=second_lab, status=LabMembership.Status.ENDED, active_marker=None,
            ended_at=second_lab.archived_at,
        )

    def leave(self, member, status=LeaveRequest.Status.PENDING, *, start=None):
        if start is None:
            start = self.when - timedelta(hours=2)
        end = start + timedelta(hours=1)
        return LeaveRequest.objects.create(
            membership=member, status=status, approval_method=LeaveRequest.ApprovalMethod.MANUAL,
            start_at=start, end_at=end, effective_end_at=end,
            lab_name_snapshot=member.lab.name, reason="test leave",
        )

    def command_lines(self, **options):
        output = StringIO()
        call_command("process_due_events", stdout=output, **options)
        return output.getvalue().splitlines()

    def run_command(self, **options):
        return self.command_lines(**options)[0]

    def appointment_and_usage(self, member):
        lab = member.lab
        category = EquipmentCategory.objects.create(lab=lab, name="Instruments")
        device = Equipment.objects.create(lab=lab, category=category, name="Scope", asset_code="001")
        start = self.when - timedelta(hours=2)
        fields = {
            "membership": member, "equipment": device, "start_at": start,
            "end_at": start + timedelta(hours=1), "effective_end_at": start + timedelta(hours=1),
            "approval_method": "MANUAL", "lab_name_snapshot": lab.name, "equipment_name_snapshot": device.name,
        }
        appointment = Reservation.objects.create(status=Reservation.Status.PENDING, **fields)
        running = Reservation.objects.create(status=Reservation.Status.IN_USE, **fields)
        usage = UsageRecord.objects.create(reservation=running, started_at=start, start_condition="NORMAL")
        ActiveUsage.objects.create(equipment=device, usage=usage)
        return appointment, usage

    def test_pages_group_actual_labs_and_deliver_each_change_once(self):
        first = self.leave(self.first)
        second = self.leave(self.second)
        third = self.leave(self.first, LeaveRequest.Status.APPROVED)
        fourth = self.leave(self.second, LeaveRequest.Status.APPROVED)
        fifth = self.leave(self.first)
        future = self.leave(self.first, start=self.when + timedelta(days=1))

        with (
            patch(f"{_COMMAND}.now", return_value=self.when) as clock,
            patch(f"{_COMMAND}.list_due_leave_ids", wraps=list_due_leave_ids) as candidates,
            patch(f"{_COMMAND}.process_due_leaves", wraps=process_due_leaves) as worker,
        ):
            self.assertEqual(self.run_command(batch_size=3), "LEAVE updated 5 request(s).")
        clock.assert_called_once_with()
        self.assertEqual(candidates.call_args_list, [
            call(now=self.when, after_id=0, limit=3),
            call(now=self.when, after_id=third.pk, limit=3),
        ])
        self.assertEqual(worker.call_args_list, [
            call(lab_id=self.first.lab_id, leave_ids=[first.pk, third.pk]),
            call(lab_id=self.second.lab_id, leave_ids=[second.pk]),
            call(lab_id=self.second.lab_id, leave_ids=[fourth.pk]),
            call(lab_id=self.first.lab_id, leave_ids=[fifth.pk]),
        ])

        for row in (first, second, third, fourth, fifth):
            original_status = row.status
            row.refresh_from_db()
            expected_status = "COMPLETED" if original_status == "APPROVED" else "EXPIRED"
            self.assertEqual(row.status, expected_status)
            log = AuditLog.objects.get(target_type="LEAVE_REQUEST", target_id=row.pk)
            self.assertEqual(log.action, f"LEAVE_{expected_status}")
            self.assertEqual((log.actor_role, log.actor_id, log.scope, log.lab_id),
                             ("SYSTEM", None, "LAB", row.membership.lab_id))
            self.assertEqual((log.before_data, log.after_data),
                             ({"status": original_status}, {"status": expected_status}))
        future.refresh_from_db()
        self.assertEqual(future.status, "PENDING")
        self.assertCountEqual(
            Notification.objects.values_list("event_type", "target_id", "recipient_id"),
            [("LEAVE_EXPIRED", row.pk, row.membership.user_id) for row in (first, second, fifth)],
        )

        self.assertEqual(self.run_command(batch_size=3), "LEAVE updated 0 request(s).")
        self.assertEqual(AuditLog.objects.count(), 5)
        self.assertEqual(Notification.objects.count(), 3)

    def test_page_limit_leaves_remaining_candidates_for_a_later_run(self):
        first = self.leave(self.first)
        second = self.leave(self.second)

        self.assertEqual(self.run_command(batch_size=1, max_batches=1), "LEAVE updated 1 request(s).")
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual((first.status, second.status), ("EXPIRED", "PENDING"))

        self.assertEqual(self.run_command(batch_size=1, max_batches=1), "LEAVE updated 1 request(s).")
        second.refresh_from_db()
        self.assertEqual(second.status, "EXPIRED")

    def test_worker_uses_its_own_lock_time_for_candidates(self):
        future = self.leave(self.first, start=self.when + timedelta(days=1))

        with patch(f"{_COMMAND}.now", return_value=self.when + timedelta(days=2)):
            self.assertEqual(self.run_command(), "LEAVE updated 0 request(s).")

        future.refresh_from_db()
        self.assertEqual(future.status, "PENDING")
        self.assertFalse(AuditLog.objects.exists())
        self.assertFalse(Notification.objects.exists())

    def test_receipt_errors_stop_dispatch_without_retry(self):
        first = self.leave(self.first)
        self.leave(self.second)

        for error in (CommitOutcomeUnknown(), PostCommitError()):
            with self.subTest(error=type(error).__name__):
                output = StringIO()
                with patch(f"{_COMMAND}.process_due_leaves", side_effect=error) as worker:
                    with self.assertRaises(type(error)):
                        call_command("process_due_events", stdout=output)
                worker.assert_called_once_with(lab_id=self.first.lab_id, leave_ids=[first.pk])
                self.assertEqual(output.getvalue(), "")

    def test_all_work_types_have_separate_bounds_and_preserve_actual_occupation(self):
        first_leave, second_leave = self.leave(self.first), self.leave(self.second)
        first_res, first_use = self.appointment_and_usage(self.first)
        second_res, second_use = self.appointment_and_usage(self.second)
        one_each = [
            "LEAVE updated 1 request(s).", "RES updated 1 reservation(s).",
            "USAGE recorded 1 overdue event(s).", "QUAL expired 0 qualification(s).",
        ]

        for leave, booking, usage, pending in (
            (first_leave, first_res, first_use, (second_leave, second_res, second_use)),
            (second_leave, second_res, second_use, None),
        ):
            with self.subTest(lab=booking.membership.lab_id):
                self.assertEqual(self.command_lines(batch_size=1, max_batches=1), one_each)
                leave.refresh_from_db()
                booking.refresh_from_db()
                usage.refresh_from_db()
                self.assertEqual((leave.status, booking.status), ("EXPIRED", "EXPIRED"))
                self.assertIsNone(usage.ended_at)
                self.assertEqual(usage.authorization_ended_at, usage.reservation.end_at)
                self.assertTrue(ActiveUsage.objects.filter(usage=usage).exists())
                self.assertTrue(UsageAnomaly.objects.filter(usage=usage, anomaly_type="OVERDUE").exists())
                if pending is not None:
                    pending_leave, pending_res, pending_use = pending
                    for row in (pending_leave, pending_res, pending_use):
                        row.refresh_from_db()
                    self.assertEqual((pending_leave.status, pending_res.status), ("PENDING", "PENDING"))
                    self.assertIsNone(pending_use.authorization_ended_at)

        self.assertEqual(self.command_lines(batch_size=1, max_batches=1), [
            "LEAVE updated 0 request(s).", "RES updated 0 reservation(s).", "USAGE recorded 0 overdue event(s).",
            "QUAL expired 0 qualification(s).",
        ])
        self.assertCountEqual(AuditLog.objects.values_list("action", flat=True),
                              ["LEAVE_EXPIRED", "RESERVATION_EXPIRED", "USAGE_OVERDUE"] * 2)
        self.assertCountEqual(Notification.objects.values_list("event_type", flat=True),
                              ["LEAVE_EXPIRED", "RESERVATION_EXPIRED", "USAGE_ANOMALY_USER"] * 2)

    def test_later_worker_error_propagates_without_retry_or_later_dispatch(self):
        leave = self.leave(self.first)
        reservation, usage = self.appointment_and_usage(self.first)
        output = StringIO()
        with (patch(f"{_COMMAND}.process_due_reservations", side_effect=CommitOutcomeUnknown()) as worker,
              patch(f"{_COMMAND}.process_due_usages") as usage_worker,
              self.assertRaises(CommitOutcomeUnknown)):
            call_command("process_due_events", stdout=output)
        worker.assert_called_once_with(lab_id=self.first.lab_id, reservation_ids=[reservation.pk])
        usage_worker.assert_not_called()
        self.assertEqual(output.getvalue(), "")
        leave.refresh_from_db()
        reservation.refresh_from_db()
        usage.refresh_from_db()
        self.assertEqual((leave.status, reservation.status), ("EXPIRED", "PENDING"))
        self.assertIsNone(usage.authorization_ended_at)
