from dataclasses import replace

from django.utils import timezone

from accounts.models import User
from common.context import DeniedAuditContext, OperationContext
from common.enums import ActorRole, Scope
from common.transactions import business_transaction
from org.models import Lab
from tests.mysql import BusinessMySQLTestCase

from .models import AuditLog, Result
from .services import Action, record_denial, record_event


class A01ReservationAndJoinAuditContractTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.now = timezone.now()
        self.leader = User.objects.create(username="a01-contract-leader")
        self.member = User.objects.create(username="a01-contract-member")
        self.admin = User.objects.create(
            username="a01-contract-admin", account_type=User.AccountType.ADMIN,
        )
        self.lab = Lab.objects.create(name="A01 contracts", created_by=self.leader)
        self.leader_ctx = OperationContext(
            self.leader.pk, ActorRole.LEADER, Scope.LAB, self.lab.pk,
            self.now, "a01-request", "a01-event", None,
        )
        self.member_ctx = OperationContext(
            self.member.pk, ActorRole.MEMBER, Scope.LAB, self.lab.pk,
            self.now, "a01-request", "a01-event", None,
        )
        self.admin_ctx = OperationContext(
            self.admin.pk, ActorRole.PLATFORM_ADMIN, Scope.LAB, self.lab.pk,
            self.now, "a01-request", "a01-event", None,
        )

    def cancel(self, **changes):
        values = dict(
            ctx=self.leader_ctx, action="RESERVATION_CANCELLED", target_type="RESERVATION",
            target_id=42, result=Result.SUCCESS, reason_code="LEAVE_APPROVED",
            before_data={"status": "PENDING"}, after_data={"status": "CANCELLED"},
        )
        return record_event(**(values | changes))

    def test_new_cancellation_reasons_map_to_exact_roles_and_status_transitions(self):
        pairs = (
            ("MEMBER_EXIT", "MEMBER", self.member_ctx),
            ("MEMBER_REMOVED", "LEADER", self.leader_ctx),
            ("LAB_DISSOLVED", "PLATFORM_ADMIN", self.admin_ctx),
            ("FAULT_CONFIRMED", "LEADER", self.leader_ctx),
        )
        with business_transaction():
            for reason, role, ctx in pairs:
                for previous in ("PENDING", "APPROVED"):
                    with self.subTest(reason=reason, previous=previous):
                        row = self.cancel(
                            ctx=ctx, reason_code=reason,
                            before_data={"status": previous},
                        )
                        self.assertEqual(
                            (row.action, row.actor_id, row.actor_role, row.scope, row.lab_id,
                             row.target_type, row.target_id, row.result, row.reason_code,
                             row.before_data, row.after_data),
                            ("RESERVATION_CANCELLED", ctx.actor_id, role, "LAB", self.lab.pk,
                             "RESERVATION", 42, "SUCCESS", reason,
                             {"status": previous}, {"status": "CANCELLED"}),
                        )
        self.assertEqual(AuditLog.objects.filter(action="RESERVATION_CANCELLED").count(), 8)

    def test_cancellation_rejects_wrong_role_reason_scope_target_and_snapshots(self):
        with business_transaction():
            invalid = (
                {"ctx": self.leader_ctx, "reason_code": "MEMBER_EXIT"},
                {"ctx": self.member_ctx, "reason_code": "MEMBER_REMOVED"},
                {"ctx": self.leader_ctx, "reason_code": "LAB_DISSOLVED"},
                {"ctx": self.member_ctx, "reason_code": "LAB_DISSOLVED"},
                {"ctx": self.admin_ctx, "reason_code": "LEAVE_APPROVED"},
                {"ctx": self.leader_ctx, "reason_code": "UNKNOWN_REASON"},
                {"ctx": self.leader_ctx, "reason_code": None},
                {"ctx": replace(self.leader_ctx, scope=Scope.PLATFORM, lab_id=None)},
                {"target_type": "EQUIPMENT", "reason_code": "MEMBER_REMOVED"},
                {"target_id": True, "reason_code": "MEMBER_REMOVED"},
                {"target_id": 0, "reason_code": "MEMBER_REMOVED"},
                {"result": Result.DENIED},
                {"result": Result.FAILED},
                {"before_data": {"status": "IN_USE"}},
                {"before_data": {"status": "PENDING", "reason": "private"}},
                {"after_data": {"status": "CANCELLED", "reason_code": "MEMBER_EXIT"}},
                {"after_data": {"status": "CANCELLED", "invalidated_reason": "LAB_DISSOLVED"}},
            )
            for change in invalid:
                with self.subTest(change=change), self.assertRaises(ValueError):
                    self.cancel(**change)
        self.assertFalse(AuditLog.objects.exists())

    def test_existing_cancellation_expiry_and_denial_contracts_remain_compatible(self):
        with business_transaction():
            for reason, ctx in (
                ("LEAVE_APPROVED", self.leader_ctx),
                ("OWNER_CANCELLED", self.member_ctx),
                ("OWNER_CANCELLED", self.leader_ctx),
                ("LEADER_CANCELLED", self.leader_ctx),
            ):
                with self.subTest(reason=reason, role=ctx.actor_role):
                    row = self.cancel(ctx=ctx, reason_code=reason)
                    self.assertEqual((row.reason_code, row.before_data, row.after_data),
                                     (reason, {"status": "PENDING"}, {"status": "CANCELLED"}))
            system_ctx = OperationContext(
                None, ActorRole.SYSTEM, Scope.LAB, self.lab.pk, self.now,
                "a01-request", "a01-event", None,
            )
            for previous in ("PENDING", "APPROVED"):
                row = self.cancel(
                    ctx=system_ctx, action="RESERVATION_EXPIRED", reason_code=None,
                    before_data={"status": previous}, after_data={"status": "EXPIRED"},
                )
                self.assertEqual((row.action, row.actor_id, row.actor_role, row.reason_code),
                                 ("RESERVATION_EXPIRED", None, "SYSTEM", ""))
        denial_ctx = DeniedAuditContext(
            self.member.pk, ActorRole.MEMBER, Scope.PLATFORM, None, self.now,
            "a01-request", None,
        )
        for reason in ("MEMBER_EXIT", "MEMBER_REMOVED", "LAB_DISSOLVED"):
            with self.subTest(denial_reason=reason), self.assertRaises(ValueError):
                record_denial(
                    ctx=denial_ctx, action="RESERVATION_CANCELLED",
                    result=Result.DENIED, reason_code=reason,
                )
        allowed = record_denial(
            ctx=denial_ctx, action="RESERVATION_CANCELLED",
            result=Result.DENIED, reason_code="STATE_CONFLICT",
        )
        self.assertEqual((allowed.result, allowed.reason_code), ("DENIED", "STATE_CONFLICT"))

    def test_lab_join_invalidated_contract_is_strict(self):
        with business_transaction():
            row = record_event(
                ctx=self.admin_ctx, action=Action.LAB_JOIN_INVALIDATED,
                target_type="LAB_JOIN_REQUEST", target_id=77, result=Result.SUCCESS,
                reason_code=None, before_data={"status": "PENDING"},
                after_data={"status": "INVALIDATED", "invalidated_reason": "LAB_DISSOLVED"},
            )
            self.assertEqual(
                (row.action, row.actor_id, row.actor_role, row.scope, row.lab_id,
                 row.target_type, row.target_id, row.result, row.reason_code,
                 row.before_data, row.after_data),
                ("LAB_JOIN_INVALIDATED", self.admin.pk, "PLATFORM_ADMIN", "LAB", self.lab.pk,
                 "LAB_JOIN_REQUEST", 77, "SUCCESS", "",
                 {"status": "PENDING"},
                 {"status": "INVALIDATED", "invalidated_reason": "LAB_DISSOLVED"}),
            )
            platform_ctx = OperationContext(
                self.admin.pk, ActorRole.PLATFORM_ADMIN, Scope.PLATFORM, None,
                self.now, "a01-request", "a01-event", None,
            )
            base = dict(
                ctx=self.admin_ctx, action=Action.LAB_JOIN_INVALIDATED,
                target_type="LAB_JOIN_REQUEST", target_id=77, result=Result.SUCCESS,
                reason_code=None, before_data={"status": "PENDING"},
                after_data={"status": "INVALIDATED", "invalidated_reason": "LAB_DISSOLVED"},
            )
            invalid = (
                {"ctx": self.leader_ctx},
                {"ctx": self.member_ctx},
                {"ctx": platform_ctx},
                {"reason_code": "LAB_DISSOLVED"},
                {"target_type": "LAB"},
                {"target_id": True},
                {"target_id": 0},
                {"result": Result.DENIED},
                {"result": Result.FAILED},
                {"before_data": {"status": "APPROVED"}},
                {"before_data": {"status": "PENDING", "extra": True}},
                {"before_data": None},
                {"after_data": {"status": "INVALIDATED"}},
                {"after_data": {"status": "INVALIDATED", "invalidated_reason": "MEMBER_EXIT"}},
                {"after_data": {"status": "REJECTED", "invalidated_reason": "LAB_DISSOLVED"}},
                {"after_data": {"status": "INVALIDATED", "invalidated_reason": "LAB_DISSOLVED", "note": "x"}},
                {"after_data": {"status": "INVALIDATED", "invalidated_reason": "LAB_DISSOLVED", "applicant": 1}},
            )
            for change in invalid:
                with self.subTest(change=change), self.assertRaises(ValueError):
                    record_event(**(base | change))
        self.assertEqual(AuditLog.objects.filter(action="LAB_JOIN_INVALIDATED").count(), 1)

    def test_existing_join_approve_and_reject_contracts_are_preserved(self):
        with business_transaction():
            rejected = record_event(
                ctx=self.leader_ctx, action=Action.LAB_JOIN_REJECTED,
                target_type="LAB_JOIN_REQUEST", target_id=11, result=Result.SUCCESS,
                before_data={"status": "PENDING"}, after_data={"status": "REJECTED"},
            )
            approved = record_event(
                ctx=self.leader_ctx, action=Action.LAB_JOIN_APPROVED,
                target_type="LAB_JOIN_REQUEST", target_id=12, result=Result.SUCCESS,
                before_data={"status": "PENDING"},
                after_data={"status": "APPROVED", "created_membership_id": 9},
            )
            self.assertEqual((rejected.action, rejected.after_data), ("LAB_JOIN_REJECTED", {"status": "REJECTED"}))
            self.assertEqual(
                (approved.action, approved.after_data),
                ("LAB_JOIN_APPROVED", {"status": "APPROVED", "created_membership_id": 9}),
            )
            with self.assertRaises(ValueError):
                record_event(
                    ctx=self.admin_ctx, action=Action.LAB_JOIN_REJECTED,
                    target_type="LAB_JOIN_REQUEST", target_id=13, result=Result.SUCCESS,
                    before_data={"status": "PENDING"}, after_data={"status": "REJECTED"},
                )