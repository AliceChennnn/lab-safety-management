from contextlib import contextmanager, nullcontext
from datetime import timedelta
from unittest.mock import Mock, patch

from django.db import OperationalError
from django.test import SimpleTestCase
from django.utils import timezone

from accounts.models import User
from common.context import RequestContext
from common.enums import ActorRole, Scope
from common.exceptions import (
    AccessDenied, AuthRequired, CommitOutcomeUnknown, InvalidInput,
    PostCommitError, ResourceNotFound, StateConflict,
)
from common.transactions import TransactionReceipt
from notice.services import NotificationContractError
from org.models import LabCreationRequest, LabJoinRequest
from workflows.org_context import OrgOperation, prepare_operation_context


class OperationContextTests(SimpleTestCase):
    """Real AUTH checks against controlled User/Session reads, without a database."""

    def setUp(self):
        self.request = RequestContext(3, "a" * 32, "org-test", "127.0.0.1")
        self.now = timezone.now()
        self.actor = User(pk=3, session_version=2)
        self.session = Mock(expire_date=self.now + timedelta(minutes=20))
        self.session.get_decoded.return_value = {
            "user_id": 3, "session_version": 2,
            "last_activity_at": (self.now - timedelta(minutes=10)).isoformat(),
        }
        self.receipt = TransactionReceipt()
        self.outer = self.enterContext(patch(
            "workflows.org_context.business_transaction", return_value=nullcontext(self.receipt)
        ))
        self.users = self.enterContext(patch(
            "workflows.org_context.lock_users", return_value={3: self.actor}
        ))
        self.records = self.enterContext(patch("workflows.org_context._lock_records", return_value=None))
        self.recipients = self.enterContext(patch(
            "workflows.org_context._submission_recipients", return_value=(1, 5)
        ))
        self.clock = self.enterContext(patch("workflows.org_context.timezone.now", return_value=self.now))
        self.enterContext(patch("accounts.permissions.connection.in_atomic_block", True))
        self.read_session = self.enterContext(patch(
            "accounts.permissions._session_for_key", return_value=self.session
        ))
        self.enterContext(patch("accounts.services._session_for_key", return_value=self.session))
        self.read_user = self.enterContext(patch.object(User.objects, "filter"))
        self.read_user.return_value.first.return_value = self.actor

    def creation(self, **kwargs):
        return prepare_operation_context(self.request, operation=OrgOperation.SUBMIT_CREATION, **kwargs)

    def test_lock_order_and_time_before_identity_and_recipient_recheck(self):
        order = []

        @contextmanager
        def transaction(*, request_id):
            self.assertEqual(request_id, self.request.request_id)
            order.append("global")
            yield self.receipt

        def read_session(key, *, lock=False):
            order.append("session lock" if lock else "session recheck")
            return self.session

        self.outer.side_effect = transaction
        self.recipients.side_effect = lambda lab: order.append("recipients") or (1, 5)
        self.users.side_effect = lambda **kwargs: order.append("users") or {3: self.actor}
        self.read_session.side_effect = read_session
        self.records.side_effect = lambda *args: order.append("records")
        self.clock.side_effect = lambda: order.append("clock") or self.now
        self.read_user.return_value.first.side_effect = lambda: order.append("identity") or self.actor
        with self.creation() as prepared:
            self.assertIs(prepared.receipt, self.receipt)
            self.assertEqual(prepared.ctx.now, self.now)
            self.assertEqual(prepared.ctx.actor_id, self.actor.pk)
            self.assertEqual(prepared.ctx.actor_role, ActorRole.BUSINESS_USER)
            self.assertEqual(prepared.ctx.scope, Scope.PLATFORM)
            self.assertEqual(prepared.ctx.source_ip, self.request.source_ip)
            self.assertNotIn(self.request.session_key, repr(prepared))
        self.users.assert_called_once_with(user_ids=(3, 1, 5))
        self.assertEqual(order, [
            "global", "recipients", "users", "session lock", "records", "clock",
            "identity", "session recheck", "recipients",
        ])
        self.session.save.assert_not_called()

    def test_foreground_refresh_only_after_authorization(self):
        with self.creation(foreground=True):
            self.session.save.assert_called_once_with(
                update_fields=["session_data", "expire_date"], force_update=True
            )
            self.assertEqual(self.session.expire_date, self.now + timedelta(minutes=30))
        self.session.save.reset_mock()
        self.actor.account_type = User.AccountType.ADMIN
        with self.assertRaises(AccessDenied), self.creation(foreground=True):
            self.fail("ADMIN cannot submit")
        self.session.save.assert_not_called()

    def test_session_owner_or_missing_row_fails_before_business_locks(self):
        for row in (None, Mock(get_decoded=Mock(return_value={"user_id": 8}))):
            self.read_session.return_value = row
            with self.assertRaises(AuthRequired), self.creation(foreground=True):
                self.fail("Invalid Session")
        self.records.assert_not_called()
        self.clock.assert_not_called()
        self.session.save.assert_not_called()

    def test_wait_for_business_locks_can_cross_idle_cutoff(self):
        self.session.expire_date = self.now + timedelta(hours=1)

        def wait_for_records(*args):
            self.clock.return_value = self.now + timedelta(minutes=20)

        self.records.side_effect = wait_for_records
        with self.assertRaises(AuthRequired), self.creation(foreground=True):
            self.fail("The lock-time sample must see the idle deadline")
        self.session.save.assert_not_called()

    def test_revalidation_reads_current_account_after_locks(self):
        for current in (None, User(pk=3, is_active=False, session_version=2), User(pk=3, session_version=3)):
            self.read_user.return_value.first.return_value = current
            with self.subTest(user=current), self.assertRaises(AuthRequired), self.creation(foreground=True):
                self.fail("Stale identity")
        self.session.save.assert_not_called()

    def test_untrusted_operation_shape_rejected_before_transaction(self):
        cases = (
            {"operation": "REVIEW_JOIN", "lab_id": 2, "request_id": 4},
            {"operation": OrgOperation.SUBMIT_CREATION, "lab_id": 2},
            {"operation": OrgOperation.SUBMIT_JOIN, "lab_id": True},
            {"operation": OrgOperation.SUBMIT_JOIN, "lab_id": 2, "request_id": 4},
            {"operation": OrgOperation.REVIEW_CREATION, "request_id": 2**63},
            {"operation": OrgOperation.REVIEW_JOIN, "request_id": 4},
            {"operation": OrgOperation.REVIEW_JOIN, "lab_id": 2},
            {"operation": OrgOperation.SUBMIT_CREATION, "foreground": "yes"},
        )
        for fields in cases:
            with self.subTest(fields=fields), self.assertRaises(InvalidInput), prepare_operation_context(
                self.request, **fields
            ):
                self.fail("Untrusted selectors")
        with self.assertRaises(InvalidInput), prepare_operation_context(
            {"actor_id": 3}, operation=OrgOperation.SUBMIT_CREATION
        ):
            self.fail("Missing RequestContext")
        self.outer.assert_not_called()

    def test_recipients_are_requeried_and_new_unlocked_ids_abort_without_relocking(self):
        self.recipients.side_effect = [(1, 5), (5,), (5,), (1, 5)]
        with self.creation() as prepared:
            self.assertEqual(prepared.recipient_ids, (5,))
        with self.assertRaises(StateConflict), self.creation(foreground=True):
            self.fail("Unlocked recipient")
        self.assertEqual(self.users.call_count, 2)
        self.session.save.assert_not_called()

    def test_join_review_uses_local_leader_and_rechecks_applicant_binding(self):
        with (
            patch.object(LabJoinRequest.objects, "filter") as rows,
            patch("workflows.org_context.require_lab_leader") as leader,
        ):
            rows.return_value.values_list.return_value = [7]
            self.records.return_value = 7
            fields = dict(operation=OrgOperation.REVIEW_JOIN, lab_id=12, request_id=9)
            with prepare_operation_context(self.request, **fields) as prepared:
                self.assertEqual(prepared.recipient_ids, (7,))
                self.assertEqual(prepared.ctx.actor_role, ActorRole.LEADER)
                self.assertEqual(prepared.ctx.lab_id, 12)
            leader.assert_called_once_with(3, 12)
            rows.assert_called_once_with(pk=9, lab_id=12)
            self.users.assert_called_once_with(user_ids=(3, 7))
            self.records.return_value = 8
            with self.assertRaises(StateConflict), prepare_operation_context(self.request, **fields):
                self.fail("Applicant changed")
            self.records.return_value = None
            with self.assertRaises(ResourceNotFound), prepare_operation_context(self.request, **fields):
                self.fail("Missing application")

    def test_join_submission_derives_notice_without_leader_authority(self):
        with (
            patch("workflows.org_context.require_active_lab") as active,
            prepare_operation_context(self.request, operation=OrgOperation.SUBMIT_JOIN, lab_id=12) as prepared,
            patch.object(LabJoinRequest.objects, "filter") as rows,
        ):
            active.assert_called_once_with(12)
            self.assertIs(prepared.ctx.scope, Scope.PLATFORM)
            self.assertIsNone(prepared.ctx.lab_id)
            result = LabJoinRequest(pk=7, applicant_id=3, lab_id=12)
            scoped = rows.return_value.filter.return_value
            scoped.filter.return_value.first.return_value = result
            notice = prepared.notification_context(result)
            rows.return_value.filter.assert_called_once_with(lab_id=12)
            scoped.filter.assert_called_once_with(applicant_id=3, created_at=self.now, status="PENDING")
            self.assertEqual(notice.lab_id, 12)
            self.assertEqual(notice.event_key, "lab_join_request:7:1:submitted")
            self.assertIs(notice.scope, Scope.LAB)
            self.assertIs(notice.actor_role, ActorRole.BUSINESS_USER)
            self.assertEqual(notice.actor_id, prepared.ctx.actor_id)
            self.assertIsNot(notice, prepared.ctx)
            self.assertIsNone(prepared.ctx.lab_id)
            with self.assertRaises(NotificationContractError):
                prepared.notification_context(LabCreationRequest(pk=7))
            scoped.filter.return_value.first.return_value = None
            with self.assertRaises(NotificationContractError):
                prepared.notification_context(result)

    def test_creation_review_does_not_trust_django_admin_flags(self):
        self.actor.is_staff = self.actor.is_superuser = True
        with patch.object(LabCreationRequest.objects, "filter") as rows:
            rows.return_value.values_list.return_value = [7]
            self.records.return_value = 7
            fields = dict(operation=OrgOperation.REVIEW_CREATION, request_id=8)
            with self.assertRaises(AccessDenied), prepare_operation_context(self.request, **fields):
                self.fail("Business account cannot approve creation")
            self.actor.account_type = User.AccountType.ADMIN
            with prepare_operation_context(self.request, **fields) as prepared:
                self.assertEqual(prepared.ctx.actor_role, ActorRole.PLATFORM_ADMIN)
                self.assertEqual(prepared.ctx.scope, Scope.PLATFORM)
                self.assertIsNone(prepared.ctx.lab_id)

    def test_outer_exit_errors_and_database_errors_propagate_without_retry(self):
        for error in (CommitOutcomeUnknown(), PostCommitError(), OperationalError()):
            @contextmanager
            def fail_on_exit(**kwargs):
                yield self.receipt
                raise error

            self.outer.side_effect = fail_on_exit
            with self.subTest(error=type(error)), self.assertRaises(type(error)) as caught, self.creation():
                pass
            self.assertIs(caught.exception, error)
        self.assertEqual(self.outer.call_count, 3)
