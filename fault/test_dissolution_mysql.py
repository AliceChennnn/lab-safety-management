from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch

from django.db import IntegrityError, transaction
from django.db.transaction import TransactionManagementError
from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog, Result
from audit.services import Action
from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput, ResourceNotFound, ServiceUnavailable, StateConflict
from common.transactions import business_transaction, lock_users
from equipment.lifecycle import close_dissolved_lab_booking
from equipment.models import Equipment, EquipmentCategory
from notice.models import Notification
from org.models import Lab, LabMembership
from reservation.models import Reservation
from tests.mysql import BusinessMySQLTestCase
from usage.models import ActiveUsage, UsageRecord

from .models import ActiveFault, FaultBookingRecovery, FaultReport
from .services import close_fault_for_lab_dissolution


class DissolvedLabFaultClosureTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(AuditLog, FaultReport, ActiveFault, ActiveUsage, UsageRecord, Reservation)
        self.now = timezone.now()
        self.admin = User.objects.create(username="fault-dissolution-admin", account_type=User.AccountType.ADMIN)
        member = User.objects.create(username="fault-dissolution-member")
        self.lab = Lab.objects.create(name="Optics", created_by=member)
        self.other_lab = Lab.objects.create(name="Electronics", created_by=member)
        self.reporter = LabMembership.objects.create(lab=self.lab, user=member)
        self.other_reporter = LabMembership.objects.create(lab=self.other_lab, user=member)
        self.category = EquipmentCategory.objects.create(lab=self.lab, name="Instruments")
        self.other_category = EquipmentCategory.objects.create(lab=self.other_lab, name="Controls")
        self.equipment = self.make_equipment("A01-F-01")
        self.other_equipment = self.make_equipment("A01-F-02", category=self.other_category)
        self.ctx = OperationContext(
            self.admin.pk, ActorRole.PLATFORM_ADMIN, Scope.LAB, self.lab.pk,
            self.now, "fault-dissolution", "fault-dissolution", None,
        )

    def make_equipment(self, code, *, category=None, status=Equipment.Status.SUSPECTED_FAULT):
        category = self.category if category is None else category
        return Equipment.objects.create(
            lab_id=category.lab_id, category=category, asset_code=code, name="Meter",
            status=status, booking_open=False, policy_version=2,
        )

    def make_fault(self, *, equipment=None, status=FaultReport.Status.REPORTED):
        equipment = self.equipment if equipment is None else equipment
        reporter = self.reporter if equipment.lab_id == self.lab.pk else self.other_reporter
        return FaultReport.objects.create(
            equipment=equipment, reporter=reporter, status=status, description="Meter shut off",
            occurrence_stage=FaultReport.OccurrenceStage.BEFORE, reported_at=self.now - timedelta(hours=1),
        )

    def mark_open(self, fault):
        return ActiveFault.objects.create(equipment_id=fault.equipment_id, fault=fault)

    def archive_lab(self, *, archived_at=None):
        Lab.objects.filter(pk=self.lab.pk).update(
            status=Lab.Status.ARCHIVED, archived_at=self.now if archived_at is None else archived_at,
        )

    def close(self, *, equipment=None, ctx=None):
        equipment = self.equipment if equipment is None else equipment
        return close_fault_for_lab_dissolution(equipment_id=equipment.pk, ctx=self.ctx if ctx is None else ctx)

    def test_closes_reported_and_confirmed_faults_once_without_reopening_or_repairing_equipment(self):
        confirmed_equipment = self.make_equipment("A01-F-03", status=Equipment.Status.FAULTED)
        reported = self.make_fault()
        confirmed = self.make_fault(equipment=confirmed_equipment, status=FaultReport.Status.CONFIRMED)
        confirmed.confirmed_by_id = self.reporter.user_id
        confirmed.confirmed_at = self.now - timedelta(minutes=45)
        confirmed.confirmation_note = "Verified on site"
        confirmed.save(update_fields=("confirmed_by", "confirmed_at", "confirmation_note"))
        history = self.make_fault(status=FaultReport.Status.RESOLVED)
        history.closed_at = self.now - timedelta(minutes=50)
        history.closed_by_id = self.reporter.user_id
        history.closure_note = "Repaired on a prior occasion"
        history.save(update_fields=("closed_by", "closed_at", "closure_note"))
        recovery = FaultBookingRecovery.objects.create(
            fault=history, reopened_by_id=self.reporter.user_id,
            reopened_at=self.now - timedelta(minutes=40), with_repair=True,
        )
        foreign_fault = self.make_fault(equipment=self.other_equipment)
        for fault in (reported, confirmed, foreign_fault):
            self.mark_open(fault)

        with business_transaction():
            lock_users(user_ids={self.admin.pk})
            self.archive_lab()
            self.assertEqual(self.close(), reported.pk)
            self.assertIsNone(self.close())
            self.assertEqual(self.close(equipment=confirmed_equipment), confirmed.pk)
            self.assertIsNone(self.close(equipment=confirmed_equipment))

        for fault in (reported, confirmed):
            fault.refresh_from_db()
            self.assertEqual((fault.status, fault.closed_by_id, fault.closed_at),
                             (FaultReport.Status.LAB_CLOSED, self.admin.pk, self.now))
            self.assertEqual(fault.description, "Meter shut off")
            self.assertEqual(fault.closure_note, "")
            self.assertFalse(ActiveFault.objects.filter(fault=fault).exists())
        self.assertEqual((confirmed.confirmed_by_id, confirmed.confirmed_at, confirmed.confirmation_note),
                         (self.reporter.user_id, self.now - timedelta(minutes=45), "Verified on site"))
        history.refresh_from_db()
        self.assertEqual((history.status, history.closure_note),
                         (FaultReport.Status.RESOLVED, "Repaired on a prior occasion"))
        self.assertEqual(list(FaultBookingRecovery.objects.values_list("pk", flat=True)), [recovery.pk])
        foreign_fault.refresh_from_db()
        self.assertEqual(foreign_fault.status, FaultReport.Status.REPORTED)
        self.assertTrue(ActiveFault.objects.filter(fault=foreign_fault).exists())
        for equipment, expected in ((self.equipment, Equipment.Status.SUSPECTED_FAULT),
                                    (confirmed_equipment, Equipment.Status.FAULTED)):
            equipment.refresh_from_db()
            self.assertEqual((equipment.status, equipment.booking_open, equipment.policy_version), (expected, False, 2))
        self.assertEqual(AuditLog.objects.count(), 2)
        for fault, previous in ((reported, "REPORTED"), (confirmed, "CONFIRMED")):
            audit = AuditLog.objects.get(target_id=fault.pk)
            self.assertEqual((audit.actor_id, audit.actor_role, audit.scope, audit.lab_id),
                             (self.admin.pk, ActorRole.PLATFORM_ADMIN, Scope.LAB, self.lab.pk))
            self.assertEqual((audit.action, audit.result, audit.target_type, audit.reason_code),
                             (Action.FAULT_CLOSED, Result.SUCCESS, "FAULT_REPORT", "LAB_DISSOLVED"))
            self.assertEqual((audit.occurred_at, audit.request_id), (self.now, self.ctx.request_id))
            self.assertEqual((audit.before_data, audit.after_data, audit.detail),
                             ({"status": previous}, {"status": "LAB_CLOSED"}, ""))
        self.assertFalse(Notification.objects.exists())

    def test_requires_real_admin_lab_scope_and_current_archival_time(self):
        report = self.make_fault()
        self.mark_open(report)
        disabled_admin = User.objects.create(
            username="fault-dissolution-disabled", account_type=User.AccountType.ADMIN, is_active=False,
        )
        malformed_admin = User.objects.create(username="fault-dissolution-malformed", account_type="admin")
        with business_transaction():
            lock_users(user_ids={self.admin.pk, self.reporter.user_id, disabled_admin.pk, malformed_admin.pk})
            with self.assertRaises(AccessDenied):
                self.close()
            self.archive_lab(archived_at=self.now - timedelta(microseconds=1))
            with self.assertRaises(AccessDenied):
                self.close()
            Lab.objects.filter(pk=self.lab.pk).update(status="archived", archived_at=self.now)
            with self.assertRaises(AccessDenied):
                self.close()
            self.archive_lab()
            for ctx in (
                replace(self.ctx, actor_role=ActorRole.LEADER),
                replace(self.ctx, scope=Scope.PLATFORM, lab_id=None),
                replace(self.ctx, actor_id=self.reporter.user_id),
                replace(self.ctx, actor_id=disabled_admin.pk),
                replace(self.ctx, actor_id=malformed_admin.pk),
            ):
                with self.subTest(actor=ctx.actor_id, role=ctx.actor_role, scope=ctx.scope):
                    with self.assertRaises(AccessDenied):
                        self.close(ctx=ctx)
        report.refresh_from_db()
        self.assertEqual(report.status, FaultReport.Status.REPORTED)
        self.assertTrue(ActiveFault.objects.filter(fault=report).exists())

    def test_validates_equipment_ids_and_refuses_cross_lab_or_category_binding(self):
        report = self.make_fault()
        self.mark_open(report)
        foreign_report = self.make_fault(equipment=self.other_equipment)
        self.mark_open(foreign_report)
        with business_transaction():
            lock_users(user_ids={self.admin.pk})
            self.archive_lab()
            for bad_id in (True, "1", 0, -1, 2**63):
                with self.subTest(equipment_id=bad_id), self.assertRaises(InvalidInput):
                    close_fault_for_lab_dissolution(equipment_id=bad_id, ctx=self.ctx)
            with self.assertRaises(ResourceNotFound):
                self.close(equipment=self.other_equipment)
            Equipment.objects.filter(pk=self.equipment.pk).update(category_id=self.other_category.pk)
            with self.assertRaises(ResourceNotFound):
                self.close()
        self.assertCountEqual(ActiveFault.objects.values_list("fault_id", flat=True), [report.pk, foreign_report.pk])

    def test_refuses_active_usage_marker_or_unfinished_usage_or_in_use_reservation(self):
        fault = self.make_fault()
        self.mark_open(fault)
        start = self.now - timedelta(hours=2)
        end = self.now - timedelta(hours=1)
        reservation = Reservation.objects.create(
            equipment=self.equipment, membership=self.reporter,
            start_at=start, end_at=end, effective_end_at=end,
            status=Reservation.Status.IN_USE, approval_method=Reservation.ApprovalMethod.AUTO,
            lab_name_snapshot=self.lab.name, equipment_name_snapshot=self.equipment.name,
        )
        usage = UsageRecord.objects.create(
            reservation=reservation, started_at=start, start_condition="NORMAL",
            authorization_ended_at=end, authorization_end_reason="OVERDUE",
        )
        marker = ActiveUsage.objects.create(equipment=self.equipment, usage=usage)
        with business_transaction():
            lock_users(user_ids={self.admin.pk})
            self.archive_lab()
            with self.assertRaises(StateConflict):
                self.close()
            self.assertTrue(ActiveUsage.objects.filter(pk=marker.pk).exists())
            self.assertTrue(UsageRecord.objects.filter(pk=usage.pk, ended_at__isnull=True).exists())
            marker.delete()  # Model incomplete actual-use data without its auxiliary marker.
            with self.assertRaises(StateConflict):
                self.close()
            UsageRecord.objects.filter(pk=usage.pk).update(ended_at=self.now)
            with self.assertRaises(StateConflict):
                self.close()
            Reservation.objects.filter(pk=reservation.pk).update(status=Reservation.Status.COMPLETED)
            ActiveUsage.objects.create(equipment=self.equipment, usage=usage)
            with self.assertRaises(StateConflict):
                self.close()
        fault.refresh_from_db()
        self.assertEqual(fault.status, FaultReport.Status.REPORTED)
        self.assertTrue(ActiveFault.objects.filter(fault=fault).exists())
        self.assertTrue(ActiveUsage.objects.filter(equipment=self.equipment, usage=usage).exists())

    def test_fails_closed_on_missing_mismatched_terminal_or_duplicate_fault_marker(self):
        target = self.make_fault()
        foreign = self.make_fault(equipment=self.other_equipment)
        with business_transaction():
            lock_users(user_ids={self.admin.pk})
            self.archive_lab()
            with self.assertRaises(ServiceUnavailable):
                self.close()
            marker = ActiveFault.objects.create(equipment=self.equipment, fault=foreign)
            with self.assertRaises(ServiceUnavailable):
                self.close()
            ActiveFault.objects.filter(pk=marker.pk).update(fault_id=target.pk)
            FaultReport.objects.filter(pk=target.pk).update(status=FaultReport.Status.RESOLVED)
            with self.assertRaises(ServiceUnavailable):
                self.close()
            FaultReport.objects.filter(pk=target.pk).update(status=FaultReport.Status.REPORTED)
            duplicate = self.make_fault()
            with self.assertRaises(ServiceUnavailable):
                self.close()
        self.assertTrue(ActiveFault.objects.filter(pk=marker.pk, fault=target).exists())
        self.assertCountEqual(
            FaultReport.objects.filter(equipment=self.equipment, status=FaultReport.Status.REPORTED)
            .values_list("pk", flat=True),
            [target.pk, duplicate.pk],
        )

    def test_no_open_fault_returns_none_and_caller_rollback_restores_changed_fault_and_marker(self):
        report = self.make_fault()
        marker = self.mark_open(report)
        empty_equipment = self.make_equipment("A01-F-04")
        with self.assertRaisesRegex(RuntimeError, "later dissolution write failed"), business_transaction():
            lock_users(user_ids={self.admin.pk})
            self.archive_lab()
            self.assertIsNone(self.close(equipment=empty_equipment))
            self.assertEqual(self.close(), report.pk)
            self.assertFalse(ActiveFault.objects.filter(pk=marker.pk).exists())
            self.assertTrue(AuditLog.objects.filter(action=Action.FAULT_CLOSED, target_id=report.pk).exists())
            raise RuntimeError("later dissolution write failed")
        report.refresh_from_db()
        self.lab.refresh_from_db()
        self.assertEqual((report.status, report.closed_by_id, report.closed_at, self.lab.status),
                         (FaultReport.Status.REPORTED, None, None, Lab.Status.ACTIVE))
        self.assertTrue(ActiveFault.objects.filter(pk=marker.pk, fault=report).exists())
        self.assertFalse(AuditLog.objects.exists())

    def test_second_fault_audit_insert_failure_rolls_back_dissolution_writes(self):
        first = self.make_fault()
        second_equipment = self.make_equipment("A01-F-05")
        second = self.make_fault(equipment=second_equipment)
        first_marker = self.mark_open(first)
        second_marker = self.mark_open(second)
        bookable = self.make_equipment("A01-F-06", status=Equipment.Status.AVAILABLE)
        bookable.booking_open = True
        bookable.save(update_fields=("booking_open",))
        create = AuditLog.objects.create

        def reject_second_closure(**fields):
            if fields["action"] == Action.FAULT_CLOSED and fields["target_id"] == second.pk:
                self.assertTrue(AuditLog.objects.filter(action=Action.FAULT_CLOSED, target_id=first.pk).exists())
                self.assertFalse(ActiveFault.objects.filter(pk__in=(first_marker.pk, second_marker.pk)).exists())
                fields["target_id"] = 0
            return create(**fields)

        with (
            patch.object(AuditLog.objects, "create", side_effect=reject_second_closure),
            self.assertRaises(IntegrityError) as raised,
            business_transaction(),
        ):
            lock_users(user_ids={self.admin.pk})
            self.archive_lab()
            self.assertEqual(close_dissolved_lab_booking(ctx=self.ctx, lab_id=self.lab.pk), [bookable.pk])
            self.assertEqual(self.close(), first.pk)
            self.close(equipment=second_equipment)

        self.assertEqual(raised.exception.args[0], 3819)  # MySQL enforced the positive audit target CHECK.
        self.lab.refresh_from_db()
        bookable.refresh_from_db()
        self.assertEqual(self.lab.status, Lab.Status.ACTIVE)
        self.assertTrue(bookable.booking_open)
        self.assertCountEqual(ActiveFault.objects.values_list("pk", flat=True), [first_marker.pk, second_marker.pk])
        for fault in (first, second):
            fault.refresh_from_db()
            self.assertEqual((fault.status, fault.closed_by_id, fault.closed_at), ("REPORTED", None, None))
        self.assertFalse(AuditLog.objects.exists())

    def test_requires_the_caller_public_transaction(self):
        self.archive_lab()
        with self.assertRaises(TransactionManagementError), transaction.atomic():
            self.close()
