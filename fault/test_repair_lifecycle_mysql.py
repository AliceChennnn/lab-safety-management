from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from threading import Event

from django.contrib.sessions.backends.db import SessionStore
from django.db import connection, connections, transaction
from django.db.transaction import TransactionManagementError
from django.utils import timezone

from accounts.models import User
from accounts.permissions import lock_session, revalidate_session
from audit.models import AuditLog
from common.context import OperationContext, RequestContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, ResourceNotFound, StateConflict
from common.transactions import business_savepoint, business_transaction, lock_users
from equipment.models import Equipment, EquipmentCategory
from notice.models import Announcement, AnnouncementRevision
from org.models import Lab, LabMembership
from reservation.models import Reservation
from reservation.services import cancel_unstarted_reservations
from tests.mysql import BusinessMySQLTestCase
from usage.models import UsageRecord
from workflows.announcements import publish_system_announcement

from .lifecycle import (
    complete_fault_repair,
    confirm_fault_report,
    dismiss_fault_report,
    reopen_fault_booking,
    scrap_fault_report,
)
from .models import ActiveFault, FaultBookingRecovery, FaultReport
from .selectors import get_booking_recovery_in_lab


class FaultRepairLifecycleMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(Equipment, FaultReport, ActiveFault, FaultBookingRecovery,
                                  Announcement, AnnouncementRevision, AuditLog)
        self.leader = User.objects.create_user(username="local-leader")
        self.peer = User.objects.create_user(username="other-leader")
        self.member = User.objects.create_user(username="local-member")
        self.lab = Lab.objects.create(name="Local", created_by=self.leader)
        self.other_lab = Lab.objects.create(name="Other", created_by=self.peer)
        for user in (self.leader, self.peer):
            LabMembership.objects.create(user=user, lab=self.lab, role=LabMembership.Role.LEADER)
        LabMembership.objects.create(user=self.peer, lab=self.other_lab, role=LabMembership.Role.LEADER)
        self.reporter = LabMembership.objects.create(user=self.member, lab=self.lab)
        category = EquipmentCategory.objects.create(lab=self.lab, name="Workshop")
        self.device = Equipment.objects.create(
            lab=self.lab, category=category, name="Device", asset_code="C02",
            status=Equipment.Status.FAULTED, booking_open=False,
        )
        confirmed_at = timezone.now() - timedelta(minutes=1)
        self.fault = FaultReport.objects.create(
            equipment=self.device, reporter=self.reporter, status=FaultReport.Status.CONFIRMED,
            description="private report", occurrence_stage=FaultReport.OccurrenceStage.OTHER,
            reported_at=confirmed_at - timedelta(minutes=1),
            confirmed_by=self.leader, confirmed_at=confirmed_at,
        )
        ActiveFault.objects.create(equipment=self.device, fault=self.fault)

    @contextmanager
    def operation(self, user=None, lab=None):
        user = user or self.leader
        lab = lab or self.lab
        session = SessionStore()
        session.update({
            "user_id": user.pk,
            "session_version": user.session_version,
            "last_activity_at": timezone.now().isoformat(),
        })
        session.create()
        request = RequestContext(user.pk, session.session_key, "fault-repair-test", None)
        with business_transaction(lab_ids=(lab.pk,), request_id=request.request_id):
            lock_users(user_ids=[user.pk])
            lock_session(request)
            Equipment.objects.select_for_update().filter(pk=self.device.pk, lab=lab).first()
            FaultReport.objects.select_for_update().filter(pk=self.fault.pk, equipment__lab=lab).first()
            ActiveFault.objects.select_for_update().filter(equipment=self.device, equipment__lab=lab).first()
            now = timezone.now()
            revalidate_session(request, now=now)
            with business_savepoint():
                yield OperationContext(
                    user.pk, ActorRole.LEADER, Scope.LAB, lab.pk, now, request.request_id, "repair", None,
                )

    def repair(self, ctx, *, combined=False, equipment_id=None):
        return complete_fault_repair(
            ctx=ctx, equipment_id=self.device.pk if equipment_id is None else equipment_id,
            fault_id=self.fault.pk, closure_note="  private repair note  ", reopen_booking=combined,
        )

    def reopen(self, ctx):
        return reopen_fault_booking(ctx=ctx, equipment_id=self.device.pk, fault_id=self.fault.pk)

    def reported_device(self):
        FaultReport.objects.filter(pk=self.fault.pk).update(
            status=FaultReport.Status.REPORTED, confirmed_by=None, confirmed_at=None,
        )
        Equipment.objects.filter(pk=self.device.pk).update(status=Equipment.Status.SUSPECTED_FAULT)

    def pending_reservation(self):
        start = timezone.now() + timedelta(hours=1)
        end = start + timedelta(hours=1)
        return Reservation.objects.create(
            membership=self.reporter, equipment=self.device, status=Reservation.Status.PENDING,
            approval_method=Reservation.ApprovalMethod.MANUAL, start_at=start,
            end_at=end, effective_end_at=end, lab_name_snapshot=self.lab.name,
            equipment_name_snapshot=self.device.name,
        )

    def publish(self, ctx, event_type, recovery=None):
        event_key = f"fault:{self.fault.pk}:1:{event_type.lower()}"
        data = {"fault_id": self.fault.pk}
        if recovery is not None:
            data["recovery_id"] = recovery.pk
        return publish_system_announcement(
            ctx=replace(ctx, event_key=event_key), lab_id=self.lab.pk, event_type=event_type,
            event_key=event_key, data=data,
        )

    def assert_confirmed_and_closed_for_booking(self):
        self.fault.refresh_from_db()
        self.device.refresh_from_db()
        self.assertEqual((self.fault.status, self.fault.closed_at), ("CONFIRMED", None))
        self.assertEqual((self.device.status, self.device.booking_open), ("FAULTED", False))
        self.assertTrue(ActiveFault.objects.filter(fault=self.fault, equipment=self.device).exists())
        for model in (FaultBookingRecovery, Announcement, AnnouncementRevision, AuditLog):
            self.assertFalse(model.objects.exists())

    def test_combined_repair_reopens_once_and_reuses_audited_announcement(self):
        with self.operation() as ctx:
            recovery = self.repair(ctx, combined=True)
            row = self.publish(ctx, "REPAIR_AND_REOPEN", recovery)
        self.fault.refresh_from_db()
        self.device.refresh_from_db()
        self.assertEqual(
            (self.fault.status, self.fault.closed_by_id, self.fault.closed_at, self.fault.closure_note),
            ("RESOLVED", self.leader.pk, ctx.now, "private repair note"),
        )
        self.assertEqual((self.device.status, self.device.booking_open), ("AVAILABLE", True))
        self.assertFalse(ActiveFault.objects.filter(fault=self.fault).exists())
        stored = get_booking_recovery_in_lab(lab_id=self.lab.pk, fault_id=self.fault.pk, recovery_id=recovery.pk)
        self.assertEqual((stored.reopened_by_id, stored.reopened_at, stored.with_repair),
                         (self.leader.pk, ctx.now, True))
        self.assertNotIn("private", row.content)
        self.assertEqual(row.source, Announcement.Source.SYSTEM)
        log = AuditLog.objects.get(target_id=row.pk)
        self.assertEqual((log.action, log.actor_role, log.actor_id, log.lab_id),
                         ("SYSTEM_ANNOUNCEMENT_CREATED", "SYSTEM", None, self.lab.pk))
        with self.operation() as ctx:
            self.assertIsNone(self.reopen(ctx))
            self.assertEqual(self.publish(ctx, "REPAIR_AND_REOPEN", recovery).pk, row.pk)
        for model in (FaultBookingRecovery, Announcement, AnnouncementRevision, AuditLog):
            self.assertEqual(model.objects.count(), 1)

    def test_separate_repair_and_reopening_preserve_each_operator(self):
        with self.operation() as ctx:
            self.assertIsNone(self.repair(ctx))
            repaired = self.publish(ctx, "REPAIR_COMPLETED")
        self.device.refresh_from_db()
        self.assertEqual((self.device.status, self.device.booking_open), ("AVAILABLE", False))
        self.assertFalse(FaultBookingRecovery.objects.exists())
        with self.operation(self.peer) as ctx:
            recovery = self.reopen(ctx)
            reopened = self.publish(ctx, "BOOKING_REOPENED", recovery)
        self.fault.refresh_from_db()
        self.assertEqual(self.fault.closed_by_id, self.leader.pk)
        self.assertEqual((recovery.reopened_by_id, recovery.reopened_at, recovery.with_repair),
                         (self.peer.pk, ctx.now, False))
        self.assertIn("暂未开放预约", repaired.content)
        self.assertNotIn("维修", reopened.content)
        self.assertCountEqual(AuditLog.objects.values_list("target_id", flat=True), [repaired.pk, reopened.pk])

    def test_reopening_after_dismissal_creates_only_a_separate_recovery(self):
        self.reported_device()
        reservation = self.pending_reservation()

        with self.operation() as ctx:
            dismissed = dismiss_fault_report(
                ctx=ctx, equipment_id=self.device.pk, fault_id=self.fault.pk, closure_note="private inspection",
            )
        self.assertEqual((dismissed.status, dismissed.closed_by_id, dismissed.closed_at),
                         ("DISMISSED", self.leader.pk, ctx.now))
        self.assertFalse(ActiveFault.objects.filter(fault=self.fault).exists())
        self.device.refresh_from_db()
        self.assertEqual((self.device.status, self.device.booking_open), ("AVAILABLE", False))

        with self.operation(self.peer) as ctx:
            recovery = self.reopen(ctx)
            row = self.publish(ctx, "BOOKING_REOPENED", recovery)

        self.fault.refresh_from_db()
        reservation.refresh_from_db()
        self.assertEqual(reservation.status, "PENDING")
        self.assertEqual((self.fault.status, self.fault.closed_by_id), ("DISMISSED", self.leader.pk))
        self.assertEqual((recovery.with_repair, recovery.reopened_by_id), (False, self.peer.pk))
        self.assertNotIn("维修", row.content)
        self.assertNotIn("private", row.content)
        self.assertEqual(Announcement.objects.count(), 1)
        self.assertEqual(AuditLog.objects.get().target_id, row.pk)

    def test_confirmation_keeps_marker_and_composes_cancellation_and_audited_announcement(self):
        self.reported_device()
        reservation = self.pending_reservation()

        with self.operation(self.peer) as ctx:
            confirmed = confirm_fault_report(
                ctx=ctx, equipment_id=self.device.pk, fault_id=self.fault.pk,
                confirmation_note="  private diagnostic  ",
            )
            changes = cancel_unstarted_reservations(
                ctx=ctx, reservation_ids=[reservation.pk], reason_code="FAULT_CONFIRMED",
            )
            row = self.publish(ctx, "FAULT_CONFIRMED")

        self.assertEqual(changes, [reservation.pk])
        reservation.refresh_from_db()
        self.assertEqual((reservation.status, reservation.cancel_reason), ("CANCELLED", "FAULT_CONFIRMED"))
        self.assertEqual(
            (confirmed.status, confirmed.confirmed_by_id, confirmed.confirmed_at, confirmed.confirmation_note),
            ("CONFIRMED", self.peer.pk, ctx.now, "private diagnostic"),
        )
        self.device.refresh_from_db()
        self.assertEqual((self.device.status, self.device.booking_open), ("FAULTED", False))
        self.assertTrue(ActiveFault.objects.filter(fault=self.fault, equipment=self.device).exists())
        self.assertNotIn("private", row.content)
        self.assertEqual(AuditLog.objects.get().target_id, row.pk)
        with self.assertRaises(StateConflict), self.operation() as ctx:
            confirm_fault_report(ctx=ctx, equipment_id=self.device.pk, fault_id=self.fault.pk,
                                 confirmation_note="duplicate")

    def test_scrap_requires_processed_reservations_and_does_not_advertise_repair(self):
        reservation = self.pending_reservation()
        with self.assertRaises(StateConflict), self.operation() as ctx:
            scrap_fault_report(ctx=ctx, equipment_id=self.device.pk, fault_id=self.fault.pk,
                               closure_note="Beyond repair")
        self.assert_confirmed_and_closed_for_booking()

        with self.operation() as ctx:
            cancel_unstarted_reservations(ctx=ctx, reservation_ids=[reservation.pk], reason_code="FAULT_CONFIRMED")
            scrapped = scrap_fault_report(ctx=ctx, equipment_id=self.device.pk, fault_id=self.fault.pk,
                                          closure_note="Beyond repair")
        self.device.refresh_from_db()
        self.assertEqual((self.device.status, self.device.booking_open), ("ARCHIVED", False))
        self.assertEqual((scrapped.status, scrapped.closed_by_id, scrapped.closed_at, scrapped.closure_note),
                         ("SCRAPPED", self.leader.pk, ctx.now, "Beyond repair"))
        self.assertFalse(ActiveFault.objects.filter(fault=self.fault).exists())
        self.assertFalse(FaultBookingRecovery.objects.exists())
        self.assertFalse(Announcement.objects.exists())
        with self.assertRaises(StateConflict), self.operation() as ctx:
            self.reopen(ctx)

    def test_confirmed_safe_stop_is_required_to_reopen_after_repair(self):
        end = self.fault.reported_at + timedelta(hours=1)
        reservation = Reservation.objects.create(
            membership=self.reporter, equipment=self.device, status=Reservation.Status.IN_USE,
            approval_method=Reservation.ApprovalMethod.AUTO, start_at=self.fault.reported_at,
            end_at=end, effective_end_at=end, lab_name_snapshot=self.lab.name,
            equipment_name_snapshot=self.device.name,
        )
        usage = UsageRecord.objects.create(
            reservation=reservation, started_at=reservation.start_at, start_condition="NORMAL",
        )
        with self.assertRaises(StateConflict), self.operation() as ctx:
            self.repair(ctx, combined=True)
        self.assert_confirmed_and_closed_for_booking()
        usage.refresh_from_db()
        self.assertIsNone(usage.ended_at)

    def test_downstream_failure_rolls_back_recovery_revision_audit_and_device(self):
        with self.assertRaisesRegex(RuntimeError, "downstream"), self.operation() as ctx:
            recovery = self.repair(ctx, combined=True)
            row = self.publish(ctx, "REPAIR_AND_REOPEN", recovery)
            self.assertTrue(row.revisions.filter(revision_no=1).exists())
            self.assertTrue(AuditLog.objects.filter(target_id=row.pk).exists())
            raise RuntimeError("downstream")
        self.assert_confirmed_and_closed_for_booking()

    def test_member_and_outsider_scope_do_not_authorize_repair(self):
        with self.assertRaises(AccessDenied), self.operation(self.member) as ctx:
            self.repair(ctx)
        with self.assertRaises(ResourceNotFound), self.operation(self.peer, self.other_lab) as ctx:
            self.repair(ctx)
        another_device = Equipment.objects.create(
            lab=self.lab, category=self.device.category, name="Other device", asset_code="C02-2",
        )
        with self.assertRaises(ResourceNotFound), self.operation() as ctx:
            self.repair(ctx, equipment_id=another_device.pk)
        with self.assertRaises(TransactionManagementError):
            self.repair(OperationContext(self.leader.pk, ActorRole.LEADER, Scope.LAB, self.lab.pk,
                                         timezone.now(), "outside", "repair", None))
        self.assert_confirmed_and_closed_for_booking()

    def test_out_of_scope_ids_do_not_wait_on_foreign_row_locks(self):
        foreign_category = EquipmentCategory.objects.create(lab=self.other_lab, name="Foreign")
        foreign_device = Equipment.objects.create(
            lab=self.other_lab, category=foreign_category, asset_code="C02-X", name="Foreign device",
        )
        foreign_report = FaultReport.objects.create(
            equipment=foreign_device, reporter=LabMembership.objects.get(lab=self.other_lab, user=self.peer),
            description="foreign report", occurrence_stage=FaultReport.OccurrenceStage.OTHER,
        )
        locked = Event()
        release = Event()

        def hold_foreign_rows():
            try:
                with transaction.atomic():
                    Equipment.objects.select_for_update().get(pk=foreign_device.pk)
                    FaultReport.objects.select_for_update().get(pk=foreign_report.pk)
                    locked.set()
                    if not release.wait(timeout=10):
                        raise AssertionError("Test did not release the foreign rows.")
            finally:
                connections.close_all()

        with connection.cursor() as cursor:
            cursor.execute("SELECT @@SESSION.innodb_lock_wait_timeout")
            original_timeout = cursor.fetchone()[0]
            cursor.execute("SET SESSION innodb_lock_wait_timeout = 1")
        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                holder = pool.submit(hold_foreign_rows)
                try:
                    self.assertTrue(locked.wait(timeout=5), "The independent connection did not acquire its locks.")
                    for equipment_id, fault_id in (
                        (foreign_device.pk, foreign_report.pk),
                        (self.device.pk, foreign_report.pk),
                    ):
                        with self.assertRaises(ResourceNotFound), self.operation() as ctx:
                            complete_fault_repair(
                                ctx=ctx, equipment_id=equipment_id, fault_id=fault_id, closure_note="repair",
                            )
                finally:
                    release.set()
                holder.result(timeout=5)
        finally:
            with connection.cursor() as cursor:
                cursor.execute("SET SESSION innodb_lock_wait_timeout = %s", [original_timeout])
        self.assert_confirmed_and_closed_for_booking()
