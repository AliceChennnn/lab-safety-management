from dataclasses import replace
from datetime import timedelta

from django.utils import timezone

from accounts.models import User
from audit.models import Result
from audit.services import Action, record_event
from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.transactions import business_transaction, lock_users
from org.models import Lab, LabMembership
from tests.mysql import BusinessMySQLTestCase

from .models import Notification
from .services import NotificationContractError, create_notifications, notify_lab_dissolved


class GovernanceNotifications(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.admin = User.objects.create_user(username="admin", account_type="ADMIN")
        self.user = User.objects.create_user(username="member")
        self.other = User.objects.create_user(username="other")
        self.lab = Lab.objects.create(name="Lab", created_by=self.admin)
        self.member = LabMembership.objects.create(lab=self.lab, user=self.user)
        self.ctx = OperationContext(
            self.admin.pk, ActorRole.PLATFORM_ADMIN, Scope.LAB, self.lab.pk, timezone.now(),
            "org-operation", "org", None,
        )

    def lock(self):
        lock_users(user_ids=[self.admin.pk, self.user.pk, self.other.pk])

    def event(self, action, target_type, target_id, before, after):
        log = record_event(
            action=action, ctx=self.ctx, target_type=target_type, target_id=target_id,
            before_data=before, after_data=after, reason_code=None, result=Result.SUCCESS,
        )
        if action == Action.LAB_DISSOLVED:
            key = f"lab:{target_id}:1:dissolved"
        else:
            purpose = "appointed" if action == Action.LAB_LEADER_APPOINTED else "removed"
            key = f"lab_membership:{target_id}:{log.pk}:{purpose}"
        return dict(ctx=replace(self.ctx, event_key=key), event_type=action.value,
                    target_type=target_type, target_id=target_id, event_key=key, data={})

    def role_change(self, appointed):
        old, new = ("MEMBER", "LEADER") if appointed else ("LEADER", "MEMBER")
        action = Action.LAB_LEADER_APPOINTED if appointed else Action.LAB_LEADER_REMOVED
        self.assertEqual(LabMembership.objects.filter(pk=self.member.pk, role=old).update(role=new), 1)
        return self.event(action, "LAB_MEMBERSHIP", self.member.pk, {"role": old}, {"role": new})

    def test_repeated_appointment_and_replay_after_demotion(self):
        with business_transaction():
            self.lock()
            first = self.role_change(True)
            original, = create_notifications(recipient_ids=[self.user.pk], **first)
        Notification.objects.filter(pk=original.pk).update(read_at=self.ctx.now)
        with business_transaction():
            self.lock()
            User.objects.filter(pk=self.user.pk).update(is_active=False)
            removal = self.role_change(False)
            create_notifications(recipient_ids=[self.user.pk], **removal)
            replay, = create_notifications(recipient_ids=[self.user.pk], **first)
            self.assertEqual((replay.pk, replay.read_at, replay.created_at),
                             (original.pk, self.ctx.now, original.created_at))
        with business_transaction():
            self.lock()
            User.objects.filter(pk=self.user.pk).update(is_active=True)
            second = self.role_change(True)
            self.assertNotEqual(first["event_key"], second["event_key"])
            create_notifications(recipient_ids=[self.user.pk], **second)
        self.assertEqual(Notification.objects.filter(recipient=self.user).count(), 3)

    def test_first_delivery_needs_matching_audit_actor_scope_state_and_owner(self):
        with business_transaction():
            self.lock()
            params = self.role_change(True)
            ctx = params["ctx"]
            missing = f"lab_membership:{self.member.pk}:99999999:appointed"
            for changes in (
                {"ctx": replace(ctx, actor_id=self.other.pk)},
                {"ctx": replace(ctx, lab_id=self.lab.pk + 1)},
                {"ctx": replace(ctx, request_id="other")},
                {"ctx": replace(ctx, now=ctx.now + timedelta(seconds=1))},
                {"ctx": replace(ctx, event_key=missing), "event_key": missing},
            ):
                with self.assertRaises(NotificationContractError):
                    create_notifications(recipient_ids=[self.user.pk], **(params | changes))
            with self.assertRaises(NotificationContractError):
                create_notifications(recipient_ids=[self.other.pk], **params)
            self.role_change(False)
            with self.assertRaises(NotificationContractError):
                create_notifications(recipient_ids=[self.user.pk], **params)
            self.role_change(True)
            with self.assertRaises(NotificationContractError):
                create_notifications(recipient_ids=[self.user.pk], **params)
        self.assertFalse(Notification.objects.exists())

    def test_dissolution_only_members_ended_in_this_operation(self):
        past = User.objects.create_user(username="past")
        LabMembership.objects.create(
            lab=self.lab, user=past, status="ENDED", active_marker=None,
            ended_at=self.ctx.now - timedelta(days=1), end_reason="LEFT",
        )
        LabMembership.objects.create(lab=self.lab, user=self.other, role="LEADER")
        User.objects.filter(pk=self.other.pk).update(is_active=False)
        with business_transaction():
            lock_users(user_ids=[self.admin.pk, self.user.pk, self.other.pk, past.pk])
            Lab.objects.filter(pk=self.lab.pk).update(status="ARCHIVED", archived_at=self.ctx.now)
            LabMembership.objects.filter(lab=self.lab, status="ACTIVE").update(
                status="ENDED", active_marker=None, ended_at=self.ctx.now, end_reason="LAB_DISSOLVED",
            )
            params = self.event(Action.LAB_DISSOLVED, "LAB", self.lab.pk,
                                {"status": "ACTIVE"}, {"status": "ARCHIVED"})
            with self.assertRaises(NotificationContractError):
                create_notifications(recipient_ids=[self.user.pk, past.pk], **params)
            self.assertFalse(Notification.objects.exists())
            ids = [self.user.pk, self.other.pk]
            with self.assertRaises(NotificationContractError):
                notify_lab_dissolved(ctx=params["ctx"], recipient_ids=[self.user.pk])
            sent = notify_lab_dissolved(ctx=params["ctx"], recipient_ids=ids)
            self.assertEqual([row.recipient_id for row in sent], ids)
            later = replace(params["ctx"], now=self.ctx.now + timedelta(days=1))
            replay = notify_lab_dissolved(ctx=later, recipient_ids=ids)
            self.assertEqual([row.pk for row in replay], [row.pk for row in sent])
            with self.assertRaises(NotificationContractError):
                create_notifications(recipient_ids=ids + [past.pk], **params)
        self.assertEqual(Notification.objects.count(), 2)
