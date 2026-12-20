from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from django.utils import timezone

from accounts.models import User
from accounts.services import LoginRequest, authenticate_login
from audit.models import AuditLog
from common.context import OperationContext, RequestContext
from common.enums import ActorRole, Scope
from common.exceptions import InvalidInput, ResourceNotFound, ServiceUnavailable, StateConflict
from common.transactions import business_transaction
from equipment.models import Equipment, EquipmentCategory
from fault.models import FaultReport
from leave.models import LeaveRequest
from notice.models import Notification
from org.models import Lab, LabMembership
from qualification.models import Qualification
from reservation.models import Reservation
from reservation.services import allocate_reservation_slots
from tests.mysql import BusinessMySQLTestCase
from workflows.usage import start_usage

from .models import ActiveUsage, UsageAnomaly, UsageRecord
from .services import OccupiedForStart, finish_usage_state, start_usage_state


class UsageLifecycleMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.start = datetime(2026, 12, 12, 10, tzinfo=UTC)
        self.end = self.start + timedelta(hours=2)
        self.owner = User.objects.create_user(username="usage-owner")
        self.leader = User.objects.create_user(username="usage-leader")
        self.lab = Lab.objects.create(name="Optics", created_by=self.leader)
        self.owner_member = LabMembership.objects.create(lab=self.lab, user=self.owner)
        LabMembership.objects.create(lab=self.lab, user=self.leader, role=LabMembership.Role.LEADER)
        self.category = EquipmentCategory.objects.create(lab=self.lab, name="Microscopes")
        self.device = Equipment.objects.create(
            lab=self.lab, category=self.category, asset_code="U-LIFECYCLE", name="Microscope",
        )
        self.ctx = OperationContext(
            actor_id=self.owner.pk, actor_role=ActorRole.MEMBER, scope=Scope.LAB, lab_id=self.lab.pk,
            now=self.start, request_id="usage-lifecycle", event_key="usage-lifecycle", source_ip=None,
        )
        self.reservation = self.reserve(self.start, self.end)
        self.grant = Qualification.objects.create(
            membership=self.owner_member, category=self.category,
            valid_from=self.start - timedelta(days=1), expires_at=self.end,
            granted_by=self.leader, trainer="Trainer", training_date=self.start.date(),
            training_evidence="Training verified", training_version=self.category.training_version,
            category_name_snapshot=self.category.name, lab_name_snapshot=self.lab.name,
        )

    def reserve(self, start, end, *, member=None):
        reservation = Reservation.objects.create(
            membership=member or self.owner_member, equipment=self.device,
            start_at=start, end_at=end, effective_end_at=end,
            status=Reservation.Status.APPROVED, approval_method=Reservation.ApprovalMethod.AUTO,
            lab_name_snapshot=self.lab.name, equipment_name_snapshot=self.device.name,
        )
        with business_transaction():
            allocate_reservation_slots(reservation.pk, ctx=replace(self.ctx, now=start))
        return reservation

    def start_at(self, now):
        with business_transaction():
            return start_usage_state(reservation_id=self.reservation.pk, ctx=replace(self.ctx, now=now))

    def finish_at(self, usage, now, *, role=ActorRole.MEMBER, confirmed_stopped=True, reason=""):
        actor_id = self.owner.pk if role is ActorRole.MEMBER else self.leader.pk
        ctx = replace(self.ctx, now=now, actor_id=actor_id, actor_role=role)
        with business_transaction():
            return finish_usage_state(
                usage_id=usage.pk, condition="NORMAL", confirmed_stopped=confirmed_stopped,
                remark="", reason=reason, ctx=ctx,
            )

    def test_start_window_is_half_open_and_single_use(self):
        for now in (self.start - timedelta(microseconds=1), self.start + timedelta(minutes=15)):
            with self.subTest(now=now), self.assertRaises(StateConflict):
                self.start_at(now)
        self.assertFalse(UsageRecord.objects.exists())
        usage = self.start_at(self.start)
        with self.assertRaises(StateConflict):
            self.start_at(self.start)
        self.reservation.refresh_from_db()
        self.assertEqual(self.reservation.status, Reservation.Status.IN_USE)
        self.assertEqual(ActiveUsage.objects.get(equipment=self.device).usage_id, usage.pk)
        self.assertEqual(self.reservation.end_at, self.end)

    def test_prior_use_blocks_next_start_even_after_its_reservation_ends(self):
        earlier_start = self.start - timedelta(hours=1)
        earlier = self.reserve(earlier_start, self.start)
        with business_transaction():
            prior_usage = start_usage_state(reservation_id=earlier.pk, ctx=replace(self.ctx, now=earlier_start))
        with self.assertRaisesRegex(OccupiedForStart, "实际使用"):
            self.start_at(self.start)
        self.assertEqual(ActiveUsage.objects.get(equipment=self.device).usage_id, prior_usage.pk)
        self.assertFalse(UsageRecord.objects.filter(reservation=self.reservation).exists())

    def test_inconsistent_previous_occupation_without_marker_fails_closed(self):
        earlier = self.reserve(self.start - timedelta(hours=1), self.start)
        Reservation.objects.filter(pk=earlier.pk).update(status=Reservation.Status.IN_USE)
        # Missing both the usage and its marker is inconsistent with an IN_USE reservation.
        with self.assertRaises(ServiceUnavailable):
            self.start_at(self.start)
        self.assertFalse(UsageRecord.objects.filter(reservation=self.reservation).exists())

        prior_usage = UsageRecord.objects.create(
            reservation=earlier, started_at=earlier.start_at, start_condition="NORMAL",
        )
        # Even a stale terminal reservation status cannot hide an unfinished actual use.
        Reservation.objects.filter(pk=earlier.pk).update(status=Reservation.Status.COMPLETED)
        with self.assertRaises(ServiceUnavailable):
            self.start_at(self.start)
        prior_usage.refresh_from_db()
        self.assertIsNone(prior_usage.ended_at)
        self.assertFalse(ActiveUsage.objects.exists())
        self.assertFalse(UsageRecord.objects.filter(reservation=self.reservation).exists())
        ActiveUsage.objects.create(equipment=self.device, usage=prior_usage)
        with self.assertRaises(ServiceUnavailable):
            self.start_at(self.start)

    def test_start_uses_full_qualification_and_only_remaining_approved_leave(self):
        now = self.start + timedelta(minutes=5)
        leave = LeaveRequest.objects.create(
            membership=self.owner_member, start_at=self.start, end_at=now, effective_end_at=now,
            status=LeaveRequest.Status.APPROVED, approval_method=LeaveRequest.ApprovalMethod.MANUAL,
            lab_name_snapshot=self.lab.name, reason="private",
        )
        self.grant.valid_from = self.start + timedelta(minutes=1)
        self.grant.save(update_fields=("valid_from",))
        with self.assertRaisesRegex(StateConflict, "资格"):
            self.start_at(now)
        self.grant.valid_from = self.start
        self.grant.save(update_fields=("valid_from",))
        later = now + timedelta(minutes=1)
        LeaveRequest.objects.filter(pk=leave.pk).update(end_at=later, effective_end_at=later)
        with self.assertRaisesRegex(StateConflict, "请假"):
            self.start_at(now)
        LeaveRequest.objects.filter(pk=leave.pk).update(end_at=now, effective_end_at=now)
        self.assertEqual(self.start_at(now).started_at, now)

    def test_owner_stop_releases_whole_slots_and_no_longer_requires_qualification(self):
        usage = self.start_at(self.start)
        self.grant.status = Qualification.Status.REVOKED
        self.grant.active_marker = None
        self.grant.save(update_fields=("status", "active_marker"))
        stopped_at = self.start + timedelta(minutes=35)
        with self.assertRaises(StateConflict):
            self.finish_at(usage, stopped_at, confirmed_stopped=False)
        self.assertTrue(ActiveUsage.objects.filter(usage=usage).exists())

        stopped = self.finish_at(usage, stopped_at)
        self.reservation.refresh_from_db()
        self.assertEqual((stopped.ended_by_id, stopped.end_method), (self.owner.pk, UsageRecord.EndMethod.OWNER))
        self.assertEqual(self.reservation.status, Reservation.Status.COMPLETED)
        self.assertEqual(self.reservation.effective_end_at, self.start + timedelta(hours=1))
        self.assertEqual((self.reservation.start_at, self.reservation.end_at), (self.start, self.end))
        self.assertEqual(
            list(self.reservation.slots.order_by("slot_start").values_list("slot_start", flat=True)),
            [self.start, self.start + timedelta(minutes=30)],
        )
        self.assertFalse(ActiveUsage.objects.filter(usage=usage).exists())

    def test_old_membership_is_not_owner_and_delegate_must_explain(self):
        usage = self.start_at(self.start)
        stopped_at = self.start + timedelta(minutes=30)
        self.owner_member.status = LabMembership.Status.ENDED
        self.owner_member.active_marker = None
        self.owner_member.ended_at = stopped_at
        self.owner_member.save(update_fields=("status", "active_marker", "ended_at"))
        LabMembership.objects.create(lab=self.lab, user=self.owner)
        with self.assertRaises(ResourceNotFound):
            self.finish_at(usage, stopped_at)
        with self.assertRaises(InvalidInput):
            self.finish_at(usage, stopped_at, role=ActorRole.LEADER, reason=" ")
        self.assertTrue(ActiveUsage.objects.filter(usage=usage).exists())

        stopped = self.finish_at(usage, stopped_at, role=ActorRole.LEADER, reason=" Confirmed stopped ")
        self.assertEqual(
            (stopped.ended_by_id, stopped.end_method, stopped.end_reason),
            (self.leader.pk, UsageRecord.EndMethod.LEADER, "Confirmed stopped"),
        )
        self.assertFalse(ActiveUsage.objects.filter(usage=usage).exists())

    def login_owner(self):
        password = uuid4().hex
        self.owner.set_password(password)
        self.owner.save(update_fields=("password",))
        login = authenticate_login(
            username=self.owner.username, password=password, expected_type=User.AccountType.BUSINESS,
            request_ctx=LoginRequest(uuid4().hex, None),
        )
        return RequestContext(self.owner.pk, login.session_key, uuid4().hex, None)

    def test_late_start_commits_system_expiry_and_still_accepts_an_independent_fault(self):
        request_ctx = self.login_owner()
        start = (timezone.now() - timedelta(hours=2)).replace(minute=0, second=0, microsecond=0)
        expired = self.reserve(start, start + timedelta(hours=1))
        with self.assertRaises(StateConflict):
            start_usage(request_ctx=request_ctx, lab_id=self.lab.pk, reservation_id=expired.pk)
        expired.refresh_from_db()
        self.assertEqual(expired.status, Reservation.Status.EXPIRED)
        self.assertFalse(expired.slots.exists())
        self.assertTrue(AuditLog.objects.filter(action="RESERVATION_EXPIRED", target_id=expired.pk).exists())
        self.assertTrue(Notification.objects.filter(event_type="RESERVATION_EXPIRED", target_id=expired.pk).exists())

        fault = start_usage(
            request_ctx=request_ctx, lab_id=self.lab.pk, reservation_id=expired.pk,
            fault_description="Microscope casing is damaged.",
        )
        self.assertTrue(fault.created)
        self.assertEqual(fault.report.occurrence_stage, FaultReport.OccurrenceStage.BEFORE)
        self.assertFalse(UsageRecord.objects.filter(reservation=expired).exists())
        self.device.refresh_from_db()
        self.assertFalse(self.device.booking_open)

    def test_start_fault_can_report_even_when_a_previous_users_occupation_is_overdue(self):
        request_ctx = self.login_owner()
        self.category.requires_qualification = False
        self.category.save(update_fields=("requires_qualification",))
        previous_user = User.objects.create_user(username="previous-user")
        previous_member = LabMembership.objects.create(lab=self.lab, user=previous_user)
        now = timezone.now()
        previous_end = now.replace(minute=now.minute // 30 * 30, second=0, microsecond=0)
        previous_start = previous_end - timedelta(hours=1)
        previous = self.reserve(previous_start, previous_end, member=previous_member)
        requested_start = previous_end + timedelta(minutes=30)
        requested = self.reserve(requested_start, requested_start + timedelta(hours=1))
        with business_transaction():
            occupied = start_usage_state(
                reservation_id=previous.pk, ctx=replace(self.ctx, actor_id=previous_user.pk, now=previous_start),
            )

        fault = start_usage(
            request_ctx=request_ctx, lab_id=self.lab.pk, reservation_id=requested.pk,
            fault_description="Microscope housing is cracked.",
        )
        self.assertTrue(fault.created)
        self.assertEqual(fault.report.reporter_id, self.owner_member.pk)
        self.assertFalse(UsageRecord.objects.filter(reservation=requested).exists())
        self.assertTrue(ActiveUsage.objects.filter(equipment=self.device, usage=occupied).exists())
        anomaly = UsageAnomaly.objects.get(usage=occupied)
        self.assertEqual(anomaly.anomaly_type, UsageAnomaly.Type.EQUIPMENT_FAULT)
        self.assertEqual(
            AuditLog.objects.get(action="USAGE_ANOMALY_MARKED", target_id=occupied.pk).actor_id,
            self.owner.pk,
        )
