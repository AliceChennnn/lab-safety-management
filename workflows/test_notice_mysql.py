from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from threading import Barrier, Event
from unittest.mock import patch
from uuid import uuid4

from django.contrib.sessions.models import Session
from django.db import DEFAULT_DB_ALIAS, OperationalError, connection, connections, transaction
from django.utils import timezone

from accounts.models import User
from accounts.services import LoginRequest, authenticate_login, logout_current
from audit.models import AuditLog, Result
from audit.services import Action
from common.context import RequestContext
from common.enums import ActorRole, Scope
from common.exceptions import AuthRequired, CommitOutcomeUnknown, PostCommitError, ResourceNotFound
from common.models import SystemWriteLock
from notice import services
from notice.models import Notification
from notice.selectors import get_unread_count
from org.models import Lab
from tests.mysql import BusinessMySQLTestCase

from . import notice, org


class NoticeWorkflowMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(User, Session, Notification, AuditLog)
        self.user = User.objects.create_user(username="reader")
        self.admin = User.objects.create_user(username="admin", account_type="ADMIN")
        self.ctx = self.login(self.user)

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

    def add(self, recipient, **fields):
        return Notification.objects.create(
            recipient=recipient, event_key=uuid4().hex, event_type="LAB_CREATION_APPROVED",
            title="Result", content="Private", **fields,
        )

    def snapshot(self):
        return Session.objects.values("session_data", "expire_date").get(pk=self.ctx.session_key)

    def single(self, row):
        return notice.mark_notification_read(request_ctx=self.ctx, notification_id=row.pk)

    def assert_anonymous_denial(self):
        row = AuditLog.objects.get(request_id=self.ctx.request_id)
        self.assertEqual((row.action, row.result, row.reason_code),
                         (Action.PROTECTED_ACCESS, Result.DENIED, "AUTH_REQUIRED"))
        self.assertEqual((row.actor_role, row.actor_id, row.scope, row.lab_id, row.target_id, row.target_type),
                         (ActorRole.ANONYMOUS, None, Scope.PLATFORM, None, None, ""))

    def test_single_read_lock_order_and_first_timestamp(self):
        lab = Lab.objects.create(name="Archive", status="ARCHIVED", archived_at=timezone.now(), created_by=self.user)
        row = self.add(self.user, lab=lab)
        events = []
        now = timezone.now() + timedelta(seconds=1)

        def observe(execute, sql, params, many, context):
            result = execute(sql, params, many, context)
            if "FOR UPDATE" in sql.upper():
                for model in (SystemWriteLock, User, Session, Notification):
                    if connection.ops.quote_name(model._meta.db_table) in sql:
                        events.append(model.__name__)
            return result

        def clock():
            events.append("clock")
            return now

        count = AuditLog.objects.count()
        with connection.execute_wrapper(observe), patch.object(notice, "timezone") as timer:
            timer.now.side_effect = clock
            self.assertIs(self.single(row), True)
        self.assertEqual(events, ["SystemWriteLock", "User", "Session", "Notification", "clock"])
        row.refresh_from_db()
        self.assertEqual(row.read_at, now)
        self.assertEqual(self.snapshot()["expire_date"], now + timedelta(minutes=30))
        self.ctx = replace(self.ctx, request_id=uuid4().hex)
        with patch.object(notice, "timezone") as timer:
            timer.now.return_value = now + timedelta(seconds=2)
            self.assertIs(self.single(row), False)
        row.refresh_from_db()
        self.assertEqual(row.read_at, now)
        self.assertEqual(self.snapshot()["expire_date"], now + timedelta(minutes=30, seconds=2))
        self.assertEqual(AuditLog.objects.count(), count)

    def test_admin_batch_and_empty_batch_preserve_read_and_foreign_rows(self):
        ctx = self.login(self.admin)
        batch = [self.add(self.admin), self.add(self.admin)]
        old = self.add(self.admin, read_at=timezone.now())
        other = self.add(self.user)
        count = AuditLog.objects.count()
        self.assertEqual(notice.mark_all_notifications_read(request_ctx=ctx), 2)
        self.assertEqual(notice.mark_all_notifications_read(request_ctx=replace(ctx, request_id=uuid4().hex)), 0)
        self.assertEqual(get_unread_count(self.admin.pk), 0)
        timestamps = Notification.objects.filter(pk__in=[n.pk for n in batch]).values_list("read_at", flat=True)
        self.assertEqual(len(set(timestamps)), 1)
        self.assertEqual(Notification.objects.get(pk=old.pk).read_at, old.read_at)
        self.assertIsNone(Notification.objects.get(pk=other.pk).read_at)
        self.assertEqual(AuditLog.objects.count(), count)

    def test_missing_and_foreign_do_not_refresh_or_probe(self):
        other = self.add(self.admin)
        before = self.snapshot()
        count = AuditLog.objects.count()
        for pk in (other.pk, other.pk + 1):
            with self.assertRaises(ResourceNotFound):
                notice.mark_notification_read(request_ctx=self.ctx, notification_id=pk)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(AuditLog.objects.count(), count)
        other.refresh_from_db()
        self.assertIsNone(other.read_at)

    def test_disabled_account(self):
        row = self.add(self.user)
        User.objects.filter(pk=self.user.pk).update(is_active=False)
        before = self.snapshot()
        with self.assertRaises(AuthRequired):
            self.single(row)
        self.assert_anonymous_denial()
        self.assertEqual(self.snapshot(), before)
        row.refresh_from_db()
        self.assertIsNone(row.read_at)

    def test_logout_while_batch_waits_for_account_does_not_restore_session(self):
        self.add(self.user)
        deleting = Event()
        waiting = Event()

        def observe_delete(execute, sql, params, many, context):
            result = execute(sql, params, many, context)
            if sql.upper().startswith("DELETE") and Session._meta.db_table in sql:
                deleting.set()
                self.assertTrue(waiting.wait(10))
            return result

        def logout():
            try:
                with connection.execute_wrapper(observe_delete):
                    logout_current(replace(self.ctx, request_id=uuid4().hex))
            finally:
                connection.close()

        def observe_wait(execute, sql, params, many, context):
            if "FOR UPDATE" in sql.upper() and User._meta.db_table in sql:
                waiting.set()
            return execute(sql, params, many, context)

        with ThreadPoolExecutor(max_workers=1) as pool:
            task = pool.submit(logout)
            self.assertTrue(deleting.wait(10))
            with connection.execute_wrapper(observe_wait), self.assertRaises(AuthRequired):
                notice.mark_all_notifications_read(request_ctx=self.ctx)
            task.result(timeout=20)
        self.assertFalse(Session.objects.filter(pk=self.ctx.session_key).exists())
        self.assertEqual(get_unread_count(self.user.pk), 1)
        self.assert_anonymous_denial()

    def test_exact_expiry_after_locks_rejects_before_update(self):
        row = self.add(self.user)
        before = self.snapshot()
        with patch.object(notice, "timezone") as timer:
            timer.now.return_value = before["expire_date"]
            with self.assertRaises(AuthRequired):
                self.single(row)
        self.assertEqual(self.snapshot(), before)
        self.assert_anonymous_denial()
        row.refresh_from_db()
        self.assertIsNone(row.read_at)

    def test_failed_batch_update_rolls_back_activity_and_all_rows(self):
        self.add(self.user)
        self.add(self.user)
        before = self.snapshot()
        update = services.mark_all_notifications_read

        def fail_after_update(**kwargs):
            self.assertEqual(update(**kwargs), 2)
            raise OperationalError("injected failure after write")

        with patch.object(services, "mark_all_notifications_read", side_effect=fail_after_update):
            with self.assertRaises(OperationalError):
                notice.mark_all_notifications_read(request_ctx=self.ctx)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(get_unread_count(self.user.pk), 2)
        self.assertFalse(AuditLog.objects.filter(request_id=self.ctx.request_id).exists())

    def test_concurrent_single_read_changes_once(self):
        row = self.add(self.user)
        start = Barrier(2, timeout=10)

        def worker():
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT CONNECTION_ID()")
                    identity = cursor.fetchone()[0]
                start.wait()
                ctx = replace(self.ctx, request_id=uuid4().hex)
                changed = notice.mark_notification_read(request_ctx=ctx, notification_id=row.pk)
                return identity, changed, Notification.objects.get(pk=row.pk).read_at
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            tasks = [pool.submit(worker) for _ in range(2)]
            first, second = [task.result(timeout=30) for task in tasks]
        self.assertNotEqual(first[0], second[0])
        self.assertCountEqual([first[1], second[1]], [True, False])
        self.assertIsNotNone(first[2])
        self.assertEqual(first[2], second[2])

    def test_org_notification_queued_after_batch_stays_unread(self):
        admin_ctx = self.login(self.admin)
        old = self.add(self.admin)
        started = Event()
        update = services.mark_all_notifications_read

        def signal(execute, sql, params, many, context):
            if "FOR UPDATE" in sql.upper() and SystemWriteLock._meta.db_table in sql:
                started.set()
            return execute(sql, params, many, context)

        def submit():
            try:
                with connection.execute_wrapper(signal):
                    return org.submit_lab_creation_request(request_ctx=self.ctx, proposed_name="Lab")
            finally:
                connection.close()

        futures = []
        with ThreadPoolExecutor(max_workers=1) as pool:
            def queue_then_update(**kwargs):
                futures.append(pool.submit(submit))
                self.assertTrue(started.wait(10))
                return update(**kwargs)

            with patch.object(services, "mark_all_notifications_read", side_effect=queue_then_update):
                self.assertEqual(notice.mark_all_notifications_read(request_ctx=admin_ctx), 1)
            result = futures[0].result(timeout=30)
        old.refresh_from_db()
        self.assertIsNotNone(old.read_at)
        new = Notification.objects.get(recipient=self.admin, read_at=None)
        self.assertEqual((new.target_type, new.target_id), ("LAB_CREATION_REQUEST", result.pk))

    def test_injected_unknown_commit_does_not_retry(self):
        row = self.add(self.user)
        db = connections[DEFAULT_DB_ALIAS]
        commit = db.commit

        def lose_ack():
            commit()
            raise OperationalError("injected lost acknowledgement")

        with (
            patch.object(db, "commit", side_effect=lose_ack) as commits,
            self.assertLogs("common.transactions", "ERROR"),
            self.assertRaises(CommitOutcomeUnknown),
        ):
            self.single(row)
        commits.assert_called_once()
        row.refresh_from_db()
        self.assertIsNotNone(row.read_at)
        self.assertFalse(AuditLog.objects.filter(request_id=self.ctx.request_id).exists())

    def test_post_commit_failure_keeps_read_without_replay(self):
        row = self.add(self.user)
        update = services.mark_notification_read

        def fail():
            raise RuntimeError("injected callback failure")

        def schedule(**kwargs):
            transaction.on_commit(fail)
            return update(**kwargs)

        with patch.object(services, "mark_notification_read", side_effect=schedule) as write:
            with self.assertRaises(PostCommitError):
                self.single(row)
        write.assert_called_once()
        row.refresh_from_db()
        self.assertIsNotNone(row.read_at)
        self.assertFalse(AuditLog.objects.filter(request_id=self.ctx.request_id).exists())
