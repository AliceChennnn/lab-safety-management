from datetime import timedelta
from unittest.mock import patch

from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog, Result
from audit.services import Action, record_event
from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput
from common.transactions import business_transaction, lock_users
from fault.models import ActiveFault, FaultReport
from org.models import Lab, LabMembership
from reservation.models import Reservation
from tests.mysql import BusinessMySQLTestCase
from usage.models import ActiveUsage, UsageRecord

from .lifecycle import close_dissolved_lab_booking
from .models import Equipment, EquipmentCategory


class DissolvedLabBookingClosureTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.now = timezone.now()
        self.leader_user = User.objects.create(username="a01-equip-leader")
        self.member_user = User.objects.create(username="a01-equip-member")
        self.admin = User.objects.create(
            username="a01-equip-admin", account_type=User.AccountType.ADMIN,
        )
        self.lab = Lab.objects.create(name="A01 equipment lab", created_by=self.leader_user)
        self.other_lab = Lab.objects.create(name="A01 other lab", created_by=self.leader_user)
        self.membership = LabMembership.objects.create(user=self.member_user, lab=self.lab)
        self.category = EquipmentCategory.objects.create(lab=self.lab, name="centrifuge")
        self.other_category = EquipmentCategory.objects.create(lab=self.other_lab, name="centrifuge")
        self.leader_ctx = OperationContext(
            self.leader_user.pk, ActorRole.LEADER, Scope.LAB, self.lab.pk,
            self.now, "a01-equip", "a01-equip", None,
        )
        self.member_ctx = OperationContext(
            self.member_user.pk, ActorRole.MEMBER, Scope.LAB, self.lab.pk,
            self.now, "a01-equip", "a01-equip", None,
        )
        self.admin_ctx = OperationContext(
            self.admin.pk, ActorRole.PLATFORM_ADMIN, Scope.LAB, self.lab.pk,
            self.now, "a01-equip", "a01-equip", None,
        )

    def equipment(self, name, *, lab=None, category=None, booking_open=True, asset_code=None):
        lab = lab or self.lab
        return Equipment.objects.create(
            lab=lab, category=category or self.category,
            asset_code=asset_code or f"ASSET-{name}", name=name, model="model-x",
            location="room-1", description="original description",
            status=Equipment.Status.AVAILABLE, booking_open=booking_open, policy_version=7,
        )

    def archive(self, *, archived_at=None):
        self.lab.status = Lab.Status.ARCHIVED
        self.lab.archived_at = archived_at or self.now
        self.lab.save(update_fields=("status", "archived_at"))

    def test_dissolution_closes_open_equipment_and_audits_each_real_change_once(self):
        first = self.equipment("first")
        closed = self.equipment("already-closed", booking_open=False)
        third = self.equipment("third")
        other = self.equipment(
            "other-lab", lab=self.other_lab, category=self.other_category,
            asset_code="OTHER-ASSET",
        )
        reservation = Reservation.objects.create(
            membership=self.membership, equipment=first,
            start_at=self.now - timedelta(minutes=10), end_at=self.now + timedelta(minutes=50),
            effective_end_at=self.now + timedelta(minutes=50),
            status=Reservation.Status.IN_USE, approval_method=Reservation.ApprovalMethod.AUTO,
            lab_name_snapshot=self.lab.name, equipment_name_snapshot=first.name,
        )
        usage = UsageRecord.objects.create(
            reservation=reservation, started_at=self.now - timedelta(minutes=10),
            start_condition="NORMAL",
        )
        active_usage = ActiveUsage.objects.create(equipment=first, usage=usage)
        fault = FaultReport.objects.create(
            equipment=first, reporter=self.membership, usage=usage,
            description="noise", occurrence_stage="DURING", status="REPORTED", reported_at=self.now,
        )
        active_fault = ActiveFault.objects.create(equipment=first, fault=fault)
        before_values = {
            row.pk: (row.lab_id, row.category_id, row.asset_code, row.name, row.model, row.location,
                     row.description, row.status, row.policy_version)
            for row in (first, closed, third, other)
        }

        with business_transaction():
            lock_users(user_ids={self.admin.pk, self.member_user.pk})
            self.archive()
            changed = close_dissolved_lab_booking(ctx=self.admin_ctx, lab_id=self.lab.pk)
            self.assertEqual(changed, sorted([first.pk, third.pk]))
            self.assertEqual(close_dissolved_lab_booking(ctx=self.admin_ctx, lab_id=self.lab.pk), [])

        for row in (first, closed, third, other):
            row.refresh_from_db()
            expected_open = row.pk == other.pk
            self.assertEqual(row.booking_open, expected_open)
            self.assertEqual(
                (row.lab_id, row.category_id, row.asset_code, row.name, row.model, row.location,
                 row.description, row.status, row.policy_version),
                before_values[row.pk],
            )
            if row.pk in (first.pk, third.pk):
                self.assertEqual(row.status, Equipment.Status.AVAILABLE)
        audits = list(AuditLog.objects.filter(action=Action.EQUIPMENT_BOOKING_CLOSED).order_by("target_id"))
        self.assertEqual([row.target_id for row in audits], sorted([first.pk, third.pk]))
        for row in audits:
            self.assertEqual(
                (row.actor_id, row.actor_role, row.scope, row.lab_id, row.target_type,
                 row.result, row.reason_code, row.before_data, row.after_data,
                 row.occurred_at, row.request_id),
                (self.admin.pk, "PLATFORM_ADMIN", "LAB", self.lab.pk, "EQUIPMENT",
                 "SUCCESS", "LAB_DISSOLVED", {"booking_open": True}, {"booking_open": False},
                 self.now, "a01-equip"),
            )
        usage.refresh_from_db()
        reservation.refresh_from_db()
        fault.refresh_from_db()
        self.assertEqual((usage.ended_at, usage.authorization_ended_at, usage.authorization_end_reason),
                         (None, None, ""))
        self.assertEqual(reservation.status, Reservation.Status.IN_USE)
        self.assertEqual(fault.status, "REPORTED")
        self.assertTrue(ActiveUsage.objects.filter(pk=active_usage.pk).exists())
        self.assertTrue(ActiveFault.objects.filter(pk=active_fault.pk).exists())

    def test_dissolution_rejects_forged_admin_archive_time_and_cross_lab_calls(self):
        row = self.equipment("guarded")
        other = self.equipment(
            "other-guarded", lab=self.other_lab, category=self.other_category,
            asset_code="OTHER-GUARDED",
        )
        business_admin = User.objects.create(username="a01-business-admin")
        disabled_admin = User.objects.create(
            username="a01-disabled-admin", account_type=User.AccountType.ADMIN, is_active=False,
        )
        platform_ctx = OperationContext(
            self.admin.pk, ActorRole.PLATFORM_ADMIN, Scope.PLATFORM, None,
            self.now, "a01-equip", "a01-equip", None,
        )
        business_spoof_ctx = OperationContext(
            business_admin.pk, ActorRole.PLATFORM_ADMIN, Scope.LAB, self.lab.pk,
            self.now, "a01-equip", "a01-equip", None,
        )
        disabled_ctx = OperationContext(
            disabled_admin.pk, ActorRole.PLATFORM_ADMIN, Scope.LAB, self.lab.pk,
            self.now, "a01-equip", "a01-equip", None,
        )
        with business_transaction():
            lock_users(user_ids={self.admin.pk, self.leader_user.pk, self.member_user.pk})
            with self.assertRaises(AccessDenied):
                close_dissolved_lab_booking(ctx=self.admin_ctx, lab_id=self.lab.pk)
            self.archive(archived_at=self.now - timedelta(seconds=1))
            with self.assertRaises(AccessDenied):
                close_dissolved_lab_booking(ctx=self.admin_ctx, lab_id=self.lab.pk)
            self.archive()
            for ctx, target_lab in (
                (self.leader_ctx, self.lab.pk),
                (self.member_ctx, self.lab.pk),
                (platform_ctx, self.lab.pk),
                (business_spoof_ctx, self.lab.pk),
                (disabled_ctx, self.lab.pk),
                (self.admin_ctx, self.other_lab.pk),
                (self.admin_ctx, 0),
                (self.admin_ctx, True),
                (self.admin_ctx, "1"),
            ):
                with self.subTest(ctx=ctx, target_lab=target_lab):
                    with self.assertRaises(AccessDenied if isinstance(target_lab, int) and not isinstance(target_lab, bool) and target_lab > 0 else InvalidInput):
                        close_dissolved_lab_booking(ctx=ctx, lab_id=target_lab)
            with self.assertRaises(InvalidInput):
                close_dissolved_lab_booking(ctx="not-a-context", lab_id=self.lab.pk)
        row.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual((row.booking_open, other.booking_open), (True, True))
        self.assertFalse(AuditLog.objects.filter(action=Action.EQUIPMENT_BOOKING_CLOSED).exists())

    def test_single_audit_failure_rolls_back_whole_batch(self):
        first = self.equipment("rollback-first")
        second = self.equipment("rollback-second")
        original = record_event
        calls = []

        def fail_second(**kwargs):
            calls.append(kwargs["target_id"])
            if len(calls) == 2:
                raise RuntimeError("audit failed")
            return original(**kwargs)

        with patch("equipment.lifecycle.record_event", side_effect=fail_second):
            with business_transaction():
                lock_users(user_ids={self.admin.pk})
                self.archive()
                with self.assertRaises(RuntimeError):
                    close_dissolved_lab_booking(ctx=self.admin_ctx, lab_id=self.lab.pk)
        self.assertEqual(calls, [first.pk, second.pk])
        for row in (first, second):
            row.refresh_from_db()
            self.assertTrue(row.booking_open)
        self.assertFalse(AuditLog.objects.filter(action=Action.EQUIPMENT_BOOKING_CLOSED).exists())

    def test_outer_dissolution_rollback_removes_equipment_changes_and_audits(self):
        first = self.equipment("outer-first")
        second = self.equipment("outer-second")
        with self.assertRaises(RuntimeError):
            with business_transaction():
                lock_users(user_ids={self.admin.pk})
                self.archive()
                self.assertEqual(
                    close_dissolved_lab_booking(ctx=self.admin_ctx, lab_id=self.lab.pk),
                    [first.pk, second.pk],
                )
                raise RuntimeError("dissolution rollback")
        self.lab.refresh_from_db()
        self.assertEqual((self.lab.status, self.lab.archived_at), (Lab.Status.ACTIVE, None))
        for row in (first, second):
            row.refresh_from_db()
            self.assertTrue(row.booking_open)
        self.assertFalse(AuditLog.objects.filter(action=Action.EQUIPMENT_BOOKING_CLOSED).exists())

    def test_booking_closed_audit_rejects_wrong_identity_reason_target_and_snapshots(self):
        with business_transaction():
            valid = record_event(
                ctx=self.admin_ctx, action=Action.EQUIPMENT_BOOKING_CLOSED,
                target_type="EQUIPMENT", target_id=1, result=Result.SUCCESS,
                reason_code="LAB_DISSOLVED",
                before_data={"booking_open": True}, after_data={"booking_open": False},
            )
            self.assertEqual(
                (valid.action, valid.actor_id, valid.actor_role, valid.scope, valid.lab_id,
                 valid.target_type, valid.target_id, valid.result, valid.reason_code,
                 valid.before_data, valid.after_data),
                ("EQUIPMENT_BOOKING_CLOSED", self.admin.pk, "PLATFORM_ADMIN", "LAB", self.lab.pk,
                 "EQUIPMENT", 1, "SUCCESS", "LAB_DISSOLVED",
                 {"booking_open": True}, {"booking_open": False}),
            )
            platform_ctx = OperationContext(
                self.admin.pk, ActorRole.PLATFORM_ADMIN, Scope.PLATFORM, None,
                self.now, "a01-equip", "a01-equip", None,
            )
            base = dict(
                ctx=self.admin_ctx, action=Action.EQUIPMENT_BOOKING_CLOSED,
                target_type="EQUIPMENT", target_id=1, result=Result.SUCCESS,
                reason_code="LAB_DISSOLVED",
                before_data={"booking_open": True}, after_data={"booking_open": False},
            )
            invalid = (
                {"ctx": self.leader_ctx},
                {"ctx": self.member_ctx},
                {"ctx": platform_ctx},
                {"reason_code": None},
                {"reason_code": "REVOKED"},
                {"reason_code": "LEADER_CANCELLED"},
                {"target_type": "EQUIPMENT_CATEGORY"},
                {"target_type": "RESERVATION"},
                {"target_id": True},
                {"target_id": 0},
                {"result": Result.DENIED},
                {"result": Result.FAILED},
                {"before_data": None},
                {"before_data": {"booking_open": 1}},
                {"before_data": {"booking_open": "true"}},
                {"before_data": {"booking_open": False}},
                {"before_data": {"booking_open": True, "status": "AVAILABLE"}},
                {"after_data": {"booking_open": 0}},
                {"after_data": {"booking_open": None}},
                {"after_data": {"booking_open": "false"}},
                {"after_data": {"booking_open": False, "status": "AVAILABLE"}},
                {"after_data": {"booking_open": False, "note": "closed"}},
            )
            for change in invalid:
                with self.subTest(change=change), self.assertRaises(ValueError):
                    record_event(**(base | change))
        self.assertEqual(AuditLog.objects.filter(action=Action.EQUIPMENT_BOOKING_CLOSED).count(), 1)