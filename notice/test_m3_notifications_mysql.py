from dataclasses import replace
from datetime import timedelta

from django.utils import timezone

from accounts.models import User
from common.context import system_context
from common.enums import Scope
from common.transactions import business_transaction, lock_users
from leave.models import LeaveRequest
from org.models import Lab, LabMembership
from tests.mysql import BusinessMySQLTestCase

from .selectors import get_unread_count
from .services import NotificationContractError, create_notification


class M3NotificationTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_user(username="owner")
        self.leader = User.objects.create_user(username="leader")
        self.other = User.objects.create_user(username="other")
        self.lab = Lab.objects.create(name="Test", created_by=self.leader)
        self.member = LabMembership.objects.create(user=self.owner, lab=self.lab)
        LabMembership.objects.create(user=self.leader, lab=self.lab, role="LEADER")
        self.now = timezone.now()
        self.ctx = system_context(now=self.now, scope=Scope.LAB, lab_id=self.lab.pk, event_key="test")
        self.users = [self.owner.pk, self.leader.pk, self.other.pk]

    def notify(self, kind, target, recipient, **changes):
        entity = "LAB_MEMBERSHIP" if kind == "MEMBER_REMOVED" else "LEAVE_REQUEST"
        key = f"{entity.lower()}:{target.pk}:1:{kind.lower()}"
        args = dict(event_type=kind, event_key=key, target_type=entity, target_id=target.pk,
                    recipient_id=recipient.pk, ctx=replace(self.ctx, event_key=key), data={})
        return create_notification(**(args | changes))

    def leave(self, status, reason=""):
        return LeaveRequest.objects.create(
            membership=self.member, status=status, start_at=self.now, end_at=self.now + timedelta(hours=1),
            effective_end_at=self.now, reason="private", termination_reason=reason,
            terminated_at=self.now if reason else None, approval_method="MANUAL", lab_name_snapshot="Test",
        )

    def test_removal_history_and_disabled_owner(self):
        with business_transaction():
            lock_users(user_ids=self.users)
            with self.assertRaises(NotificationContractError):
                self.notify("MEMBER_REMOVED", self.member, self.owner)
            LabMembership.objects.filter(pk=self.member.pk).update(
                status="ENDED", active_marker=None, ended_at=self.now, end_reason="REMOVED",
            )
            User.objects.filter(pk=self.owner.pk).update(is_active=False)
            for kind, row in (
                ("MEMBER_REMOVED", self.member),
                ("LEAVE_TERMINATED", self.leave("TERMINATED", "MEMBER_REMOVED")),
                ("LEAVE_CANCELLED_BY_DISABLE", self.leave("CANCELLED", "ACCOUNT_DISABLED")),
            ):
                with self.assertRaises(NotificationContractError):
                    self.notify(kind, row, self.other)
                notification = self.notify(kind, row, self.owner)
                self.assertNotIn("private", notification.content)
                self.assertEqual(self.notify(kind, row, self.owner).pk, notification.pk)
                with self.assertRaises(NotificationContractError):
                    self.notify(kind, row, self.owner, event_key="other:1:1:wrong")
            self.assertEqual(get_unread_count(self.owner.pk), 0)
        User.objects.filter(pk=self.owner.pk).update(is_active=True)
        self.assertEqual(get_unread_count(self.owner.pk), 3)

    def test_early_end_is_not_natural_completion(self):
        with business_transaction():
            lock_users(user_ids=self.users)
            kind = "LEAVE_ENDED_EARLY"
            with self.assertRaises(NotificationContractError):
                self.notify(kind, self.leave("COMPLETED"), self.leader)
            row = self.leave("COMPLETED", "EARLY_END")
            for user in (self.owner, self.other):
                with self.assertRaises(NotificationContractError):
                    self.notify(kind, row, user)
            self.notify(kind, row, self.leader)
            self.assertEqual(get_unread_count(self.leader.pk), 1)

    def test_expiry_binding_and_no_sole_leader_result(self):
        with business_transaction():
            lock_users(user_ids=self.users)
            row = self.leave("EXPIRED")
            with self.assertRaises(NotificationContractError):
                self.notify("LEAVE_EXPIRED", row, self.other)
            self.notify("LEAVE_EXPIRED", row, self.owner)
            row = LeaveRequest.objects.create(
                membership=self.member, status="APPROVED", approval_method="SOLE_LEADER",
                start_at=self.now, end_at=row.end_at, effective_end_at=row.end_at,
                reviewed_at=self.now, reason="private", lab_name_snapshot="Test",
            )
            with self.assertRaises(NotificationContractError):
                self.notify("LEAVE_APPROVED", row, self.owner)
