import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.db import DatabaseError
from django.utils import timezone

from accounts.models import User
from accounts.permissions import require_authenticated
from accounts.services import LoginRequest, authenticate_login
from audit.models import AuditLog, Result
from audit.services import Action
from common.context import RequestContext
from common.exceptions import AccessDenied, AuthRequired, StateConflict
from common.transactions import business_transaction, lock_users
from leave.models import LeaveRequest
from notice.models import Notification
from org.models import Lab, LabMembership
from tests.mysql import BusinessMySQLTestCase
from workflows.accounts import disable_account, restore_account


PASSWORD = "B01-Example-Pass-2026!"


class AccountDisableWorkflowMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.admin = self.user("b01-admin", User.AccountType.ADMIN)
        self.other_admin = self.user("b01-admin-2", User.AccountType.ADMIN)
        self.member = self.user("b01-member")
        self.admin_key = self.login(self.admin)
        self.other_admin_key = self.login(self.other_admin)

        # A owns ACCOUNT_DISABLED/RESTORED registration and USER target binding.
        # Keep B workflow tests at the NOTICE service boundary until that lands.
        account_notice_patcher = patch(
            "workflows.accounts.notice.create_notification",
            side_effect=self.fake_account_notice,
        )
        self.account_notice = account_notice_patcher.start()
        self.addCleanup(account_notice_patcher.stop)

    @staticmethod
    def fake_account_notice(*, recipient_id, **kwargs):
        return SimpleNamespace(recipient_id=recipient_id, **kwargs)

    def user(self, username, account_type=User.AccountType.BUSINESS):
        user = User(username=username, account_type=account_type)
        user.set_password(PASSWORD)
        user.save()
        return user

    def login(self, user):
        result = authenticate_login(
            username=user.username,
            password=PASSWORD,
            expected_type=user.account_type,
            request_ctx=LoginRequest(uuid4().hex, "127.0.0.1"),
        )
        self.assertTrue(result.session_key)
        return result.session_key

    def context(self, user, session_key):
        return RequestContext(user.pk, session_key, uuid4().hex, "127.0.0.1")

    def test_disable_revokes_old_session_and_restore_does_not_revive_it(self):
        old_key = self.login(self.member)
        old_ctx = self.context(self.member, old_key)
        self.assertEqual(require_authenticated(old_ctx).pk, self.member.pk)

        disabled = disable_account(
            request_ctx=self.context(self.admin, self.admin_key),
            target_user_id=self.member.pk,
        )
        self.assertFalse(disabled.is_active)
        self.assertEqual(disabled.session_version, 2)
        with self.assertRaises(AuthRequired):
            require_authenticated(old_ctx)

        self.assertTrue(
            AuditLog.objects.filter(
                action=Action.ACCOUNT_DISABLED,
                result=Result.SUCCESS,
                target_type="USER",
                target_id=self.member.pk,
                before_data={"status": "ACTIVE"},
                after_data={"status": "DISABLED"},
            ).exists()
        )

        disabled_audit = AuditLog.objects.get(
            action=Action.ACCOUNT_DISABLED, target_id=self.member.pk, result=Result.SUCCESS,
        )
        disable_notice = next(
            call.kwargs for call in self.account_notice.call_args_list
            if call.kwargs["event_type"] == "ACCOUNT_DISABLED"
        )
        self.assertEqual(disable_notice["recipient_id"], self.member.pk)
        self.assertEqual(disable_notice["target_type"], "USER")
        self.assertEqual(disable_notice["target_id"], self.member.pk)
        self.assertEqual(disable_notice["data"], {})
        self.assertEqual(
            disable_notice["event_key"],
            f"user:{self.member.pk}:{disabled_audit.pk}:disabled",
        )
        self.assertIsNone(disable_notice["ctx"].lab_id)

        restored = restore_account(
            request_ctx=self.context(self.admin, self.admin_key),
            target_user_id=self.member.pk,
        )
        self.assertTrue(restored.is_active)
        self.assertEqual(restored.session_version, 2)
        with self.assertRaises(AuthRequired):
            require_authenticated(old_ctx)

        new_key = self.login(self.member)
        self.assertEqual(require_authenticated(self.context(self.member, new_key)).pk, self.member.pk)
        self.member.refresh_from_db()
        self.assertEqual(self.member.session_version, 2)
        restored_audit = AuditLog.objects.get(
            action=Action.ACCOUNT_RESTORED, target_id=self.member.pk, result=Result.SUCCESS,
        )
        restore_notice = next(
            call.kwargs for call in self.account_notice.call_args_list
            if call.kwargs["event_type"] == "ACCOUNT_RESTORED"
        )
        self.assertEqual(
            restore_notice["event_key"],
            f"user:{self.member.pk}:{restored_audit.pk}:restored",
        )
        self.assertEqual(restore_notice["recipient_id"], self.member.pk)
        self.assertTrue(
            AuditLog.objects.filter(
                action=Action.ACCOUNT_RESTORED,
                result=Result.SUCCESS,
                target_id=self.member.pk,
                before_data={"status": "DISABLED"},
                after_data={"status": "ACTIVE"},
            ).exists()
        )

    def test_permission_self_last_admin_and_repeated_transitions_are_denied(self):
        member_key = self.login(self.member)

        with self.assertRaises(AccessDenied):
            disable_account(
                request_ctx=self.context(self.member, member_key),
                target_user_id=self.admin.pk,
            )
        self.assertTrue(self.admin.is_active)
        self.assertTrue(
            AuditLog.objects.filter(
                action=Action.ACCOUNT_DISABLED,
                result=Result.DENIED,
                reason_code="PERMISSION_DENIED",
                target_id=self.admin.pk,
            ).exists()
        )

        with self.assertRaises(StateConflict):
            disable_account(
                request_ctx=self.context(self.admin, self.admin_key),
                target_user_id=self.admin.pk,
            )
        self.assertTrue(
            AuditLog.objects.filter(
                action=Action.ACCOUNT_DISABLED,
                result=Result.DENIED,
                reason_code="STATE_CONFLICT",
                target_id=self.admin.pk,
            ).exists()
        )

        disabled = disable_account(
            request_ctx=self.context(self.admin, self.admin_key),
            target_user_id=self.other_admin.pk,
        )
        self.assertFalse(disabled.is_active)
        with self.assertRaises(StateConflict):
            disable_account(
                request_ctx=self.context(self.admin, self.admin_key),
                target_user_id=self.other_admin.pk,
            )
        with self.assertRaises(StateConflict):
            restore_account(
                request_ctx=self.context(self.admin, self.admin_key),
                target_user_id=self.admin.pk,
            )

        restore_account(
            request_ctx=self.context(self.admin, self.admin_key),
            target_user_id=self.other_admin.pk,
        )
        self.assertEqual(
            AuditLog.objects.filter(action=Action.ACCOUNT_DISABLED, result=Result.SUCCESS).count(), 1
        )
        self.assertEqual(
            AuditLog.objects.filter(action=Action.ACCOUNT_RESTORED, result=Result.SUCCESS).count(), 1
        )

    def test_disable_business_cancels_only_pending_leave_and_notifies_owner(self):
        now = timezone.now()
        lab = Lab.objects.create(name="B01 Lab", created_by=self.admin)
        membership = LabMembership.objects.create(lab=lab, user=self.member)
        pending = LeaveRequest.objects.create(
            membership=membership,
            status=LeaveRequest.Status.PENDING,
            start_at=now + timedelta(minutes=10),
            end_at=now + timedelta(minutes=40),
            effective_end_at=now + timedelta(minutes=40),
            reason="private pending reason",
            lab_name_snapshot=lab.name,
            approval_method="MANUAL",
        )
        approved = LeaveRequest.objects.create(
            membership=membership,
            status=LeaveRequest.Status.APPROVED,
            start_at=now + timedelta(minutes=10),
            end_at=now + timedelta(minutes=40),
            effective_end_at=now + timedelta(minutes=40),
            reason="private approved reason",
            lab_name_snapshot=lab.name,
            approval_method="MANUAL",
        )

        disable_account(
            request_ctx=self.context(self.admin, self.admin_key),
            target_user_id=self.member.pk,
        )

        pending.refresh_from_db()
        approved.refresh_from_db()
        self.assertEqual(pending.status, LeaveRequest.Status.CANCELLED)
        self.assertEqual(pending.termination_reason, "ACCOUNT_DISABLED")
        self.assertEqual(approved.status, LeaveRequest.Status.APPROVED)
        self.assertEqual(approved.termination_reason, "")

        self.assertTrue(
            AuditLog.objects.filter(
                action=Action.LEAVE_CANCELLED,
                result=Result.SUCCESS,
                target_id=pending.pk,
                after_data={
                    "status": "CANCELLED",
                    "termination_reason": "ACCOUNT_DISABLED",
                },
            ).exists()
        )
        self.assertFalse(AuditLog.objects.filter(target_id=approved.pk).exists())
        self.assertEqual(
            Notification.objects.filter(
                recipient_id=self.member.pk,
                event_type="LEAVE_CANCELLED_BY_DISABLE",
                target_id=pending.pk,
                lab_id=lab.pk,
            ).count(),
            1,
        )

    def test_due_pending_leave_uses_system_expiry_audit_and_notice(self):
        now = timezone.now()
        lab = Lab.objects.create(name="B01 Due Lab", created_by=self.admin)
        membership = LabMembership.objects.create(lab=lab, user=self.member)
        due = LeaveRequest.objects.create(
            membership=membership,
            status=LeaveRequest.Status.PENDING,
            start_at=now - timedelta(minutes=10),
            end_at=now + timedelta(minutes=20),
            effective_end_at=now + timedelta(minutes=20),
            reason="private due reason",
            lab_name_snapshot=lab.name,
            approval_method="MANUAL",
        )
        future = LeaveRequest.objects.create(
            membership=membership,
            status=LeaveRequest.Status.PENDING,
            start_at=now + timedelta(minutes=10),
            end_at=now + timedelta(minutes=40),
            effective_end_at=now + timedelta(minutes=40),
            reason="private future reason",
            lab_name_snapshot=lab.name,
            approval_method="MANUAL",
        )

        disable_account(
            request_ctx=self.context(self.admin, self.admin_key),
            target_user_id=self.member.pk,
        )

        due.refresh_from_db()
        future.refresh_from_db()
        self.assertEqual(due.status, LeaveRequest.Status.EXPIRED)
        self.assertEqual(future.status, LeaveRequest.Status.CANCELLED)
        self.assertTrue(
            AuditLog.objects.filter(
                action=Action.LEAVE_EXPIRED,
                result=Result.SUCCESS,
                target_id=due.pk,
                actor_id__isnull=True,
                before_data={"status": "PENDING"},
                after_data={"status": "EXPIRED"},
            ).exists()
        )
        self.assertTrue(
            Notification.objects.filter(
                recipient_id=self.member.pk,
                event_type="LEAVE_EXPIRED",
                target_id=due.pk,
                lab_id=lab.pk,
            ).exists()
        )
        self.assertTrue(
            Notification.objects.filter(
                recipient_id=self.member.pk,
                event_type="LEAVE_CANCELLED_BY_DISABLE",
                target_id=future.pk,
                lab_id=lab.pk,
            ).exists()
        )

    def test_account_audit_failure_rolls_back_disable_and_writes_confirmed_failure(self):
        from unittest.mock import patch

        from audit import services as audit_services

        real_record_event = audit_services.record_event

        def fail_account_audit(**kwargs):
            if kwargs.get("action") == Action.ACCOUNT_DISABLED:
                raise DatabaseError("injected audit failure")
            return real_record_event(**kwargs)

        with self.assertRaises(DatabaseError):
            with patch("workflows.accounts.audit.record_event", side_effect=fail_account_audit):
                disable_account(
                    request_ctx=self.context(self.admin, self.admin_key),
                    target_user_id=self.member.pk,
                )

        self.member.refresh_from_db()
        self.assertTrue(self.member.is_active)
        self.assertEqual(self.member.session_version, 1)
        self.assertFalse(
            AuditLog.objects.filter(action=Action.ACCOUNT_DISABLED, result=Result.SUCCESS).exists()
        )
        self.assertTrue(
            AuditLog.objects.filter(
                action=Action.ACCOUNT_DISABLED,
                result=Result.FAILED,
                reason_code="SERVICE_UNAVAILABLE",
                target_id=self.member.pk,
            ).exists()
        )

    def test_notification_failure_rolls_back_leave_cancellation(self):
        from unittest.mock import patch

        now = timezone.now()
        lab = Lab.objects.create(name="B01 Notice Failure Lab", created_by=self.admin)
        membership = LabMembership.objects.create(lab=lab, user=self.member)
        pending = LeaveRequest.objects.create(
            membership=membership,
            status=LeaveRequest.Status.PENDING,
            start_at=now + timedelta(minutes=10),
            end_at=now + timedelta(minutes=40),
            effective_end_at=now + timedelta(minutes=40),
            reason="private pending reason",
            lab_name_snapshot=lab.name,
            approval_method="MANUAL",
        )

        with self.assertRaises(RuntimeError):
            with patch(
                "workflows.accounts.notice.create_notifications",
                side_effect=RuntimeError("injected notice failure"),
            ):
                disable_account(
                    request_ctx=self.context(self.admin, self.admin_key),
                    target_user_id=self.member.pk,
                )

        self.member.refresh_from_db()
        pending.refresh_from_db()
        self.assertTrue(self.member.is_active)
        self.assertEqual(pending.status, LeaveRequest.Status.PENDING)
        self.assertFalse(
            AuditLog.objects.filter(action=Action.ACCOUNT_DISABLED, result=Result.SUCCESS).exists()
        )
        self.assertFalse(
            AuditLog.objects.filter(action=Action.LEAVE_CANCELLED, result=Result.SUCCESS).exists()
        )
        self.assertTrue(
            AuditLog.objects.filter(
                action=Action.ACCOUNT_DISABLED,
                result=Result.FAILED,
                reason_code="SERVICE_UNAVAILABLE",
                target_id=self.member.pk,
            ).exists()
        )

    def test_waiting_admin_session_is_revoked_after_concurrent_disable_commits(self):
        other_ctx = self.context(self.other_admin, self.other_admin_key)

        def late_disable():
            return disable_account(
                request_ctx=other_ctx,
                target_user_id=self.admin.pk,
            )

        with ThreadPoolExecutor(max_workers=1) as executor:
            with business_transaction():
                lock_users(user_ids=[self.admin.pk, self.other_admin.pk])
                future = executor.submit(late_disable)
                time.sleep(0.5)
                self.other_admin.is_active = False
                self.other_admin.session_version += 1
                self.other_admin.save(update_fields=["is_active", "session_version"])

            with self.assertRaises(AuthRequired):
                future.result(timeout=15)

        self.admin.refresh_from_db()
        self.other_admin.refresh_from_db()
        self.assertTrue(self.admin.is_active)
        self.assertFalse(self.other_admin.is_active)
        self.assertFalse(
            AuditLog.objects.filter(
                action=Action.ACCOUNT_DISABLED,
                result=Result.SUCCESS,
                target_id=self.admin.pk,
            ).exists()
        )
