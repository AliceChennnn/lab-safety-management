import inspect
from dataclasses import replace
from datetime import timedelta

from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog
from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput, ResourceNotFound, StateConflict
from common.transactions import business_transaction
from equipment.models import Equipment, EquipmentCategory
from equipment.services import (
    archive_scrapped_equipment,
    complete_equipment_repair,
    confirm_equipment_fault,
    dismiss_equipment_fault,
    edit_equipment_details,
    reopen_equipment_booking,
)
from fault.models import ActiveFault, FaultReport
from org.models import Lab, LabMembership
from reservation.models import Reservation
from tests.mysql import BusinessMySQLTestCase
from usage.models import ActiveUsage, UsageRecord


class EquipmentFaultLifecycleMySQLTests(BusinessMySQLTestCase):
    def test_old_confirmation_and_equal_time_newer_fault_rejected(self):
        fault = self.suspect()
        fault.status, fault.confirmed_by, fault.confirmed_at = "CONFIRMED", self.leader_user, self.now - timedelta(seconds=1)
        fault.save(update_fields=["status", "confirmed_by", "confirmed_at"])
        with business_transaction(), self.assertRaises(StateConflict):
            confirm_equipment_fault(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk)
        fault.confirmed_at = self.now
        fault.save(update_fields=["confirmed_at"])
        FaultReport.objects.create(equipment=self.equipment, reporter=self.reporter_membership, description="later",
                                   occurrence_stage="BEFORE", status="DISMISSED", reported_at=fault.reported_at,
                                   closed_by=self.leader_user, closed_at=self.now)
        with business_transaction(), self.assertRaises(StateConflict):
            confirm_equipment_fault(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk)

    def test_old_closure_rejected_but_another_leader_can_reopen(self):
        fault = self.confirmed_fault()
        self.close_fault(fault, status="RESOLVED", at=self.now - timedelta(seconds=1))
        with business_transaction(), self.assertRaises(StateConflict):
            complete_equipment_repair(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk)
        fault.closed_at = self.now
        fault.save(update_fields=["closed_at"])
        with business_transaction():
            complete_equipment_repair(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk)
        ctx = replace(self.ctx, actor_id=self.other_leader_user.pk, now=self.now + timedelta(minutes=1))
        with business_transaction():
            self.assertEqual(reopen_equipment_booking(ctx=ctx, equipment_id=self.equipment.pk, fault_id=fault.pk), self.equipment.pk)

    def test_missing_marker_does_not_prove_safe_stop(self):
        fault = self.confirmed_fault()
        reservation = self.make_reservation()
        usage = self.make_usage(reservation)
        self.close_fault(fault, status="RESOLVED")
        with business_transaction():
            complete_equipment_repair(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk)
        ActiveUsage.objects.filter(usage=usage).delete()
        with business_transaction(), self.assertRaises(StateConflict):
            reopen_equipment_booking(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk)
        UsageRecord.objects.filter(pk=usage.pk).update(ended_at=self.now, ended_by=self.reporter_user,
                                                       end_method="OWNER", end_condition="NORMAL")
        with business_transaction(), self.assertRaises(StateConflict):
            reopen_equipment_booking(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk)
        self.equipment.refresh_from_db()
        reservation.refresh_from_db()
        self.assertFalse(self.equipment.booking_open)
        self.assertEqual(reservation.status, "IN_USE")

    def test_scrap_rejects_unfinished_usage_without_marker(self):
        fault = self.confirmed_fault()
        reservation = self.make_reservation()
        usage = self.make_usage(reservation)
        self.close_fault(fault, status="SCRAPPED")
        ActiveUsage.objects.filter(usage=usage).delete()
        with business_transaction(), self.assertRaises(StateConflict):
            archive_scrapped_equipment(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk)
        self.equipment.refresh_from_db()
        usage.refresh_from_db()
        fault.refresh_from_db()
        self.assertEqual((self.equipment.status, usage.ended_at, fault.status), ("FAULTED", None, "SCRAPPED"))

    def test_old_closed_fault_cannot_change_new_fault_state(self):
        fault = self.confirmed_fault()
        self.close_fault(fault, status="RESOLVED")
        FaultReport.objects.create(equipment=self.equipment, reporter=self.reporter_membership,
                                   description="newer", occurrence_stage="BEFORE", status="RESOLVED",
                                   reported_at=fault.reported_at, closed_by=self.leader_user, closed_at=self.now)
        with business_transaction(), self.assertRaises(StateConflict):
            complete_equipment_repair(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk)
        self.equipment.refresh_from_db()
        self.assertEqual(self.equipment.status, "FAULTED")
    def setUp(self):
        super().setUp()
        self.now = timezone.now().replace(microsecond=123456)
        self.owner = User.objects.create(username="fault-owner")
        self.reporter_user = User.objects.create(username="fault-reporter")
        self.leader_user = User.objects.create(username="fault-leader")
        self.other_leader_user = User.objects.create(username="fault-other-leader")
        self.other_lab_leader_user = User.objects.create(username="fault-foreign-leader")

        self.lab = Lab.objects.create(name="Fault lab", created_by=self.owner)
        self.other_lab = Lab.objects.create(name="Other fault lab", created_by=self.owner)
        self.reporter_membership = LabMembership.objects.create(user=self.reporter_user, lab=self.lab)
        self.leader_membership = LabMembership.objects.create(
            user=self.leader_user, lab=self.lab, role=LabMembership.Role.LEADER,
        )
        self.other_leader_membership = LabMembership.objects.create(
            user=self.other_leader_user, lab=self.lab, role=LabMembership.Role.LEADER,
        )
        LabMembership.objects.create(
            user=self.other_lab_leader_user, lab=self.other_lab, role=LabMembership.Role.LEADER,
        )
        self.category = EquipmentCategory.objects.create(lab=self.lab, name="Fault category")
        self.other_category = EquipmentCategory.objects.create(lab=self.other_lab, name="Other category")
        self.equipment = Equipment.objects.create(
            lab=self.lab, category=self.category, asset_code="FL-1", name="Fault device", policy_version=7,
        )
        self.other_equipment = Equipment.objects.create(
            lab=self.other_lab, category=self.other_category, asset_code="FL-1", name="Foreign device",
        )
        self.ctx = OperationContext(
            self.leader_user.pk, ActorRole.LEADER, Scope.LAB, self.lab.pk,
            self.now, "fault-req", "fault-event", None,
        )

    def suspect(self, *, equipment=None):
        target = self.equipment if equipment is None else equipment
        target.status = Equipment.Status.SUSPECTED_FAULT
        target.booking_open = False
        target.save(update_fields=("status", "booking_open"))
        fault = FaultReport.objects.create(
            equipment=target, reporter=self.reporter_membership, description="Abnormal noise",
            occurrence_stage=FaultReport.OccurrenceStage.BEFORE,
            status=FaultReport.Status.REPORTED, reported_at=self.now - timedelta(minutes=10),
        )
        ActiveFault.objects.create(equipment=target, fault=fault)
        return fault

    def confirmed_fault(self, *, equipment=None, actor=None, at=None):
        target = self.equipment if equipment is None else equipment
        actor = self.leader_user if actor is None else actor
        at = self.now if at is None else at
        fault = self.suspect(equipment=target)
        target.status = Equipment.Status.FAULTED
        target.booking_open = False
        target.save(update_fields=("status", "booking_open"))
        fault.status = FaultReport.Status.CONFIRMED
        fault.confirmed_by = actor
        fault.confirmed_at = at
        fault.save(update_fields=("status", "confirmed_by", "confirmed_at"))
        return fault

    def close_fault(self, fault, *, status, actor=None, at=None):
        actor = self.leader_user if actor is None else actor
        at = self.now if at is None else at
        fault.status = status
        fault.closed_by = actor
        fault.closed_at = at
        fault.save(update_fields=("status", "closed_by", "closed_at"))
        ActiveFault.objects.filter(fault=fault).delete()

    def make_reservation(self, *, status=Reservation.Status.IN_USE):
        start = self.now + timedelta(hours=1)
        end = start + timedelta(hours=1)
        return Reservation.objects.create(
            membership=self.reporter_membership, equipment=self.equipment,
            start_at=start, end_at=end, effective_end_at=end,
            status=status, approval_method=Reservation.ApprovalMethod.AUTO,
            lab_name_snapshot=self.lab.name, equipment_name_snapshot=self.equipment.name,
        )

    def make_usage(self, reservation, *, active=True):
        usage = UsageRecord.objects.create(
            reservation=reservation,
            started_at=self.now - timedelta(minutes=20),
            ended_at=None if active else self.now - timedelta(minutes=5),
            start_condition="NORMAL",
            end_condition="" if active else "NORMAL",
            ended_by=None if active else self.reporter_user,
            end_method="" if active else UsageRecord.EndMethod.OWNER,
            authorization_ended_at=self.now - timedelta(minutes=15),
            authorization_end_reason="EQUIPMENT_FAULT",
        )
        if active:
            ActiveUsage.objects.create(equipment=reservation.equipment, usage=usage)
        return usage

    def test_confirm_repair_and_reopen_are_legal_changes_with_idempotent_repeats(self):
        fault = self.suspect()
        fault.status = FaultReport.Status.CONFIRMED
        fault.confirmed_by = self.leader_user
        fault.confirmed_at = self.now
        fault.save(update_fields=("status", "confirmed_by", "confirmed_at"))

        with business_transaction():
            self.assertEqual(
                confirm_equipment_fault(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk),
                self.equipment.pk,
            )
            self.assertIsNone(
                confirm_equipment_fault(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk)
            )
        self.equipment.refresh_from_db()
        fault.refresh_from_db()
        self.assertEqual(self.equipment.status, Equipment.Status.FAULTED)
        self.assertFalse(self.equipment.booking_open)
        self.assertEqual(self.equipment.policy_version, 7)
        self.assertEqual(fault.status, FaultReport.Status.CONFIRMED)
        self.assertTrue(ActiveFault.objects.filter(equipment=self.equipment, fault=fault).exists())

        self.close_fault(fault, status=FaultReport.Status.RESOLVED)
        with business_transaction():
            self.assertEqual(
                complete_equipment_repair(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk),
                self.equipment.pk,
            )
            self.assertIsNone(
                complete_equipment_repair(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk)
            )
        self.equipment.refresh_from_db()
        self.assertEqual(self.equipment.status, Equipment.Status.AVAILABLE)
        self.assertFalse(self.equipment.booking_open)

        with business_transaction():
            self.assertEqual(
                reopen_equipment_booking(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk),
                self.equipment.pk,
            )
            self.assertIsNone(
                reopen_equipment_booking(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk)
            )
        self.equipment.refresh_from_db()
        self.assertEqual(self.equipment.status, Equipment.Status.AVAILABLE)
        self.assertTrue(self.equipment.booking_open)
        self.assertEqual(self.equipment.policy_version, 7)
        self.assertEqual(self.equipment.category_id, self.category.pk)

    def test_false_alarm_restores_health_without_reopening_booking(self):
        fault = self.suspect()
        self.close_fault(fault, status=FaultReport.Status.DISMISSED)
        with business_transaction():
            self.assertEqual(
                dismiss_equipment_fault(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk),
                self.equipment.pk,
            )
            self.assertIsNone(
                dismiss_equipment_fault(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk)
            )
        self.equipment.refresh_from_db()
        self.assertEqual(self.equipment.status, Equipment.Status.AVAILABLE)
        self.assertFalse(self.equipment.booking_open)
        self.assertFalse(ActiveFault.objects.filter(equipment=self.equipment).exists())

        with business_transaction():
            self.assertEqual(
                reopen_equipment_booking(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk),
                self.equipment.pk,
            )
        self.equipment.refresh_from_db()
        self.assertTrue(self.equipment.booking_open)

    def test_repair_keeps_active_usage_and_does_not_revive_reservation_or_authorization(self):
        fault = self.confirmed_fault()
        reservation = self.make_reservation()
        usage = self.make_usage(reservation, active=True)
        self.close_fault(fault, status=FaultReport.Status.RESOLVED)

        with business_transaction():
            self.assertEqual(
                complete_equipment_repair(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk),
                self.equipment.pk,
            )
        self.equipment.refresh_from_db()
        usage.refresh_from_db()
        reservation.refresh_from_db()
        self.assertEqual(self.equipment.status, Equipment.Status.AVAILABLE)
        self.assertFalse(self.equipment.booking_open)
        self.assertTrue(ActiveUsage.objects.filter(equipment=self.equipment, usage=usage).exists())
        self.assertEqual(usage.authorization_end_reason, "EQUIPMENT_FAULT")
        self.assertEqual(usage.authorization_ended_at, self.now - timedelta(minutes=15))
        self.assertIsNone(usage.ended_at)
        self.assertEqual(reservation.status, Reservation.Status.IN_USE)

        with business_transaction(), self.assertRaises(StateConflict):
            reopen_equipment_booking(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk)
        self.equipment.refresh_from_db()
        self.assertFalse(self.equipment.booking_open)
        self.assertTrue(ActiveUsage.objects.filter(usage=usage).exists())

        # Construct a complete safe-stop fixture; C's finish workflow is not exercised here.
        ActiveUsage.objects.filter(equipment=self.equipment).delete()
        UsageRecord.objects.filter(pk=usage.pk).update(ended_at=self.now, ended_by=self.reporter_user,
                                                       end_method="OWNER", end_condition="NORMAL")
        Reservation.objects.filter(pk=reservation.pk).update(status=Reservation.Status.COMPLETED)
        with business_transaction():
            self.assertEqual(
                reopen_equipment_booking(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk),
                self.equipment.pk,
            )
        self.equipment.refresh_from_db()
        usage.refresh_from_db()
        reservation.refresh_from_db()
        self.assertTrue(self.equipment.booking_open)
        self.assertEqual(usage.authorization_end_reason, "EQUIPMENT_FAULT")
        self.assertEqual(usage.authorization_ended_at, self.now - timedelta(minutes=15))
        self.assertEqual(reservation.status, Reservation.Status.COMPLETED)

    def test_reopen_rejects_open_fault_unhealthy_or_archived_equipment_and_nonhealthy_fault(self):
        fault = self.confirmed_fault()
        self.close_fault(fault, status=FaultReport.Status.RESOLVED)
        Equipment.objects.filter(pk=self.equipment.pk).update(
            status=Equipment.Status.FAULTED, booking_open=False,
        )
        with business_transaction(), self.assertRaises(StateConflict):
            reopen_equipment_booking(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk)

        Equipment.objects.filter(pk=self.equipment.pk).update(status=Equipment.Status.AVAILABLE)
        open_fault = FaultReport.objects.create(
            equipment=self.equipment, reporter=self.reporter_membership, description="Still open",
            occurrence_stage=FaultReport.OccurrenceStage.BEFORE,
            status=FaultReport.Status.REPORTED, reported_at=self.now + timedelta(seconds=1),
        )
        ActiveFault.objects.create(equipment=self.equipment, fault=open_fault)
        with business_transaction(), self.assertRaises(StateConflict):
            reopen_equipment_booking(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk)
        ActiveFault.objects.filter(equipment=self.equipment).delete()

        scrapped = FaultReport.objects.create(
            equipment=self.equipment, reporter=self.reporter_membership, description="Scrapped",
            occurrence_stage=FaultReport.OccurrenceStage.BEFORE,
            status=FaultReport.Status.SCRAPPED, reported_at=self.now + timedelta(seconds=2),
            closed_by=self.leader_user, closed_at=self.now + timedelta(seconds=2),
        )
        with business_transaction(), self.assertRaises(StateConflict):
            reopen_equipment_booking(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=scrapped.pk)

        Equipment.objects.filter(pk=self.equipment.pk).update(status=Equipment.Status.ARCHIVED)
        latest_healthy = FaultReport.objects.create(
            equipment=self.equipment, reporter=self.reporter_membership, description="Latest healthy",
            occurrence_stage=FaultReport.OccurrenceStage.BEFORE,
            status=FaultReport.Status.RESOLVED, reported_at=self.now + timedelta(seconds=3),
            closed_by=self.leader_user, closed_at=self.now + timedelta(seconds=3),
        )
        with business_transaction(), self.assertRaises(StateConflict):
            reopen_equipment_booking(
                ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=latest_healthy.pk,
            )

    def test_archive_requires_scrapped_fact_and_no_active_usage_and_is_terminal(self):
        fault = self.confirmed_fault()
        reservation = self.make_reservation(status=Reservation.Status.COMPLETED)
        usage = self.make_usage(reservation, active=False)
        self.close_fault(fault, status=FaultReport.Status.SCRAPPED)

        older_active = self.make_usage(self.make_reservation(), active=True)
        with business_transaction(), self.assertRaises(StateConflict):
            archive_scrapped_equipment(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk)
        self.equipment.refresh_from_db()
        self.assertEqual(self.equipment.status, Equipment.Status.FAULTED)
        self.assertTrue(ActiveUsage.objects.filter(usage=older_active).exists())

        ActiveUsage.objects.filter(usage=older_active).delete()
        UsageRecord.objects.filter(pk=older_active.pk).update(ended_at=self.now, ended_by=self.reporter_user,
                                                              end_method="OWNER", end_condition="NORMAL")
        Reservation.objects.filter(pk=older_active.reservation_id).update(status=Reservation.Status.COMPLETED)
        with business_transaction():
            self.assertEqual(
                archive_scrapped_equipment(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk),
                self.equipment.pk,
            )
            self.assertIsNone(
                archive_scrapped_equipment(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk)
            )
        self.equipment.refresh_from_db()
        fault.refresh_from_db()
        reservation.refresh_from_db()
        usage.refresh_from_db()
        self.assertEqual(self.equipment.status, Equipment.Status.ARCHIVED)
        self.assertFalse(self.equipment.booking_open)
        self.assertEqual(fault.status, FaultReport.Status.SCRAPPED)
        self.assertEqual(reservation.status, Reservation.Status.COMPLETED)
        self.assertEqual(usage.end_condition, "NORMAL")
        self.assertEqual(usage.ended_at, self.now - timedelta(minutes=5))

        healthy = FaultReport.objects.create(
            equipment=self.equipment, reporter=self.reporter_membership, description="Historical",
            occurrence_stage=FaultReport.OccurrenceStage.BEFORE,
            status=FaultReport.Status.RESOLVED, reported_at=self.now + timedelta(seconds=1),
            closed_by=self.leader_user, closed_at=self.now + timedelta(seconds=1),
        )
        with business_transaction(), self.assertRaises(StateConflict):
            reopen_equipment_booking(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=healthy.pk)
        with business_transaction(), self.assertRaises(StateConflict):
            confirm_equipment_fault(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk)

        # Ordinary editing still cannot bypass the archived terminal state.
        with business_transaction(), self.assertRaises(StateConflict):
            edit_equipment_details(
                ctx=self.ctx, equipment_id=self.equipment.pk, name="Changed",
                location="", description="",
            )

    def test_rejects_wrong_actor_scope_cross_lab_and_forged_fault_facts(self):
        fault = self.suspect()
        with business_transaction(), self.assertRaises(AccessDenied):
            confirm_equipment_fault(
                ctx=replace(self.ctx, actor_role=ActorRole.MEMBER), equipment_id=self.equipment.pk,
                fault_id=fault.pk,
            )
        with business_transaction(), self.assertRaises(AccessDenied):
            confirm_equipment_fault(
                ctx=OperationContext(
                    self.leader_user.pk, ActorRole.BUSINESS_USER, Scope.PLATFORM, None,
                    self.now, "fault-req", "fault-event", None,
                ),
                equipment_id=self.equipment.pk, fault_id=fault.pk,
            )
        with business_transaction(), self.assertRaises(ResourceNotFound):
            confirm_equipment_fault(
                ctx=replace(self.ctx, lab_id=self.other_lab.pk), equipment_id=self.equipment.pk,
                fault_id=fault.pk,
            )
        with business_transaction(), self.assertRaises(ResourceNotFound):
            confirm_equipment_fault(
                ctx=replace(self.ctx, actor_id=self.other_lab_leader_user.pk),
                equipment_id=self.equipment.pk, fault_id=fault.pk,
            )

        foreign_fault = FaultReport.objects.create(
            equipment=self.other_equipment, reporter=self.reporter_membership, description="Foreign",
            occurrence_stage=FaultReport.OccurrenceStage.BEFORE,
            status=FaultReport.Status.CONFIRMED, reported_at=self.now,
            confirmed_by=self.leader_user, confirmed_at=self.now,
        )
        with business_transaction(), self.assertRaises(ResourceNotFound):
            confirm_equipment_fault(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=foreign_fault.pk)

        with business_transaction(), self.assertRaises(StateConflict):
            confirm_equipment_fault(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk)

        fault.status = FaultReport.Status.CONFIRMED
        fault.save(update_fields=("status",))
        with business_transaction(), self.assertRaises(StateConflict):
            confirm_equipment_fault(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk)
        fault.confirmed_by = self.leader_user
        fault.save(update_fields=("confirmed_by",))
        with business_transaction(), self.assertRaises(StateConflict):
            confirm_equipment_fault(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk)
        fault.confirmed_at = self.now
        fault.confirmed_by = self.other_leader_user
        fault.save(update_fields=("confirmed_by", "confirmed_at"))
        with business_transaction(), self.assertRaises(StateConflict):
            confirm_equipment_fault(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk)
        fault.confirmed_by = self.leader_user
        fault.save(update_fields=("confirmed_by",))
        ActiveFault.objects.filter(equipment=self.equipment).delete()
        with business_transaction(), self.assertRaises(StateConflict):
            confirm_equipment_fault(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk)

        # Closed faults must carry a real actor/time closure and no open marker.
        ActiveFault.objects.create(equipment=self.equipment, fault=fault)
        self.close_fault(fault, status=FaultReport.Status.DISMISSED, actor=self.other_leader_user)
        with business_transaction(), self.assertRaises(StateConflict):
            dismiss_equipment_fault(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk)
        fault.closed_by = self.leader_user
        fault.closed_at = None
        fault.save(update_fields=("closed_by", "closed_at"))
        with business_transaction(), self.assertRaises(StateConflict):
            dismiss_equipment_fault(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk)

        self.leader_user.is_active = False
        self.leader_user.save(update_fields=("is_active",))
        with business_transaction(), self.assertRaises(ResourceNotFound):
            dismiss_equipment_fault(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk)
        self.leader_user.is_active = True
        self.leader_user.save(update_fields=("is_active",))
        self.leader_membership.status = LabMembership.Status.ENDED
        self.leader_membership.active_marker = None
        self.leader_membership.ended_at = self.now
        self.leader_membership.end_reason = "LEFT"
        self.leader_membership.save(update_fields=("status", "active_marker", "ended_at", "end_reason"))
        with business_transaction(), self.assertRaises(ResourceNotFound):
            dismiss_equipment_fault(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk)

    def test_forged_active_marker_or_wrong_equipment_binding_is_rejected(self):
        fault = self.confirmed_fault()
        with business_transaction():
            self.equipment.status = Equipment.Status.SUSPECTED_FAULT
            self.equipment.save(update_fields=("status",))
            other_fault = FaultReport.objects.create(
                equipment=self.equipment, reporter=self.reporter_membership, description="Other",
                occurrence_stage=FaultReport.OccurrenceStage.BEFORE,
                status=FaultReport.Status.REPORTED, reported_at=self.now + timedelta(seconds=1),
            )
            ActiveFault.objects.filter(equipment=self.equipment).update(fault=other_fault)
            with self.assertRaises(StateConflict):
                confirm_equipment_fault(
                    ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk,
                )

        # Active marker still present after closure prevents repair/dismiss/archive.
        self.equipment.status = Equipment.Status.FAULTED
        self.equipment.booking_open = False
        self.equipment.save(update_fields=("status", "booking_open"))
        fault.status = FaultReport.Status.RESOLVED
        fault.closed_by = self.leader_user
        fault.closed_at = self.now
        fault.save(update_fields=("status", "closed_by", "closed_at"))
        with business_transaction(), self.assertRaises(StateConflict):
            complete_equipment_repair(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk)

        # Wrong equipment ID for the same laboratory fault is rejected, not coerced.
        other_local = Equipment.objects.create(
            lab=self.lab, category=self.category, asset_code="FL-2", name="Second local",
        )
        with business_transaction(), self.assertRaises(ResourceNotFound):
            complete_equipment_repair(
                ctx=self.ctx, equipment_id=other_local.pk, fault_id=fault.pk,
            )

    def test_invalid_arguments_and_no_generic_status_operation_are_exposed(self):
        for func in (
            confirm_equipment_fault, dismiss_equipment_fault, complete_equipment_repair,
            reopen_equipment_booking, archive_scrapped_equipment,
        ):
            with self.subTest(func=func.__name__):
                self.assertEqual(set(inspect.signature(func).parameters), {"ctx", "equipment_id", "fault_id"})
                for bad in (True, "1", 0, -1, 2**63):
                    with self.assertRaises(InvalidInput):
                        func(ctx=self.ctx, equipment_id=bad, fault_id=1)
                    with self.assertRaises(InvalidInput):
                        func(ctx=self.ctx, equipment_id=1, fault_id=bad)
                with self.assertRaises(InvalidInput):
                    func(ctx=None, equipment_id=1, fault_id=1)

    def test_outer_transaction_rollback_undoes_equipment_change_and_leaves_history(self):
        fault = self.suspect()
        before_audit_count = AuditLog.objects.count()
        with self.assertRaises(RuntimeError):
            with business_transaction():
                FaultReport.objects.filter(pk=fault.pk).update(
                    status=FaultReport.Status.CONFIRMED,
                    confirmed_by=self.leader_user,
                    confirmed_at=self.now,
                )
                self.assertEqual(
                    confirm_equipment_fault(ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk),
                    self.equipment.pk,
                )
                self.assertEqual(
                    Equipment.objects.get(pk=self.equipment.pk).status, Equipment.Status.FAULTED,
                )
                raise RuntimeError("rollback")
        self.equipment.refresh_from_db()
        fault.refresh_from_db()
        self.assertEqual(self.equipment.status, Equipment.Status.SUSPECTED_FAULT)
        self.assertFalse(self.equipment.booking_open)
        self.assertEqual(fault.status, FaultReport.Status.REPORTED)
        self.assertIsNone(fault.confirmed_by_id)
        self.assertTrue(ActiveFault.objects.filter(equipment=self.equipment, fault=fault).exists())
        self.assertEqual(AuditLog.objects.count(), before_audit_count)

        # Reopen change is likewise owned by the caller's outer savepoint.
        fault.status = FaultReport.Status.RESOLVED
        fault.closed_by = self.leader_user
        fault.closed_at = self.now
        fault.save(update_fields=("status", "closed_by", "closed_at"))
        ActiveFault.objects.filter(equipment=self.equipment).delete()
        Equipment.objects.filter(pk=self.equipment.pk).update(
            status=Equipment.Status.AVAILABLE, booking_open=False,
        )
        with self.assertRaises(RuntimeError):
            with business_transaction():
                self.assertEqual(
                    reopen_equipment_booking(
                        ctx=self.ctx, equipment_id=self.equipment.pk, fault_id=fault.pk,
                    ),
                    self.equipment.pk,
                )
                raise RuntimeError("rollback-reopen")
        self.equipment.refresh_from_db()
        self.assertFalse(self.equipment.booking_open)
