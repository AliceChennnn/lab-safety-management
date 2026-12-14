from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Barrier

from django.contrib.auth import get_user_model
from django.db import connections, transaction
from django.db.transaction import TransactionManagementError

from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import InvalidInput, ResourceNotFound, StateConflict
from common.transactions import business_transaction
from equipment.models import Equipment, EquipmentCategory
from org.models import Lab, LabMembership
from reservation.models import Reservation
from tests.mysql import BusinessMySQLTestCase
from usage.models import UsageRecord

from .models import ActiveFault, FaultReport
from .services import report_fault


class FaultReportServiceMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.create(username="reporter")
        self.lab = Lab.objects.create(name="Optics", created_by=self.user)
        self.member = LabMembership.objects.create(lab=self.lab, user=self.user)
        self.category = EquipmentCategory.objects.create(lab=self.lab, name="Instruments")
        self.equipment = self.make_equipment("E-01")
        self.now = datetime(2026, 12, 12, 10, tzinfo=UTC)
        self.ctx = OperationContext(
            actor_id=self.user.pk,
            actor_role=ActorRole.MEMBER,
            scope=Scope.LAB,
            lab_id=self.lab.pk,
            now=self.now,
            request_id="fault-test",
            event_key="fault-test",
            source_ip=None,
        )

    def make_equipment(self, asset_code, **fields):
        return Equipment.objects.create(
            lab=self.lab, category=self.category, asset_code=asset_code, name=asset_code, **fields,
        )

    def make_usage(self, *, equipment, membership):
        end_at = self.now + timedelta(minutes=30)
        reservation = Reservation.objects.create(
            equipment=equipment,
            membership=membership,
            start_at=self.now,
            end_at=end_at,
            effective_end_at=end_at,
            status=Reservation.Status.IN_USE,
            approval_method=Reservation.ApprovalMethod.AUTO,
            lab_name_snapshot=self.lab.name,
            equipment_name_snapshot=equipment.name,
        )
        return UsageRecord.objects.create(
            reservation=reservation, started_at=self.now, start_condition="NORMAL",
        )

    def report(self, **overrides):
        fields = {
            "equipment_id": self.equipment.pk,
            "description": "Intermittent shutoff",
            "occurrence_stage": FaultReport.OccurrenceStage.BEFORE,
            "ctx": self.ctx,
        }
        return report_fault(**(fields | overrides))

    def test_can_report_when_booking_is_closed_without_a_reservation(self):
        Equipment.objects.filter(pk=self.equipment.pk).update(booking_open=False)
        with business_transaction():
            result = self.report()

        self.assertTrue(result.created)
        self.assertEqual(result.report.reporter_id, self.member.pk)
        self.assertEqual(result.report.reported_at, self.now)
        self.assertEqual(ActiveFault.objects.get(equipment=self.equipment).fault, result.report)
        self.equipment.refresh_from_db()
        self.assertEqual(self.equipment.status, Equipment.Status.AVAILABLE)
        self.assertFalse(self.equipment.booking_open)

    def test_duplicate_returns_first_report_without_overwriting_it(self):
        with business_transaction():
            first = self.report()
        with business_transaction():
            repeat = self.report(
                description="Different observation", occurrence_stage=FaultReport.OccurrenceStage.AFTER,
            )

        first.report.refresh_from_db()
        self.assertTrue(first.created)
        self.assertFalse(repeat.created)
        self.assertEqual(repeat.report.pk, first.report.pk)
        self.assertEqual(first.report.description, "Intermittent shutoff")
        self.assertEqual(first.report.occurrence_stage, FaultReport.OccurrenceStage.BEFORE)
        self.assertEqual(FaultReport.objects.count(), 1)

    def test_rejects_cross_lab_target_and_inactive_membership(self):
        other_lab = Lab.objects.create(name="Electronics", created_by=self.user)
        LabMembership.objects.create(lab=other_lab, user=self.user)
        with self.assertRaises(ResourceNotFound), business_transaction():
            self.report(ctx=replace(self.ctx, lab_id=other_lab.pk))
        LabMembership.objects.filter(pk=self.member.pk).update(status=LabMembership.Status.ENDED, active_marker=None)
        with self.assertRaises(ResourceNotFound), business_transaction():
            self.report()
        self.assertFalse(FaultReport.objects.exists())

    def test_rejects_archived_equipment_even_if_a_marker_exists(self):
        with business_transaction():
            self.report()
        Equipment.objects.filter(pk=self.equipment.pk).update(
            status=Equipment.Status.ARCHIVED, booking_open=False,
        )
        with self.assertRaises(StateConflict), business_transaction():
            self.report()
        self.assertEqual(FaultReport.objects.count(), 1)

    def test_usage_link_requires_the_same_device_and_current_membership(self):
        other_equipment = self.make_equipment("E-02")
        owner = get_user_model().objects.create(username="other-owner")
        other_member = LabMembership.objects.create(lab=self.lab, user=owner)
        another_members_usage = self.make_usage(equipment=self.equipment, membership=other_member)
        other_devices_usage = self.make_usage(equipment=other_equipment, membership=self.member)
        own_usage = self.make_usage(equipment=self.equipment, membership=self.member)
        for usage in (another_members_usage, other_devices_usage):
            with self.subTest(usage_id=usage.pk), self.assertRaises(ResourceNotFound), business_transaction():
                self.report(usage_id=usage.pk)
        with business_transaction():
            result = self.report(usage_id=own_usage.pk, occurrence_stage=FaultReport.OccurrenceStage.DURING)
        self.assertEqual(result.report.usage_id, own_usage.pk)
        self.assertEqual(FaultReport.objects.count(), 1)

    def test_requires_business_transaction_and_valid_payload(self):
        with self.assertRaises(TransactionManagementError), transaction.atomic():
            self.report()
        for fields in ({"description": " "}, {"description": "x" * 2001}, {"occurrence_stage": "before"}):
            with self.subTest(fields=fields), self.assertRaises(InvalidInput), business_transaction():
                self.report(**fields)
        self.assertFalse(FaultReport.objects.exists())

    def test_two_connections_report_the_same_open_event(self):
        ready = Barrier(2)

        def submit():
            try:
                with connections["default"].cursor() as cursor:
                    cursor.execute("SELECT CONNECTION_ID()")
                    (connection_id,) = cursor.fetchone()
                ready.wait(timeout=5)
                with business_transaction():
                    result = self.report()
                return connection_id, result.report.pk, result.created
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(submit)
            second = executor.submit(submit)
            first_result, second_result = first.result(timeout=10), second.result(timeout=10)
        self.assertNotEqual(first_result[0], second_result[0])
        self.assertEqual(first_result[1], second_result[1])
        self.assertCountEqual((first_result[2], second_result[2]), (True, False))
        self.assertEqual(FaultReport.objects.count(), 1)
        self.assertEqual(ActiveFault.objects.count(), 1)
