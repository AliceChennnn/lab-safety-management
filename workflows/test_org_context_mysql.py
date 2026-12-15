from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.contrib.sessions.models import Session
from django.db import connection, transaction
from django.db.transaction import TransactionManagementError
from django.utils import timezone

from accounts.models import User
from accounts.services import LoginRequest, authenticate_login, logout_current
from audit.models import AuditLog
from common.context import RequestContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, AuthRequired, ResourceNotFound, StateConflict
from common.models import SystemWriteLock
from common.transactions import TransactionOutcome
from notice.services import NotificationContractError
from org.models import Lab, LabCreationRequest, LabJoinRequest, LabMembership
from org.services import (
    approve_lab_creation_request, approve_lab_join_request,
    reject_lab_creation_request, reject_lab_join_request,
    submit_lab_creation_request, submit_lab_join_request,
)
from tests.mysql import BusinessMySQLTestCase
from workflows.org_context import OrgOperation, prepare_operation_context


class OrgContextMySQLTests(BusinessMySQLTestCase):
    """Real AUTH and ORG composition inside the test database, without an ORG audit adapter."""

    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(User, Session, AuditLog, Lab, LabMembership, LabCreationRequest, LabJoinRequest)
        self.applicant = User.objects.create_user(username="applicant")
        self.admin = User.objects.create_user(username="admin", account_type=User.AccountType.ADMIN)
        self.leader = User.objects.create_user(username="leader")
        self.lab = Lab.objects.create(name="Local", created_by=self.leader)
        self.local_role = LabMembership.objects.create(
            lab=self.lab, user=self.leader, role=LabMembership.Role.LEADER
        )

    def login(self, user):
        secret = uuid4().hex
        user.set_password(secret)
        user.save(update_fields=["password"])
        result = authenticate_login(
            username=user.username, password=secret, expected_type=user.account_type,
            request_ctx=LoginRequest(uuid4().hex, "127.0.0.1"),
        )
        self.assertIsNotNone(result.session_key)
        return RequestContext(user.pk, result.session_key, uuid4().hex, "127.0.0.1")

    def test_review_locks_global_sorted_users_session_and_local_rows_before_sampling(self):
        request = LabJoinRequest.objects.create(lab=self.lab, applicant=self.applicant)
        ctx = self.login(self.leader)
        events = []

        def record_locks(execute, sql, params, many, context):
            result = execute(sql, params, many, context)
            if "FOR UPDATE" in sql:
                for model in (SystemWriteLock, User, Session, Lab, LabMembership, LabJoinRequest):
                    if connection.ops.quote_name(model._meta.db_table) in sql:
                        events.append(("User", params[0]) if model is User else model.__name__)
            return result

        def sample():
            events.append("clock")
            return timezone.now()

        with (
            connection.execute_wrapper(record_locks),
            patch("workflows.org_context.timezone") as clock,
        ):
            clock.now.side_effect = sample
            with prepare_operation_context(
                ctx, operation=OrgOperation.REVIEW_JOIN, lab_id=self.lab.pk, request_id=request.pk
            ) as prepared:
                self.assertIsNone(prepared.receipt.outcome)
                self.assertEqual(prepared.recipient_ids, (self.applicant.pk,))
                self.assertEqual(prepared.ctx.actor_role, ActorRole.LEADER)
                self.assertEqual(prepared.ctx.lab_id, self.lab.pk)
        self.assertEqual(events, [
            "SystemWriteLock", ("User", self.applicant.pk), ("User", self.leader.pk),
            "Session", "Lab", "LabMembership", "LabJoinRequest", "clock",
        ])
        self.assertIs(prepared.receipt.outcome, TransactionOutcome.COMMITTED)

    def test_submission_rechecks_all_active_admins_and_preserves_platform_scope(self):
        second = User.objects.create_user(username="second", account_type=User.AccountType.ADMIN)
        User.objects.create_user(username="disabled-admin", account_type=User.AccountType.ADMIN, is_active=False)
        ctx = self.login(self.applicant)
        with prepare_operation_context(ctx, operation=OrgOperation.SUBMIT_CREATION) as prepared:
            self.assertEqual(prepared.recipient_ids, (self.admin.pk, second.pk))
            self.assertEqual(prepared.ctx.actor_role, ActorRole.BUSINESS_USER)
            result = submit_lab_creation_request(ctx=prepared.ctx, proposed_name="New lab")
            notice = prepared.notification_context(result)
            self.assertIs(notice.scope, Scope.PLATFORM)
            self.assertIsNone(notice.lab_id)
            self.assertEqual(notice.event_key, f"lab_creation_request:{result.pk}:1:submitted")

    def test_creation_approval_derives_lab_only_from_persisted_result(self):
        request = LabCreationRequest.objects.create(applicant=self.applicant, proposed_name="New lab")
        ctx = self.login(self.admin)
        with prepare_operation_context(
            ctx, operation=OrgOperation.REVIEW_CREATION, request_id=request.pk
        ) as prepared:
            self.assertEqual(prepared.recipient_ids, (self.applicant.pk,))
            self.assertIs(prepared.ctx.actor_role, ActorRole.PLATFORM_ADMIN)
            result = approve_lab_creation_request(ctx=prepared.ctx, request_id=request.pk)
            created_id = result.created_lab_id
            result.created_lab_id = self.lab.pk
            notice = prepared.notification_context(result)
            self.assertEqual(notice.lab_id, created_id)
            self.assertIs(notice.scope, Scope.LAB)
            self.assertIs(notice.actor_role, ActorRole.PLATFORM_ADMIN)
            self.assertIsNone(prepared.ctx.lab_id)
            self.assertEqual(notice.event_key, f"lab_creation_request:{request.pk}:2:approved")
            with self.assertRaises(AccessDenied):
                reject_lab_join_request(ctx=notice, request_id=1, review_reason="Review")

    def test_join_recipients_include_only_all_effective_local_leaders(self):
        second = User.objects.create_user(username="second")
        other = Lab.objects.create(name="Other", created_by=self.leader)
        LabMembership.objects.create(lab=self.lab, user=second, role=LabMembership.Role.LEADER)
        LabMembership.objects.create(lab=self.lab, user=User.objects.create_user(username="member"))
        LabMembership.objects.create(
            lab=self.lab, user=User.objects.create_user(username="former"),
            role=LabMembership.Role.LEADER, status=LabMembership.Status.ENDED, active_marker=None,
        )
        LabMembership.objects.create(
            lab=other, user=User.objects.create_user(username="remote"), role=LabMembership.Role.LEADER
        )
        for user in (self.admin, User.objects.create_user(username="disabled", is_active=False)):
            LabMembership.objects.create(lab=self.lab, user=user, role=LabMembership.Role.LEADER)
        ctx = self.login(self.applicant)
        with prepare_operation_context(
            ctx, operation=OrgOperation.SUBMIT_JOIN, lab_id=self.lab.pk
        ) as prepared:
            self.assertEqual(prepared.recipient_ids, (self.leader.pk, second.pk))
            self.assertIs(prepared.ctx.scope, Scope.PLATFORM)
            self.assertIsNone(prepared.ctx.lab_id)
            result = submit_lab_join_request(ctx=prepared.ctx, lab_id=prepared.lab_id)
            notice = prepared.notification_context(result)
            self.assertEqual(notice.lab_id, self.lab.pk)
            self.assertIs(notice.actor_role, ActorRole.BUSINESS_USER)
            self.assertEqual(notice.now, prepared.ctx.now)
            self.assertEqual(notice.event_key, f"lab_join_request:{result.pk}:1:submitted")
            with self.assertRaises(AccessDenied):
                reject_lab_join_request(ctx=notice, request_id=result.pk, review_reason="Review")
            foreign = LabJoinRequest.objects.create(lab=other, applicant=self.applicant, created_at=prepared.ctx.now)
            with self.assertRaises(NotificationContractError):
                prepared.notification_context(foreign)
        self.assertFalse(LabMembership.objects.filter(user=self.applicant).exists())

    def test_join_review_uses_scoped_target_and_current_role(self):
        other = Lab.objects.create(name="Other", created_by=self.leader)
        foreign = LabJoinRequest.objects.create(lab=other, applicant=self.applicant)
        local = LabJoinRequest.objects.create(lab=self.lab, applicant=self.applicant)
        ctx = self.login(self.leader)
        fields = dict(operation=OrgOperation.REVIEW_JOIN, lab_id=self.lab.pk)
        for target in (foreign.pk, 2**63 - 1):
            with self.assertRaises(ResourceNotFound), prepare_operation_context(ctx, request_id=target, **fields):
                self.fail("Out-of-scope target")
        self.local_role.role = LabMembership.Role.MEMBER
        self.local_role.save(update_fields=["role"])
        with self.assertRaises(AccessDenied), prepare_operation_context(ctx, request_id=local.pk, **fields):
            self.fail("Former leader")
        admin = self.login(self.admin)
        with self.assertRaises(AccessDenied), prepare_operation_context(admin, request_id=local.pk, **fields):
            self.fail("Platform admin")

    def test_join_rejection_targets_only_the_actual_applicant(self):
        request = LabJoinRequest.objects.create(lab=self.lab, applicant=self.applicant)
        ctx = self.login(self.leader)
        with prepare_operation_context(
            ctx, operation=OrgOperation.REVIEW_JOIN, request_id=request.pk, lab_id=self.lab.pk
        ) as prepared:
            result = reject_lab_join_request(ctx=prepared.ctx, request_id=request.pk, review_reason="Private")
            self.assertEqual(prepared.recipient_ids, (self.applicant.pk,))
            notice = prepared.notification_context(result)
            self.assertEqual(notice.event_key, f"lab_join_request:{request.pk}:2:rejected")
            self.assertEqual(notice.lab_id, self.lab.pk)

    def test_join_approval_and_creation_rejection_bind_scope_to_outcome(self):
        join = LabJoinRequest.objects.create(lab=self.lab, applicant=self.applicant)
        creation = LabCreationRequest.objects.create(applicant=self.applicant, proposed_name="New lab")
        with prepare_operation_context(
            self.login(self.leader), operation=OrgOperation.REVIEW_JOIN,
            lab_id=self.lab.pk, request_id=join.pk,
        ) as prepared:
            with self.assertRaises(NotificationContractError):
                prepared.notification_context(join)
            result = approve_lab_join_request(ctx=prepared.ctx, request_id=join.pk)
            notice = prepared.notification_context(result)
            self.assertEqual(notice.lab_id, self.lab.pk)
            self.assertEqual(notice.event_key, f"lab_join_request:{join.pk}:2:approved")
        with prepare_operation_context(
            self.login(self.admin), operation=OrgOperation.REVIEW_CREATION, request_id=creation.pk
        ) as prepared:
            result = reject_lab_creation_request(ctx=prepared.ctx, request_id=creation.pk, review_reason="Private")
            notice = prepared.notification_context(result)
            self.assertIs(notice.scope, Scope.PLATFORM)
            self.assertIsNone(notice.lab_id)
            self.assertEqual(notice.event_key, f"lab_creation_request:{creation.pk}:2:rejected")

    def test_session_owner_version_disable_and_logout_are_rechecked(self):
        ctx = self.login(self.applicant)
        fields = dict(operation=OrgOperation.SUBMIT_CREATION, foreground=True)
        with self.assertRaises(AuthRequired), prepare_operation_context(
            replace(ctx, actor_id=self.leader.pk), **fields
        ):
            self.fail("Session owner mismatch")
        User.objects.filter(pk=self.applicant.pk).update(is_active=False)
        with self.assertRaises(AuthRequired), prepare_operation_context(ctx, **fields):
            self.fail("Disabled account")
        User.objects.filter(pk=self.applicant.pk).update(is_active=True, session_version=2)
        with self.assertRaises(AuthRequired), prepare_operation_context(ctx, **fields):
            self.fail("Stale version")
        self.applicant.refresh_from_db()
        fresh = self.login(self.applicant)
        logout_current(fresh)
        with self.assertRaises(AuthRequired), prepare_operation_context(fresh, **fields):
            self.fail("Deleted Session")
        self.assertFalse(Session.objects.filter(pk=fresh.session_key).exists())

    def test_foreground_refresh_commits_or_rolls_back_with_outer_transaction(self):
        ctx = self.login(self.applicant)
        session = Session.objects.get(pk=ctx.session_key)
        original = session.expire_date
        fields = dict(operation=OrgOperation.SUBMIT_CREATION, foreground=True)
        with self.assertRaises(StateConflict), prepare_operation_context(ctx, **fields) as aborted:
            session.refresh_from_db()
            self.assertGreater(session.expire_date, original)
            raise StateConflict()
        self.assertIs(aborted.receipt.outcome, TransactionOutcome.ROLLED_BACK)
        session.refresh_from_db()
        self.assertEqual(session.expire_date, original)
        with prepare_operation_context(ctx, **fields) as successful:
            pass
        session.refresh_from_db()
        self.assertEqual(session.get_decoded()["last_activity_at"], successful.ctx.now.isoformat())
        self.assertEqual(session.expire_date, successful.ctx.now + timedelta(minutes=30))

    def test_expiry_at_lock_time_does_not_refresh(self):
        ctx = self.login(self.applicant)
        session = Session.objects.get(pk=ctx.session_key)
        original = (session.session_data, session.expire_date)
        with patch("workflows.org_context.timezone") as clock:
            clock.now.return_value = session.expire_date
            with self.assertRaises(AuthRequired), prepare_operation_context(
                ctx, operation=OrgOperation.SUBMIT_CREATION, foreground=True
            ):
                self.fail("Expired Session")
        session.refresh_from_db()
        self.assertTrue((session.session_data, session.expire_date) == original)

    def test_cannot_enter_from_plain_atomic(self):
        ctx = self.login(self.applicant)
        with transaction.atomic(), self.assertRaises(TransactionManagementError), prepare_operation_context(
            ctx, operation=OrgOperation.SUBMIT_CREATION
        ):
            self.fail("Nested outer transaction")
