from contextlib import contextmanager, nullcontext
from dataclasses import replace
from unittest.mock import Mock, patch

from django.db import OperationalError
from django.db.transaction import TransactionManagementError
from django.test import SimpleTestCase
from django.utils import timezone

from audit.models import Result
from audit.services import Action
from common.context import DeniedAuditContext, OperationContext, RequestContext
from common.enums import ActorRole, Scope
from common.exceptions import (
    AccessDenied, AuthRequired, CommitOutcomeUnknown, InvalidInput, PostCommitError,
    ServiceUnavailable, StateConflict,
)
from common.transactions import TransactionOutcome
from notice.services import NotificationContractError
from org import services as org_services
from org.models import LabCreationRequest, LabJoinRequest
from workflows import org
from workflows.org_context import OrgOperation, PreparedOperation


class OrgWorkflowTests(SimpleTestCase):
    def setUp(self):
        self.request = RequestContext(3, "a" * 32, "test-request", "127.0.0.1")
        self.ctx = OperationContext(
            3, ActorRole.BUSINESS_USER, Scope.PLATFORM, None, timezone.now(),
            self.request.request_id, self.request.request_id, self.request.source_ip,
        )
        self.receipt = Mock(outcome=None)
        self.prepared = PreparedOperation(self.ctx, self.receipt, (5,), 12, None)
        self.stored = LabJoinRequest(pk=7, lab_id=12, applicant_id=3)
        self.notice_ctx = replace(self.ctx, scope=Scope.LAB, lab_id=12, event_key="lab_join_request:7:1:submitted")
        self.prepare = self.enterContext(patch("workflows.org.prepare_operation_context", side_effect=self.transaction))
        self.enterContext(patch("workflows.org.business_savepoint", side_effect=nullcontext))
        self.enterContext(patch("audit.services.business_savepoint", side_effect=nullcontext))
        self.persisted = self.enterContext(patch.object(
            PreparedOperation, "persisted_outcome", return_value=(self.stored, self.notice_ctx)
        ))
        self.submit = self.enterContext(patch("org.services.submit_lab_join_request"))
        self.write = self.enterContext(patch("audit.services.AuditLog.objects.create"))
        self.notify = self.enterContext(patch(
            "notice.services.create_notifications", return_value=[Mock(recipient_id=5)]
        ))
        self.denial = self.enterContext(patch("audit.services.record_denial"))

    @contextmanager
    def transaction(self, request_ctx, *, evidence, **kwargs):
        evidence.receipt = self.receipt
        evidence.identity = DeniedAuditContext(
            3, ActorRole.BUSINESS_USER, Scope.PLATFORM, None, self.ctx.now,
            request_ctx.request_id, request_ctx.source_ip,
        )
        try:
            yield self.prepared
        except Exception:
            self.receipt.outcome = TransactionOutcome.ROLLED_BACK
            raise
        self.receipt.outcome = TransactionOutcome.COMMITTED

    def join(self):
        return org.submit_lab_join_request(request_ctx=self.request, lab_id=12)

    def test_join_uses_platform_for_service_and_lab_for_audit_and_notice(self):
        self.assertIs(self.join(), self.stored)
        self.assertIs(self.receipt.outcome, TransactionOutcome.COMMITTED)
        self.assertEqual(self.prepare.call_args.kwargs["operation"], OrgOperation.SUBMIT_JOIN)
        self.assertIs(self.prepare.call_args.kwargs["foreground"], True)
        self.submit.assert_called_once_with(ctx=self.ctx, lab_id=12)
        fields = self.write.call_args.kwargs
        self.assertEqual(fields["action"], Action.LAB_JOIN_SUBMITTED)
        self.assertEqual(fields["actor_role"], ActorRole.BUSINESS_USER)
        self.assertEqual((fields["scope"], fields["lab_id"]), (Scope.LAB, 12))
        self.assertEqual(fields["after_data"], {"status": "PENDING"})
        self.assertIsNone(fields["before_data"])
        self.notify.assert_called_once_with(
            recipient_ids=(5,), event_type="LAB_JOIN_SUBMITTED", event_key=self.notice_ctx.event_key,
            data={}, ctx=self.notice_ctx, target_type="LAB_JOIN_REQUEST", target_id=7,
        )
        self.denial.assert_not_called()

    def test_creation_approval_uses_stored_lab_id_and_platform_audit(self):
        admin = replace(self.ctx, actor_role=ActorRole.PLATFORM_ADMIN)
        self.prepared = PreparedOperation(admin, self.receipt, (5,), None, 7)
        stored = LabCreationRequest(pk=7, status="APPROVED", created_lab_id=8)
        notice_ctx = replace(admin, scope=Scope.LAB, lab_id=8, event_key="lab_creation_request:7:2:approved")
        self.persisted.return_value = (stored, notice_ctx)
        with patch("org.services.approve_lab_creation_request") as approve:
            approve.return_value = LabCreationRequest(pk=7, created_lab_id=999)
            result = org.approve_lab_creation_request(request_ctx=self.request, request_id=7)
        self.assertIs(result, stored)
        fields = self.write.call_args.kwargs
        self.assertEqual(fields["after_data"], {"status": "APPROVED", "created_lab_id": 8})
        self.assertEqual((fields["scope"], fields["lab_id"]), (Scope.PLATFORM, None))
        self.assertIs(self.notify.call_args.kwargs["ctx"], notice_ctx)

    def test_join_approval_uses_stored_membership_id(self):
        leader = replace(self.ctx, actor_role=ActorRole.LEADER, scope=Scope.LAB, lab_id=12)
        self.prepared = PreparedOperation(leader, self.receipt, (5,), 12, 7)
        self.stored.status = "APPROVED"
        self.stored.created_membership_id = 42
        self.persisted.return_value = (self.stored, replace(leader, event_key="lab_join_request:7:2:approved"))
        with patch("org.services.approve_lab_join_request") as approve:
            approve.return_value = LabJoinRequest(pk=7, created_membership_id=999)
            org.approve_lab_join_request(request_ctx=self.request, lab_id=12, request_id=7)
        self.assertEqual(self.write.call_args.kwargs["after_data"], {"status": "APPROVED", "created_membership_id": 42})

    def test_both_formal_rejections_are_success_without_private_text(self):
        for joining in (False, True):
            if joining:
                ctx = replace(self.ctx, actor_role=ActorRole.LEADER, scope=Scope.LAB, lab_id=12)
                result = LabJoinRequest(pk=7, lab_id=12, status="REJECTED")
                workflow = org.reject_lab_join_request
                fields = {"lab_id": 12}
                action = Action.LAB_JOIN_REJECTED
            else:
                ctx = replace(self.ctx, actor_role=ActorRole.PLATFORM_ADMIN)
                result = LabCreationRequest(pk=7, status="REJECTED")
                workflow = org.reject_lab_creation_request
                fields = {}
                action = Action.LAB_CREATION_REJECTED
            self.prepared = PreparedOperation(ctx, self.receipt, (5,), ctx.lab_id, 7)
            self.persisted.return_value = (result, ctx)
            with self.subTest(action=action), patch.object(org_services, workflow.__name__) as service:
                workflow(request_ctx=self.request, request_id=7, review_reason="Private", **fields)
                service.assert_called_once_with(ctx=ctx, request_id=7, review_reason="Private")
                log = self.write.call_args.kwargs
                self.assertEqual((log["action"], log["result"]), (action, Result.SUCCESS))
                self.assertEqual(log["before_data"], {"status": "PENDING"})
                self.assertEqual(log["after_data"], {"status": "REJECTED"})
                self.assertNotIn("Private", repr(log))
                self.assertNotIn("Private", repr(self.notify.call_args))
                self.denial.assert_not_called()

    def test_denial_runs_after_rollback_and_keeps_original_exception(self):
        original = StateConflict()
        self.submit.side_effect = original
        outcomes = []

        def unavailable(**fields):
            outcomes.append(self.receipt.outcome)
            raise OperationalError()

        self.denial.side_effect = unavailable
        with self.assertRaises(StateConflict) as caught:
            self.join()
        self.assertIs(caught.exception, original)
        self.assertEqual(outcomes, [TransactionOutcome.ROLLED_BACK])
        self.assertEqual(self.denial.call_args.kwargs["result"], Result.DENIED)
        self.assertIsNone(self.denial.call_args.kwargs["target_id"])
        self.notify.assert_not_called()

    def test_unverified_scope_or_session_never_records_requested_target(self):
        for error in (AuthRequired(), InvalidInput(), AccessDenied()):
            self.prepare.side_effect = error
            with self.subTest(error=error), self.assertRaises(type(error)):
                org.approve_lab_join_request(request_ctx=self.request, lab_id=12, request_id=7)
            fields = self.denial.call_args.kwargs
            self.assertIsNone(fields["target_id"])
            self.assertIsNone(fields["target_type"])
            self.assertIsNone(fields["ctx"].actor_id)
            self.assertIsNone(fields["ctx"].lab_id)
            self.assertIs(fields["ctx"].scope, Scope.PLATFORM)
            self.assertEqual(fields["reason_code"], error.code)

    def test_missing_required_recipients_prevents_write(self):
        self.prepared = replace(self.prepared, recipient_ids=())
        with self.assertRaises(StateConflict):
            self.join()
        self.submit.assert_not_called()
        self.write.assert_not_called()
        self.notify.assert_not_called()

    def test_missing_required_audit_or_notification_rolls_back(self):
        self.write.return_value = None
        with self.assertRaises(ServiceUnavailable):
            self.join()
        self.notify.assert_not_called()
        self.write.return_value = Mock()
        self.notify.return_value = []
        with self.assertRaises(NotificationContractError):
            self.join()
        self.assertEqual(self.denial.call_count, 2)
        for call in self.denial.call_args_list:
            self.assertEqual(call.kwargs["result"], Result.FAILED)
            self.assertEqual(call.kwargs["reason_code"], "SERVICE_UNAVAILABLE")
            self.assertIsNone(call.kwargs["target_id"])

    def test_transaction_error_after_rollback_survives_independent_audit_failure(self):
        original = TransactionManagementError()
        self.submit.side_effect = original
        outcomes = []

        def fail_audit(**kwargs):
            outcomes.append(self.receipt.outcome)
            raise OperationalError()

        self.denial.side_effect = fail_audit
        with self.assertRaises(TransactionManagementError) as caught:
            self.join()
        self.assertIs(caught.exception, original)
        self.submit.assert_called_once()
        self.assertEqual(outcomes, [TransactionOutcome.ROLLED_BACK])
        fields = self.denial.call_args.kwargs
        self.assertEqual((fields["result"], fields["reason_code"]), (Result.FAILED, "TRANSACTION_MANAGEMENT_ERROR"))
        self.assertIsNone(fields["target_id"])

    def test_transaction_error_without_receipt_skips_business_and_audit(self):
        original = TransactionManagementError()
        self.prepare.side_effect = original
        with self.assertRaises(TransactionManagementError) as caught:
            self.join()
        self.assertIs(caught.exception, original)
        self.prepare.assert_called_once()
        self.submit.assert_not_called()
        self.denial.assert_not_called()

    def test_unconfirmed_rollback_does_not_produce_failed_record(self):
        @contextmanager
        def unconfirmed(request_ctx, *, evidence, **kwargs):
            evidence.receipt = self.receipt
            yield self.prepared
            self.receipt.outcome = TransactionOutcome.UNKNOWN
            raise error

        self.prepare.side_effect = unconfirmed
        for error in (OperationalError(), TransactionManagementError()):
            self.submit.reset_mock()
            with self.subTest(error=error), self.assertRaises(type(error)) as caught:
                self.join()
            self.assertIs(caught.exception, error)
            self.submit.assert_called_once()
        self.denial.assert_not_called()

    def test_exit_classifications_propagate_without_retry_or_denial(self):
        for error in (CommitOutcomeUnknown(), PostCommitError()):
            self.submit.reset_mock()
            self.notify.reset_mock()

            @contextmanager
            def fail_on_exit(*args, **kwargs):
                yield self.prepared
                raise error

            self.prepare.side_effect = fail_on_exit
            with self.subTest(error=error), self.assertRaises(type(error)) as caught:
                self.join()
            self.assertIs(caught.exception, error)
            self.submit.assert_called_once()
            self.notify.assert_called_once()
        self.denial.assert_not_called()
