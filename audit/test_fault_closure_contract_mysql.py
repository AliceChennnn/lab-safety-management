from dataclasses import replace

from django.db import transaction
from django.db.transaction import TransactionManagementError
from django.utils import timezone

from accounts.models import User
from common.context import DeniedAuditContext, OperationContext
from common.enums import ActorRole, Scope
from common.transactions import business_transaction
from org.models import Lab
from tests.mysql import BusinessMySQLTestCase

from .models import AuditLog, Result
from .services import Action, record_denial, record_event


class FaultClosureAuditContractMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(AuditLog)
        self.admin = User.objects.create(username="fault-closure-audit-admin", account_type=User.AccountType.ADMIN)
        self.lab = Lab.objects.create(name="Fault audit lab", created_by=self.admin)
        self.ctx = OperationContext(
            self.admin.pk, ActorRole.PLATFORM_ADMIN, Scope.LAB, self.lab.pk,
            timezone.now(), "fault-closure-audit", "fault-closure-audit", None,
        )

    def record(self, **overrides):
        event = {
            "ctx": self.ctx, "action": Action.FAULT_CLOSED,
            "target_type": "FAULT_REPORT", "target_id": 20, "result": Result.SUCCESS,
            "reason_code": "LAB_DISSOLVED", "before_data": {"status": "REPORTED"},
            "after_data": {"status": "LAB_CLOSED"},
        }
        return record_event(**(event | overrides))

    def test_persists_each_allowed_closure_state(self):
        with business_transaction():
            for pk, status in ((20, "REPORTED"), (21, "CONFIRMED")):
                self.record(target_id=pk, before_data={"status": status})
        logs = list(AuditLog.objects.order_by("target_id"))
        self.assertEqual(len(logs), 2)
        for log, pk, status in zip(logs, (20, 21), ("REPORTED", "CONFIRMED"), strict=True):
            self.assertEqual((log.actor_id, log.actor_role, log.scope, log.lab_id),
                             (self.admin.pk, ActorRole.PLATFORM_ADMIN, Scope.LAB, self.lab.pk))
            self.assertEqual((log.action, log.target_type, log.target_id, log.result, log.reason_code),
                             (Action.FAULT_CLOSED, "FAULT_REPORT", pk, Result.SUCCESS, "LAB_DISSOLVED"))
            self.assertEqual((log.before_data, log.after_data), ({"status": status}, {"status": "LAB_CLOSED"}))

    def test_rejects_invalid_context_target_result_reason_and_snapshots(self):
        invalid = (
            {"ctx": replace(self.ctx, actor_role=ActorRole.LEADER)},
            {"ctx": replace(self.ctx, scope=Scope.PLATFORM, lab_id=None)},
            {"target_type": "EQUIPMENT"}, {"target_id": 0}, {"target_id": True},
            {"target_type": None, "target_id": None},
            {"result": Result.DENIED}, {"result": Result.FAILED}, {"reason_code": None},
            {"reason_code": "REPAIRED"},
            {"before_data": None}, {"before_data": {"status": "RESOLVED"}},
            {"before_data": {"status": "REPORTED", "description": "Private"}},
            {"after_data": {"status": "RESOLVED"}},
            {"after_data": {"status": "LAB_CLOSED", "closure_note": "Private"}},
        )
        with business_transaction():
            for overrides in invalid:
                with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                    self.record(**overrides)

        denied = DeniedAuditContext(
            self.admin.pk, ActorRole.PLATFORM_ADMIN, Scope.PLATFORM, None,
            self.ctx.now, self.ctx.request_id, None,
        )
        with self.assertRaises(ValueError):
            record_denial(ctx=denied, action=Action.FAULT_CLOSED, result=Result.FAILED,
                          reason_code="LAB_DISSOLVED")
        self.assertFalse(AuditLog.objects.exists())

    def test_success_requires_a_public_business_transaction(self):
        with self.assertRaises(TransactionManagementError):
            self.record()
        with transaction.atomic(), self.assertRaises(TransactionManagementError):
            self.record()
        self.assertFalse(AuditLog.objects.exists())
