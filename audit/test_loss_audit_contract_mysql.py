from dataclasses import replace

from django.utils import timezone

from accounts.models import User
from common.context import DeniedAuditContext, OperationContext
from common.enums import ActorRole, Scope
from common.transactions import business_savepoint, business_transaction
from org.models import Lab
from tests.mysql import BusinessMySQLTestCase

from .models import AuditLog, Result
from .services import Action, record_denial, record_event


class M3LossAuditContractMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.now = timezone.now()
        self.member = User.objects.create(username="loss-audit-member")
        self.leader = User.objects.create(username="loss-audit-leader")
        self.admin = User.objects.create(
            username="loss-audit-admin", account_type=User.AccountType.ADMIN,
        )
        self.system = User.objects.create(username="loss-audit-system")
        self.lab = Lab.objects.create(name="Loss audit", created_by=self.leader)
        self.member_ctx = OperationContext(
            self.member.pk, ActorRole.MEMBER, Scope.LAB, self.lab.pk,
            self.now, "loss-request", "loss-event", None,
        )
        self.leader_ctx = OperationContext(
            self.leader.pk, ActorRole.LEADER, Scope.LAB, self.lab.pk,
            self.now, "loss-request", "loss-event", None,
        )
        self.admin_ctx = OperationContext(
            self.admin.pk, ActorRole.PLATFORM_ADMIN, Scope.LAB, self.lab.pk,
            self.now, "loss-request", "loss-event", None,
        )
        self.system_ctx = OperationContext(
            None, ActorRole.SYSTEM, Scope.LAB, self.lab.pk,
            self.now, "loss-request", "loss-event", None,
        )

    def cancel(self, **changes):
        values = dict(
            ctx=self.leader_ctx, action=Action.RESERVATION_CANCELLED,
            target_type="RESERVATION", target_id=42, result=Result.SUCCESS,
            reason_code="QUALIFICATION_REVOKED",
            before_data={"status": "APPROVED"}, after_data={"status": "CANCELLED"},
        )
        return record_event(**(values | changes))

    def anomaly(self, **changes):
        values = dict(
            ctx=self.leader_ctx, action=Action.USAGE_ANOMALY_MARKED,
            target_type="USAGE_RECORD", target_id=51, result=Result.SUCCESS,
            reason_code=None, before_data=None,
            after_data={"anomaly_type": "QUALIFICATION_LOST"},
        )
        return record_event(**(values | changes))

    def test_loss_cancellation_reasons_map_to_exact_roles_and_statuses(self):
        pairs = (
            ("ACCOUNT_DISABLED", self.admin_ctx, "PLATFORM_ADMIN"),
            ("QUALIFICATION_REVOKED", self.leader_ctx, "LEADER"),
            ("QUALIFICATION_EXPIRED", self.system_ctx, "SYSTEM"),
            ("QUALIFICATION_LOST", self.leader_ctx, "LEADER"),
            ("POLICY_CHANGED", self.leader_ctx, "LEADER"),
            ("EQUIPMENT_ARCHIVED", self.leader_ctx, "LEADER"),
        )
        with business_transaction():
            for reason, ctx, role in pairs:
                for previous in ("PENDING", "APPROVED"):
                    row = self.cancel(
                        ctx=ctx, reason_code=reason, before_data={"status": previous},
                    )
                    self.assertEqual(
                        (row.action, row.actor_id, row.actor_role, row.scope, row.lab_id,
                         row.target_type, row.target_id, row.result, row.reason_code,
                         row.before_data, row.after_data),
                        ("RESERVATION_CANCELLED", ctx.actor_id, role, "LAB", self.lab.pk,
                         "RESERVATION", 42, "SUCCESS", reason,
                         {"status": previous}, {"status": "CANCELLED"}),
                    )
        self.assertEqual(AuditLog.objects.filter(action="RESERVATION_CANCELLED").count(), 12)

    def test_cancellation_rejects_unconfirmed_roles_reasons_and_extra_snapshots(self):
        invalid = (
            {"ctx": self.member_ctx, "reason_code": "ACCOUNT_DISABLED"},
            {"ctx": self.member_ctx, "reason_code": "EQUIPMENT_ARCHIVED"},
            {"ctx": self.system_ctx, "reason_code": "EQUIPMENT_ARCHIVED"},
            {"ctx": self.leader_ctx, "reason_code": "ACCOUNT_DISABLED"},
            {"ctx": self.admin_ctx, "reason_code": "QUALIFICATION_REVOKED"},
            {"ctx": self.leader_ctx, "reason_code": "QUALIFICATION_EXPIRED"},
            {"ctx": self.system_ctx, "reason_code": "QUALIFICATION_LOST"},
            {"ctx": self.member_ctx, "reason_code": "QUALIFICATION_LOST"},
            {"ctx": self.leader_ctx, "reason_code": "POLICY_CHANGED",
             "before_data": {"status": "IN_USE"}},
            {"ctx": self.leader_ctx, "reason_code": "POLICY_CHANGED",
             "after_data": {"status": "CANCELLED", "note": "x"}},
            {"ctx": self.leader_ctx, "reason_code": "UNKNOWN_REASON"},
            {"ctx": self.leader_ctx, "reason_code": None},
        )
        with business_transaction():
            for change in invalid:
                with self.subTest(change=change), self.assertRaises(ValueError):
                    self.cancel(**change)
        self.assertFalse(AuditLog.objects.exists())

    def test_usage_anomaly_roles_and_types_are_strictly_fixed(self):
        valid = (
            (self.admin_ctx, "ACCOUNT_DISABLED"),
            (self.leader_ctx, "POLICY_CHANGED"),
            (self.leader_ctx, "QUALIFICATION_LOST"),
            (self.system_ctx, "QUALIFICATION_LOST"),
            (self.member_ctx, "EQUIPMENT_FAULT"),
            (self.leader_ctx, "EQUIPMENT_FAULT"),
        )
        with business_transaction():
            for ctx, anomaly_type in valid:
                row = self.anomaly(ctx=ctx, after_data={"anomaly_type": anomaly_type})
                self.assertEqual(
                    (row.action, row.actor_id, row.actor_role, row.scope, row.lab_id,
                     row.target_type, row.target_id, row.result, row.reason_code,
                     row.before_data, row.after_data),
                    ("USAGE_ANOMALY_MARKED", ctx.actor_id, ctx.actor_role, "LAB", self.lab.pk,
                     "USAGE_RECORD", 51, "SUCCESS", "", None, {"anomaly_type": anomaly_type}),
                )
        invalid = (
            {"ctx": self.member_ctx, "after_data": {"anomaly_type": "ACCOUNT_DISABLED"}},
            {"ctx": self.leader_ctx, "after_data": {"anomaly_type": "ACCOUNT_DISABLED"}},
            {"ctx": self.admin_ctx, "after_data": {"anomaly_type": "QUALIFICATION_LOST"}},
            {"ctx": self.member_ctx, "after_data": {"anomaly_type": "QUALIFICATION_LOST"}},
            {"ctx": self.system_ctx, "after_data": {"anomaly_type": "EQUIPMENT_FAULT"}},
            {"ctx": self.member_ctx, "after_data": {"anomaly_type": "OVERDUE"}},
            {"ctx": self.leader_ctx, "after_data": {"anomaly_type": "MEMBERSHIP_LOST"}},
            {"ctx": self.leader_ctx, "after_data": {"anomaly_type": "QUALIFICATION_LOST", "note": "x"}},
            {"ctx": self.leader_ctx, "after_data": {"type": "QUALIFICATION_LOST"}},
            {"ctx": self.leader_ctx, "before_data": {"anomaly_type": "QUALIFICATION_LOST"}},
            {"ctx": self.leader_ctx, "reason_code": "QUALIFICATION_LOST"},
            {"ctx": self.leader_ctx, "target_type": "RESERVATION"},
            {"ctx": self.leader_ctx, "target_id": True},
            {"ctx": self.leader_ctx, "result": Result.DENIED},
            {"ctx": self.leader_ctx, "result": Result.FAILED},
            {"ctx": replace(self.leader_ctx, scope=Scope.PLATFORM, lab_id=None)},
        )
        with business_transaction():
            for change in invalid:
                with self.subTest(change=change), self.assertRaises(ValueError):
                    self.anomaly(**change)
            denial = DeniedAuditContext(
                self.leader.pk, ActorRole.LEADER, Scope.PLATFORM, None,
                self.now, "deny-request", None,
            )
            with self.assertRaises(ValueError):
                record_denial(
                    ctx=denial, action=Action.USAGE_ANOMALY_MARKED, result=Result.DENIED,
                    reason_code="STATE_CONFLICT", target_type="USAGE_RECORD", target_id=51,
                )

    def test_audit_rows_share_caller_savepoint_rollback(self):
        with business_transaction():
            self.cancel()
            with self.assertRaises(RuntimeError):
                with business_savepoint():
                    self.anomaly()
                    raise RuntimeError("rollback usage anomaly audit")
        self.assertEqual(
            list(AuditLog.objects.values_list("action", flat=True)),
            ["RESERVATION_CANCELLED"],
        )