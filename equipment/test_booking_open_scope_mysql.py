from datetime import timedelta

from django.db import OperationalError, connection
from django.utils import timezone

from accounts.models import User
from fault.models import ActiveFault, FaultReport
from org.models import Lab, LabMembership
from reservation.models import Reservation, ReservationSlot
from tests.mysql import MySQLTransactionTestCase
from usage.models import ActiveUsage, UsageRecord

from .models import Equipment, EquipmentCategory
from .selectors import booking_open_equipment_in_lab


class BookingOpenScopeMySQLTests(MySQLTransactionTestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="scope-user")
        self.lab = Lab.objects.create(name="Optics", created_by=self.user)
        self.category = EquipmentCategory.objects.create(lab=self.lab, name="Microscopes")
        self.member = LabMembership.objects.create(lab=self.lab, user=self.user)

    def device(self, name, **attributes):
        return Equipment.objects.create(lab=self.lab, category=self.category, name=name,
                                        asset_code=name, **attributes)

    def report(self, device, status):
        now = timezone.now()
        closed = status not in FaultReport.OPEN_STATUSES
        return FaultReport.objects.create(
            equipment=device, reporter=self.member, description="Display blank",
            occurrence_stage=FaultReport.OccurrenceStage.OTHER, status=status, reported_at=now,
            closed_at=now if closed else None, closed_by=self.user if closed else None,
        )

    def test_filters_lab_category_health_and_booking_flag(self):
        eligible = self.device("open")
        self.device("closed", booking_open=False)
        for status in (Equipment.Status.ARCHIVED, Equipment.Status.SUSPECTED_FAULT, Equipment.Status.FAULTED):
            self.device(status, status=status, booking_open=False)
        other = Lab.objects.create(name="Other", created_by=self.user)
        other_category = EquipmentCategory.objects.create(lab=other, name="Other category")
        Equipment.objects.create(lab=other, category=other_category, name="Other", asset_code="open")
        Equipment.objects.create(lab=self.lab, category=other_category, name="Wrong category", asset_code="wrong")

        rows = booking_open_equipment_in_lab(lab_id=self.lab.pk)
        with self.assertNumQueries(1):
            self.assertEqual(list(rows.values_list("pk", flat=True)), [eligible.pk])
        self.lab.status = Lab.Status.ARCHIVED
        self.lab.save(update_fields=["status"])
        self.assertEqual(rows.count(), 0)

    def test_open_reports_with_and_without_markers_and_closed_history(self):
        for status in FaultReport.OPEN_STATUSES:
            self.report(self.device(f"unmarked-{status}"), status)
            marked = self.device(f"marked-{status}")
            ActiveFault.objects.create(equipment=marked, fault=self.report(marked, status))
        historical = self.device("back in service")
        self.report(historical, FaultReport.Status.DISMISSED)
        self.report(historical, FaultReport.Status.RESOLVED)
        stale = self.device("stale marker")
        ActiveFault.objects.create(equipment=stale, fault=self.report(stale, FaultReport.Status.RESOLVED))

        rows = booking_open_equipment_in_lab(lab_id=self.lab.pk)
        with self.assertNumQueries(1):
            self.assertEqual(rows.count(), 1)
        self.assertEqual(rows.get(), historical)

    def test_misbound_marker_excludes_both_devices_even_across_labs(self):
        wrong_device = self.device("marker device")
        other = Lab.objects.create(name="Other", created_by=self.user)
        category = EquipmentCategory.objects.create(lab=other, name="Sensors")
        member = LabMembership.objects.create(lab=other, user=self.user)
        actual_device = Equipment.objects.create(lab=other, category=category, name="Sensor", asset_code="S")
        closed_report = FaultReport.objects.create(
            equipment=actual_device, reporter=member, description="Resolved",
            occurrence_stage="OTHER", status=FaultReport.Status.RESOLVED, closed_at=timezone.now(),
        )
        ActiveFault.objects.create(equipment=wrong_device, fault=closed_report)

        for lab in (self.lab, other):
            with self.subTest(lab=lab.pk):
                self.assertFalse(booking_open_equipment_in_lab(lab_id=lab.pk).exists())

    def test_occupation_reservation_slots_and_qualification_do_not_reduce_count(self):
        device = self.device("occupied")
        now = timezone.now()
        start = now.replace(minute=now.minute // 30 * 30, second=0, microsecond=0)
        end = start + timedelta(minutes=30)
        booking = Reservation.objects.create(
            membership=self.member, equipment=device, start_at=start, end_at=end, effective_end_at=end,
            status=Reservation.Status.IN_USE, approval_method=Reservation.ApprovalMethod.AUTO,
            lab_name_snapshot=self.lab.name, equipment_name_snapshot=device.name,
        )
        ReservationSlot.objects.create(equipment=device, reservation=booking, slot_start=start)
        usage = UsageRecord.objects.create(
            reservation=booking, started_at=start, start_condition="NORMAL",
            authorization_ended_at=now, authorization_end_reason="QUALIFICATION_LOST",
        )
        ActiveUsage.objects.create(equipment=device, usage=usage)

        self.assertTrue(self.category.requires_qualification)
        self.assertEqual(booking_open_equipment_in_lab(lab_id=self.lab.pk).get(), device)

    def test_count_propagates_database_failure(self):
        def fail_read(execute, sql, params, many, context):
            raise OperationalError("simulated read failure")

        with connection.execute_wrapper(fail_read), self.assertRaises(OperationalError):
            booking_open_equipment_in_lab(lab_id=self.lab.pk).count()
