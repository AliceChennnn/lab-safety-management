from dataclasses import replace
from datetime import timedelta

from django.utils import timezone

from accounts.models import User
from common.context import OperationContext, system_context
from common.enums import ActorRole, Scope
from common.transactions import business_transaction, lock_users
from leave.lifecycle import cancel_disabled_user_pending
from leave.models import LeaveRequest
from org.models import Lab, LabMembership
from tests.mysql import BusinessMySQLTestCase

from .models import AuditLog, Result
from .services import record_event


class LeaveLifecycleAuditIntegrationTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.now = timezone.now().replace(second=0, microsecond=0)
        self.admin = User.objects.create(username="admin", account_type=User.AccountType.ADMIN)
        self.user = User.objects.create(username="member")
        self.lab = Lab.objects.create(name="Lab", created_by=self.admin)
        self.member = LabMembership.objects.create(lab=self.lab, user=self.user)
        self.ctx = OperationContext(self.admin.pk, ActorRole.PLATFORM_ADMIN, Scope.PLATFORM, None,
                                    self.now, "disable-integration", "disable", None)

    def leave(self, status, start, end):
        return LeaveRequest.objects.create(
            membership=self.member, status=status, start_at=start, end_at=end, effective_end_at=end,
            reason="private", lab_name_snapshot="Lab", approval_method="MANUAL",
        )

    def test_real_disabled_leave_changes_bind_real_audit_and_skip_repeats(self):
        past = self.leave("PENDING", self.now, self.now + timedelta(minutes=30))
        completed = self.leave("APPROVED", self.now - timedelta(minutes=30), self.now)
        pending = self.leave("PENDING", self.now + timedelta(minutes=10), self.now + timedelta(minutes=30))
        keep = self.leave("APPROVED", self.now + timedelta(minutes=10), self.now + timedelta(minutes=30))
        with business_transaction():
            lock_users(user_ids=[self.admin.pk, self.user.pk])
            User.objects.filter(pk=self.user.pk).update(is_active=False)
            changes = cancel_disabled_user_pending(ctx=self.ctx, user_id=self.user.pk)
            self.assertEqual(changes.due_ids, {past.pk, completed.pk})
            self.assertEqual(changes.changed_ids, {pending.pk})
            system = system_context(now=self.now, scope=Scope.LAB, lab_id=self.lab.pk, event_key="due")
            actual_admin = replace(self.ctx, scope=Scope.LAB, lab_id=self.lab.pk)
            for pk in sorted(changes.due_ids):
                row = LeaveRequest.objects.get(pk=pk, membership__lab_id=self.lab.pk)
                old = "PENDING" if row.status == "EXPIRED" else "APPROVED"
                action = "LEAVE_EXPIRED" if row.status == "EXPIRED" else "LEAVE_COMPLETED"
                record_event(ctx=system, action=action, target_type="LEAVE_REQUEST", target_id=pk,
                             result=Result.SUCCESS, before_data={"status": old}, after_data={"status": row.status})
            row = LeaveRequest.objects.get(pk=pending.pk, membership__lab_id=self.lab.pk)
            record_event(ctx=actual_admin, action="LEAVE_CANCELLED", target_type="LEAVE_REQUEST", target_id=row.pk,
                         result=Result.SUCCESS, before_data={"status": "PENDING"},
                         after_data={"status": row.status, "termination_reason": row.termination_reason})
            repeat = cancel_disabled_user_pending(ctx=self.ctx, user_id=self.user.pk)
            self.assertFalse(repeat.due_ids or repeat.changed_ids)
        keep.refresh_from_db()
        self.assertEqual(keep.status, "APPROVED")
        rows = {row.target_id: row for row in AuditLog.objects.all()}
        self.assertEqual(set(rows), {past.pk, completed.pk, pending.pk})
        self.assertEqual((rows[past.pk].actor_id, rows[past.pk].action), (None, "LEAVE_EXPIRED"))
        self.assertEqual((rows[completed.pk].actor_id, rows[completed.pk].action), (None, "LEAVE_COMPLETED"))
        self.assertEqual((rows[pending.pk].actor_id, rows[pending.pk].after_data),
                         (self.admin.pk, {"status": "CANCELLED", "termination_reason": "ACCOUNT_DISABLED"}))
        for row in rows.values():
            self.assertNotIn("private", str(row.after_data))

    def test_failure_after_audit_rolls_back_real_leave_and_account(self):
        pending = self.leave("PENDING", self.now + timedelta(minutes=10), self.now + timedelta(minutes=30))
        with self.assertRaisesRegex(RuntimeError, "injected"), business_transaction():
            lock_users(user_ids=[self.admin.pk, self.user.pk])
            User.objects.filter(pk=self.user.pk).update(is_active=False)
            changes = cancel_disabled_user_pending(ctx=self.ctx, user_id=self.user.pk)
            self.assertEqual(changes.changed_ids, {pending.pk})
            record_event(ctx=replace(self.ctx, scope=Scope.LAB, lab_id=self.lab.pk), action="LEAVE_CANCELLED",
                         target_type="LEAVE_REQUEST", target_id=pending.pk, result=Result.SUCCESS,
                         before_data={"status": "PENDING"},
                         after_data={"status": "CANCELLED", "termination_reason": "ACCOUNT_DISABLED"})
            raise RuntimeError("injected")
        pending.refresh_from_db()
        self.user.refresh_from_db()
        self.assertEqual(pending.status, "PENDING")
        self.assertTrue(self.user.is_active)
        self.assertFalse(AuditLog.objects.exists())
