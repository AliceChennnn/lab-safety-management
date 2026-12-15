from dataclasses import replace
from unittest.mock import patch

from django.db import transaction
from django.db.transaction import TransactionManagementError
from django.utils import timezone

from accounts.models import User
from common.context import DeniedAuditContext, OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import StateConflict
from common.transactions import business_savepoint, business_transaction
from org.models import Lab
from tests.mysql import BusinessMySQLTestCase

from .models import AuditLog, Result
from .services import record_denial, record_event


class OrgLeaveAuditTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.admin = User.objects.create(username="admin", account_type=User.AccountType.ADMIN)
        self.actor = User.objects.create(username="actor")
        self.lab = Lab.objects.create(name="lab", created_by=self.actor)
        self.now = timezone.now()

    def ctx(self, role):
        actor = None if role is ActorRole.SYSTEM else (self.admin.pk if role is ActorRole.PLATFORM_ADMIN else self.actor.pk)
        return OperationContext(actor, role, Scope.LAB, self.lab.pk, self.now, "m3-audit", "m3", None)

    def emit(self, action, role, before, after, target="LEAVE_REQUEST", **overrides):
        values = dict(ctx=self.ctx(role), action=action, target_type=target, target_id=9,
                      result=Result.SUCCESS, before_data=before, after_data=after)
        return record_event(**(values | overrides))

    def test_org_membership_and_lab_transitions(self):
        cases = [
            ("LAB_LEADER_APPOINTED", ActorRole.PLATFORM_ADMIN, {"role": "MEMBER"}, {"role": "LEADER"}, "LAB_MEMBERSHIP"),
            ("LAB_LEADER_REMOVED", ActorRole.PLATFORM_ADMIN, {"role": "LEADER"}, {"role": "MEMBER"}, "LAB_MEMBERSHIP"),
            ("LAB_MEMBER_LEFT", ActorRole.MEMBER, {"status": "ACTIVE"}, {"status": "ENDED", "end_reason": "LEFT"}, "LAB_MEMBERSHIP"),
            ("LAB_MEMBER_REMOVED", ActorRole.LEADER, {"status": "ACTIVE"}, {"status": "ENDED", "end_reason": "REMOVED"}, "LAB_MEMBERSHIP"),
            ("LAB_DISSOLVED", ActorRole.PLATFORM_ADMIN, {"status": "ACTIVE"}, {"status": "ARCHIVED"}, "LAB"),
        ]
        with business_transaction():
            for action, role, before, after, target in cases:
                with self.subTest(action=action):
                    log = self.emit(action, role, before, after, target)
                    self.assertEqual((log.action, log.target_type, log.before_data, log.after_data),
                                     (action, target, before, after))

    def test_leave_all_agreed_success_transitions(self):
        member, leader, system, admin = ActorRole.MEMBER, ActorRole.LEADER, ActorRole.SYSTEM, ActorRole.PLATFORM_ADMIN
        cases = [
            ("LEAVE_SUBMITTED", member, None, {"status": "PENDING", "approval_method": "MANUAL"}),
            ("LEAVE_APPROVED", leader, {"status": "PENDING"}, {"status": "APPROVED", "approval_method": "MANUAL"}),
            ("LEAVE_AUTO_APPROVED", leader, None, {"status": "APPROVED", "approval_method": "SOLE_LEADER"}),
            ("LEAVE_REJECTED", leader, {"status": "PENDING"}, {"status": "REJECTED"}),
            ("LEAVE_WITHDRAWN", member, {"status": "PENDING"}, {"status": "WITHDRAWN"}),
            ("LEAVE_CANCELLED", member, {"status": "APPROVED"}, {"status": "CANCELLED", "termination_reason": "OWNER_CANCELLED"}),
            ("LEAVE_CANCELLED", admin, {"status": "PENDING"}, {"status": "CANCELLED", "termination_reason": "ACCOUNT_DISABLED"}),
            ("LEAVE_EARLY_ENDED", member, {"status": "APPROVED"}, {"status": "COMPLETED", "termination_reason": "EARLY_END"}),
            ("LEAVE_EXPIRED", system, {"status": "PENDING"}, {"status": "EXPIRED"}),
            ("LEAVE_COMPLETED", system, {"status": "APPROVED"}, {"status": "COMPLETED"}),
            ("LEAVE_TERMINATED", member, {"status": "PENDING"}, {"status": "TERMINATED", "termination_reason": "MEMBER_EXIT"}),
            ("LEAVE_TERMINATED", leader, {"status": "APPROVED"}, {"status": "TERMINATED", "termination_reason": "MEMBER_REMOVED"}),
            ("LEAVE_TERMINATED", admin, {"status": "APPROVED"}, {"status": "TERMINATED", "termination_reason": "LAB_DISSOLVED"}),
        ]
        with business_transaction():
            for action, role, before, after in cases:
                with self.subTest(action=action, role=role):
                    log = self.emit(action, role, before, after)
                    self.assertEqual((log.action, log.actor_role, log.before_data, log.after_data),
                                     (action, role.value, before, after))
                    self.assertEqual(log.detail, "")

    def test_rejects_untrusted_scope_role_target_and_private_payload(self):
        ctx = self.ctx(ActorRole.MEMBER)
        valid = dict(action="LEAVE_SUBMITTED", role=ActorRole.MEMBER, before=None,
                     after={"status": "PENDING", "approval_method": "MANUAL"})
        with business_transaction():
            for changes in (
                {"ctx": replace(ctx, scope=Scope.PLATFORM, lab_id=None)},
                {"role": ActorRole.PLATFORM_ADMIN}, {"target": "USER"}, {"target_id": True},
                {"after": {"status": "PENDING", "approval_method": "MANUAL", "reason": "private"}},
                {"after": {"status": "PENDING", "approval_method": "SOLE_LEADER"}},
                {"result": Result.FAILED}, {"reason_code": "private"}, {"before": {}},
            ):
                with self.subTest(changes=changes), self.assertRaises(ValueError):
                    self.emit(**(valid | changes))
        self.assertFalse(AuditLog.objects.exists())

    def test_wrong_reason_transition_and_actor_combinations_rejected(self):
        with business_transaction():
            for role, before, after in (
                (ActorRole.MEMBER, {"status": "PENDING"}, {"status": "CANCELLED", "termination_reason": "ACCOUNT_DISABLED"}),
                (ActorRole.PLATFORM_ADMIN, {"status": "APPROVED"}, {"status": "CANCELLED", "termination_reason": "ACCOUNT_DISABLED"}),
                (ActorRole.SYSTEM, {"status": "PENDING"}, {"status": "TERMINATED", "termination_reason": "LAB_DISSOLVED"}),
                (ActorRole.LEADER, {"status": "PENDING"}, {"status": "TERMINATED", "termination_reason": "LEFT"}),
            ):
                action = "LEAVE_CANCELLED" if after["status"] == "CANCELLED" else "LEAVE_TERMINATED"
                with self.subTest(role=role, after=after), self.assertRaises(ValueError):
                    self.emit(action, role, before, after)

    def test_org_actions_reject_incorrect_roles_reasons_and_targets(self):
        values = dict(action="LAB_MEMBER_REMOVED", role=ActorRole.LEADER,
                      before={"status": "ACTIVE"},
                      after={"status": "ENDED", "end_reason": "REMOVED"}, target="LAB_MEMBERSHIP")
        with business_transaction():
            for change in ({"role": ActorRole.MEMBER}, {"target": "LAB"},
                           {"after": {"status": "ENDED", "end_reason": "LEFT"}},
                           {"after": {"status": "ENDED", "end_reason": "REMOVED", "reason": "private"}},
                           {"before": {"status": "ENDED"}}):
                with self.subTest(change=change), self.assertRaises(ValueError):
                    self.emit(**(values | change))

    def test_owner_leader_and_platform_admin_denial_contract(self):
        with business_transaction():
            log = self.emit("LEAVE_WITHDRAWN", ActorRole.LEADER,
                            {"status": "PENDING"}, {"status": "WITHDRAWN"})
            self.assertEqual(log.actor_role, "LEADER")
        ctx = DeniedAuditContext(self.admin.pk, ActorRole.PLATFORM_ADMIN, Scope.PLATFORM, None,
                                 self.now, "failure", None)
        values = dict(ctx=ctx, action="LAB_DISSOLVED", result=Result.FAILED,
                      reason_code="TRANSACTION_MANAGEMENT_ERROR")
        log = record_denial(**values)
        self.assertEqual((log.result, log.reason_code), ("FAILED", "TRANSACTION_MANAGEMENT_ERROR"))
        for reason in ("UNKNOWN", "POST_COMMIT_ERROR", "ACCOUNT_DISABLED"):
            with self.subTest(reason=reason), self.assertRaises(ValueError):
                record_denial(**(values | {"reason_code": reason}))

    def test_success_requires_business_transaction_and_rolls_back_with_business(self):
        args = ("LEAVE_EXPIRED", ActorRole.SYSTEM, {"status": "PENDING"}, {"status": "EXPIRED"})
        with transaction.atomic(), self.assertRaises(TransactionManagementError):
            self.emit(*args)
        with self.assertRaises(StateConflict), business_transaction():
            self.emit(*args)
            raise StateConflict()
        self.assertFalse(AuditLog.objects.exists())

    def test_failed_audit_rolls_back_other_changes(self):
        with business_transaction():
            with self.assertRaises(RuntimeError), business_savepoint():
                Lab.objects.filter(pk=self.lab.pk).update(name="changed")
                with patch.object(AuditLog.objects, "create", side_effect=RuntimeError):
                    self.emit("LEAVE_EXPIRED", ActorRole.SYSTEM, {"status": "PENDING"}, {"status": "EXPIRED"})
        self.lab.refresh_from_db()
        self.assertEqual(self.lab.name, "lab")

    def test_denials_are_independent_and_anonymous_unverified_target_is_omitted(self):
        ctx = DeniedAuditContext(None, ActorRole.ANONYMOUS, Scope.PLATFORM, None, self.now, "denial", None)
        values = dict(ctx=ctx, action="LEAVE_SUBMITTED", result=Result.DENIED, reason_code="AUTH_REQUIRED")
        with business_transaction(), self.assertRaises(ValueError):
            record_denial(**values)
        log = record_denial(**values)
        self.assertEqual((log.actor_id, log.scope, log.target_type), (None, "PLATFORM", ""))
        with self.assertRaises(ValueError):
            record_denial(**(values | {"target_type": "LEAVE_REQUEST", "target_id": 9}))
        with self.assertRaises(ValueError):
            record_denial(**(values | {"reason_code": "private"}))
