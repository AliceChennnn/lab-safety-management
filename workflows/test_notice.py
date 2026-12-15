from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock, call, patch
from uuid import uuid4

from django.db import OperationalError
from django.db.transaction import TransactionManagementError
from django.test import SimpleTestCase
from django.utils import timezone

from accounts.models import User
from audit.services import Action, Result
from common.context import RequestContext
from common.enums import ActorRole, Scope
from common.exceptions import (
    AccessDenied, AuthRequired, CommitOutcomeUnknown, InvalidInput, PostCommitError,
    ResourceNotFound, ServiceUnavailable,
)
from common.transactions import TransactionOutcome
from notice import services
from notice.selectors import get_my_notification, get_unread_count, list_my_notifications
from workflows import notice


class NoticeReadTests(SimpleTestCase):
    def setUp(self):
        self.ctx = RequestContext(7, uuid4().hex, uuid4().hex, "127.0.0.1")
        self.now = timezone.now()
        self.events = Mock()
        self.exit_error = None
        self.enterContext(patch.object(notice, "business_transaction", self.transaction))
        for name in ("lock_users", "lock_session", "_lock_notifications", "revalidate_session",
                     "refresh_locked_session", "record_denial", "services", "timezone"):
            self.events.attach_mock(self.enterContext(patch.object(notice, name)), name)
        self.events.timezone.now.return_value = self.now
        self.events.revalidate_session.return_value = User(pk=7)
        self.events._lock_notifications.return_value = True
        self.events.services.mark_notification_read.return_value = True

    @contextmanager
    def transaction(self, *, request_id):
        self.events.begin(request_id)
        receipt = SimpleNamespace(outcome=None)
        try:
            yield receipt
        except Exception:
            receipt.outcome = TransactionOutcome.ROLLED_BACK
            self.events.rollback()
            raise
        if self.exit_error:
            raise self.exit_error
        self.events.commit()

    def single(self):
        return notice.mark_notification_read(request_ctx=self.ctx, notification_id=3)

    def test_single_locks_revalidates_and_refreshes_before_update(self):
        self.assertIs(self.single(), True)
        self.assertEqual(self.events.mock_calls, [
            call.begin(self.ctx.request_id), call.lock_users(user_ids=(7,)), call.lock_session(self.ctx),
            call._lock_notifications(7, 3), call.timezone.now(),
            call.revalidate_session(self.ctx, now=self.now), call.refresh_locked_session(self.ctx, now=self.now),
            call.services.mark_notification_read(recipient_id=7, notification_id=3, now=self.now),
            call.commit(),
        ])

    def test_admin_zero_and_nonzero_batches(self):
        self.events.revalidate_session.return_value = User(pk=7, account_type=User.AccountType.ADMIN)
        for count in (0, 3):
            self.events._lock_notifications.return_value = count
            self.events.services.mark_all_notifications_read.return_value = count
            self.assertEqual(notice.mark_all_notifications_read(request_ctx=self.ctx), count)
            self.events.services.mark_all_notifications_read.assert_called_with(recipient_id=7, now=self.now)
        self.assertEqual(self.events.refresh_locked_session.call_count, 2)
        self.events.record_denial.assert_not_called()

    def test_invalid_single_cannot_become_bulk(self):
        for value in (None, True, "3", 0, -1, 2**63):
            with self.assertRaises(ResourceNotFound):
                notice.mark_notification_read(request_ctx=self.ctx, notification_id=value)
            with self.assertRaises(ResourceNotFound):
                get_my_notification(user_id=7, notification_id=value)
        with self.assertRaises(InvalidInput):
            notice.mark_all_notifications_read(request_ctx=object())
        self.events.begin.assert_not_called()

    def test_missing_is_scoped_and_does_not_refresh(self):
        self.events._lock_notifications.return_value = False
        with self.assertRaises(ResourceNotFound):
            self.single()
        self.events.revalidate_session.assert_called_once_with(self.ctx, now=self.now)
        self.events.refresh_locked_session.assert_not_called()
        self.events.record_denial.assert_not_called()
        self.assertFalse(self.events.services.mock_calls)

    def test_expired_session_precedes_missing_and_audits_after_rollback(self):
        self.events._lock_notifications.return_value = False
        self.events.revalidate_session.side_effect = AuthRequired
        with self.assertRaises(AuthRequired):
            self.single()
        self.assertEqual([c[0] for c in self.events.mock_calls[-3:]], ["rollback", "timezone.now", "record_denial"])
        kwargs = self.events.record_denial.call_args.kwargs
        facts = kwargs["ctx"]
        self.assertEqual((facts.actor_id, facts.actor_role, facts.scope, facts.lab_id),
                         (None, ActorRole.ANONYMOUS, Scope.PLATFORM, None))
        self.assertEqual(kwargs, dict(ctx=facts, action=Action.PROTECTED_ACCESS,
                                     result=Result.DENIED, reason_code="AUTH_REQUIRED"))
        self.events.refresh_locked_session.assert_not_called()

    def test_missing_account_and_failed_denial_audit_preserve_auth_error(self):
        self.events.lock_users.side_effect = ResourceNotFound
        self.events.record_denial.side_effect = OperationalError
        with self.assertRaises(AuthRequired):
            self.single()
        self.events.record_denial.assert_called_once()
        self.events.lock_session.assert_not_called()

    def test_verified_denial_uses_platform_role_without_target(self):
        self.events.services.mark_notification_read.side_effect = AccessDenied
        with self.assertRaises(AccessDenied):
            self.single()
        kwargs = self.events.record_denial.call_args.kwargs
        facts = kwargs["ctx"]
        self.assertEqual((facts.actor_id, facts.actor_role, facts.scope, facts.lab_id),
                         (7, ActorRole.BUSINESS_USER, Scope.PLATFORM, None))
        self.assertEqual(kwargs["reason_code"], "PERMISSION_DENIED")
        self.assertNotIn("target_id", kwargs)

    def test_batch_mismatch_aborts(self):
        self.events._lock_notifications.return_value = 2
        self.events.services.mark_all_notifications_read.return_value = 1
        with self.assertRaises(ServiceUnavailable):
            notice.mark_all_notifications_read(request_ctx=self.ctx)
        self.events.rollback.assert_called_once()
        self.events.record_denial.assert_not_called()

    def test_database_errors_propagate(self):
        for error in (TransactionManagementError(), OperationalError()):
            self.events.services.mark_notification_read.side_effect = error
            with self.assertRaises(type(error)) as caught:
                self.single()
            self.assertIs(caught.exception, error)
        self.events.record_denial.assert_not_called()

    def test_exit_errors_never_replay_or_audit(self):
        for error in (CommitOutcomeUnknown(), PostCommitError()):
            self.events.reset_mock()
            self.exit_error = error
            with self.assertRaises(type(error)) as caught:
                self.single()
            self.assertIs(caught.exception, error)
            self.events.services.mark_notification_read.assert_called_once()
            self.events.record_denial.assert_not_called()

    def test_internal_services_require_business_transaction(self):
        with self.assertRaises(TransactionManagementError):
            services.mark_notification_read(recipient_id=7, notification_id=3, now=self.now)
        with self.assertRaises(TransactionManagementError):
            services.mark_all_notifications_read(recipient_id=7, now=self.now)

    def test_invalid_recipient_cannot_alias_an_account(self):
        for value in (True, "1", None, 0):
            self.assertEqual(list(list_my_notifications(user_id=value)), [])
            self.assertEqual(get_unread_count(value), 0)
            with self.assertRaises(ResourceNotFound):
                get_my_notification(user_id=value, notification_id=1)
