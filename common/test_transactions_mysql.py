from concurrent.futures import Future
from datetime import timedelta
from threading import Event, Thread
from unittest import SkipTest

from django.contrib.sessions.models import Session
from django.db import DEFAULT_DB_ALIAS, IntegrityError, OperationalError, connection, connections
from django.db.migrations.loader import MigrationLoader
from django.db.transaction import TransactionManagementError
from django.test import TransactionTestCase
from django.utils import timezone

from common.exceptions import ServiceUnavailable, StateConflict
from common.models import SystemWriteLock
from common.transactions import TransactionOutcome, business_savepoint, business_transaction


class MySQLTransactionTestCase(TransactionTestCase):
    @classmethod
    def setUpClass(cls):
        if connection.vendor != "mysql" or connection.mysql_is_mariadb:
            raise SkipTest("本组测试需要真实 MySQL/InnoDB。")
        super().setUpClass()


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


class BusinessTransactionMySQLTests(MySQLTransactionTestCase):
    wait_timeout = 12
    join_timeout = 20

    def setUp(self):
        lock_table = SystemWriteLock._meta.db_table
        session_table = Session._meta.db_table
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT TABLE_NAME, ENGINE FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME IN (%s, %s)",
                [lock_table, session_table],
            )
            self.assertEqual(dict(cursor.fetchall()), {lock_table: "InnoDB", session_table: "InnoDB"})
        SystemWriteLock.objects.get_or_create(pk=1)

    def test_missing_lock_rejects_operation(self):
        SystemWriteLock.objects.filter(pk=1).delete()

        with self.assertRaises(ServiceUnavailable) as caught, business_transaction():
            self.fail("缺少锁记录时不能进入业务代码。")

        self.assertEqual(caught.exception.code, "SERVICE_UNAVAILABLE")
        self.assertFalse(SystemWriteLock.objects.exists())
        self.assertTrue(connection.get_autocommit())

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
            ready, contender = self._start_contender(lock_wait_seconds=1)
            self.assertTrue(ready.wait(self.wait_timeout), "竞争连接未就绪。")
            with self.assertRaises(OperationalError) as caught:
                contender.result(timeout=self.wait_timeout)
            self.assertEqual(caught.exception.args[0], 1205)  # ER_LOCK_WAIT_TIMEOUT
            self.assertIsNone(holder.outcome)

        self.assertIs(holder.outcome, TransactionOutcome.COMMITTED)

    def test_global_lock_is_released_after_commit_and_rollback(self):
        for outcome in (TransactionOutcome.COMMITTED, TransactionOutcome.ROLLED_BACK):
            with self.subTest(outcome=outcome):
                rejection = StateConflict()
                try:
                    with business_transaction(lab_ids=(1,)) as holder:
                        ready, contender = self._start_contender(lock_wait_seconds=5)
                        self.assertTrue(ready.wait(self.wait_timeout), "竞争连接未就绪。")
                        if outcome is TransactionOutcome.ROLLED_BACK:
                            raise rejection
                except StateConflict as error:
                    self.assertIs(error, rejection)

                self.assertIs(holder.outcome, outcome)
                self.assertIs(contender.result(timeout=self.wait_timeout), TransactionOutcome.COMMITTED)

    def test_nested_business_transaction_is_rejected(self):
        with business_transaction() as receipt:
            with self.assertRaises(TransactionManagementError), business_transaction():
                self.fail("禁止进入嵌套公共事务。")
            self._write_marker("after-rejection")

        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)
        self.assertTrue(Session.objects.filter(pk="mysql-tx-after-rejection").exists())

    def _write_marker(self, name: str) -> None:
        # 复用迁移已建的 Session 表观察持久化结果，只写测试标记。
        Session.objects.create(
            session_key=f"mysql-tx-{name}", session_data="", expire_date=timezone.now() + timedelta(days=1)
        )

    def _start_contender(self, *, lock_wait_seconds: int) -> tuple[Event, Future[TransactionOutcome | None]]:
        with connection.cursor() as cursor:
            cursor.execute("SELECT CONNECTION_ID()")
            (holder_id,) = cursor.fetchone()

        ready = Event()
        outcome: Future[TransactionOutcome | None] = Future()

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
                    with business_transaction(lab_ids=(2,)) as receipt:
                        pass
                finally:
                    worker_db.close()
            except BaseException as error:
                outcome.set_exception(error)
            else:
                outcome.set_result(receipt.outcome)
            finally:
                # 连接初始化失败时也唤醒主线程，由 Future 传递原异常。
                ready.set()

        worker = Thread(target=contend, name="mysql-global-lock-contender", daemon=True)
        worker.start()
        self.addCleanup(self._join_contender, worker)
        return ready, outcome

    def _join_contender(self, worker: Thread) -> None:
        worker.join(timeout=self.join_timeout)
        self.assertFalse(worker.is_alive(), "MySQL 竞争线程未在时限内退出。")
