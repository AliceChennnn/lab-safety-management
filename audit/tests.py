from unittest.mock import patch

from django.db.utils import InterfaceError
from django.test import SimpleTestCase
from django.utils import timezone

from common.context import AnonymousAuditContext, DeniedAuditContext, OperationContext
from common.enums import ActorRole, Scope

from .services import Action, Result, record_denial, record_event


class AuditContractTests(SimpleTestCase):
    def setUp(self):
        self.now = timezone.now()
        self.anonymous = AnonymousAuditContext(self.now, "req-1", None)
        self.member = OperationContext(
            1, ActorRole.BUSINESS_USER, Scope.PLATFORM, None, self.now, "req-1", "req-1", None,
        )

    @patch("audit.services.AuditLog.objects.create")
    def test_success_uses_trusted_metadata(self, create):
        with patch("audit.services.connection.in_atomic_block", True):
            result = record_event(
                ctx=self.member, action=Action.LOGIN, result=Result.SUCCESS,
                target_type="USER", target_id=1,
            )
        self.assertIs(result, create.return_value)
        self.assertEqual(create.call_args.kwargs["actor_id"], 1)
        self.assertEqual(create.call_args.kwargs["occurred_at"], self.now)
        self.assertEqual(create.call_args.kwargs["request_id"], "req-1")

    def test_success_requires_callers_transaction(self):
        with self.assertRaises(ValueError):
            record_event(ctx=self.member, action=Action.LOGIN, result=Result.SUCCESS,
                         target_type="USER", target_id=1)

    @patch("audit.services.AuditLog.objects.create")
    def test_rejects_sensitive_fields_and_anonymous_success(self, create):
        for ctx, after in ((self.anonymous, None), (self.member, {"password": "synthetic"})):
            with self.subTest(ctx=ctx), self.assertRaises(ValueError):
                record_event(ctx=ctx, action=Action.LOGIN, result=Result.SUCCESS,
                             target_type="USER", target_id=1, after_data=after)
        create.assert_not_called()

    @patch("audit.services.connection.get_autocommit", return_value=True)
    @patch("audit.services.AuditLog.objects.create")
    def test_failed_login_keeps_candidate_out_of_actor(self, create, autocommit):
        record_event(ctx=self.anonymous, action=Action.LOGIN, result=Result.DENIED,
                     reason_code="LOGIN_REJECTED", target_type="USER", target_id=9)
        self.assertIsNone(create.call_args.kwargs["actor_id"])
        self.assertEqual(create.call_args.kwargs["target_id"], 9)

    @patch("audit.services.connection.get_autocommit", return_value=True)
    @patch("audit.services.AuditLog.objects.create", side_effect=InterfaceError)
    def test_denial_db_failure_does_not_replace_original_result(self, create, autocommit):
        ctx = DeniedAuditContext(None, ActorRole.ANONYMOUS, Scope.PLATFORM, None,
                                 self.now, "req-1", None)
        with self.assertLogs("audit.services", "ERROR"):
            self.assertIsNone(record_denial(ctx=ctx, action=Action.PROTECTED_ACCESS,
                                            result=Result.DENIED, reason_code="AUTH_REQUIRED"))

    @patch("audit.services._write_independent")
    def test_login_failure_rejects_authenticated_actor_through_both_entry_points(self, write):
        attributed = DeniedAuditContext(
            1, ActorRole.BUSINESS_USER, Scope.PLATFORM, None, self.now, "req-1", None,
        )
        for result, reason in ((Result.DENIED, "LOGIN_REJECTED"), (Result.FAILED, "SERVICE_UNAVAILABLE")):
            with self.subTest(result=result):
                with self.assertRaises(ValueError):
                    record_event(ctx=self.member, action=Action.LOGIN, result=result,
                                 reason_code=reason, target_type="USER", target_id=1)
                with self.assertRaises(ValueError):
                    record_denial(ctx=attributed, action=Action.LOGIN, result=result, reason_code=reason,
                                  target_type="USER", target_id=1)
        write.assert_not_called()
