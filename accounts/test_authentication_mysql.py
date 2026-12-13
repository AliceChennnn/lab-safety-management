from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.contrib.sessions.models import Session
from django.db import DEFAULT_DB_ALIAS, DatabaseError, connections
from django.utils import timezone

from accounts.models import User
from accounts.permissions import lock_session, require_authenticated, revalidate_session
from accounts.services import (
    LoginRequest,
    authenticate_login,
    change_password,
    create_platform_admin,
    logout_current,
    refresh_locked_session,
    refresh_session,
    register_business,
)
from audit.models import AuditLog, Result
from audit.services import Action
from common.context import RequestContext
from common.enums import ActorRole
from common.exceptions import AuthRequired, ServiceUnavailable, StateConflict
from common.transactions import business_transaction, lock_users
from tests.mysql import BusinessMySQLTestCase


class AuthenticationMySQLTests(BusinessMySQLTestCase):
    credentials = {"username": "researcher", "password": "Example-Sample31!"}

    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(User, Session, AuditLog)
        self.user = register_business(request_ctx=self.metadata(), **self.credentials)

    def metadata(self, previous=None):
        return LoginRequest(uuid4().hex, "127.0.0.1", previous)

    def context(self, key):
        metadata = self.metadata()
        return RequestContext(self.user.pk, key, metadata.request_id, metadata.source_ip)

    def login(self, *, previous=None, **overrides):
        data = {**self.credentials, "expected_type": User.AccountType.BUSINESS, **overrides}
        return authenticate_login(request_ctx=self.metadata(previous), **data)

    def test_login_rotates_persisted_key_and_audits_each_success(self):
        first = self.login().session_key
        second = self.login(previous=first).session_key
        self.assertNotEqual(first, second)
        self.assertFalse(Session.objects.filter(pk=first).exists())
        self.assertEqual(require_authenticated(self.context(second)).pk, self.user.pk)
        self.assertEqual(AuditLog.objects.filter(action=Action.LOGIN, result=Result.SUCCESS).count(), 2)

    def test_success_audit_failure_rolls_back_session_rotation_and_counter_reset(self):
        first = self.login().session_key
        User.objects.filter(pk=self.user.pk).update(failed_login_count=2)
        from accounts.services import record_event

        def fail_success(**values):
            if values["result"] == Result.SUCCESS:
                raise DatabaseError()
            return record_event(**values)

        with patch("accounts.services.record_event", side_effect=fail_success):
            with self.assertRaises(ServiceUnavailable):
                self.login(previous=first)
        self.user.refresh_from_db()
        self.assertEqual(self.user.failed_login_count, 2)
        self.assertEqual(list(Session.objects.values_list("pk", flat=True)), [first])
        self.assertEqual(AuditLog.objects.filter(action=Action.LOGIN, result=Result.SUCCESS).count(), 1)

    def test_registration_audit_failure_keeps_new_account_from_committing(self):
        with patch("accounts.services.record_event", side_effect=DatabaseError):
            with self.assertRaises(ServiceUnavailable):
                register_business(username="another", password=self.credentials["password"],
                                  request_ctx=self.metadata())
        self.assertFalse(User.objects.filter(username="another").exists())

    def test_failed_login_count_commits_when_failure_audit_cannot_be_written(self):
        with patch("audit.services.AuditLog.objects.create", side_effect=DatabaseError):
            with self.assertLogs("audit.services", level="ERROR"):
                self.assertIsNone(self.login(password="Different-Example17!").session_key)
        self.user.refresh_from_db()
        self.assertEqual(self.user.failed_login_count, 1)
        self.assertFalse(Session.objects.exists())

    def test_log_out_only_deletes_current_session_and_refresh_cannot_recreate_it(self):
        first, second = self.login().session_key, self.login().session_key
        current = self.context(first)
        logout_current(current)
        with self.assertRaises(AuthRequired):
            refresh_session(current)
        self.assertEqual(list(Session.objects.values_list("pk", flat=True)), [second])

    def test_changed_password_invalidates_both_sessions(self):
        first, second = self.login().session_key, self.login().session_key
        change_password(self.context(first), old_password=self.credentials["password"],
                        new_password="New-Example47!")
        self.assertFalse(Session.objects.filter(pk=first).exists())
        for key in (first, second):
            with self.subTest(key_still_stored=key == second), self.assertRaises(AuthRequired):
                require_authenticated(self.context(key))
        self.user.refresh_from_db()
        self.assertEqual(self.user.session_version, 2)
        self.assertIsNotNone(self.login(password="New-Example47!").session_key)

    def test_locked_recheck_does_not_use_cached_identity(self):
        key = self.login().session_key
        ctx = self.context(key)
        self.assertTrue(require_authenticated(ctx).is_active)
        with business_transaction():
            lock_users(user_ids=[self.user.pk])
            lock_session(ctx)
            User.objects.filter(pk=self.user.pk).update(is_active=False)
            with self.assertRaises(AuthRequired):
                revalidate_session(ctx, now=timezone.now())

    def test_logout_contends_on_same_user_lock_as_business_write(self):
        key = self.login().session_key
        ctx = self.context(key)

        def logout_on_other_connection():
            db = connections[DEFAULT_DB_ALIAS]
            try:
                settings = db.settings_dict
                db.settings_dict = {
                    **settings,
                    "OPTIONS": {**settings["OPTIONS"], "connect_timeout": 5, "read_timeout": 8},
                }
                with db.cursor() as cursor:
                    cursor.execute("SET SESSION innodb_lock_wait_timeout = %s", [1])
                logout_current(ctx)
            finally:
                db.close()

        with ThreadPoolExecutor(max_workers=1) as worker:
            with business_transaction():
                lock_users(user_ids=[self.user.pk])
                contender = worker.submit(logout_on_other_connection)
                with self.assertRaises(ServiceUnavailable):
                    contender.result(timeout=12)
                self.assertTrue(Session.objects.filter(pk=key).exists())
            worker.submit(logout_on_other_connection).result(timeout=12)
        self.assertFalse(Session.objects.filter(pk=key).exists())

    def test_expired_session_cannot_be_refreshed(self):
        key = self.login().session_key
        Session.objects.filter(pk=key).update(expire_date=timezone.now() - timedelta(seconds=1))
        with self.assertRaises(AuthRequired):
            refresh_session(self.context(key))

    def test_locked_interaction_extends_activity_at_minute_29(self):
        key = self.login().session_key
        ctx = self.context(key)
        original = Session.objects.get(pk=key)
        now = original.expire_date - timedelta(minutes=1)
        with business_transaction():
            lock_users(user_ids=[self.user.pk])
            lock_session(ctx)
            self.assertEqual(refresh_locked_session(ctx, now=now).pk, self.user.pk)
        refreshed = Session.objects.get(pk=key)
        self.assertEqual(refreshed.expire_date, now + timedelta(minutes=30))

    def test_stale_business_identity_refreshed_after_logout_cannot_restore_session(self):
        key = self.login().session_key
        ctx = self.context(key)
        self.assertEqual(require_authenticated(ctx).pk, self.user.pk)

        def late_interaction():
            try:
                with business_transaction():
                    lock_users(user_ids=[self.user.pk])
                    lock_session(ctx)
                    refresh_locked_session(ctx, now=timezone.now())
            finally:
                connections[DEFAULT_DB_ALIAS].close()

        logout_current(ctx)
        with ThreadPoolExecutor(max_workers=1) as worker:
            with self.assertRaises(AuthRequired):
                worker.submit(late_interaction).result(timeout=12)
        self.assertFalse(Session.objects.filter(pk=key).exists())

    def _run_parallel_requests(self, operation, *, account_sql):
        start = Barrier(2, timeout=8)

        def worker_request():
            db = connections[DEFAULT_DB_ALIAS]
            settings = db.settings_dict
            db.settings_dict = {
                **settings, "OPTIONS": {**settings["OPTIONS"], "connect_timeout": 5, "read_timeout": 10},
            }
            synchronized = False

            def wait_at_account_query(execute, sql, params, many, context):
                nonlocal synchronized
                if not synchronized and "accounts_user" in sql and account_sql in sql:
                    synchronized = True
                    start.wait()
                return execute(sql, params, many, context)

            try:
                with db.cursor() as cursor:
                    cursor.execute("SET SESSION innodb_lock_wait_timeout = %s", [5])
                    cursor.execute("SELECT CONNECTION_ID()")
                    (connection_id,) = cursor.fetchone()
                with db.execute_wrapper(wait_at_account_query):
                    result = operation()
                self.assertTrue(synchronized, "未执行预期的账号写入或加锁查询。")
                return connection_id, result
            finally:
                db.close()

        with ThreadPoolExecutor(max_workers=2) as worker:
            futures = [worker.submit(worker_request) for _ in range(2)]
            first, second = [future.result(timeout=20) for future in futures]
        self.assertNotEqual(first[0], second[0])
        return [first[1], second[1]]

    def test_parallel_failed_logins_do_not_lose_a_failure_count(self):
        results = self._run_parallel_requests(
            lambda: self.login(password="Different-Example17!").session_key,
            account_sql="FOR UPDATE",
        )
        self.user.refresh_from_db()
        self.assertEqual(self.user.failed_login_count, 2)
        self.assertEqual(results, [None, None])
        self.assertEqual(AuditLog.objects.filter(action=Action.LOGIN, result=Result.DENIED).count(), 2)

    def test_parallel_registration_with_same_name_commits_one_account_and_audit(self):
        def register():
            try:
                register_business(username="parallel-researcher", password=self.credentials["password"],
                                  request_ctx=self.metadata())
            except StateConflict:
                return False
            return True

        self.assertCountEqual(self._run_parallel_requests(register, account_sql="INSERT INTO"), [False, True])
        account = User.objects.get(username="parallel-researcher")
        self.assertEqual(AuditLog.objects.filter(action=Action.REGISTER, target_id=account.pk,
                                                 result=Result.SUCCESS).count(), 1)

    def test_platform_account_uses_separate_entry_without_django_admin_privileges(self):
        admin = create_platform_admin(username="operator", password=self.credentials["password"],
                                      request_ctx=self.metadata())
        self.assertFalse(admin.is_staff)
        self.assertFalse(admin.is_superuser)
        created = AuditLog.objects.get(action=Action.CREATE_ADMIN, result=Result.SUCCESS)
        self.assertEqual(created.actor_role, ActorRole.SYSTEM)
        self.assertIsNone(created.actor_id)
        self.assertIsNone(created.source_ip)
        self.assertEqual(created.target_id, admin.pk)
        self.assertIsNone(self.login(username=admin.username).session_key)
        self.assertIsNotNone(self.login(username=admin.username, expected_type=User.AccountType.ADMIN).session_key)
        rejected = AuditLog.objects.get(action=Action.LOGIN, result=Result.DENIED)
        self.assertIsNone(rejected.actor_id)
        self.assertEqual(rejected.target_id, admin.pk)
