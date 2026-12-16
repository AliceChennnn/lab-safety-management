from datetime import timedelta
from uuid import uuid4

from django.db import OperationalError, connection
from django.test import override_settings
from django.utils import timezone

from accounts.models import User
from accounts.services import LoginRequest, authenticate_login
from audit.models import AuditLog, Result
from audit.services import Action
from common.context import RequestContext
from common.exceptions import AccessDenied, InvalidInput, StateConflict
from equipment.models import Equipment, EquipmentCategory
from notice.models import Notification
from org.models import Lab, LabMembership
from reservation.models import Reservation
from tests.mysql import BusinessMySQLTestCase
from usage.models import ActiveUsage, UsageRecord
from workflows.fault import report_fault
from workflows.reservation import approve_reservation, submit_reservation
from workflows.usage import finish_usage


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class CRealIndependentAuditContractTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.owner, self.owner_ctx = self.login("contract-owner")
        self.leader, self.leader_ctx = self.login("contract-leader")
        self.lab = Lab.objects.create(name="Contract Lab", created_by=self.leader)
        self.member = LabMembership.objects.create(lab=self.lab, user=self.owner)
        LabMembership.objects.create(lab=self.lab, user=self.leader, role=LabMembership.Role.LEADER)
        category = EquipmentCategory.objects.create(
            lab=self.lab, name="Manual", requires_qualification=False, approval_mode="MANUAL",
        )
        self.equipment = Equipment.objects.create(lab=self.lab, category=category, name="Kit", asset_code="CT-01")

    def login(self, username):
        secret = uuid4().hex
        user = User.objects.create_user(username=username, password=secret)
        result = authenticate_login(
            username=username, password=secret, expected_type=User.AccountType.BUSINESS,
            request_ctx=LoginRequest(uuid4().hex, None),
        )
        return user, RequestContext(user.pk, result.session_key, uuid4().hex, None)

    def check_event(self, *, ctx, action, result, reason, target_type="", target_id=None):
        event = AuditLog.objects.get(request_id=ctx.request_id)
        self.assertEqual((event.actor_id, event.actor_role, event.scope, event.lab_id),
                         (ctx.actor_id, "BUSINESS_USER", "PLATFORM", None))
        self.assertEqual((event.action, event.result, event.reason_code), (action, result, reason))
        self.assertEqual((event.target_type, event.target_id), (target_type, target_id))
        self.assertIsNone(event.before_data)
        self.assertIsNone(event.after_data)

    def test_expiry_is_committed_before_real_independent_approval_denial(self):
        start = timezone.now() - timedelta(hours=1)
        booking = Reservation.objects.create(
            membership=self.member, equipment=self.equipment, start_at=start, end_at=start + timedelta(minutes=30),
            effective_end_at=start + timedelta(minutes=30), status=Reservation.Status.PENDING,
            approval_method=Reservation.ApprovalMethod.MANUAL, lab_name_snapshot=self.lab.name,
            equipment_name_snapshot=self.equipment.name,
        )
        with self.assertRaises(StateConflict):
            approve_reservation(request_ctx=self.leader_ctx, lab_id=self.lab.pk, reservation_id=booking.pk)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Reservation.Status.EXPIRED)
        self.assertTrue(AuditLog.objects.filter(action=Action.RESERVATION_EXPIRED, target_id=booking.pk).exists())
        self.assertTrue(Notification.objects.filter(event_type="RESERVATION_EXPIRED", target_id=booking.pk).exists())
        self.check_event(
            ctx=self.leader_ctx, action=Action.RESERVATION_APPROVED, result=Result.DENIED, reason="STATE_CONFLICT",
            target_type="RESERVATION", target_id=booking.pk,
        )

    def test_failed_approval_notice_leaves_only_confirmed_independent_failure(self):
        start = (timezone.now() + timedelta(days=1)).replace(minute=0, second=0, microsecond=0)
        booking = submit_reservation(
            request_ctx=self.owner_ctx, lab_id=self.lab.pk, equipment_id=self.equipment.pk,
            start_at=start, end_at=start + timedelta(hours=1),
        )
        observed = []
        table = f"INSERT INTO {connection.ops.quote_name(Notification._meta.db_table)} "

        def corrupt_notice(execute, sql, params, many, context):
            if sql.startswith(table) and "MANUAL_RESERVATION_APPROVED" in params:
                observed.append((booking.slots.count(), AuditLog.objects.filter(
                    request_id=self.leader_ctx.request_id, action=Action.RESERVATION_APPROVED, result=Result.SUCCESS,
                ).count()))
                raise OperationalError("injected notice write failure")
            return execute(sql, params, many, context)

        with connection.execute_wrapper(corrupt_notice), self.assertRaises(OperationalError):
            approve_reservation(request_ctx=self.leader_ctx, lab_id=self.lab.pk, reservation_id=booking.pk)
        booking.refresh_from_db()
        self.assertEqual(observed, [(2, 1)])
        self.assertEqual((booking.status, booking.slots.count()), (Reservation.Status.PENDING, 0))
        self.assertFalse(Notification.objects.filter(event_type="MANUAL_RESERVATION_APPROVED").exists())
        self.check_event(
            ctx=self.leader_ctx, action=Action.RESERVATION_APPROVED, result=Result.FAILED,
            reason="SERVICE_UNAVAILABLE", target_type="RESERVATION", target_id=booking.pk,
        )

    def test_local_leader_refusal_is_attributed_to_verified_delegated_finish(self):
        now = timezone.now()
        booking = Reservation.objects.create(
            membership=self.member, equipment=self.equipment, start_at=now - timedelta(minutes=8),
            end_at=now + timedelta(minutes=25), effective_end_at=now + timedelta(minutes=25),
            status=Reservation.Status.IN_USE, approval_method=Reservation.ApprovalMethod.MANUAL,
            lab_name_snapshot=self.lab.name, equipment_name_snapshot=self.equipment.name,
        )
        usage = UsageRecord.objects.create(reservation=booking, started_at=now, start_condition="NORMAL")
        ActiveUsage.objects.create(equipment=self.equipment, usage=usage)
        with self.assertRaises(StateConflict):
            finish_usage(
                request_ctx=self.leader_ctx, lab_id=self.lab.pk, usage_id=usage.pk,
                condition="NORMAL", confirmed_stopped=False, reason="Private note",
            )
        self.assertTrue(ActiveUsage.objects.filter(usage=usage).exists())
        self.check_event(
            ctx=self.leader_ctx, action=Action.USAGE_ENDED_BY_LEADER, result=Result.DENIED,
            reason="STATE_CONFLICT", target_type="USAGE_RECORD", target_id=usage.pk,
        )

    def test_invalid_first_report_has_no_claimed_fault_target(self):
        with self.assertRaises(InvalidInput):
            report_fault(
                request_ctx=self.owner_ctx, lab_id=self.lab.pk, equipment_id=self.equipment.pk,
                description=" ", occurrence_stage="OTHER",
            )
        self.check_event(
            ctx=self.owner_ctx, action=Action.FAULT_REPORTED, result=Result.DENIED, reason="INVALID_INPUT",
        )

    def test_permission_refusal_has_only_protected_access_without_target(self):
        start = (timezone.now() + timedelta(days=1)).replace(minute=0, second=0, microsecond=0)
        booking = Reservation.objects.create(
            membership=self.member, equipment=self.equipment, start_at=start, end_at=start + timedelta(hours=1),
            effective_end_at=start + timedelta(hours=1), status=Reservation.Status.PENDING,
            approval_method=Reservation.ApprovalMethod.MANUAL, lab_name_snapshot=self.lab.name,
            equipment_name_snapshot=self.equipment.name,
        )
        with self.assertRaises(AccessDenied):
            approve_reservation(request_ctx=self.owner_ctx, lab_id=self.lab.pk, reservation_id=booking.pk)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Reservation.Status.PENDING)
        self.check_event(
            ctx=self.owner_ctx, action=Action.PROTECTED_ACCESS, result=Result.DENIED, reason="PERMISSION_DENIED",
        )
