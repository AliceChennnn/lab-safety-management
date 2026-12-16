from dataclasses import replace
from datetime import timedelta

from django.utils import timezone

from accounts.models import User
from audit.models import AuditLog, Result
from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import ResourceNotFound
from common.transactions import business_transaction, lock_users
from tests.mysql import BusinessMySQLTestCase

from .events import EVENTS
from .models import Notification
from .selectors import get_my_notification, get_unread_count, list_my_notifications
from .services import NotificationContractError, NotificationEventConflict, create_notifications
from .targets import resolve_notification_target


class AccountNotificationTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(User, AuditLog, Notification)
        self.actor = User.objects.create_user(username="operator", account_type=User.AccountType.ADMIN)
        self.admin = User.objects.create_user(username="admin", account_type=User.AccountType.ADMIN)
        self.member = User.objects.create_user(username="member")
        self.now = timezone.now()

    def params(self, user, audit_id, active):
        purpose = "restored" if active else "disabled"
        key = f"user:{user.pk}:{audit_id}:{purpose}"
        ctx = OperationContext(
            actor_id=self.actor.pk, actor_role=ActorRole.PLATFORM_ADMIN, scope=Scope.PLATFORM,
            lab_id=None, now=self.now, request_id="account-test", event_key=key, source_ip=None,
        )
        return dict(recipient_ids=[user.pk], event_type=f"ACCOUNT_{purpose.upper()}",
                    event_key=key, data={}, ctx=ctx, target_type="USER", target_id=user.pk)

    def audit(self, user, active, **changes):
        # Persist the B01 contract without importing its workflow or mocking NOTICE.
        fields = dict(
            actor=self.actor, actor_role=ActorRole.PLATFORM_ADMIN, scope=Scope.PLATFORM,
            target_type="USER", target_id=user.pk, request_id="account-test",
            occurred_at=self.now, result=Result.SUCCESS, reason_code="",
            action="ACCOUNT_RESTORED" if active else "ACCOUNT_DISABLED",
            before_data={"status": "DISABLED" if active else "ACTIVE"},
            after_data={"status": "ACTIVE" if active else "DISABLED"},
        )
        return AuditLog.objects.create(**(fields | changes))

    def transition(self, user, active):
        self.assertEqual(User.objects.filter(pk=user.pk, is_active=not active).update(is_active=active), 1)
        audit = self.audit(user, active)
        params = self.params(user, audit.pk, active)
        row, = create_notifications(**params)
        self.assertEqual((row.recipient_id, row.target_id, row.target_type, row.lab_id),
                         (user.pk, user.pk, "USER", None))
        template = EVENTS[audit.action]
        self.assertEqual((row.event_key, row.event_type, row.title, row.content, row.created_at),
                         (params["event_key"], audit.action, template.title, template.content, self.now))
        return row, params

    def test_two_delivery_cycles_for_each_account_type(self):
        for user in (self.admin, self.member):
            rows = []
            for sequence, active in enumerate((False, True, False, True), 1):
                with business_transaction():
                    lock_users(user_ids=[user.pk, self.actor.pk])
                    self.now = timezone.now()
                    row, params = self.transition(user, active)
                    rows.append((row, params))
                user.refresh_from_db()
                if not active:
                    self.assertEqual(get_unread_count(user.pk), 0)
                    self.assertFalse(list_my_notifications(user_id=user.pk).exists())
                    with self.assertRaises(ResourceNotFound):
                        get_my_notification(user_id=user.pk, notification_id=row.pk)
                else:
                    self.assertEqual(get_unread_count(user.pk), sequence)
                    for old, _ in rows:
                        detail = get_my_notification(user_id=user.pk, notification_id=old.pk)
                        self.assertEqual(detail["content"], old.content)
                        self.assertIsNone(resolve_notification_target(account=user, notification_id=old.pk))
                with business_transaction():
                    lock_users(user_ids=[user.pk, self.actor.pk])
                    for old, original in rows:
                        replay = replace(original["ctx"], now=self.now + timedelta(days=1), request_id="retry")
                        receipts = create_notifications(**(original | {"recipient_ids": [user.pk] * 2, "ctx": replay}))
                        self.assertEqual(receipts, [old])
                        self.assertEqual(receipts[0].created_at, old.created_at)
            self.assertEqual(Notification.objects.filter(recipient=user).count(), 4)

    def test_read_receipt_conflict_and_mixed_recipients(self):
        with business_transaction():
            lock_users(user_ids=[self.actor.pk, self.admin.pk, self.member.pk])
            row, params = self.transition(self.member, False)
            Notification.objects.filter(pk=row.pk).update(read_at=self.now)
            self.assertEqual(create_notifications(**params)[0].read_at, self.now)
            for ids in ([self.admin.pk], [self.member.pk, self.admin.pk]):
                with self.assertRaisesRegex(NotificationContractError, "recipient"):
                    create_notifications(**(params | {"recipient_ids": ids}))
            Notification.objects.filter(pk=row.pk).update(content="different")
            with self.assertRaises(NotificationEventConflict):
                create_notifications(**params)
        self.assertEqual(Notification.objects.count(), 1)

    def test_missing_and_mismatched_audit_rows(self):
        with business_transaction():
            lock_users(user_ids=[self.actor.pk, self.admin.pk, self.member.pk])
            with self.assertRaisesRegex(NotificationContractError, "binding mismatch"):
                create_notifications(**self.params(self.member, 99, True))
            for changes in (
                dict(result=Result.DENIED), dict(result=Result.FAILED), dict(actor=self.admin),
                dict(actor_role=ActorRole.BUSINESS_USER), dict(target_id=self.admin.pk),
                dict(target_type="LAB"), dict(request_id="other"),
                dict(occurred_at=self.now - timedelta(seconds=1)),
                dict(action="ACCOUNT_DISABLED"), dict(action="LOGIN"), dict(reason_code="INVALID"),
                dict(before_data=None), dict(after_data={}),
                dict(before_data={"status": "ACTIVE"}), dict(after_data={"status": "DISABLED"}),
                dict(before_data={"status": "DISABLED", "extra": True}),
                dict(after_data={"status": "ACTIVE", "extra": True}),
                dict(before_data={"status": "ACTIVE"}, after_data={"status": "DISABLED"}),
            ):
                audit = self.audit(self.member, True, **changes)
                with self.subTest(changes=changes), self.assertRaisesRegex(
                    NotificationContractError, "binding mismatch"
                ):
                    create_notifications(**self.params(self.member, audit.pk, True))
            User.objects.filter(pk=self.member.pk).update(is_active=False)
            audit = self.audit(self.member, False, after_data={"status": "ACTIVE"})
            with self.assertRaisesRegex(NotificationContractError, "binding mismatch"):
                create_notifications(**self.params(self.member, audit.pk, False))
        self.assertFalse(Notification.objects.exists())

    def test_wrong_operator_and_state(self):
        params = self.params(self.member, 1, False)
        with business_transaction():
            lock_users(user_ids=[self.actor.pk, self.member.pk])
            with self.assertRaisesRegex(NotificationContractError, "operator"):
                create_notifications(**(params | {"ctx": replace(params["ctx"], actor_id=self.member.pk)}))
            with self.assertRaisesRegex(NotificationContractError, "state"):
                create_notifications(**params)

    def test_unrelated_action_rolls_back_account_audit_and_prior_write(self):
        with self.assertRaisesRegex(NotificationContractError, "binding mismatch"), business_transaction():
            lock_users(user_ids=[self.actor.pk, self.member.pk, self.admin.pk])
            self.transition(self.member, False)
            User.objects.filter(pk=self.admin.pk).update(is_active=False)
            audit = self.audit(self.admin, False, action="LOGIN")
            create_notifications(**self.params(self.admin, audit.pk, False))
        for user in (self.member, self.admin):
            user.refresh_from_db()
            self.assertTrue(user.is_active)
        self.assertFalse(AuditLog.objects.exists())
        self.assertFalse(Notification.objects.exists())
