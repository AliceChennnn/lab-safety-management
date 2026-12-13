from collections.abc import Callable
from concurrent.futures import Future
from datetime import timedelta
from threading import Event, Thread

from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.core.management import call_command
from django.db import DEFAULT_DB_ALIAS, IntegrityError, OperationalError, connection, connections, transaction
from django.db.migrations.loader import MigrationLoader
from django.db.transaction import TransactionManagementError
from django.utils import timezone

from common.exceptions import ResourceNotFound, ServiceUnavailable, StateConflict
from common.models import SystemWriteLock
from common.transactions import (
    TransactionOutcome,
    business_savepoint,
    business_transaction,
    lock_users,
    observed_outer_transaction,
)
from tests.mysql import BusinessMySQLTestCase, MySQLTransactionTestCase


class SystemWriteLockMigrationTests(MySQLTransactionTestCase):
    def test_migration_seeds_singleton_and_mysql_enforces_check(self):
        # 从空锁表重放数据迁移，不修改测试库的迁移记录或其他表。
        SystemWriteLock.objects.all().delete()
        loader = MigrationLoader(None)
        migration_key = ("common", "0002_seed_system_write_lock")
        migration = loader.get_migration(*migration_key)
        before_seed = loader.project_state([migration_key], at_end=False)
        with connection.schema_editor() as schema_editor:
            migration.apply(before_seed, schema_editor)

        self.assertEqual(list(SystemWriteLock.objects.values_list("pk", flat=True)), [1])

        with self.assertRaises(IntegrityError) as caught:
            SystemWriteLock.objects.create(pk=2)

        self.assertEqual(caught.exception.args[0], 3819)  # ER_CHECK_CONSTRAINT_VIOLATED
        self.assertEqual(list(SystemWriteLock.objects.values_list("pk", flat=True)), [1])


class MissingSystemWriteLockTests(MySQLTransactionTestCase):
    def test_missing_lock_rejects_operation(self):
        self.assert_innodb_tables(SystemWriteLock, Session, get_user_model())
        SystemWriteLock.objects.filter(pk=1).delete()

        with self.assertRaises(ServiceUnavailable) as caught, business_transaction():
            self.fail("缺少锁记录时不能进入业务代码。")

        self.assertEqual(caught.exception.code, "SERVICE_UNAVAILABLE")
        self.assertFalse(SystemWriteLock.objects.exists())
        self.assertTrue(connection.get_autocommit())

    def test_observed_transaction_commits_without_a_global_lock_row(self):
        self.assert_innodb_tables(SystemWriteLock, Session)
        SystemWriteLock.objects.filter(pk=1).delete()

        with observed_outer_transaction() as receipt:
            self.assertIsNone(receipt.outcome)
            with self.assertRaises(TransactionManagementError):
                lock_users(user_ids=())
            with self.assertRaises(TransactionManagementError), business_savepoint():
                self.fail("共享入口不能授予业务保存点权限。")
            Session.objects.create(session_key="mysql-observed-commit", session_data="", expire_date=timezone.now())

        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)
        self.assertTrue(Session.objects.filter(pk="mysql-observed-commit").exists())
        self.assertFalse(SystemWriteLock.objects.exists())
        self.assertTrue(connection.get_autocommit())


class BusinessMySQLSetupTests(BusinessMySQLTestCase):
    def setUp(self):
        # 每个回归用例单独运行时也从 flush 后的空锁表开始。
        call_command("flush", database=DEFAULT_DB_ALIAS, interactive=False, verbosity=0)
        self.assertFalse(SystemWriteLock.objects.exists())
        super().setUp()
        self.assertEqual(connection.vendor, "mysql")
        self.assertFalse(connection.mysql_is_mariadb)
        self.assert_innodb_tables(Session)
        self.assertEqual(list(SystemWriteLock.objects.values_list("pk", flat=True)), [1])

    def test_lock_is_initialized_after_flush_and_business_transaction_commits(self):
        with business_transaction() as receipt:
            Session.objects.create(session_key="mysql-flush-commit", session_data="", expire_date=timezone.now())

        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)
        self.assertTrue(Session.objects.filter(pk="mysql-flush-commit").exists())
        self.assertEqual(list(SystemWriteLock.objects.values_list("pk", flat=True)), [1])

    def test_lock_is_initialized_after_flush_and_business_transaction_rolls_back(self):
        with self.assertRaises(StateConflict), business_transaction() as receipt:
            SystemWriteLock.objects.get(pk=1).delete()
            self.assertFalse(SystemWriteLock.objects.exists())
            raise StateConflict()

        self.assertIs(receipt.outcome, TransactionOutcome.ROLLED_BACK)
        self.assertEqual(list(SystemWriteLock.objects.values_list("pk", flat=True)), [1])


