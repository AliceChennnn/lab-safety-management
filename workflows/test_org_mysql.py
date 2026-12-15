from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.contrib.sessions.models import Session
from django.db import DEFAULT_DB_ALIAS, OperationalError, connections, transaction

from accounts.models import User
from accounts.services import LoginRequest, authenticate_login, logout_current
from audit.models import AuditLog, Result
from audit.services import Action
from common.context import RequestContext
from common.enums import ActorRole, Scope
from common.exceptions import (
    AccessDenied, AuthRequired, CommitOutcomeUnknown, InvalidInput, PostCommitError,
    ResourceNotFound, StateConflict,
)
from notice.models import Notification
from notice.services import create_notifications
from org import services as org_services
from org.models import Lab, LabCreationRequest, LabJoinRequest, LabMembership
from tests.mysql import BusinessMySQLTestCase
from workflows import org


class OrgWorkflowFixture(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(
            User, Session, Lab, LabMembership, LabCreationRequest, LabJoinRequest, AuditLog, Notification,
        )
        self.applicant = User.objects.create_user(username="applicant")
        self.admin = User.objects.create_user(username="admin", account_type=User.AccountType.ADMIN)
        self.leader = User.objects.create_user(username="leader")
        self.lab = Lab.objects.create(name="Local", created_by=self.leader)
        LabMembership.objects.create(user=self.leader, lab=self.lab, role=LabMembership.Role.LEADER)

        self.notice_ids = set(Notification.objects.values_list("pk", flat=True))

    def business_snapshot(self):
        return {
            model.__name__: list(model.objects.order_by("pk").values())
            for model in (Lab, LabMembership, LabCreationRequest, LabJoinRequest, Notification)
        }

    def assert_private(self, ctx, marker):
        output = repr((
            list(AuditLog.objects.filter(request_id=ctx.request_id).values()),
            list(Notification.objects.values()),
        ))
        self.assertFalse(marker in output or ctx.session_key in output, "Private data in audit or notice")

    def protected_snapshot(self):
        return {
            **self.business_snapshot(),
            "sessions": list(Session.objects.order_by("pk").values()),
            "success": list(AuditLog.objects.filter(result=Result.SUCCESS).order_by("pk").values()),
        }

    def assert_protected_state(self, baseline):
        current = self.protected_snapshot()
        # Report the affected table without printing Session data or private text.
        for table, rows in baseline.items():
            self.assertTrue(current[table] == rows, f"Protected state changed in {table}")

    def second_leader(self):
        user = User.objects.create_user(username="second")
        LabMembership.objects.create(user=user, lab=self.lab, role=LabMembership.Role.LEADER)
        return user

    def login(self, user):
        secret = uuid4().hex
        user.set_password(secret)
        user.save(update_fields=["password"])
        return self.login_with_password(user, secret)

    def login_with_password(self, user, secret):
        result = authenticate_login(
            username=user.username, password=secret, expected_type=user.account_type,
            request_ctx=LoginRequest(uuid4().hex, "127.0.0.1"),
        )
        self.assertIsNotNone(result.session_key)
        return RequestContext(user.pk, result.session_key, uuid4().hex, "127.0.0.1")

    def session_snapshot(self, ctx):
        return Session.objects.values("session_data", "expire_date").get(pk=ctx.session_key)

    def assert_event(self, ctx, request, action, role, recipients, purpose, *, approval=None, logged_out=False):
        request.refresh_from_db()
        join = isinstance(request, LabJoinRequest)
        target = "LAB_JOIN_REQUEST" if join else "LAB_CREATION_REQUEST"
        lab_id = request.lab_id if join else None
        notice_lab = request.lab_id if join else request.created_lab_id
        log = AuditLog.objects.get(request_id=ctx.request_id)
        submitted = purpose == "submitted"
        occurred = request.created_at if submitted else request.reviewed_at
        self.assertEqual((log.action, log.result), (action, Result.SUCCESS))
        self.assertEqual((log.actor_id, log.actor_role), (ctx.actor_id, role))
        self.assertEqual((log.scope, log.lab_id), (Scope.LAB if join else Scope.PLATFORM, lab_id))
        self.assertEqual((log.target_type, log.target_id), (target, request.pk))
        self.assertEqual((log.occurred_at, log.source_ip), (occurred, ctx.source_ip))
        self.assertEqual(log.before_data, None if submitted else {"status": "PENDING"})
        status = "PENDING" if submitted else purpose.upper()
        self.assertEqual(request.status, status)
        self.assertEqual(log.after_data, {"status": status, **(approval or {})})
        self.assertEqual((log.detail, log.reason_code), ("", ""))
        key = f"{target.lower()}:{request.pk}:{1 if submitted else 2}:{purpose}"
        templates = {
            Action.LAB_CREATION_SUBMITTED: ("实验室创建申请待审", "有一项实验室创建申请等待审核。"),
            Action.LAB_CREATION_APPROVED: ("实验室创建申请已批准", "你的创建申请已批准，实验室已创建。"),
            Action.LAB_CREATION_REJECTED: ("实验室创建申请已拒绝", "你的实验室创建申请未获批准。"),
            Action.LAB_JOIN_SUBMITTED: ("实验室加入申请待审", "有一项实验室加入申请等待审核。"),
            Action.LAB_JOIN_APPROVED: ("实验室加入申请已批准", "你的实验室加入申请已批准。"),
            Action.LAB_JOIN_REJECTED: ("实验室加入申请已拒绝", "你的实验室加入申请未获批准。"),
        }
        rows = Notification.objects.exclude(pk__in=self.notice_ids)
        self.notice_ids.update(rows.values_list("pk", flat=True))
        self.assertCountEqual(list(rows.values_list("recipient_id", flat=True)), recipients)
        for row in rows:
            self.assertEqual((row.event_type, row.target_id), (action.value, request.pk))
            self.assertEqual((row.title, row.content), templates[action])
            self.assertEqual((row.target_type, row.lab_id, row.event_key), (target, notice_lab, key))
            self.assertEqual(row.created_at, occurred)
            self.assertNotIn("Private", row.title + row.content)
        if logged_out:
            self.assertFalse(Session.objects.filter(pk=ctx.session_key).exists())
            return
        session = Session.objects.get(pk=ctx.session_key)
        self.assertEqual(session.get_decoded()["last_activity_at"], occurred.isoformat())
        self.assertEqual(session.expire_date, occurred + timedelta(minutes=30))


class OrgWorkflowMySQLTests(OrgWorkflowFixture):
    def test_creation_submit_and_approve_have_distinct_audit_and_notice_scopes(self):
        second = User.objects.create_user(username="second", account_type=User.AccountType.ADMIN)
        User.objects.create_user(username="disabled", account_type=User.AccountType.ADMIN, is_active=False)
        applicant = self.login(self.applicant)
        request = org.submit_lab_creation_request(
            request_ctx=applicant, proposed_name="Private lab", proposed_description="Private description"
        )
        self.assert_event(
            applicant, request, Action.LAB_CREATION_SUBMITTED, ActorRole.BUSINESS_USER,
            [self.admin.pk, second.pk], "submitted",
        )
        admin = self.login(self.admin)
        approved = org.approve_lab_creation_request(request_ctx=admin, request_id=request.pk)
        lab = Lab.objects.get(creation_request=approved)
        self.assertTrue(LabMembership.objects.filter(
            lab=lab, user=self.applicant, role=LabMembership.Role.LEADER
        ).exists())
        self.assert_event(
            admin, approved, Action.LAB_CREATION_APPROVED, ActorRole.PLATFORM_ADMIN,
            [self.applicant.pk], "approved", approval={"created_lab_id": lab.pk},
        )

    def test_formal_creation_rejection_is_success(self):
        marker = uuid4().hex
        request = LabCreationRequest.objects.create(
            applicant=self.applicant, proposed_name=marker, proposed_description=marker,
        )
        admin = self.login(self.admin)
        rejected = org.reject_lab_creation_request(
            request_ctx=admin, request_id=request.pk, review_reason=marker
        )
        self.assert_event(
            admin, rejected, Action.LAB_CREATION_REJECTED, ActorRole.PLATFORM_ADMIN,
            [self.applicant.pk], "rejected",
        )
        self.assertEqual(rejected.review_reason, marker)
        self.assert_private(admin, marker)
        self.assertIsNone(rejected.created_lab_id)

    def test_join_submit_notifies_exact_local_leaders_then_approval_targets_applicant(self):
        second = User.objects.create_user(username="second")
        disabled = User.objects.create_user(username="disabled", is_active=False)
        for user in (second, self.admin, disabled):
            LabMembership.objects.create(user=user, lab=self.lab, role=LabMembership.Role.LEADER)
        LabMembership.objects.create(user=User.objects.create_user(username="member"), lab=self.lab)
        LabMembership.objects.create(
            user=User.objects.create_user(username="former"), lab=self.lab,
            role=LabMembership.Role.LEADER, status=LabMembership.Status.ENDED, active_marker=None,
        )
        remote = User.objects.create_user(username="remote")
        other = Lab.objects.create(name="Other", created_by=remote)
        LabMembership.objects.create(user=remote, lab=other, role=LabMembership.Role.LEADER)
        applicant = self.login(self.applicant)
        request = org.submit_lab_join_request(request_ctx=applicant, lab_id=self.lab.pk)
        self.assert_event(
            applicant, request, Action.LAB_JOIN_SUBMITTED, ActorRole.BUSINESS_USER,
            [self.leader.pk, second.pk], "submitted",
        )
        self.assertFalse(LabMembership.objects.filter(user=self.applicant).exists())
        leader = self.login(self.leader)
        approved = org.approve_lab_join_request(request_ctx=leader, lab_id=self.lab.pk, request_id=request.pk)
        membership = LabMembership.objects.get(user=self.applicant, lab=self.lab)
        self.assertEqual(membership.role, LabMembership.Role.MEMBER)
        self.assert_event(
            leader, approved, Action.LAB_JOIN_APPROVED, ActorRole.LEADER,
            [self.applicant.pk], "approved", approval={"created_membership_id": membership.pk},
        )

    def test_formal_join_rejection_is_success_even_for_disabled_applicant(self):
        request = LabJoinRequest.objects.create(applicant=self.applicant, lab=self.lab)
        User.objects.filter(pk=self.applicant.pk).update(is_active=False)
        leader = self.login(self.leader)
        rejected = org.reject_lab_join_request(
            request_ctx=leader, lab_id=self.lab.pk, request_id=request.pk, review_reason="Private reason"
        )
        self.assert_event(
            leader, rejected, Action.LAB_JOIN_REJECTED, ActorRole.LEADER,
            [self.applicant.pk], "rejected",
        )
        self.assertFalse(LabMembership.objects.filter(user=self.applicant).exists())

    def test_verified_business_identity_survives_permission_denial_without_target(self):
        request = LabJoinRequest.objects.create(applicant=self.applicant, lab=self.lab)
        marker = uuid4().hex
        Lab.objects.filter(pk=self.lab.pk).update(name=marker)
        actor = User.objects.create_user(username="member", is_staff=True, is_superuser=True)
        LabMembership.objects.create(user=actor, lab=self.lab)
        ctx = self.login(actor)
        before = self.session_snapshot(ctx)
        baseline = self.protected_snapshot()
        with self.assertRaises(AccessDenied):
            org.approve_lab_join_request(request_ctx=ctx, lab_id=self.lab.pk, request_id=request.pk)
        log = AuditLog.objects.get(request_id=ctx.request_id)
        self.assertEqual((log.result, log.reason_code), (Result.DENIED, "PERMISSION_DENIED"))
        self.assert_private(ctx, marker)
        self.assertEqual((log.action, log.target_type), (Action.LAB_JOIN_APPROVED, ""))
        self.assertEqual((log.before_data, log.after_data, log.detail), (None, None, ""))
        self.assertEqual((log.actor_id, log.actor_role), (actor.pk, ActorRole.BUSINESS_USER))
        self.assertEqual((log.scope, log.lab_id, log.target_id), (Scope.PLATFORM, None, None))
        self.assertEqual(self.session_snapshot(ctx), before)
        self.assertFalse(Notification.objects.exists())
        self.assert_protected_state(baseline)

    def test_foreign_target_has_no_denial_scope_or_target(self):
        other = Lab.objects.create(name="Other", created_by=self.applicant)
        foreign = LabJoinRequest.objects.create(lab=other, applicant=self.applicant)
        ctx = self.login(self.leader)
        baseline = self.protected_snapshot()
        with self.assertRaises(ResourceNotFound):
            org.reject_lab_join_request(
                request_ctx=ctx, lab_id=self.lab.pk, request_id=foreign.pk, review_reason="Private"
            )
        log = AuditLog.objects.get(request_id=ctx.request_id)
        self.assertEqual((log.result, log.reason_code), (Result.DENIED, "RESOURCE_NOT_FOUND"))
        self.assertEqual((log.actor_role, log.scope, log.lab_id), (ActorRole.BUSINESS_USER, Scope.PLATFORM, None))
        self.assertEqual((log.target_type, log.target_id), ("", None))
        foreign.refresh_from_db()
        self.assertEqual(foreign.status, "PENDING")
        self.assert_protected_state(baseline)

    def test_revoked_session_is_anonymous_and_cannot_be_refreshed(self):
        request = LabJoinRequest.objects.create(applicant=self.applicant, lab=self.lab)
        ctx = self.login(self.leader)
        logout_current(replace(ctx, request_id=uuid4().hex))
        baseline = self.protected_snapshot()
        with self.assertRaises(AuthRequired):
            org.approve_lab_join_request(request_ctx=ctx, lab_id=self.lab.pk, request_id=request.pk)
        log = AuditLog.objects.get(request_id=ctx.request_id)
        self.assertEqual((log.result, log.reason_code), (Result.DENIED, "AUTH_REQUIRED"))
        self.assertEqual((log.actor_id, log.actor_role), (None, ActorRole.ANONYMOUS))
        self.assertEqual((log.scope, log.lab_id, log.target_id), (Scope.PLATFORM, None, None))
        self.assertFalse(Session.objects.filter(pk=ctx.session_key).exists())
        self.assertFalse(Notification.objects.exists())
        self.assert_protected_state(baseline)

    def test_duplicate_approval_preserves_first_success_and_records_verified_denial(self):
        request = LabJoinRequest.objects.create(applicant=self.applicant, lab=self.lab)
        ctx = self.login(self.leader)
        fields = dict(lab_id=self.lab.pk, request_id=request.pk)
        approved = org.approve_lab_join_request(request_ctx=ctx, **fields)
        again = replace(ctx, request_id=uuid4().hex)
        before = self.session_snapshot(ctx)
        baseline = self.protected_snapshot()
        with self.assertRaises(StateConflict):
            org.approve_lab_join_request(request_ctx=again, **fields)
        self.assertEqual(self.session_snapshot(ctx), before)
        log = AuditLog.objects.get(request_id=again.request_id)
        self.assertEqual((log.result, log.reason_code), (Result.DENIED, "STATE_CONFLICT"))
        self.assertEqual((log.actor_role, log.lab_id, log.target_id), (ActorRole.LEADER, self.lab.pk, request.pk))
        self.assertEqual(LabMembership.objects.get(user=self.applicant).pk, approved.created_membership_id)
        self.assertEqual(Notification.objects.count(), 1)
        self.assertEqual(AuditLog.objects.filter(action=Action.LAB_JOIN_APPROVED, result=Result.SUCCESS).count(), 1)
        self.assert_protected_state(baseline)

    def test_invalid_submission_and_denial_storage_failure_preserve_input_error(self):
        ctx = self.login(self.applicant)
        before = self.session_snapshot(ctx)
        baseline = self.protected_snapshot()
        with (
            patch.object(AuditLog.objects, "create", side_effect=OperationalError(uuid4().hex)) as write,
            self.assertLogs("audit.services", "ERROR") as logs,
            self.assertRaises(InvalidInput),
        ):
            org.submit_lab_creation_request(request_ctx=ctx, proposed_name="  ")
        write.assert_called_once()
        self.assertEqual(logs.output, ["ERROR:audit.services:AUDIT_STORAGE_FAILED action=LAB_CREATION_SUBMITTED"])
        self.assertEqual(self.session_snapshot(ctx), before)
        self.assertFalse(LabCreationRequest.objects.exists())
        self.assertFalse(Notification.objects.exists())
        self.assert_protected_state(baseline)

    def test_success_audit_error_rolls_back_lab_leader_request_and_refresh(self):
        request = LabCreationRequest.objects.create(applicant=self.applicant, proposed_name="New lab")
        ctx = self.login(self.admin)
        before = self.session_snapshot(ctx)
        create = AuditLog.objects.create
        original = OperationalError("audit write failed")

        def fail_success(**fields):
            if fields["result"] == Result.SUCCESS:
                self.assertTrue(Lab.objects.filter(creation_request=request).exists())
                raise original
            self.assertFalse(transaction.get_connection().in_atomic_block)
            return create(**fields)

        baseline = self.protected_snapshot()
        with (
            patch.object(AuditLog.objects, "create", side_effect=fail_success) as writes,
            self.assertRaises(OperationalError) as caught,
        ):
            org.approve_lab_creation_request(request_ctx=ctx, request_id=request.pk)
        self.assertEqual(writes.call_count, 2)
        self.assertIs(caught.exception, original)
        self.assertEqual(self.session_snapshot(ctx), before)
        request.refresh_from_db()
        self.assertEqual((request.status, request.created_lab_id, request.reviewed_by_id), ("PENDING", None, None))
        self.assertEqual(Lab.objects.count(), 1)
        self.assertFalse(LabMembership.objects.filter(user=self.applicant).exists())
        self.assertFalse(Notification.objects.exists())
        log = AuditLog.objects.get(request_id=ctx.request_id)
        self.assertEqual((log.result, log.reason_code, log.target_id), (Result.FAILED, "SERVICE_UNAVAILABLE", request.pk))
        self.assert_protected_state(baseline)

    def test_notice_error_rolls_back_membership_success_log_notice_and_refresh(self):
        request = LabJoinRequest.objects.create(applicant=self.applicant, lab=self.lab)
        ctx = self.login(self.leader)
        before = self.session_snapshot(ctx)

        def fail_after_write(**kwargs):
            create_notifications(**kwargs)
            self.assertTrue(Notification.objects.exists())
            self.assertTrue(AuditLog.objects.filter(request_id=ctx.request_id, result=Result.SUCCESS).exists())
            raise OperationalError("notice write failed")

        baseline = self.protected_snapshot()
        with (
            patch("notice.services.create_notifications", side_effect=fail_after_write) as notify,
            self.assertRaisesRegex(OperationalError, "notice write failed"),
        ):
            org.approve_lab_join_request(request_ctx=ctx, lab_id=self.lab.pk, request_id=request.pk)
        self.assertEqual(self.session_snapshot(ctx), before)
        request.refresh_from_db()
        self.assertEqual((request.status, request.created_membership_id), ("PENDING", None))
        self.assertFalse(LabMembership.objects.filter(user=self.applicant).exists())
        self.assertFalse(Notification.objects.exists())
        log = AuditLog.objects.get(request_id=ctx.request_id)
        self.assertEqual((log.result, log.scope, log.lab_id, log.target_id), (Result.FAILED, Scope.LAB, self.lab.pk, request.pk))
        notify.assert_called_once()
        self.assert_protected_state(baseline)

    def test_no_active_leader_prevents_join_submission(self):
        ctx = self.login(self.applicant)
        User.objects.filter(pk=self.leader.pk).update(is_active=False)
        baseline = self.protected_snapshot()
        with self.assertRaises(StateConflict):
            org.submit_lab_join_request(request_ctx=ctx, lab_id=self.lab.pk)
        self.assertFalse(LabJoinRequest.objects.exists())
        self.assertFalse(Notification.objects.exists())
        log = AuditLog.objects.get(request_id=ctx.request_id)
        self.assertEqual((log.result, log.scope, log.target_id), (Result.DENIED, Scope.PLATFORM, None))
        self.assert_protected_state(baseline)

    def test_rolled_back_submission_never_attaches_transient_target_to_failure(self):
        ctx = self.login(self.applicant)
        before = self.session_snapshot(ctx)

        def fail_after_creation(**kwargs):
            self.assertTrue(LabCreationRequest.objects.filter(pk=kwargs["target_id"]).exists())
            raise OperationalError("notice unavailable")

        baseline = self.protected_snapshot()
        with (
            patch("notice.services.create_notifications", side_effect=fail_after_creation) as notify,
            self.assertRaises(OperationalError),
        ):
            org.submit_lab_creation_request(request_ctx=ctx, proposed_name="Private")
        self.assertFalse(LabCreationRequest.objects.exists())
        self.assertFalse(Notification.objects.exists())
        self.assertEqual(self.session_snapshot(ctx), before)
        log = AuditLog.objects.get(request_id=ctx.request_id)
        self.assertEqual((log.result, log.actor_id, log.scope), (Result.FAILED, self.applicant.pk, Scope.PLATFORM))
        self.assertEqual((log.target_type, log.target_id), ("", None))
        notify.assert_called_once()
        self.assert_protected_state(baseline)

    def test_transaction_error_rolls_back_writes_then_records_one_independent_failure(self):
        ctx = self.login(self.applicant)
        before = self.session_snapshot(ctx)
        original = transaction.TransactionManagementError()

        def fail_after_notice(**kwargs):
            create_notifications(**kwargs)
            self.assertTrue(LabJoinRequest.objects.filter(pk=kwargs["target_id"]).exists())
            self.assertTrue(Notification.objects.filter(target_id=kwargs["target_id"]).exists())
            self.assertTrue(AuditLog.objects.filter(request_id=ctx.request_id, result=Result.SUCCESS).exists())
            raise original

        baseline = self.protected_snapshot()
        with (
            patch("org.services.submit_lab_join_request", wraps=org_services.submit_lab_join_request) as submit,
            patch("notice.services.create_notifications", side_effect=fail_after_notice) as notify,
            self.assertRaises(transaction.TransactionManagementError) as caught,
        ):
            org.submit_lab_join_request(request_ctx=ctx, lab_id=self.lab.pk)
        self.assertIs(caught.exception, original)
        submit.assert_called_once()
        self.assertFalse(LabJoinRequest.objects.exists())
        self.assertFalse(Notification.objects.exists())
        self.assertEqual(self.session_snapshot(ctx), before)
        log = AuditLog.objects.get(request_id=ctx.request_id)
        self.assertEqual((log.result, log.reason_code), (Result.FAILED, "TRANSACTION_MANAGEMENT_ERROR"))
        self.assertEqual((log.action, log.actor_id), (Action.LAB_JOIN_SUBMITTED, self.applicant.pk))
        self.assertEqual((log.scope, log.lab_id, log.target_type, log.target_id), (Scope.PLATFORM, None, "", None))
        notify.assert_called_once()
        self.assert_protected_state(baseline)

    def test_nested_workflow_has_no_receipt_or_independent_audit(self):
        ctx = self.login(self.applicant)
        with (
            transaction.atomic(),
            patch("org.services.submit_lab_join_request") as submit,
            patch("audit.services.record_denial") as denial,
            self.assertRaises(transaction.TransactionManagementError),
        ):
            org.submit_lab_join_request(request_ctx=ctx, lab_id=self.lab.pk)
        submit.assert_not_called()
        denial.assert_not_called()
        self.assertFalse(AuditLog.objects.filter(request_id=ctx.request_id).exists())

    def test_injected_lost_acknowledgement_does_not_retry_or_audit_failure(self):
        ctx = self.login(self.applicant)
        db = connections[DEFAULT_DB_ALIAS]
        commit = db.commit

        def lose_acknowledgement():
            commit()
            raise OperationalError("injected acknowledgement loss")

        with (
            patch.object(db, "commit", side_effect=lose_acknowledgement) as commits,
            self.assertLogs("common.transactions", "ERROR"),
            self.assertRaises(CommitOutcomeUnknown),
        ):
            org.submit_lab_creation_request(request_ctx=ctx, proposed_name="New lab")
        commits.assert_called_once()
        self.assertEqual(LabCreationRequest.objects.count(), 1)
        self.assertEqual(Notification.objects.count(), 1)
        self.assertEqual(AuditLog.objects.get(request_id=ctx.request_id).result, Result.SUCCESS)

    def test_post_commit_callback_failure_preserves_only_success(self):
        ctx = self.login(self.applicant)

        def schedule_failure(**kwargs):
            def fail():
                raise RuntimeError("injected callback failure")

            transaction.on_commit(fail)
            return create_notifications(**kwargs)

        with patch("notice.services.create_notifications", side_effect=schedule_failure), self.assertRaises(PostCommitError):
            org.submit_lab_join_request(request_ctx=ctx, lab_id=self.lab.pk)
        self.assertEqual(LabJoinRequest.objects.count(), 1)
        self.assertEqual(Notification.objects.count(), 1)
        self.assertEqual(AuditLog.objects.get(request_id=ctx.request_id).result, Result.SUCCESS)
