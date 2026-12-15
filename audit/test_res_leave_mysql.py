from dataclasses import replace

from django.db import transaction
from django.db.transaction import TransactionManagementError
from django.utils import timezone

from accounts.models import User
from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import StateConflict
from common.transactions import business_transaction
from org.models import Lab
from tests.mysql import BusinessMySQLTestCase

from .models import AuditLog, Result
from .services import record_event


class ReservationLeaveAuditTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.user = User.objects.create(username="leader")
        self.lab = Lab.objects.create(name="Lab", created_by=self.user)
        self.ctx = OperationContext(self.user.pk, ActorRole.LEADER, Scope.LAB, self.lab.pk,
                                    timezone.now(), "res-audit", "res-audit", None)

    def call(self, **changes):
        values = dict(ctx=self.ctx, action="RESERVATION_CANCELLED", target_type="RESERVATION", target_id=42,
                      result=Result.SUCCESS, reason_code="LEAVE_APPROVED",
                      before_data={"status": "PENDING"}, after_data={"status": "CANCELLED"})
        return record_event(**(values | changes))

    def test_both_original_statuses_and_real_actor_are_recorded(self):
        with business_transaction():
            for previous in ("PENDING", "APPROVED"):
                row = self.call(before_data={"status": previous})
                self.assertEqual((row.action, row.actor_id, row.actor_role, row.lab_id, row.target_id),
                                 ("RESERVATION_CANCELLED", self.user.pk, "LEADER", self.lab.pk, 42))
                self.assertEqual((row.reason_code, row.before_data, row.after_data),
                                 ("LEAVE_APPROVED", {"status": previous}, {"status": "CANCELLED"}))

    def test_expiry_requires_system_and_has_no_reason(self):
        ctx = replace(self.ctx, actor_id=None, actor_role=ActorRole.SYSTEM, source_ip=None)
        with business_transaction():
            for previous in ("PENDING", "APPROVED"):
                row = self.call(ctx=ctx, action="RESERVATION_EXPIRED", reason_code=None,
                                before_data={"status": previous}, after_data={"status": "EXPIRED"})
                self.assertEqual((row.action, row.actor_id, row.reason_code), ("RESERVATION_EXPIRED", None, ""))

    def test_cancel_rejects_wrong_identity_reason_scope_target_and_snapshot(self):
        with business_transaction():
            for change in (
                {"ctx": replace(self.ctx, actor_role=ActorRole.MEMBER)},
                {"ctx": replace(self.ctx, scope=Scope.PLATFORM, lab_id=None)},
                {"reason_code": None}, {"reason_code": "ACCOUNT_DISABLED"},
                {"target_type": "USER"}, {"target_id": True}, {"result": Result.FAILED},
                {"before_data": {"status": "IN_USE"}},
                {"before_data": {"status": "PENDING", "reason": "private"}},
                {"after_data": {"status": "CANCELLED", "user_id": self.user.pk}},
            ):
                with self.subTest(change=change), self.assertRaises(ValueError):
                    self.call(**change)
        self.assertFalse(AuditLog.objects.exists())

    def test_expiry_rejects_human_reason_and_wrong_state(self):
        system = replace(self.ctx, actor_id=None, actor_role=ActorRole.SYSTEM, source_ip=None)
        expiry = dict(ctx=system, action="RESERVATION_EXPIRED", reason_code=None,
                      after_data={"status": "EXPIRED"})
        with business_transaction():
            for change in ({"ctx": self.ctx}, {"reason_code": "LEAVE_APPROVED"},
                           {"before_data": {"status": "CANCELLED"}},
                           {"after_data": {"status": "CANCELLED"}}):
                with self.subTest(change=change), self.assertRaises(ValueError):
                    self.call(**(expiry | change))

    def test_public_transaction_required_and_outer_rollback_removes_event(self):
        with transaction.atomic(), self.assertRaises(TransactionManagementError):
            self.call()
        with self.assertRaises(StateConflict), business_transaction():
            self.call()
            raise StateConflict()
        self.assertFalse(AuditLog.objects.exists())