class BusinessTransactionMySQLTests(BusinessMySQLTestCase):
    wait_timeout = 12
    join_timeout = 20

    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(Session, get_user_model())

    def test_outer_transaction_commits_database_write(self):
        with business_transaction() as receipt:
            self._write_marker("commit")
            self.assertIsNone(receipt.outcome)

        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)
        self.assertTrue(Session.objects.filter(pk="mysql-tx-commit").exists())

    def test_outer_transaction_rolls_back_all_writes(self):
        rejection = StateConflict()
        with self.assertRaises(StateConflict) as caught, business_transaction() as receipt:
            self._write_marker("outer")
            with business_savepoint():
                self._write_marker("savepoint")
            raise rejection

        self.assertIs(caught.exception, rejection)
        self.assertIs(receipt.outcome, TransactionOutcome.ROLLED_BACK)
        self.assertFalse(Session.objects.filter(pk__in=("mysql-tx-outer", "mysql-tx-savepoint")).exists())

    def test_observed_transaction_rolls_back_database_write(self):
        rejection = StateConflict()
        with self.assertRaises(StateConflict) as caught, observed_outer_transaction() as receipt:
            self._write_marker("observed-rollback")
            raise rejection

        self.assertIs(caught.exception, rejection)
        self.assertIs(receipt.outcome, TransactionOutcome.ROLLED_BACK)
        self.assertFalse(Session.objects.filter(pk="mysql-tx-observed-rollback").exists())
        self.assertTrue(connection.get_autocommit())

    def test_savepoint_rollback_preserves_outer_writes(self):
        with business_transaction() as receipt:
            self._write_marker("before")
            with self.assertRaises(StateConflict), business_savepoint():
                self._write_marker("rejected")
                raise StateConflict()
            self._write_marker("after")

        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)
        self.assertCountEqual(
            Session.objects.filter(pk__startswith="mysql-tx-").values_list("pk", flat=True),
            ["mysql-tx-before", "mysql-tx-after"],
        )

    def test_concurrent_transaction_waits_for_global_lock(self):
        with business_transaction(lab_ids=(1,)) as holder:
            ready, contender = self._start_contender(self._contend_for_global_lock, lock_wait_seconds=1)
            self.assertTrue(ready.wait(self.wait_timeout), "竞争连接未就绪。")
            with self.assertRaises(OperationalError) as caught:
                contender.result(timeout=self.wait_timeout)
            self.assertEqual(caught.exception.args[0], 1205)  # ER_LOCK_WAIT_TIMEOUT
            self.assertIsNone(holder.outcome)

        self.assertIs(holder.outcome, TransactionOutcome.COMMITTED)

    def test_observed_transaction_can_commit_while_another_connection_holds_global_lock(self):
        def write_without_global_lock():
            with observed_outer_transaction() as receipt:
                self._write_marker("without-global-lock")
            self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)

        with business_transaction() as holder:
            ready, contender = self._start_contender(write_without_global_lock, lock_wait_seconds=1)
            self.assertTrue(ready.wait(self.wait_timeout), "竞争连接未就绪。")
            contender.result(timeout=self.wait_timeout)
            self.assertIsNone(holder.outcome)
            self.assertTrue(Session.objects.filter(pk="mysql-tx-without-global-lock").exists())

        self.assertIs(holder.outcome, TransactionOutcome.COMMITTED)

    def test_global_lock_is_released_after_commit_and_rollback(self):
        for outcome in (TransactionOutcome.COMMITTED, TransactionOutcome.ROLLED_BACK):
            with self.subTest(outcome=outcome):
                rejection = StateConflict()
                try:
                    with business_transaction(lab_ids=(1,)) as holder:
                        ready, contender = self._start_contender(self._contend_for_global_lock, lock_wait_seconds=5)
                        self.assertTrue(ready.wait(self.wait_timeout), "竞争连接未就绪。")
                        if outcome is TransactionOutcome.ROLLED_BACK:
                            raise rejection
                except StateConflict as error:
                    self.assertIs(error, rejection)

                self.assertIs(holder.outcome, outcome)
                contender.result(timeout=self.wait_timeout)

    def test_nested_business_transaction_is_rejected(self):
        with business_transaction() as receipt:
            with self.assertRaises(TransactionManagementError), business_transaction():
                self.fail("禁止进入嵌套公共事务。")
            self._write_marker("after-rejection")

        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)
        self.assertTrue(Session.objects.filter(pk="mysql-tx-after-rejection").exists())

    def test_lock_users_executes_sorted_unique_locking_queries_for_active_and_inactive_users(self):
        user_model = get_user_model()
        first = user_model.objects.create(username="lock-inactive", is_active=False)
        second = user_model.objects.create(username="lock-active")
        queries = []

        def capture_query(execute, sql, params, many, context):
            queries.append((sql, params))
            return execute(sql, params, many, context)

        with business_transaction(), connection.execute_wrapper(capture_query):
            self.assertEqual(lock_users(user_ids=()), {})
            users = lock_users(user_ids=(second.pk, first.pk, second.pk))

        self.assertEqual(list(users), [first.pk, second.pk])
        self.assertEqual(users, {first.pk: first, second.pk: second})
        self.assertFalse(users[first.pk].is_active)
        self.assertEqual([params for _, params in queries], [(first.pk,), (second.pk,)])
        for sql, _ in queries:
            self.assertTrue(sql.endswith("FOR UPDATE"))

    def test_lock_users_rejects_missing_account_and_ordinary_atomic(self):
        user = get_user_model().objects.create(username="lock-existing")
        with transaction.atomic(), self.assertRaises(TransactionManagementError):
            lock_users(user_ids=(user.pk,))

        with self.assertRaises(ResourceNotFound), business_transaction() as receipt:
            lock_users(user_ids=(user.pk, user.pk + 1))

        self.assertIs(receipt.outcome, TransactionOutcome.ROLLED_BACK)

    def test_user_row_lock_blocks_other_connection_until_business_transaction_exits(self):
        user_model = get_user_model()
        user = user_model.objects.create(username="lock-contended", is_active=False)

        def contend_for_user():
            # 模拟仅锁账号的事务，确保竞争来自账号行锁。
            with transaction.atomic():
                user_model._base_manager.using(DEFAULT_DB_ALIAS).select_for_update().get(pk=user.pk)

        for outcome in (TransactionOutcome.COMMITTED, TransactionOutcome.ROLLED_BACK):
            with self.subTest(outcome=outcome):
                rejection = StateConflict()
                try:
                    with business_transaction() as holder:
                        lock_users(user_ids=(user.pk,))
                        ready, contender = self._start_contender(contend_for_user, lock_wait_seconds=1)
                        self.assertTrue(ready.wait(self.wait_timeout), "竞争连接未就绪。")
                        with self.assertRaises(OperationalError) as caught:
                            contender.result(timeout=self.wait_timeout)
                        self.assertEqual(caught.exception.args[0], 1205)  # ER_LOCK_WAIT_TIMEOUT
                        if outcome is TransactionOutcome.ROLLED_BACK:
                            raise rejection
                except StateConflict as error:
                    self.assertIs(error, rejection)

                self.assertIs(holder.outcome, outcome)
                _, contender = self._start_contender(contend_for_user, lock_wait_seconds=1)
                contender.result(timeout=self.wait_timeout)

    def _write_marker(self, name: str) -> None:
        # 复用迁移已建的 Session 表观察持久化结果，只写测试标记。
        Session.objects.create(
            session_key=f"mysql-tx-{name}", session_data="", expire_date=timezone.now() + timedelta(days=1)
        )

    def _contend_for_global_lock(self) -> None:
        with business_transaction(lab_ids=(2,)) as receipt:
            pass
        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)

    def _start_contender(self, operation: Callable[[], None], *, lock_wait_seconds: int) -> tuple[Event, Future[None]]:
        with connection.cursor() as cursor:
            cursor.execute("SELECT CONNECTION_ID()")
            (holder_id,) = cursor.fetchone()

        ready = Event()
        outcome: Future[None] = Future()

        def contend():
            worker_db = connections[DEFAULT_DB_ALIAS]
            try:
                try:
                    # 仅为线程的客户端连接限制 I/O 等待，设置字典与主线程隔离。
                    settings = worker_db.settings_dict
                    worker_db.settings_dict = {
                        **settings,
                        "OPTIONS": {
                            **settings["OPTIONS"],
                            "connect_timeout": 5,
                            "read_timeout": 10,
                            "write_timeout": 5,
                        },
                    }
                    with worker_db.cursor() as cursor:
                        cursor.execute("SET SESSION innodb_lock_wait_timeout = %s", [lock_wait_seconds])
                        cursor.execute("SELECT CONNECTION_ID()")
                        self.assertNotEqual(cursor.fetchone()[0], holder_id)
                    ready.set()
                    operation()
                finally:
                    worker_db.close()
            except BaseException as error:
                outcome.set_exception(error)
            else:
                outcome.set_result(None)
            finally:
                # 连接初始化失败时也唤醒主线程，由 Future 传递原异常。
                ready.set()

        worker = Thread(target=contend, name="mysql-lock-contender", daemon=True)
        worker.start()
        self.addCleanup(self._join_contender, worker)
        return ready, outcome

    def _join_contender(self, worker: Thread) -> None:
        worker.join(timeout=self.join_timeout)
        self.assertFalse(worker.is_alive(), "MySQL 竞争线程未在时限内退出。")
