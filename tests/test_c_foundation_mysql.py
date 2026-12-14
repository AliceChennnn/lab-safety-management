from datetime import UTC, datetime, timedelta

from django.contrib.auth import get_user_model

from equipment.models import Equipment, EquipmentCategory
from fault.models import ActiveFault, FaultReport
from fault.selectors import get_open_fault
from org.models import Lab, LabMembership
from reservation.models import Reservation, ReservationSlot
from reservation.selectors import has_reservation_conflict
from tests.mysql import MySQLTransactionTestCase
from usage.models import ActiveUsage, UsageRecord
from usage.selectors import get_active_usage, has_usage_leave_conflict


class ReservationUsageFaultFoundationTests(MySQLTransactionTestCase):
    def test_overdue_actual_use_and_fault_remain_separate_from_reservation_slots(self):
        now = datetime(2026, 12, 12, 8, tzinfo=UTC)
        user = get_user_model().objects.create_user(username="c-foundation-member")
        lab = Lab.objects.create(name="Lab", created_by=user)
        member = LabMembership.objects.create(lab=lab, user=user)
        category = EquipmentCategory.objects.create(lab=lab, name="Optics")
        equipment = Equipment.objects.create(
            lab=lab, category=category, asset_code="OPT-C-01", name="Microscope",
        )
        start = now - timedelta(hours=1)
        reservation = Reservation.objects.create(
            membership=member,
            equipment=equipment,
            start_at=start,
            end_at=now,
            effective_end_at=now,
            status=Reservation.Status.IN_USE,
            approval_method=Reservation.ApprovalMethod.AUTO,
            lab_name_snapshot=lab.name,
            equipment_name_snapshot=equipment.name,
        )
        ReservationSlot.objects.create(reservation=reservation, equipment=equipment, slot_start=start)
        usage = UsageRecord.objects.create(
            reservation=reservation,
            started_at=start,
            start_condition="NORMAL",
            authorization_ended_at=now,
            authorization_end_reason="OVERDUE",
        )
        ActiveUsage.objects.create(equipment=equipment, usage=usage)
        fault = FaultReport.objects.create(
            equipment=equipment, reporter=member, usage=usage,
            description="Reported during use", occurrence_stage="DURING",
        )
        ActiveFault.objects.create(equipment=equipment, fault=fault)

        future_start = now + timedelta(hours=1)
        future_end = future_start + timedelta(minutes=30)
        self.assertFalse(has_reservation_conflict(
            equipment_id=equipment.pk, start_at=future_start, end_at=future_end, now=now,
        ))
        self.assertEqual(get_active_usage(equipment.pk), usage)
        self.assertTrue(has_usage_leave_conflict(
            membership_id=member.pk, start_at=future_start, end_at=future_end, now=now,
        ))
        self.assertEqual(get_open_fault(equipment.pk), fault)
        self.assertTrue(ActiveUsage.objects.filter(equipment=equipment, usage=usage).exists())
        reservation.refresh_from_db()
        self.assertEqual(reservation.status, Reservation.Status.IN_USE)
