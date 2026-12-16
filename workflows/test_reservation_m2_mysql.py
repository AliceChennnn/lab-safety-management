from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

from django.utils import timezone

from accounts.models import User
from accounts.services import LoginRequest, authenticate_login
from audit.models import AuditLog
from audit.services import Action
from common.context import OperationContext, RequestContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput, ResourceConflict, ServiceUnavailable, StateConflict
from common.transactions import business_transaction
from equipment.models import Equipment, EquipmentCategory
from leave.models import LeaveRequest
from notice.models import Notification
from org.models import Lab, LabMembership
from reservation import services
from reservation.models import Reservation, ReservationSlot
from tests.mysql import BusinessMySQLTestCase

from . import reservation as workflow


class ReservationM2Tests(BusinessMySQLTestCase):
    now = datetime(2027, 1, 6, 9, tzinfo=UTC)

    def setUp(self):
        super().setUp()
        self.leader = User.objects.create_user(username="res-leader")
        self.member = User.objects.create_user(username="res-member")
        self.lab = Lab.objects.create(name="Optics", created_by=self.leader)
        self.leadership = LabMembership.objects.create(lab=self.lab, user=self.leader, role="LEADER")
        self.membership = LabMembership.objects.create(lab=self.lab, user=self.member)
        self.category = EquipmentCategory.objects.create(lab=self.lab, name="Meter", requires_qualification=False)
        self.equipment = Equipment.objects.create(
            lab=self.lab, category=self.category, asset_code="meter-01", name="Meter",
        )
        self.start = self.now + timedelta(hours=1)
        self.end = self.start + timedelta(hours=1)

    def context(self, user, role, *, now=None):
        return OperationContext(
            actor_id=user.pk, actor_role=role, scope=Scope.LAB, lab_id=self.lab.pk,
            now=self.now if now is None else now, request_id=uuid4().hex, event_key="reservation",
            source_ip=None,
        )

    def session_context(self, user):
        password = uuid4().hex
        user.set_password(password)
        user.save(update_fields=("password",))
        login = authenticate_login(
            username=user.username, password=password, expected_type="BUSINESS",
            request_ctx=LoginRequest(uuid4().hex, None),
        )
        return RequestContext(user.pk, login.session_key, uuid4().hex, None)

    def submit(self, ctx=None):
        ctx = ctx or self.context(self.member, ActorRole.MEMBER)
        with business_transaction():
            return services.submit_reservation(
                ctx=ctx, equipment_id=self.equipment.pk, start_at=self.start, end_at=self.end,
            )

    def manual_mode(self):
        EquipmentCategory.objects.filter(pk=self.category.pk).update(approval_mode="MANUAL")

    def test_automatic_approval_atomically_allocates_two_slots_and_refuses_overlap(self):
        reservation = self.submit()
        self.assertEqual((reservation.status, reservation.approval_method), ("APPROVED", "AUTO"))
        self.assertEqual(
            list(reservation.slots.order_by("slot_start").values_list("slot_start", flat=True)),
            [self.start, self.start + timedelta(minutes=30)],
        )
        with self.assertRaises(ResourceConflict):
            self.submit()
        self.assertEqual(Reservation.objects.count(), 1)

    def test_pending_is_slotless_and_stays_manual_after_equipment_policy_change(self):
        self.manual_mode()
        reservation = self.submit()
        self.assertEqual((reservation.status, reservation.approval_method), ("PENDING", "MANUAL"))
        self.assertFalse(reservation.slots.exists())
        EquipmentCategory.objects.filter(pk=self.category.pk).update(approval_mode="AUTO")
        with business_transaction():
            approved = services.approve_reservation(
                ctx=self.context(self.leader, ActorRole.LEADER), reservation_id=reservation.pk,
            )
        self.assertEqual(
            (approved.status, approved.approval_method, approved.reviewed_by_id),
            ("APPROVED", "MANUAL", self.leader.pk),
        )
        self.assertEqual(approved.slots.count(), 2)

    def test_sole_leader_can_submit_new_manual_booking_but_cannot_review_own_pending(self):
        self.manual_mode()
        another = User.objects.create_user(username="res-other-leader")
        secondary_role = LabMembership.objects.create(lab=self.lab, user=another, role="LEADER")
        ctx = self.context(self.leader, ActorRole.LEADER)
        pending = self.submit(ctx)
        self.assertEqual(pending.status, "PENDING")
        with self.assertRaises(AccessDenied), business_transaction():
            services.approve_reservation(ctx=ctx, reservation_id=pending.pk)
        secondary_role.status = "ENDED"
        secondary_role.active_marker = None
        secondary_role.ended_at = self.now
        secondary_role.save(update_fields=("status", "active_marker", "ended_at"))
        direct = self.submit(ctx)
        self.assertEqual(
            (direct.status, direct.approval_method, direct.reviewed_by_id),
            ("APPROVED", "SOLE_LEADER", self.leader.pk),
        )
        pending.refresh_from_db()
        self.assertEqual(pending.status, "PENDING")

    def test_leave_and_current_qualification_block_reservation_allocation(self):
        EquipmentCategory.objects.filter(pk=self.category.pk).update(requires_qualification=True)
        with self.assertRaises(StateConflict):
            self.submit()
        EquipmentCategory.objects.filter(pk=self.category.pk).update(requires_qualification=False)
        LeaveRequest.objects.create(
            membership=self.membership, status="APPROVED", approval_method="MANUAL",
            start_at=self.start, end_at=self.end, effective_end_at=self.end,
            reason="private", lab_name_snapshot=self.lab.name,
        )
        with self.assertRaises(StateConflict):
            self.submit()
        self.assertFalse(Reservation.objects.exists())

    def test_rejection_remains_available_when_booking_is_closed_and_owner_can_cancel(self):
        self.manual_mode()
        pending = self.submit()
        Equipment.objects.filter(pk=self.equipment.pk).update(booking_open=False)
        reviewer = self.context(self.leader, ActorRole.LEADER)
        with self.assertRaises(StateConflict), business_transaction():
            services.approve_reservation(ctx=reviewer, reservation_id=pending.pk)
        with business_transaction():
            rejected = services.reject_reservation(ctx=reviewer, reservation_id=pending.pk, reason="closed equipment")
        self.assertEqual((rejected.status, rejected.review_reason), ("REJECTED", "closed equipment"))
        Equipment.objects.filter(pk=self.equipment.pk).update(booking_open=True)
        EquipmentCategory.objects.filter(pk=self.category.pk).update(approval_mode="AUTO")
        approved = self.submit()
        self.assertTrue(approved.slots.exists())
        with business_transaction():
            cancelled = services.cancel_reservation(
                ctx=self.context(self.member, ActorRole.MEMBER), reservation_id=approved.pk,
            )
        self.assertEqual((cancelled.status, cancelled.cancel_reason), ("CANCELLED", "OWNER_CANCELLED"))
        self.assertFalse(cancelled.slots.exists())

    def test_leader_without_an_eligible_peer_cannot_create_manual_pending(self):
        self.manual_mode()
        other = User.objects.create_user(username="unavailable-leader", is_active=False)
        LabMembership.objects.create(lab=self.lab, user=other, role=LabMembership.Role.LEADER)
        with self.assertRaises(StateConflict):
            self.submit(self.context(self.leader, ActorRole.LEADER))
        self.assertFalse(Reservation.objects.exists())

    def test_leader_cancellation_explanation_is_required_and_saved_with_slot_release(self):
        reservation = self.submit()
        ctx = self.context(self.leader, ActorRole.LEADER)
        with self.assertRaises(InvalidInput), business_transaction():
            services.cancel_reservation(ctx=ctx, reservation_id=reservation.pk)
        self.assertTrue(reservation.slots.exists())
        with business_transaction():
            cancelled = services.cancel_reservation(
                ctx=ctx, reservation_id=reservation.pk, reason="  Planned maintenance  ",
            )
        self.assertEqual(cancelled.cancellation_note, "Planned maintenance")
        self.assertEqual(cancelled.cancel_reason, "LEADER_CANCELLED")
        self.assertFalse(cancelled.slots.exists())

    def test_authenticated_submit_fails_closed_until_success_audit_contract_exists(self):
        request_ctx = self.session_context(self.member)
        start = (timezone.now() + timedelta(days=1)).replace(minute=0, second=0, microsecond=0)
        available_actions = tuple(action for action in Action if action.value != "RESERVATION_SUBMITTED")
        with patch("workflows.c_context.Action", available_actions), self.assertRaises(ServiceUnavailable):
            workflow.submit_reservation(
                request_ctx=request_ctx, lab_id=self.lab.pk, equipment_id=self.equipment.pk,
                start_at=start, end_at=start + timedelta(hours=1),
            )
        self.assertFalse(Reservation.objects.exists())
        self.assertFalse(ReservationSlot.objects.exists())
        self.assertFalse(Notification.objects.exists())

    def test_authenticated_review_records_expiry_before_rejecting_the_requested_approval(self):
        self.manual_mode()
        pending = self.submit()
        expired_start = timezone.now() - timedelta(hours=1)
        expired_end = expired_start + timedelta(hours=1)
        Reservation.objects.filter(pk=pending.pk).update(
            start_at=expired_start, end_at=expired_end, effective_end_at=expired_end,
        )
        with self.assertRaises(StateConflict):
            workflow.approve_reservation(
                request_ctx=self.session_context(self.leader), lab_id=self.lab.pk, reservation_id=pending.pk,
            )
        pending.refresh_from_db()
        self.assertEqual(pending.status, "EXPIRED")
        event = AuditLog.objects.get(action="RESERVATION_EXPIRED", target_id=pending.pk)
        self.assertEqual((event.actor_role, event.actor_id), ("SYSTEM", None))
        notice = Notification.objects.get(event_type="RESERVATION_EXPIRED", target_id=pending.pk)
        self.assertEqual(notice.recipient_id, self.member.pk)
