from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.db import connections, transaction, OperationalError
from django.utils import timezone

from audit.models import AuditLog
from common.exceptions import (
    AccessDenied, AuthRequired, CommitOutcomeUnknown, PostCommitError, ResourceNotFound, ServiceUnavailable,
    StateConflict,
)
from fault.models import ActiveFault, FaultBookingRecovery
from notice.models import Announcement, Notification
from notice.services import NotificationContractError
from org.models import LabMembership
from reservation.models import ReservationSlot
from usage.models import ActiveUsage

from . import fault_lifecycle as workflow
from .test_fault_mysql import _FaultFixtures


class FaultDecisionTests(_FaultFixtures):
    def setUp(self):
        super().setUp()
        self.leader_ctx = self.login(self.leader.user)
        self.other = self.make_member("next-owner", LabMembership.Role.MEMBER)

    def decide(self, report, action, ctx=None):
        return workflow.handle_fault(
            request_ctx=replace(ctx or self.leader_ctx, request_id=uuid4().hex),
            lab_id=self.lab.pk, fault_id=report.pk, decision=action,
            note="" if action == "reopen" else "private resolution",
        )

    def booking(self, member, status, minutes):
        row = self.make_reservation(member, status)
        row.start_at = timezone.now() + timedelta(minutes=minutes)
        row.end_at = row.effective_end_at = row.start_at + timedelta(hours=1)
        row.save()
        if status == "APPROVED":
            ReservationSlot.objects.create(reservation=row, equipment=self.equipment, slot_start=row.start_at)
        return row

    def assert_events(self, report, *purposes):
        self.assertCountEqual(Announcement.objects.values_list("event_key", flat=True),
                              [f"fault:{report.pk}:1:{purpose}" for purpose in purposes])
        records = AuditLog.objects.filter(action="SYSTEM_ANNOUNCEMENT_CREATED")
        self.assertEqual(records.count(), len(purposes))
        for row in Announcement.objects.all():
            self.assertTrue(records.filter(actor_role="SYSTEM", actor_id=None, target_id=row.pk).exists())
            self.assertIn(self.equipment.name, row.content)
            self.assertNotIn("private resolution", row.content)
            self.assertNotIn("Excess noise", row.content)

    def test_confirm_expiry_first_cancels_window_and_future_not_actual_use(self):
        usage = self.make_active_usage(self.member)
        due = self.booking(self.member, "APPROVED", -90)
        window = self.booking(self.other, "APPROVED", -4)
        pending = self.booking(self.other, "PENDING", 65)
        report = self.report().report
        self.assertEqual(self.decide(report, "confirm"), [window.pk, pending.pk])
        due.refresh_from_db()
        self.assertEqual(due.status, "EXPIRED")
        self.assertFalse(due.slots.exists())
        for row in (window, pending):
            row.refresh_from_db()
            self.assertEqual((row.status, row.cancel_reason), ("CANCELLED", "FAULT_CONFIRMED"))
            self.assertFalse(row.slots.exists())
            self.assertTrue(Notification.objects.filter(
                recipient_id=self.other.user_id, event_type="RESERVATION_CANCELLED_BY_FAULT",
                event_key=f"reservation:{row.pk}:1:cancelled_by_fault",
            ).exists())
            self.assertTrue(AuditLog.objects.filter(
                actor_id=self.leader.user_id, action="RESERVATION_CANCELLED", target_id=row.pk,
                reason_code="FAULT_CONFIRMED", before_data={"status": "PENDING" if row == pending else "APPROVED"},
            ).exists())
        self.assert_events(report, "fault_confirmed")
        for action in ("confirm", "repair_and_reopen", "scrap"):
            with self.assertRaises(StateConflict):
                self.decide(report, action)
        self.assertTrue(ActiveUsage.objects.filter(usage=usage).exists())
        self.assertTrue(ActiveFault.objects.filter(fault=report).exists())
        self.assertFalse(FaultBookingRecovery.objects.exists())
        self.assert_events(report, "fault_confirmed")

    def test_dismissal_preserves_bookings_and_notifies_exact_subjects(self):
        operator = self.make_member("operator", LabMembership.Role.MEMBER)
        use = self.make_active_usage(operator)
        future = self.booking(self.other, "APPROVED", 60)
        self.booking(self.other, "PENDING", 120)
        report = self.report().report
        self.assertEqual(self.decide(report, "dismiss"), [])
        future.refresh_from_db()
        self.assertEqual(future.status, "APPROVED")
        self.assertTrue(future.slots.exists())
        self.assertCountEqual(Notification.objects.filter(
            event_key=f"fault_report:{report.pk}:1:dismissed",
        ).values_list("recipient_id", flat=True), [self.member.user_id, self.other.user_id, operator.user_id])
        self.assert_events(report)
        with self.assertRaises(StateConflict):
            self.decide(report, "reopen")
        use.refresh_from_db()
        self.assertIsNotNone(use.authorization_ended_at)
        self.assertTrue(ActiveUsage.objects.filter(usage=use).exists())

    def test_dismissal_separate_reopening_and_replay(self):
        report = self.report().report
        self.decide(report, "dismiss")
        self.assert_events(report)
        self.decide(report, "reopen")
        self.decide(report, "reopen")
        self.assert_events(report, "booking_reopened")
        self.assertFalse(FaultBookingRecovery.objects.get().with_repair)
        self.assertEqual(AuditLog.objects.filter(action="EQUIPMENT_BOOKING_REOPENED").count(), 1)

    def test_combined_repair_and_reopen_is_a_single_publication(self):
        report = self.report().report
        self.decide(report, "confirm")
        self.decide(report, "repair_and_reopen")
        report.refresh_from_db()
        self.assertEqual(report.status, "RESOLVED")
        recovery = FaultBookingRecovery.objects.get(fault=report)
        self.assertTrue(recovery.with_repair)
        self.assertEqual((recovery.reopened_by_id, recovery.reopened_at), (self.leader.user_id, report.closed_at))
        self.assert_events(report, "fault_confirmed", "repair_and_reopen")
        self.assertTrue(AuditLog.objects.filter(action="FAULT_RESOLVED", target_id=report.pk).exists())

    def test_competing_leaders_cannot_both_confirm_and_dismiss(self):
        report = self.report().report
        second = self.make_member("second-leader", LabMembership.Role.LEADER)
        other_ctx = self.login(second.user)
        barrier = Barrier(2)

        def decide(action, ctx):
            try:
                with connections["default"].cursor() as cursor:
                    cursor.execute("SELECT CONNECTION_ID()")
                    connection_id, = cursor.fetchone()
                barrier.wait(timeout=10)
                try:
                    self.decide(report, action, ctx)
                except StateConflict:
                    return connection_id, None
                return connection_id, action
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            confirm = pool.submit(decide, "confirm", self.leader_ctx)
            dismiss = pool.submit(decide, "dismiss", other_ctx)
            left, right = confirm.result(timeout=20), dismiss.result(timeout=20)
        self.assertNotEqual(left[0], right[0])
        self.assertEqual([left[1], right[1]].count(None), 1)
        report.refresh_from_db()
        confirmed = left[1] == "confirm"
        self.assertEqual(report.status, "CONFIRMED" if confirmed else "DISMISSED")
        self.assertEqual(ActiveFault.objects.filter(fault=report).exists(), confirmed)
        self.assertEqual(Notification.objects.filter(event_type="FAULT_DISMISSED").exists(), not confirmed)
        self.assertEqual(Announcement.objects.exists(), confirmed)
        self.assertEqual(AuditLog.objects.filter(action__in=("FAULT_CONFIRMED", "FAULT_DISMISSED"),
                                                 result="SUCCESS").count(), 1)

    def test_separate_repair_and_reopen_by_second_leader(self):
        report = self.report().report
        self.decide(report, "confirm")
        self.decide(report, "repair")
        self.equipment.refresh_from_db()
        self.assertEqual((self.equipment.status, self.equipment.booking_open), ("AVAILABLE", False))
        self.assertFalse(FaultBookingRecovery.objects.exists())
        self.assert_events(report, "fault_confirmed", "repair_completed")
        another = self.make_member("other-leader", LabMembership.Role.LEADER)
        self.decide(report, "reopen", self.login(another.user))
        recovery = FaultBookingRecovery.objects.get()
        self.assertFalse(recovery.with_repair)
        self.assertEqual(recovery.reopened_by_id, another.user_id)
        self.assert_events(report, "fault_confirmed", "repair_completed", "booking_reopened")

    def test_scrap_is_terminal_without_repair_or_reopening(self):
        report = self.report().report
        self.decide(report, "confirm")
        self.decide(report, "scrap")
        self.equipment.refresh_from_db()
        self.assertEqual((self.equipment.status, self.equipment.booking_open), ("ARCHIVED", False))
        self.assertFalse(ActiveFault.objects.exists())
        self.assertTrue(AuditLog.objects.filter(action="FAULT_SCRAPPED", target_id=report.pk).exists())
        with self.assertRaises(StateConflict):
            self.decide(report, "reopen")
        self.assert_events(report, "fault_confirmed")

    def test_failed_cancellation_notice_rolls_back_fault_device_slots_and_audit(self):
        future = self.booking(self.member, "APPROVED", 60)
        report = self.report().report
        with (patch.object(workflow, "notify_fault_recipients", side_effect=NotificationContractError("fail")),
              self.assertRaises(NotificationContractError)):
            self.decide(report, "confirm")
        for row in (report, self.equipment, future):
            row.refresh_from_db()
        self.assertEqual((report.status, self.equipment.status, future.status),
                         ("REPORTED", "SUSPECTED_FAULT", "APPROVED"))
        self.assertTrue(future.slots.exists())
        self.assertFalse(AuditLog.objects.filter(action__in=("FAULT_CONFIRMED", "RESERVATION_CANCELLED"),
                                                result="SUCCESS").exists())
        self.assertTrue(AuditLog.objects.filter(action="FAULT_CONFIRMED", result="FAILED",
                                               reason_code="SERVICE_UNAVAILABLE", actor_id=self.leader.user_id,
                                               scope="PLATFORM", target_id=None).exists())
        self.assert_events(report)

    def test_announcement_audit_failure_reverts_repair_and_opening(self):
        report = self.report().report
        self.decide(report, "confirm")
        with (patch("workflows.announcements._record", side_effect=ServiceUnavailable()),
              self.assertRaises(ServiceUnavailable)):
            self.decide(report, "repair_and_reopen")
        report.refresh_from_db()
        self.equipment.refresh_from_db()
        self.assertEqual((report.status, self.equipment.status, self.equipment.booking_open),
                         ("CONFIRMED", "FAULTED", False))
        self.assertTrue(ActiveFault.objects.filter(fault=report).exists())
        self.assertFalse(FaultBookingRecovery.objects.exists())
        self.assertFalse(AuditLog.objects.filter(action__in=("FAULT_RESOLVED", "EQUIPMENT_BOOKING_REOPENED"),
                                                result="SUCCESS").exists())
        self.assertTrue(AuditLog.objects.filter(action="FAULT_RESOLVED", result="FAILED",
                                               reason_code="SERVICE_UNAVAILABLE", scope="PLATFORM",
                                               target_id=None).exists())
        self.assert_events(report, "fault_confirmed")

    def test_failed_confirmation_announcement_rolls_back_delivered_cancellations(self):
        booking = self.booking(self.other, "APPROVED", 60)
        report = self.report().report

        def fail(**kwargs):
            self.assertTrue(Notification.objects.filter(event_type="RESERVATION_CANCELLED_BY_FAULT",
                                                        target_id=booking.pk).exists())
            self.assertFalse(booking.slots.exists())
            raise ServiceUnavailable()

        with (patch.object(workflow, "publish_system_announcement", side_effect=fail),
              self.assertRaises(ServiceUnavailable)):
            self.decide(report, "confirm")
        booking.refresh_from_db()
        report.refresh_from_db()
        self.assertEqual((booking.status, report.status), ("APPROVED", "REPORTED"))
        self.assertTrue(booking.slots.exists())
        self.assertFalse(Notification.objects.filter(event_type="RESERVATION_CANCELLED_BY_FAULT").exists())
        self.assertFalse(AuditLog.objects.filter(action="RESERVATION_CANCELLED").exists())

    def test_dismissal_audit_failure_restores_marker_and_device(self):
        report = self.report().report
        with (patch.object(workflow.audit, "record_event", return_value=None),
              self.assertRaises(ServiceUnavailable)):
            self.decide(report, "dismiss")
        report.refresh_from_db()
        self.equipment.refresh_from_db()
        self.assertEqual((report.status, self.equipment.status), ("REPORTED", "SUSPECTED_FAULT"))
        self.assertTrue(ActiveFault.objects.filter(fault=report).exists())
        self.assertFalse(Notification.objects.filter(event_type="FAULT_DISMISSED").exists())

    def test_session_role_scope_and_expiry_before_rejected_decision(self):
        row = self.booking(self.other, "PENDING", -1)
        report = self.report().report
        with self.assertRaises(AuthRequired):
            self.decide(report, "confirm", replace(self.leader_ctx, session_key="gone"))
        with self.assertRaises(AccessDenied):
            self.decide(report, "confirm", self.ctx)
        with self.assertRaises(ResourceNotFound):
            workflow.handle_fault(request_ctx=self.leader_ctx, lab_id=self.lab.pk, fault_id=report.pk + 1,
                                  decision="confirm", note="absent")
        self.assertTrue(AuditLog.objects.filter(
            action="FAULT_CONFIRMED", result="DENIED", reason_code="RESOURCE_NOT_FOUND",
            actor_id=self.leader.user_id, actor_role="BUSINESS_USER", scope="PLATFORM",
            lab_id=None, target_id=None, target_type="", before_data__isnull=True, after_data__isnull=True,
        ).exists())
        row.refresh_from_db()
        self.assertEqual(row.status, "PENDING")
        with self.assertRaises(StateConflict):
            self.decide(report, "repair")
        row.refresh_from_db()
        self.assertEqual(row.status, "EXPIRED")
        self.assertTrue(AuditLog.objects.filter(action="RESERVATION_EXPIRED", target_id=row.pk).exists())
        self.assertTrue(AuditLog.objects.filter(action="FAULT_RESOLVED", result="DENIED",
                                               reason_code="STATE_CONFLICT", target_id=None).exists())

    def test_unknown_confirmation_commit_does_not_create_failed_audit(self):
        report = self.report().report
        db = connections["default"]
        commit = db.commit

        def lost_receipt():
            commit()
            raise OperationalError("lost acknowledgement")

        with patch.object(db, "commit", side_effect=lost_receipt), self.assertRaises(CommitOutcomeUnknown):
            self.decide(report, "confirm")
        report.refresh_from_db()
        self.assertEqual(report.status, "CONFIRMED")
        self.assertEqual(AuditLog.objects.filter(action="FAULT_CONFIRMED", result="SUCCESS").count(), 1)
        self.assertFalse(AuditLog.objects.filter(action="FAULT_CONFIRMED", result="FAILED").exists())
        self.assert_events(report, "fault_confirmed")

    def test_postcommit_confirmation_error_does_not_create_failed_audit(self):
        report = self.report().report
        publish = workflow.publish_system_announcement

        def publish_then_callback(**kwargs):
            result = publish(**kwargs)
            def fail():
                raise RuntimeError("callback failure")
            transaction.on_commit(fail)
            return result

        with patch.object(workflow, "publish_system_announcement", side_effect=publish_then_callback), \
                self.assertRaises(PostCommitError):
            self.decide(report, "confirm")
        report.refresh_from_db()
        self.assertEqual(report.status, "CONFIRMED")
        self.assertEqual(AuditLog.objects.filter(action="FAULT_CONFIRMED", result="SUCCESS").count(), 1)
        self.assertFalse(AuditLog.objects.filter(action="FAULT_CONFIRMED", result="FAILED").exists())
        self.assert_events(report, "fault_confirmed")
