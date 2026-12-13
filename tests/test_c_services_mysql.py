from datetime import UTC, datetime, timedelta

from django.contrib.auth import get_user_model

from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.transactions import TransactionOutcome, business_transaction
from equipment.models import Equipment, EquipmentCategory
from fault.models import ActiveFault, FaultReport
from fault.services import report_fault
from org.models import Lab, LabMembership
from reservation.models import Reservation, ReservationSlot
from reservation.services import allocate_reservation_slots
from tests.mysql import BusinessMySQLTestCase


class ReservationFaultServiceTransactionTests(BusinessMySQLTestCase):
    def test_workflow_failure_rolls_back_slots_and_first_fault_together(self):
        now = datetime(2026, 12, 12, 8, tzinfo=UTC)
        user = get_user_model().objects.create_user(username="service-member")
        lab = Lab.objects.create(name="Lab", created_by=user)
        member = LabMembership.objects.create(lab=lab, user=user)
        category = EquipmentCategory.objects.create(lab=lab, name="Optics")
        equipment = Equipment.objects.create(
            lab=lab, category=category, asset_code="C-SVC-01", name="Microscope",
        )
        start_at = now + timedelta(minutes=30)
        end_at = start_at + timedelta(hours=1)
        reservation = Reservation.objects.create(
            membership=member,
            equipment=equipment,
            start_at=start_at,
            end_at=end_at,
            effective_end_at=end_at,
            status=Reservation.Status.APPROVED,
            approval_method=Reservation.ApprovalMethod.AUTO,
            lab_name_snapshot=lab.name,
            equipment_name_snapshot=equipment.name,
        )
        context = OperationContext(
            actor_id=user.pk, actor_role=ActorRole.MEMBER, scope=Scope.LAB,
            lab_id=lab.pk, now=now, request_id="c-service-rollback",
            event_key="c_service:1:1:rollback", source_ip=None,
        )

        with self.assertRaisesRegex(RuntimeError, "second workflow step failed"):
            with business_transaction() as receipt:
                self.assertEqual(len(allocate_reservation_slots(reservation.pk, ctx=context)), 2)
                result = report_fault(
                    equipment_id=equipment.pk, description="Fault before use",
                    occurrence_stage=FaultReport.OccurrenceStage.BEFORE, ctx=context,
                )
                self.assertTrue(result.created)
                raise RuntimeError("second workflow step failed")

        self.assertIs(receipt.outcome, TransactionOutcome.ROLLED_BACK)
        self.assertFalse(ReservationSlot.objects.filter(reservation=reservation).exists())
        self.assertFalse(ActiveFault.objects.filter(equipment=equipment).exists())
        self.assertFalse(FaultReport.objects.filter(equipment=equipment).exists())
