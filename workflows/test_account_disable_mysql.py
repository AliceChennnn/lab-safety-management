import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.db import DatabaseError
from django.utils import timezone

from accounts.models import User
from accounts.permissions import require_authenticated
from accounts.services import LoginRequest, authenticate_login
from audit.models import AuditLog, Result
from audit.services import Action
from common.context import OperationContext, RequestContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, AuthRequired, ResourceNotFound, StateConflict
from common.transactions import business_transaction, lock_users
from equipment.models import Equipment, EquipmentCategory, EquipmentPolicyRequest
from equipment.services import invalidate_disabled_user_creation_requests
from leave.models import LeaveRequest
from notice import services as notice_services
from notice.models import Notification
from notice.selectors import get_my_notification, get_unread_count, list_my_notifications
from org.models import Lab, LabMembership
from reservation.models import Reservation, ReservationSlot
from tests.mysql import BusinessMySQLTestCase
from usage.models import ActiveUsage, UsageAnomaly, UsageRecord
from workflows import accounts as accounts_workflow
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

    def policy_request(self, lab, user, status="PENDING"):
        return EquipmentPolicyRequest.objects.create(
            lab=lab, requested_by=user, request_type=EquipmentPolicyRequest.Kind.CREATE_CATEGORY,
            target_type=EquipmentPolicyRequest.Target.CATEGORY, proposed_changes={}, reason="test", status=status,
        )

    def test_disabled_user_policy_requests_across_labs_and_restoration(self):
        labs = [Lab.objects.create(name=f"Policy lab {i}", created_by=self.member) for i in range(2)]
        rows = [self.policy_request(lab, self.member) for lab in labs]
        other_user = self.user("other-policy-applicant")
        other = self.policy_request(labs[0], other_user)
        terminal = self.policy_request(labs[0], self.member, status="INVALIDATED")
        approved = EquipmentPolicyRequest.objects.create(
            lab=labs[0], requested_by=self.member, request_type=EquipmentPolicyRequest.Kind.CREATE_CATEGORY,
            target_type=EquipmentPolicyRequest.Target.CATEGORY, proposed_changes={}, reason="test", status="APPROVED",
            reviewed_by=other_user, reviewed_at=timezone.now(), target_id=99,
        )
        rejected = EquipmentPolicyRequest.objects.create(
            lab=labs[0], requested_by=self.member, request_type=EquipmentPolicyRequest.Kind.CREATE_CATEGORY,
            target_type=EquipmentPolicyRequest.Target.CATEGORY, proposed_changes={}, reason="test", status="REJECTED",
            reviewed_by=other_user, reviewed_at=timezone.now(), review_reason="rejected",
        )
        disable_account(request_ctx=self.context(self.admin, self.admin_key), target_user_id=self.member.pk)
        for row in rows:
            row.refresh_from_db()
            self.assertEqual(row.status, "INVALIDATED")
            self.assertTrue(AuditLog.objects.filter(
                action=Action.EQUIPMENT_POLICY_INVALIDATED, target_id=row.pk, actor_id=self.admin.pk,
                actor_role="PLATFORM_ADMIN", scope="LAB", lab_id=row.lab_id, result=Result.SUCCESS,
                before_data={"status": "PENDING"}, after_data={"status": "INVALIDATED"},
            ).exists())
            self.assertTrue(Notification.objects.filter(
                event_type="EQUIPMENT_POLICY_INVALIDATED", recipient_id=self.member.pk,
                target_id=row.pk, lab_id=row.lab_id,
                event_key=f"equipment_policy_request:{row.pk}:2:invalidated",
            ).exists())
        other.refresh_from_db()
        self.assertEqual(other.status, "PENDING")
        self.assertFalse(AuditLog.objects.filter(action=Action.EQUIPMENT_POLICY_INVALIDATED, target_id=terminal.pk).exists())
        approved.refresh_from_db()
        rejected.refresh_from_db()
        self.assertEqual((approved.status, rejected.status), ("APPROVED", "REJECTED"))
        self.assertFalse(AuditLog.objects.filter(action=Action.EQUIPMENT_POLICY_INVALIDATED,
                                                 target_id__in=[approved.pk, rejected.pk]).exists())
        restore_account(request_ctx=self.context(self.admin, self.admin_key), target_user_id=self.member.pk)
        self.assertEqual(EquipmentPolicyRequest.objects.filter(pk__in=[row.pk for row in rows], status="INVALIDATED").count(), 2)

    def test_disabled_leader_invalidates_all_pending_extended_policy_request_kinds(self):
        from equipment import policy as equipment_policy

        target = self.user("b01-five-kinds-leader")
        second = self.user("b01-five-kinds-second")
        lab = Lab.objects.create(name="B02 five kinds lab", created_by=second)
        LabMembership.objects.create(user=target, lab=lab, role="LEADER")
        LabMembership.objects.create(user=second, lab=lab, role="LEADER")
        category = EquipmentCategory.objects.create(
            lab=lab, name="Cat A", requires_qualification=True, approval_mode="AUTO",
            training_requirement="Old", policy_version=2, training_version=3,
        )
        other_category = EquipmentCategory.objects.create(lab=lab, name="Cat B", policy_version=1)
        equipment = Equipment.objects.create(
            lab=lab, category=category, asset_code="B02-KINDS-1", name="Eq", model="M1",
        )
        ctx = OperationContext(target.pk, ActorRole.LEADER, Scope.LAB, lab.pk,
                               timezone.now(), "five-kinds", "submit", None)
        specimens = [
            (EquipmentPolicyRequest.Kind.CHANGE_APPROVAL_MODE, category.pk, "MANUAL"),
            (EquipmentPolicyRequest.Kind.CHANGE_QUALIFICATION, category.pk, False),
            (EquipmentPolicyRequest.Kind.CHANGE_TRAINING, category.pk, "New"),
            (EquipmentPolicyRequest.Kind.CHANGE_EQUIPMENT_CATEGORY, equipment.pk, other_category.pk),
            (EquipmentPolicyRequest.Kind.CHANGE_EQUIPMENT_MODEL, equipment.pk, "M2"),
        ]
        with business_transaction():
            requests = [
                equipment_policy.submit_policy_change(
                    ctx=ctx, kind=kind, target_id=target_id, value=value, reason="safety change",
                ).request
                for kind, target_id, value in specimens
            ]
        self.assertEqual(
            sorted(row.request_type for row in requests),
            sorted(kind for kind, _, _ in specimens),
        )
        self.assertTrue(all(row.status == "PENDING" for row in requests))
        disable_account(request_ctx=self.context(self.admin, self.admin_key), target_user_id=target.pk)
        for row in requests:
            row.refresh_from_db()
            self.assertEqual(row.status, "INVALIDATED")
            self.assertTrue(AuditLog.objects.filter(
                action=Action.EQUIPMENT_POLICY_INVALIDATED, target_id=row.pk, actor_id=self.admin.pk,
                actor_role="PLATFORM_ADMIN", scope="LAB", lab_id=lab.pk, result=Result.SUCCESS,
                before_data={"status": "PENDING"}, after_data={"status": "INVALIDATED"},
            ).exists())
            self.assertTrue(Notification.objects.filter(
                event_type="EQUIPMENT_POLICY_INVALIDATED", recipient_id=target.pk, target_id=row.pk,
                lab_id=lab.pk, event_key=f"equipment_policy_request:{row.pk}:2:invalidated",
            ).exists())
        self.assertEqual(
            EquipmentPolicyRequest.objects.filter(
                requested_by=target, status="INVALIDATED",
            ).count(),
            len(specimens),
        )
        restore_account(request_ctx=self.context(self.admin, self.admin_key), target_user_id=target.pk)
        self.assertEqual(
            EquipmentPolicyRequest.objects.filter(
                requested_by=target, status="INVALIDATED",
            ).count(),
            len(specimens),
        )

    def test_policy_hook_rejects_forged_facts_and_returns_exact_ids_once(self):
        lab = Lab.objects.create(name="Hook lab", created_by=self.member)
        row = self.policy_request(lab, self.member)
        ctx = OperationContext(self.admin.pk, ActorRole.PLATFORM_ADMIN, Scope.PLATFORM, None,
                               timezone.now(), "test", "test", None)
        with business_transaction():
            lock_users(user_ids=[self.admin.pk, self.member.pk])
            with self.assertRaises(AccessDenied):
                invalidate_disabled_user_creation_requests(ctx=ctx, user_id=self.member.pk)
            self.member.is_active = False
            self.member.save(update_fields=["is_active"])
            with self.assertRaises(AccessDenied):
                invalidate_disabled_user_creation_requests(
                    ctx=OperationContext(self.member.pk, ActorRole.PLATFORM_ADMIN, Scope.PLATFORM, None,
                                         ctx.now, "test", "test", None), user_id=self.member.pk)
            self.assertEqual(invalidate_disabled_user_creation_requests(ctx=ctx, user_id=self.member.pk), [row.pk])
            self.assertEqual(invalidate_disabled_user_creation_requests(ctx=ctx, user_id=self.member.pk), [])

    def test_policy_audit_admin_exception_does_not_expand_other_actions_or_roles(self):
        from audit import services as audit_services

        lab = Lab.objects.create(name="Audit lab", created_by=self.member)
        row = self.policy_request(lab, self.member)
        with business_transaction():
            for role, action in ((ActorRole.SYSTEM, Action.EQUIPMENT_POLICY_INVALIDATED),
                                 (ActorRole.MEMBER, Action.EQUIPMENT_POLICY_REJECTED),
                                 (ActorRole.PLATFORM_ADMIN, Action.EQUIPMENT_POLICY_REJECTED)):
                actor_id = None if role is ActorRole.SYSTEM else self.admin.pk
                ctx = OperationContext(actor_id, role, Scope.LAB, lab.pk, timezone.now(), "audit", "audit", None)
                with self.assertRaises(ValueError):
                    audit_services.record_event(
                        ctx=ctx, action=action, target_type="EQUIPMENT_POLICY_REQUEST", target_id=row.pk,
                        result=Result.SUCCESS, before_data={"status": "PENDING"},
                        after_data={"status": "INVALIDATED" if action is Action.EQUIPMENT_POLICY_INVALIDATED else "REJECTED"},
                    )

    def test_policy_notice_and_audit_failure_roll_back_disable(self):
        from audit import services as audit_services
        from notice import services as notice_services

        lab = Lab.objects.create(name="Rollback lab", created_by=self.member)
        row = self.policy_request(lab, self.member)
        real_audit, real_notice = audit_services.record_event, notice_services.create_notifications
        def fail_audit(**kwargs):
            if kwargs.get("action") is Action.EQUIPMENT_POLICY_INVALIDATED:
                raise DatabaseError("injected policy audit failure")
            return real_audit(**kwargs)
        def fail_notice(**kwargs):
            if kwargs.get("event_type") == "EQUIPMENT_POLICY_INVALIDATED":
                raise DatabaseError("injected policy notice failure")
            return real_notice(**kwargs)
        for name, failure in (("audit.record_event", fail_audit), ("notice.create_notifications", fail_notice)):
            with patch(f"workflows.accounts.{name}", side_effect=failure):
                with self.assertRaises(DatabaseError):
                    disable_account(request_ctx=self.context(self.admin, self.admin_key), target_user_id=self.member.pk)
            self.member.refresh_from_db()
            row.refresh_from_db()
            self.assertTrue(self.member.is_active)
            self.assertEqual(self.member.session_version, 1)
            self.assertEqual(row.status, "PENDING")
            self.assertFalse(AuditLog.objects.filter(action=Action.EQUIPMENT_POLICY_INVALIDATED, result=Result.SUCCESS).exists())
            self.assertFalse(Notification.objects.filter(event_type="EQUIPMENT_POLICY_INVALIDATED").exists())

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
        disable_notice = Notification.objects.get(
            event_type="ACCOUNT_DISABLED", recipient_id=self.member.pk,
            target_type="USER", target_id=self.member.pk, lab_id__isnull=True,
        )
        self.assertEqual(
            disable_notice.event_key,
            f"user:{self.member.pk}:{disabled_audit.pk}:disabled",
        )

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
        restore_notice = Notification.objects.get(
            event_type="ACCOUNT_RESTORED", recipient_id=self.member.pk,
            target_type="USER", target_id=self.member.pk, lab_id__isnull=True,
        )
        self.assertEqual(
            restore_notice.event_key,
            f"user:{self.member.pk}:{restored_audit.pk}:restored",
        )
        self.assertTrue(
            AuditLog.objects.filter(
                action=Action.ACCOUNT_RESTORED,
                result=Result.SUCCESS,
                target_id=self.member.pk,
                before_data={"status": "DISABLED"},
                after_data={"status": "ACTIVE"},
            ).exists()
        )

    def test_real_account_notifications_support_cycles_admin_and_read_history(self):
        from notice import services as notice_services

        notice_spy = patch(
            "workflows.accounts.notice.create_notification",
            wraps=notice_services.create_notification,
        )
        account_notice = notice_spy.start()
        self.addCleanup(notice_spy.stop)
        expected_keys = set()
        for _ in range(2):
            disable_account(
                request_ctx=self.context(self.admin, self.admin_key),
                target_user_id=self.member.pk,
            )
            disabled_audit = AuditLog.objects.filter(
                action=Action.ACCOUNT_DISABLED, target_id=self.member.pk, result=Result.SUCCESS,
            ).order_by("-pk").first()
            disabled_key = f"user:{self.member.pk}:{disabled_audit.pk}:disabled"
            disabled_notice = Notification.objects.get(event_key=disabled_key)
            self.assertEqual(disabled_notice.event_type, "ACCOUNT_DISABLED")
            self.assertEqual(disabled_notice.recipient_id, self.member.pk)
            self.assertEqual(disabled_notice.target_type, "USER")
            self.assertEqual(disabled_notice.target_id, self.member.pk)
            self.assertIsNone(disabled_notice.lab_id)
            expected_keys.add(disabled_key)

            self.assertEqual(get_unread_count(self.member.pk), 0)
            self.assertFalse(list_my_notifications(user_id=self.member.pk).exists())
            with self.assertRaises(ResourceNotFound):
                get_my_notification(user_id=self.member.pk, notification_id=disabled_notice.pk)

            restore_account(
                request_ctx=self.context(self.admin, self.admin_key),
                target_user_id=self.member.pk,
            )
            restored_audit = AuditLog.objects.filter(
                action=Action.ACCOUNT_RESTORED, target_id=self.member.pk, result=Result.SUCCESS,
            ).order_by("-pk").first()
            restored_key = f"user:{self.member.pk}:{restored_audit.pk}:restored"
            restored_notice = Notification.objects.get(event_key=restored_key)
            self.assertEqual(restored_notice.event_type, "ACCOUNT_RESTORED")
            self.assertEqual(restored_notice.recipient_id, self.member.pk)
            self.assertEqual(restored_notice.target_type, "USER")
            self.assertEqual(restored_notice.target_id, self.member.pk)
            expected_keys.add(restored_key)

        self.assertEqual(
            Notification.objects.filter(
                recipient_id=self.member.pk,
                event_type__in=["ACCOUNT_DISABLED", "ACCOUNT_RESTORED"],
            ).count(),
            4,
        )
        self.assertEqual(
            list_my_notifications(user_id=self.member.pk).count(),
            4,
        )
        for notice in Notification.objects.filter(recipient_id=self.member.pk).order_by("pk"):
            detail = get_my_notification(user_id=self.member.pk, notification_id=notice.pk)
            self.assertEqual(detail["id"], notice.pk)
            self.assertTrue(detail["content"])
        self.assertEqual(
            {notice.event_key for notice in Notification.objects.filter(recipient_id=self.member.pk)},
            expected_keys,
        )

        disable_account(
            request_ctx=self.context(self.admin, self.admin_key),
            target_user_id=self.other_admin.pk,
        )
        admin_audit = AuditLog.objects.get(
            action=Action.ACCOUNT_DISABLED, target_id=self.other_admin.pk, result=Result.SUCCESS,
        )
        admin_notice = Notification.objects.get(
            event_type="ACCOUNT_DISABLED", recipient_id=self.other_admin.pk,
        )
        self.assertEqual(
            admin_notice.event_key,
            f"user:{self.other_admin.pk}:{admin_audit.pk}:disabled",
        )
        self.assertFalse(list_my_notifications(user_id=self.other_admin.pk).exists())

        restore_account(
            request_ctx=self.context(self.admin, self.admin_key),
            target_user_id=self.other_admin.pk,
        )
        self.assertEqual(
            get_my_notification(
                user_id=self.other_admin.pk, notification_id=admin_notice.pk,
            )["id"],
            admin_notice.pk,
        )
        account_calls = [
            call.kwargs for call in account_notice.call_args_list
            if call.kwargs["event_type"] in {"ACCOUNT_DISABLED", "ACCOUNT_RESTORED"}
        ]
        self.assertEqual(len(account_calls), 6)
        self.assertTrue(all(call["data"] == {} for call in account_calls))
        self.assertTrue(all(call["target_type"] == "USER" for call in account_calls))
        self.assertTrue(all(call["ctx"].event_key == call["event_key"] for call in account_calls))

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

        restore_account(
            request_ctx=self.context(self.admin, self.admin_key),
            target_user_id=self.member.pk,
        )
        pending.refresh_from_db()
        approved.refresh_from_db()
        self.assertEqual(pending.status, LeaveRequest.Status.CANCELLED)
        self.assertEqual(pending.termination_reason, "ACCOUNT_DISABLED")
        self.assertEqual(approved.status, LeaveRequest.Status.APPROVED)
        self.assertEqual(
            AuditLog.objects.filter(action=Action.LEAVE_CANCELLED, target_id=pending.pk).count(),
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

    def test_account_notice_failure_rolls_back_state_version_audit_and_notification(self):
        with self.assertRaises(DatabaseError):
            with patch(
                "workflows.accounts.notice.create_notification",
                side_effect=DatabaseError("injected account notice failure"),
            ):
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
        self.assertFalse(
            Notification.objects.filter(event_type="ACCOUNT_DISABLED").exists()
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

    def test_lock_plan_includes_other_leaders_before_session_and_business_locks(self):
        lab = Lab.objects.create(name="B01 plan lab", created_by=self.member)
        membership = LabMembership.objects.create(lab=lab, user=self.member)
        other_leader = self.user("b01-plan-leader")
        LabMembership.objects.create(lab=lab, user=other_leader, role=LabMembership.Role.LEADER)
        events = []
        real_lock_users = accounts_workflow.lock_users
        real_lock_session = accounts_workflow.lock_session

        def lock_users_spy(**kwargs):
            events.append(("users", tuple(kwargs["user_ids"])))
            return real_lock_users(**kwargs)

        def lock_session_spy(request_ctx):
            events.append(("session", None))
            return real_lock_session(request_ctx)

        with patch("workflows.accounts.lock_users", side_effect=lock_users_spy), patch(
            "workflows.accounts.lock_session", side_effect=lock_session_spy,
        ):
            disable_account(
                request_ctx=self.context(self.admin, self.admin_key), target_user_id=self.member.pk,
            )
        self.assertEqual([item[0] for item in events], ["users", "session"])
        planned_ids = events[0][1]
        self.assertEqual(planned_ids, tuple(sorted(planned_ids)))
        self.assertTrue({self.admin.pk, self.member.pk, other_leader.pk} <= set(planned_ids))
        self.assertEqual(LabMembership.objects.filter(pk=membership.pk).get().user_id, self.member.pk)

    def test_scope_drift_after_lock_plan_is_rejected_without_extra_user_lock(self):
        lab = Lab.objects.create(name="B01 drift lab", created_by=self.member)
        LabMembership.objects.create(lab=lab, user=self.member)
        other_leader = self.user("b01-drift-leader")
        LabMembership.objects.create(lab=lab, user=other_leader, role=LabMembership.Role.LEADER)
        real_plan = accounts_workflow._plan_disable_lock_users
        calls = []

        def stale_plan(**kwargs):
            planned_users, planned_labs = real_plan(**kwargs)
            calls.append(list(planned_users))
            return [uid for uid in planned_users if uid != other_leader.pk], planned_labs

        with patch("workflows.accounts._plan_disable_lock_users", side_effect=stale_plan):
            with self.assertRaises(StateConflict):
                disable_account(
                    request_ctx=self.context(self.admin, self.admin_key), target_user_id=self.member.pk,
                )
        self.assertTrue(AuditLog.objects.filter(
            action=Action.ACCOUNT_DISABLED, result=Result.DENIED, target_id=self.member.pk,
            reason_code="STATE_CONFLICT",
        ).exists())
        self.member.refresh_from_db()
        self.assertTrue(self.member.is_active)

    def test_decision_time_is_sampled_after_current_locks_and_drives_natural_expiry(self):
        lab, membership, equipment = self.scope("B01 lock-time lab")
        fixed_now = timezone.now() + timedelta(minutes=2)
        due = self.booking(
            lab, membership, equipment, start_at=fixed_now - timedelta(seconds=30),
        )
        events = []
        real_lock_users = accounts_workflow.lock_users
        real_lock_session = accounts_workflow.lock_session
        real_now = accounts_workflow.timezone.now

        def lock_users_spy(**kwargs):
            events.append("users")
            return real_lock_users(**kwargs)

        def lock_session_spy(request_ctx):
            events.append("session")
            return real_lock_session(request_ctx)

        def now_spy():
            events.append("now")
            return fixed_now

        with patch("workflows.accounts.lock_users", side_effect=lock_users_spy), patch(
            "workflows.accounts.lock_session", side_effect=lock_session_spy,
        ), patch("workflows.accounts.timezone.now", side_effect=now_spy):
            disable_account(
                request_ctx=self.context(self.admin, self.admin_key), target_user_id=self.member.pk,
            )
        self.assertEqual(events, ["users", "session", "now"])
        due.refresh_from_db()
        self.assertEqual((due.status, due.cancel_reason), ("EXPIRED", ""))
        self.assertTrue(AuditLog.objects.filter(
            action=Action.ACCOUNT_DISABLED, result=Result.SUCCESS, target_id=self.member.pk,
            occurred_at=fixed_now,
        ).exists())
        self.assertTrue(AuditLog.objects.filter(
            action=Action.RESERVATION_EXPIRED, target_id=due.pk, actor_role="SYSTEM",
        ).exists())
        self.assertFalse(AuditLog.objects.filter(
            action=Action.RESERVATION_CANCELLED, target_id=due.pk,
        ).exists())
        self.assertIs(real_now, accounts_workflow.timezone.now)

    def scope(self, name):
        lab = Lab.objects.create(name=name, created_by=self.member)
        membership = LabMembership.objects.create(lab=lab, user=self.member)
        category = EquipmentCategory.objects.create(lab=lab, name=f"{name}-cat")
        equipment = Equipment.objects.create(
            lab=lab, category=category, name=f"{name}-eq", asset_code=f"{name}-{uuid4().hex[:8]}",
        )
        return lab, membership, equipment

    def booking(self, lab, membership, equipment, *, status="PENDING", start_at=None):
        start = start_at or (timezone.now() + timedelta(hours=2))
        end = start + timedelta(hours=1)
        row = Reservation.objects.create(
            membership=membership, equipment=equipment, start_at=start, end_at=end,
            effective_end_at=end, status=status,
            approval_method="AUTO" if status != "PENDING" else "MANUAL",
            lab_name_snapshot=lab.name, equipment_name_snapshot=equipment.name,
        )
        ReservationSlot.objects.create(reservation=row, equipment=equipment, slot_start=start)
        return row

    def test_cross_lab_disable_cancels_target_bookings_only_and_restore_keeps_history(self):
        lab1, member1, equip1 = self.scope("B01 lab 1")
        lab2, member2, equip2 = self.scope("B01 lab 2")
        first = self.booking(lab1, member1, equip1)
        same_membership = self.booking(lab1, member1, equip1, start_at=timezone.now() + timedelta(hours=4))
        second = self.booking(lab2, member2, equip2)
        other_user = self.user("b01-other-member")
        LabMembership.objects.create(lab=lab1, user=other_user)
        other_membership = LabMembership.objects.get(lab=lab1, user=other_user)
        other = self.booking(lab1, other_membership, equip1, start_at=timezone.now() + timedelta(hours=6))
        old_key = self.login(self.member)

        disable_account(request_ctx=self.context(self.admin, self.admin_key), target_user_id=self.member.pk)

        for row, membership in ((first, member1), (same_membership, member1), (second, member2)):
            row.refresh_from_db()
            self.assertEqual((row.status, row.cancel_reason, row.cancelled_by_id),
                             (Reservation.Status.CANCELLED, "ACCOUNT_DISABLED", self.admin.pk))
            self.assertIsNotNone(row.cancelled_at)
            self.assertTrue(AuditLog.objects.filter(
                action=Action.RESERVATION_CANCELLED, result=Result.SUCCESS,
                target_type="RESERVATION", target_id=row.pk, reason_code="ACCOUNT_DISABLED",
                actor_id=self.admin.pk, actor_role="PLATFORM_ADMIN", scope="LAB",
                lab_id=membership.lab_id,
                before_data={"status": "PENDING"}, after_data={"status": "CANCELLED"},
            ).exists())
            self.assertTrue(Notification.objects.filter(
                event_type="RESERVATION_CANCELLED", recipient_id=self.member.pk,
                lab_id=membership.lab_id, target_type="RESERVATION", target_id=row.pk,
                event_key=f"reservation:{row.pk}:1:cancelled",
            ).exists())
        other.refresh_from_db()
        self.assertEqual(other.status, Reservation.Status.PENDING)

        restore_account(request_ctx=self.context(self.admin, self.admin_key), target_user_id=self.member.pk)
        for row in (first, same_membership, second):
            row.refresh_from_db()
            self.assertEqual(row.status, Reservation.Status.CANCELLED)
        with self.assertRaises(AuthRequired):
            require_authenticated(self.context(self.member, old_key))

    def test_due_booking_expires_before_rejected_disable_savepoint(self):
        lab, membership, equipment = self.scope("B01 expiry lab")
        due = self.booking(
            lab, membership, equipment, start_at=timezone.now() - timedelta(minutes=5),
        )
        self.member.is_active = False
        self.member.save(update_fields=["is_active"])

        with self.assertRaises(StateConflict):
            disable_account(request_ctx=self.context(self.admin, self.admin_key), target_user_id=self.member.pk)

        due.refresh_from_db()
        self.assertEqual(due.status, Reservation.Status.EXPIRED)
        self.assertTrue(AuditLog.objects.filter(
            action=Action.RESERVATION_EXPIRED, result=Result.SUCCESS,
            target_type="RESERVATION", target_id=due.pk, actor_id=None, actor_role="SYSTEM",
            scope="LAB", lab_id=lab.pk, before_data={"status": "PENDING"},
            after_data={"status": "EXPIRED"},
        ).exists())
        self.assertTrue(Notification.objects.filter(
            event_type="RESERVATION_EXPIRED", recipient_id=self.member.pk,
            target_type="RESERVATION", target_id=due.pk,
            event_key=f"reservation:{due.pk}:1:expired",
        ).exists())
        self.assertTrue(AuditLog.objects.filter(
            action=Action.ACCOUNT_DISABLED, result=Result.DENIED,
            target_type="USER", target_id=self.member.pk, reason_code="STATE_CONFLICT",
        ).exists())
        self.assertFalse(AuditLog.objects.filter(
            action=Action.ACCOUNT_DISABLED, result=Result.SUCCESS,
            target_type="USER", target_id=self.member.pk,
        ).exists())

    def test_reservation_notice_failure_rolls_back_cross_lab_disable(self):
        lab1, member1, equip1 = self.scope("B01 rollback lab 1")
        lab2, member2, equip2 = self.scope("B01 rollback lab 2")
        first = self.booking(lab1, member1, equip1)
        second = self.booking(lab2, member2, equip2)
        before_version = User.objects.get(pk=self.member.pk).session_version
        original = notice_services.create_notification

        def fail_second_cancel(*args, **kwargs):
            if kwargs.get("event_type") == "RESERVATION_CANCELLED" and kwargs.get("target_id") == second.pk:
                raise notice_services.NotificationContractError("forced late cancel notice failure")
            return original(*args, **kwargs)

        with patch("workflows.accounts.notice.create_notification", side_effect=fail_second_cancel):
            with self.assertRaises(notice_services.NotificationContractError):
                disable_account(
                    request_ctx=self.context(self.admin, self.admin_key), target_user_id=self.member.pk,
                )

        self.member.refresh_from_db()
        self.assertTrue(self.member.is_active)
        self.assertEqual(self.member.session_version, before_version)
        for row in (first, second):
            row.refresh_from_db()
            self.assertEqual(row.status, Reservation.Status.PENDING)
            self.assertIsNone(row.cancelled_by_id)
            self.assertEqual(row.cancel_reason, "")
        self.assertFalse(AuditLog.objects.filter(
            action=Action.ACCOUNT_DISABLED, result=Result.SUCCESS,
            target_type="USER", target_id=self.member.pk,
        ).exists())
        self.assertFalse(AuditLog.objects.filter(
            action=Action.RESERVATION_CANCELLED, target_id__in=[first.pk, second.pk],
        ).exists())
        self.assertFalse(Notification.objects.filter(
            event_type="RESERVATION_CANCELLED", recipient_id=self.member.pk,
        ).exists())
        self.assertTrue(AuditLog.objects.filter(
            action=Action.ACCOUNT_DISABLED, result=Result.FAILED,
            target_type="USER", target_id=self.member.pk, reason_code="SERVICE_UNAVAILABLE",
        ).exists())

    def test_late_usage_notice_failure_rolls_back_account_and_reservation_changes(self):
        lab, membership, equipment = self.scope("B01 usage rollback lab")
        pending = self.booking(lab, membership, equipment)
        start = timezone.now() - timedelta(hours=1)
        end = timezone.now() + timedelta(hours=1)
        booking = Reservation.objects.create(
            membership=membership, equipment=equipment, start_at=start, end_at=end,
            effective_end_at=end, status=Reservation.Status.IN_USE, approval_method="AUTO",
            lab_name_snapshot=lab.name, equipment_name_snapshot=equipment.name,
        )
        ReservationSlot.objects.create(reservation=booking, equipment=equipment, slot_start=start)
        usage = UsageRecord.objects.create(
            reservation=booking, started_at=start, start_condition="NORMAL",
        )
        active = ActiveUsage.objects.create(usage=usage, equipment=equipment)
        before_version = User.objects.get(pk=self.member.pk).session_version
        original = notice_services.create_notifications

        def fail_usage_notice(*args, **kwargs):
            if kwargs.get("event_type") == "USAGE_ANOMALY_USER":
                raise notice_services.NotificationContractError("forced usage notice failure")
            return original(*args, **kwargs)

        with patch("workflows.usage_overdue.notice.create_notifications", side_effect=fail_usage_notice):
            with self.assertRaises(notice_services.NotificationContractError):
                disable_account(
                    request_ctx=self.context(self.admin, self.admin_key), target_user_id=self.member.pk,
                )

        self.member.refresh_from_db()
        self.assertTrue(self.member.is_active)
        self.assertEqual(self.member.session_version, before_version)
        pending.refresh_from_db()
        self.assertEqual(pending.status, Reservation.Status.PENDING)
        self.assertFalse(Notification.objects.filter(
            event_type__in=["ACCOUNT_DISABLED", "RESERVATION_CANCELLED"], recipient_id=self.member.pk,
        ).exists())
        self.assertFalse(UsageAnomaly.objects.filter(usage=usage).exists())
        self.assertIsNone(UsageRecord.objects.get(pk=usage.pk).ended_at)
        self.assertTrue(ActiveUsage.objects.filter(pk=active.pk).exists())
        self.assertFalse(AuditLog.objects.filter(
            action=Action.RESERVATION_CANCELLED, target_id=pending.pk,
        ).exists())
        self.assertFalse(AuditLog.objects.filter(
            action=Action.ACCOUNT_DISABLED, result=Result.SUCCESS, target_id=self.member.pk,
        ).exists())
        self.assertTrue(AuditLog.objects.filter(
            action=Action.ACCOUNT_DISABLED, result=Result.FAILED, target_id=self.member.pk,
        ).exists())
