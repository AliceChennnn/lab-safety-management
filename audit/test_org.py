from contextlib import nullcontext
from dataclasses import replace
from unittest.mock import patch

from django.db import InterfaceError
from django.test import SimpleTestCase
from django.utils import timezone

from common.context import DeniedAuditContext, OperationContext
from common.enums import ActorRole, Scope

from .models import Result
from .services import Action, record_denial, record_event


class OrgAuditContractTests(SimpleTestCase):
    def setUp(self):
        now = timezone.now()
        self.submitter = OperationContext(
            1, ActorRole.BUSINESS_USER, Scope.PLATFORM, None, now, "req-1", "event-1", None,
        )
        self.denied = DeniedAuditContext(
            None, ActorRole.ANONYMOUS, Scope.PLATFORM, None, now, "req-1", None,
        )

    def test_creation_submission_rejects_other_roles_scopes_and_targets(self):
        event = {
            "ctx": self.submitter,
            "action": Action.LAB_CREATION_SUBMITTED,
            "target_type": "LAB_CREATION_REQUEST",
            "target_id": 7,
            "result": Result.SUCCESS,
            "after_data": {"status": "PENDING"},
        }
        for changes in (
            {"ctx": replace(self.submitter, actor_role=ActorRole.PLATFORM_ADMIN)},
            {"ctx": replace(self.submitter, scope=Scope.LAB, lab_id=2)},
            {"target_type": "USER"},
            {"target_id": None},
            {"target_id": True},
            {"target_id": 2**63},
            {"before_data": {"status": "PENDING"}},
            {"after_data": {"status": "PENDING", "proposed_name": "synthetic"}},
            {"reason_code": "PERMISSION_DENIED"},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                record_event(**(event | changes))

    @patch("audit.services.business_savepoint", side_effect=nullcontext)
    @patch("audit.services.AuditLog.objects.create")
    def test_join_approval_accepts_only_status_and_optional_result_id(self, create, savepoint):
        leader = replace(self.submitter, actor_role=ActorRole.LEADER, scope=Scope.LAB, lab_id=2)
        event = {
            "ctx": leader,
            "action": Action.LAB_JOIN_APPROVED,
            "target_type": "LAB_JOIN_REQUEST",
            "target_id": 7,
            "result": Result.SUCCESS,
            "before_data": {"status": "PENDING"},
        }
        for changes in (
            {"ctx": replace(leader, scope=Scope.PLATFORM, lab_id=None)},
            {"ctx": replace(leader, actor_role=ActorRole.BUSINESS_USER)},
            {"before_data": None},
            {"before_data": {"status": "PENDING", "private_text": "synthetic"}},
            {"after_data": ["APPROVED"]},
            {"after_data": {"status": "REJECTED"}},
            {"after_data": {"status": "APPROVED", "created_membership_id": True}},
            {"after_data": {"status": "APPROVED", "created_membership_id": 0}},
            {"after_data": {"status": "APPROVED", "created_membership_id": 2**63}},
            {"after_data": {"status": "APPROVED", "created_lab_id": 3}},
            {"after_data": {"status": "APPROVED", "review_reason": "synthetic"}},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                record_event(**(event | {"after_data": {"status": "APPROVED"}} | changes))
        create.assert_not_called()
        savepoint.assert_not_called()
        for payload in ({"status": "APPROVED"}, {"status": "APPROVED", "created_membership_id": 3}):
            with self.subTest(payload=payload):
                self.assertIs(record_event(**event, after_data=payload), create.return_value)
                self.assertEqual(create.call_args.kwargs["after_data"], payload)
                self.assertEqual(create.call_args.kwargs["lab_id"], 2)

    @patch("audit.services._write_independent")
    def test_org_denials_require_separate_context_and_known_outcome(self, write):
        for result, reason in (
            (Result.DENIED, "AUTH_REQUIRED"),
            (Result.FAILED, "SERVICE_UNAVAILABLE"),
        ):
            with self.subTest(result=result), self.assertRaises(ValueError):
                record_event(ctx=self.submitter, action=Action.LAB_CREATION_SUBMITTED,
                             target_type=None, target_id=None, result=result, reason_code=reason)
        for result, reason in (
            (Result.SUCCESS, ""),
            (Result.DENIED, "LOGIN_LOCKED"),
            (Result.FAILED, "COMMIT_OUTCOME_UNKNOWN"),
            (Result.FAILED, "POST_COMMIT_ERROR"),
        ):
            with self.subTest(reason=reason), self.assertRaises(ValueError):
                record_denial(ctx=self.denied, action=Action.LAB_JOIN_APPROVED,
                              result=result, reason_code=reason)
        write.assert_not_called()

    @patch("audit.services._write_independent")
    def test_transaction_management_error_is_org_failed_only(self, write):
        reason = "TRANSACTION_MANAGEMENT_ERROR"
        for action, result in (
            (Action.LAB_JOIN_APPROVED, Result.DENIED),
            (Action.PROTECTED_ACCESS, Result.FAILED),
        ):
            with self.subTest(action=action), self.assertRaises(ValueError):
                record_denial(ctx=self.denied, action=action, result=result, reason_code=reason)
        write.assert_not_called()
        record_denial(ctx=self.denied, action=Action.LAB_CREATION_SUBMITTED,
                      result=Result.FAILED, reason_code=reason)
        write.assert_called_once()
        self.assertEqual(write.call_args.args[0]["reason_code"], reason)

    @patch("audit.services._write_independent")
    def test_denial_fields_follow_verified_scope_and_target_whitelist(self, write):
        lab_context = DeniedAuditContext(
            1, ActorRole.MEMBER, Scope.LAB, 2, self.denied.now, "req-1", None,
        )
        for ctx, action, target_type, target_id in (
            (lab_context, Action.LAB_CREATION_APPROVED, None, None),
            (lab_context, Action.LAB_JOIN_APPROVED, "LAB_CREATION_REQUEST", 7),
            (lab_context, Action.LAB_JOIN_APPROVED, "LAB_JOIN_REQUEST", None),
            (lab_context, Action.LAB_JOIN_APPROVED, None, 7),
            (self.denied, Action.LAB_JOIN_APPROVED, "LAB_JOIN_REQUEST", 7),
        ):
            with self.subTest(ctx=ctx, action=action, target_type=target_type, target_id=target_id):
                with self.assertRaises(ValueError):
                    record_denial(ctx=ctx, action=action, result=Result.DENIED,
                                  reason_code="PERMISSION_DENIED",
                                  target_type=target_type, target_id=target_id)
        write.assert_not_called()
        record_denial(ctx=self.denied, action=Action.LAB_JOIN_SUBMITTED, result=Result.DENIED,
                      reason_code="AUTH_REQUIRED")
        fields = write.call_args.args[0]
        self.assertIsNone(fields["actor_id"])
        self.assertEqual(fields["scope"], Scope.PLATFORM)
        self.assertIsNone(fields["lab_id"])
        self.assertEqual(fields["target_type"], "")
        self.assertIsNone(fields["target_id"])

    @patch("audit.services.connection.get_autocommit", return_value=True)
    @patch("audit.services.AuditLog.objects.create", side_effect=InterfaceError("synthetic"))
    def test_org_denial_storage_failure_preserves_original_result(self, create, autocommit):
        with self.assertLogs("audit.services", "ERROR") as logs:
            self.assertIsNone(record_denial(ctx=self.denied, action=Action.LAB_JOIN_APPROVED,
                                            result=Result.DENIED, reason_code="AUTH_REQUIRED"))
        self.assertEqual(logs.output, ["ERROR:audit.services:AUDIT_STORAGE_FAILED action=LAB_JOIN_APPROVED"])
