from datetime import timedelta
from uuid import uuid4

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from accounts.models import User
from common.exceptions import ResourceNotFound
from org.models import Lab, LabMembership
from tests.mysql import MySQLTransactionTestCase

from .models import Notification
from .selectors import get_my_notification, get_unread_count, list_my_notifications


class InboxMySQLTests(MySQLTransactionTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(User, Notification)
        self.user = User.objects.create_user(username="reader")
        self.admin = User.objects.create_user(username="admin", account_type="ADMIN")
        self.now = timezone.now()

    def add(self, recipient, **fields):
        return Notification.objects.create(
            recipient=recipient, event_key=uuid4().hex, event_type="LAB_CREATION_APPROVED",
            title="Result", content="Private", created_at=fields.pop("created_at", self.now), **fields,
        )

    def test_stable_order_filter_and_projection(self):
        newest = self.add(self.user, created_at=self.now + timedelta(seconds=1))
        older = self.add(self.user)
        read = self.add(self.user, read_at=self.now)
        self.add(self.admin)
        with CaptureQueriesContext(connection) as queries:
            rows = list(list_my_notifications(user_id=self.user.pk))
            unread = list(list_my_notifications(user_id=self.user.pk, unread_only=True))
            detail = get_my_notification(user_id=self.user.pk, notification_id=older.pk)
            count = get_unread_count(self.user.pk)
        self.assertEqual([row["id"] for row in rows], [newest.pk, read.pk, older.pk])
        self.assertEqual([row["id"] for row in unread], [newest.pk, older.pk])
        self.assertEqual(count, 2)
        self.assertEqual(set(rows[0]), {"id", "title", "created_at", "read_at"})
        self.assertEqual(detail, {**rows[-1], "content": "Private"})
        self.assertEqual(len(queries), 4)
        for query in queries:
            self.assertTrue(query["sql"].upper().startswith("SELECT"))
            self.assertNotIn("FOR UPDATE", query["sql"].upper())
            self.assertNotIn("event_key", query["sql"])

    def test_platform_role_never_grants_foreign_content(self):
        own = self.add(self.admin)
        other = self.add(self.user)
        self.assertEqual([r["id"] for r in list_my_notifications(user_id=self.admin.pk)], [own.pk])
        for actor, target in ((self.admin, other.pk), (self.user, own.pk), (self.user, own.pk + other.pk)):
            with self.assertRaises(ResourceNotFound):
                get_my_notification(user_id=actor.pk, notification_id=target)

    def test_ended_membership_and_archived_lab_keep_personal_history(self):
        lab = Lab.objects.create(name="Archive", created_by=self.user, status="ARCHIVED", archived_at=self.now)
        LabMembership.objects.create(user=self.user, lab=lab, status="ENDED", active_marker=None, ended_at=self.now)
        row = self.add(self.user, lab=lab, target_type="LAB_CREATION_REQUEST", target_id=123)
        self.assertEqual(get_unread_count(self.user.pk), 1)
        detail = get_my_notification(user_id=self.user.pk, notification_id=row.pk)
        self.assertNotIn("lab_id", detail)
        self.assertNotIn("target_id", detail)
        self.assertEqual(detail["content"], row.content)
        self.assertEqual(list_my_notifications(user_id=self.user.pk).get()["id"], row.pk)

    def test_disable_and_restore(self):
        row = self.add(self.user)
        User.objects.filter(pk=self.user.pk).update(is_active=False)
        self.assertEqual(list(list_my_notifications(user_id=self.user.pk)), [])
        self.assertEqual(get_unread_count(self.user.pk), 0)
        with self.assertRaises(ResourceNotFound):
            get_my_notification(user_id=self.user.pk, notification_id=row.pk)
        User.objects.filter(pk=self.user.pk).update(is_active=True)
        self.assertEqual(get_unread_count(self.user.pk), 1)
