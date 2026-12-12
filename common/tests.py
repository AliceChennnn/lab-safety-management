import logging
from contextvars import Context, copy_context
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from django.contrib.auth import get_user_model
from django.db import (
    DEFAULT_DB_ALIAS,
    DatabaseError,
    NotSupportedError,
    OperationalError,
    connections,
    models,
    transaction,
)
from django.db.backends.base.base import NO_DB_ALIAS
from django.db.backends.mysql.base import Database, DatabaseWrapper
from django.db.backends.signals import connection_created
from django.db.transaction import TransactionManagementError
from django.test import SimpleTestCase

from common.exceptions import (
    AccessDenied,
    AuthRequired,
    BusinessError,
    CommitOutcomeUnknown,
    ExpectedBusinessError,
    InvalidInput,
    PostCommitError,
    ResourceConflict,
    ResourceNotFound,
    ServiceUnavailable,
    StateConflict,
)
from common.models import SystemWriteLock
from common.transactions import (
    TransactionOutcome,
    business_savepoint,
    business_transaction,
    lock_users,
    observed_outer_transaction,
)


class SystemWriteLockTests(SimpleTestCase):
    def test_only_field_is_positive_small_integer_primary_key_defaulting_to_one(self):
        pk = SystemWriteLock._meta.pk
        self.assertEqual(list(SystemWriteLock._meta.get_fields()), [pk])
        self.assertEqual(pk.name, "id")
        self.assertIsInstance(pk, models.PositiveSmallIntegerField)
        self.assertTrue(pk.primary_key)
        self.assertEqual(SystemWriteLock().pk, 1)

    def test_check_requires_id_one(self):
        (constraint,) = SystemWriteLock._meta.constraints
        self.assertIsInstance(constraint, models.CheckConstraint)
        self.assertEqual(constraint.condition, models.Q(id=1))

    def test_seed_uses_historical_model_and_migration_database(self):
        migration = import_module("common.migrations.0002_seed_system_write_lock")
        apps = Mock()
        schema_editor = SimpleNamespace(connection=SimpleNamespace(alias="migration_db"))

        migration.seed_system_write_lock(apps, schema_editor)

        apps.get_model.assert_called_once_with("common", "SystemWriteLock")
        manager = apps.get_model.return_value.objects
        manager.using.assert_called_once_with("migration_db")
        manager.using.return_value.get_or_create.assert_called_once_with(pk=1)


class BusinessErrorTests(SimpleTestCase):
    def test_base_error_exposes_code_and_safe_message(self):
        error = BusinessError("EXAMPLE", "公开提示。")
        self.assertEqual(error.code, "EXAMPLE")
        self.assertEqual(error.safe_message, "公开提示。")
        self.assertEqual(str(error), error.safe_message)

    def test_expected_rejection_types_and_codes(self):
        cases = (
            (AuthRequired, "AUTH_REQUIRED"),
            (AccessDenied, "PERMISSION_DENIED"),
            (ResourceNotFound, "RESOURCE_NOT_FOUND"),
            (InvalidInput, "INVALID_INPUT"),
            (StateConflict, "STATE_CONFLICT"),
            (ResourceConflict, "RESERVATION_CONFLICT"),
        )
        for error_type, code in cases:
            with self.subTest(error_type=error_type):
                error = error_type()
                self.assertIsInstance(error, ExpectedBusinessError)
                self.assertIsInstance(error, BusinessError)
                self.assertEqual(error.code, code)
                self.assertTrue(error.safe_message)

    def test_infrastructure_errors_do_not_match_expected_rejection(self):
        cases = (
            (ServiceUnavailable, "SERVICE_UNAVAILABLE"),
            (CommitOutcomeUnknown, "COMMIT_OUTCOME_UNKNOWN"),
        )
        for error_type, code in cases:
            with self.subTest(error_type=error_type):
                error = error_type()
                self.assertIsInstance(error, BusinessError)
                self.assertNotIsInstance(error, ExpectedBusinessError)
                self.assertEqual(error.code, code)

    def test_unknown_commit_message_requires_verification_before_retrying(self):
        error = CommitOutcomeUnknown()
        self.assertNotIsInstance(error, ServiceUnavailable)
        self.assertEqual(
            error.safe_message,
            "操作结果暂时无法确认，请先查询当前状态，不要重复提交。",
        )

    def test_post_commit_error_describes_confirmed_commit_and_prohibits_retry(self):
        error = PostCommitError()
        self.assertIsInstance(error, BusinessError)
        self.assertNotIsInstance(error, (ExpectedBusinessError, ServiceUnavailable, CommitOutcomeUnknown))
        self.assertEqual(error.code, "POST_COMMIT_ERROR")
        self.assertIn("操作已提交", error.safe_message)
        self.assertIn("不要重复提交", error.safe_message)


class _TransactionTestCase(SimpleTestCase):
    def setUp(self):
        # 运行 Django 的真实 atomic 和 MySQL wrapper，底层驱动及 ORM 查询使用替身。
        settings = connections[DEFAULT_DB_ALIAS].settings_dict
        self.connection = DatabaseWrapper(settings, DEFAULT_DB_ALIAS)
        self.driver = Mock(spec=["autocommit", "close", "commit", "cursor", "rollback"])
        self.connection.connection = self.driver
        self.connection.autocommit = True
        self.connect = self.enterContext(
            patch.object(self.connection, "get_new_connection", side_effect=AssertionError("意外连接数据库"))
        )
        wrappers = {DEFAULT_DB_ALIAS: self.connection}
        self.enterContext(patch("django.db.transaction.connections", wrappers))
        self.enterContext(patch("common.transactions.connections", wrappers))
        self.using = self.enterContext(patch.object(SystemWriteLock.objects, "using"))
        self.locked_query = self.using.return_value.select_for_update.return_value


class BusinessTransactionTests(_TransactionTestCase):
    def test_acquires_global_lock_and_confirms_commit_after_exit(self):
        with business_transaction(lab_ids=(2, 5)) as receipt:
            self.using.assert_called_once_with(DEFAULT_DB_ALIAS)
            self.using.return_value.select_for_update.assert_called_once_with()
            self.locked_query.get.assert_called_once_with(pk=1)
            self.assertTrue(self.connection.in_atomic_block)
            self.assertIsNone(receipt.outcome)
            self.driver.commit.assert_not_called()
        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)
        self.driver.commit.assert_called_once_with()
        self.driver.rollback.assert_not_called()
        self.assertNotIn("commit", vars(self.connection))
        self.assertNotIn("rollback", vars(self.connection))

    def test_missing_lock_fails_closed(self):
        self.locked_query.get.side_effect = SystemWriteLock.DoesNotExist()
        with self.assertRaises(ServiceUnavailable), business_transaction():
            self.fail("缺少锁记录时禁止执行业务")
        self.locked_query.get.assert_called_once_with(pk=1)
        self.locked_query.get_or_create.assert_not_called()
        self.assertEqual(len(self.using.mock_calls), 3)
        self.driver.rollback.assert_called_once_with()
        self.driver.commit.assert_not_called()

    def test_lock_query_database_error_propagates_before_business(self):
        failure = DatabaseError("lock query failed")
        self.locked_query.get.side_effect = failure
        with self.assertRaises(DatabaseError) as caught, business_transaction():
            self.fail("锁查询失败时禁止执行业务")
        self.assertIs(caught.exception, failure)
        self.driver.rollback.assert_called_once_with()
        self.driver.commit.assert_not_called()

    def test_rejects_nested_entry(self):
        with business_transaction() as receipt:
            with self.assertRaises(TransactionManagementError), business_transaction():
                self.fail("禁止嵌套进入公共事务")
        self.locked_query.get.assert_called_once_with(pk=1)
        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)

    def test_rejects_external_atomic(self):
        with transaction.atomic():
            with self.assertRaises(TransactionManagementError), business_transaction():
                self.fail("禁止进入外部事务")
        self.using.assert_not_called()

    def test_rejects_disabled_autocommit(self):
        self.connection.autocommit = False
        with self.assertRaises(TransactionManagementError), business_transaction():
            self.fail("进入前必须启用 autocommit")
        self.using.assert_not_called()
        self.driver.autocommit.assert_not_called()

    def test_rejects_backend_without_mysql_row_locks(self):
        self.connection.vendor = "sqlite"
        with self.assertRaises(NotSupportedError), business_transaction():
            self.fail("禁止使用无锁事务后端")
        self.using.assert_not_called()
        self.driver.autocommit.assert_not_called()

    def test_lock_users_acquires_sorted_unique_rows_on_default_database(self):
        user_model = get_user_model()
        first = user_model(pk=2, is_active=False)
        second = user_model(pk=9)
        with (
            patch("common.transactions.get_user_model", return_value=user_model) as resolve_model,
            patch.object(user_model._base_manager, "using") as using,
            business_transaction() as receipt,
        ):
            locked = using.return_value.select_for_update.return_value
            locked.get.side_effect = (first, second)

            users = lock_users(user_ids=(user_id for user_id in (9, 2, 9)))

            self.locked_query.get.assert_called_once_with(pk=1)
            resolve_model.assert_called_once_with()
            using.assert_called_once_with(DEFAULT_DB_ALIAS)
            using.return_value.select_for_update.assert_called_once_with()
            self.assertEqual(locked.get.call_args_list, [call(pk=2), call(pk=9)])
            self.assertEqual(list(users), [2, 9])
            self.assertIs(users[2], first)
            self.assertIs(users[9], second)
            self.driver.commit.assert_not_called()

        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)

    def test_lock_users_rejects_missing_row_and_rolls_back_on_exit(self):
        user_model = get_user_model()
        with (
            patch.object(user_model._base_manager, "using") as using,
            self.assertRaises(ResourceNotFound) as caught,
            business_transaction() as receipt,
        ):
            locked = using.return_value.select_for_update.return_value
            locked.get.side_effect = (user_model(pk=2), user_model.DoesNotExist())
            lock_users(user_ids=(9, 5, 2))

        self.assertEqual(caught.exception.code, "RESOURCE_NOT_FOUND")
        self.assertEqual(locked.get.call_args_list, [call(pk=2), call(pk=5)])
        self.assertIs(receipt.outcome, TransactionOutcome.ROLLED_BACK)
        self.driver.rollback.assert_called_once_with()
        self.driver.commit.assert_not_called()

    def test_lock_users_validates_all_ids_before_querying(self):
        invalid_ids = (True, False, 0, -1, "2", 2.0, None, [2])
        with patch("common.transactions.get_user_model") as resolve_model, business_transaction():
            for invalid_id in invalid_ids:
                with self.subTest(invalid_id=invalid_id), self.assertRaises(InvalidInput) as caught:
                    lock_users(user_ids=(1, invalid_id))
                self.assertEqual(caught.exception.code, "INVALID_INPUT")
            with self.assertRaises(InvalidInput):
                lock_users(user_ids=None)
            resolve_model.assert_not_called()

    def test_lock_users_returns_empty_without_querying(self):
        with patch("common.transactions.get_user_model") as resolve_model, business_transaction():
            self.assertEqual(lock_users(user_ids=iter(())), {})
            resolve_model.assert_not_called()

    def test_lock_users_requires_public_transaction_even_for_empty_input(self):
        with self.assertRaises(TransactionManagementError):
            lock_users(user_ids=())
        with transaction.atomic(), self.assertRaises(TransactionManagementError):
            lock_users(user_ids=(1,))
        self.driver.cursor.assert_not_called()

    def test_lock_users_rejects_call_before_global_lock_succeeds(self):
        def fail_global_lock(*, pk):
            self.assertTrue(self.connection.in_atomic_block)
            with self.assertRaises(TransactionManagementError):
                lock_users(user_ids=(1,))
            raise SystemWriteLock.DoesNotExist()

        self.locked_query.get.side_effect = fail_global_lock
        with self.assertRaises(ServiceUnavailable), business_transaction():
            self.fail("缺少锁记录时禁止执行业务")

    def test_lock_users_rejects_new_atomic_in_commit_callback(self):
        def callback():
            with transaction.atomic(), self.assertRaises(TransactionManagementError):
                lock_users(user_ids=())

        with business_transaction() as receipt:
            transaction.on_commit(callback)

        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)

    def test_lock_users_rejects_rollback_only_transaction(self):
        with patch("common.transactions.get_user_model") as resolve_model:
            with self.assertRaises(ServiceUnavailable), business_transaction() as receipt:
                transaction.set_rollback(True)
                with self.assertRaises(ServiceUnavailable):
                    lock_users(user_ids=(1,))
            resolve_model.assert_not_called()
        self.assertIs(receipt.outcome, TransactionOutcome.ROLLED_BACK)

    def test_lock_users_propagates_database_error_without_retry(self):
        user_model = get_user_model()
        failure = DatabaseError("user lock query failed")
        with (
            patch.object(user_model._base_manager, "using") as using,
            self.assertRaises(DatabaseError) as caught,
            business_transaction() as receipt,
        ):
            locked = using.return_value.select_for_update.return_value
            locked.get.side_effect = failure
            lock_users(user_ids=(1, 2))

        self.assertIs(caught.exception, failure)
        locked.get.assert_called_once_with(pk=1)
        self.assertIs(receipt.outcome, TransactionOutcome.ROLLED_BACK)
        self.driver.commit.assert_not_called()

    def test_savepoint_requires_public_transaction(self):
        with transaction.atomic():
            with self.assertRaises(TransactionManagementError), business_savepoint():
                self.fail("保存点必须属于公共事务")
        self.driver.cursor.assert_not_called()

    def test_savepoint_rejects_new_atomic_in_commit_callback(self):
        def callback():
            self.driver.commit.assert_called_once_with()
            with transaction.atomic(), self.assertRaises(TransactionManagementError):
                with business_savepoint():
                    pass

        with business_transaction() as receipt:
            transaction.on_commit(callback)

        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)
        self.assertEqual(self.driver.commit.call_count, 2)
        self.driver.cursor.assert_not_called()

    def test_catches_expected_rejection_only_after_savepoint_rollback(self):
        rejection = StateConflict()
        before_savepoint = Mock()
        rejected_branch = Mock()
        after_exit = Mock()
        with business_transaction() as receipt:
            transaction.on_commit(before_savepoint)
            try:
                with business_savepoint():
                    transaction.on_commit(rejected_branch)
                    raise rejection
            except ExpectedBusinessError as error:
                self.assertIs(error, rejection)
                self.assertFalse(transaction.get_rollback())
                queries = self.driver.cursor.return_value.execute.call_args_list
                self.assertEqual(len(queries), 3)
                self.assertTrue(queries[0].args[0].startswith("SAVEPOINT "))
                self.assertTrue(queries[1].args[0].startswith("ROLLBACK TO SAVEPOINT "))
                self.assertTrue(queries[2].args[0].startswith("RELEASE SAVEPOINT "))
                self.assertIsNone(receipt.outcome)
            transaction.on_commit(after_exit)
        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)
        self.driver.commit.assert_called_once_with()
        before_savepoint.assert_called_once_with()
        rejected_branch.assert_not_called()
        after_exit.assert_called_once_with()

    def test_successful_savepoint_does_not_commit_outer_transaction(self):
        with business_transaction() as receipt:
            with business_savepoint():
                pass
            self.assertIsNone(receipt.outcome)
            self.driver.commit.assert_not_called()
        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)

    def test_infrastructure_and_unexpected_exceptions_propagate(self):
        for failure in (ServiceUnavailable(), CommitOutcomeUnknown(), DatabaseError(), RuntimeError()):
            with self.subTest(error=type(failure).__name__):
                with self.assertRaises(type(failure)) as caught:
                    with business_transaction() as receipt:
                        try:
                            with business_savepoint():
                                raise failure
                        except ExpectedBusinessError:
                            self.fail("意外捕获为普通业务拒绝")
                self.assertIs(caught.exception, failure)
                self.assertIs(receipt.outcome, TransactionOutcome.ROLLED_BACK)
        self.assertEqual(self.driver.rollback.call_count, 4)
        self.driver.commit.assert_not_called()

    def test_failure_to_rollback_savepoint_propagates_and_aborts_outer(self):
        execute = self.driver.cursor.return_value.execute
        execute.side_effect = [None, Database.OperationalError("savepoint unavailable")]
        with self.assertRaises(ServiceUnavailable), business_transaction() as receipt:
            try:
                with business_savepoint():
                    raise StateConflict()
            except ExpectedBusinessError:
                self.fail("保存点回滚失败后禁止继续外层业务")
        self.assertIs(receipt.outcome, TransactionOutcome.ROLLED_BACK)
        self.driver.rollback.assert_called_once_with()
        self.driver.commit.assert_not_called()
        self.assertEqual(execute.call_count, 2)

    def test_outer_rollback_only_never_reports_success(self):
        with self.assertRaises(ServiceUnavailable), business_transaction() as receipt:
            transaction.set_rollback(True)
        self.assertIs(receipt.outcome, TransactionOutcome.ROLLED_BACK)
        self.driver.rollback.assert_called_once_with()
        self.driver.commit.assert_not_called()

    def test_rollback_only_refuses_further_savepoints(self):
        with self.assertRaises(ServiceUnavailable), business_transaction() as receipt:
            transaction.set_rollback(True)
            with business_savepoint():
                self.fail("损坏的事务禁止执行保存点业务")
        self.assertIs(receipt.outcome, TransactionOutcome.ROLLED_BACK)
        self.driver.cursor.assert_not_called()
        self.driver.commit.assert_not_called()

    def test_inner_rollback_only_propagates_instead_of_committing_outer(self):
        with self.assertRaises(ServiceUnavailable), business_transaction() as receipt:
            with business_savepoint():
                transaction.set_rollback(True)
        self.assertIs(receipt.outcome, TransactionOutcome.ROLLED_BACK)
        self.driver.rollback.assert_called_once_with()
        self.driver.commit.assert_not_called()

    def test_connection_closed_inside_atomic_does_not_commit(self):
        with self.assertRaises(ServiceUnavailable), business_transaction() as receipt:
            self.connection.close()
        self.assertIs(receipt.outcome, TransactionOutcome.ROLLED_BACK)
        self.assertIsNone(self.connection.connection)
        self.driver.commit.assert_not_called()

    def test_unknown_commit_discards_connection_does_not_retry_and_only_logs_code_and_id(self):
        self.driver.commit.side_effect = Database.OperationalError("driver detail")
        with self.assertLogs("common.transactions", "ERROR") as logs:
            with self.assertRaises(CommitOutcomeUnknown):
                with business_transaction(request_id="req-42") as receipt:
                    self.assertIsNone(receipt.outcome)
        self.assertIs(receipt.outcome, TransactionOutcome.UNKNOWN)
        self.assertEqual(logs.output, ["ERROR:common.transactions:COMMIT_OUTCOME_UNKNOWN request_id=req-42"])
        self.assertIsNone(logs.records[0].exc_info)
        self.driver.commit.assert_called_once_with()
        self.driver.rollback.assert_called_once_with()
        self.driver.close.assert_called_once_with()
        self.locked_query.get.assert_called_once_with(pk=1)
        self.connect.assert_not_called()
        self.assertIsNone(self.connection.connection)
        self.assertNotIn("commit", vars(self.connection))
        self.assertNotIn("rollback", vars(self.connection))

    def test_unknown_commit_omits_unsafe_request_id(self):
        self.driver.commit.side_effect = Database.OperationalError()
        with self.assertLogs("common.transactions", "ERROR") as logs:
            with self.assertRaises(CommitOutcomeUnknown):
                with business_transaction(request_id="req\nunsafe"):
                    pass
        self.assertEqual(logs.output, ["ERROR:common.transactions:COMMIT_OUTCOME_UNKNOWN"])

    def test_interface_error_during_commit_closes_before_autocommit_restore(self):
        self.driver.commit.side_effect = Database.InterfaceError("lost commit response")
        # Django 退出时可能尝试在新连接上恢复 autocommit。仍禁止真实连接。
        self.connect.side_effect = Database.OperationalError("cannot open another connection")
        with self.assertLogs("common.transactions", "ERROR"):
            with self.assertRaises(CommitOutcomeUnknown), business_transaction() as receipt:
                pass
        self.assertIs(receipt.outcome, TransactionOutcome.UNKNOWN)
        self.driver.commit.assert_called_once_with()
        self.driver.autocommit.assert_called_once_with(False)
        self.driver.close.assert_called_once_with()
        self.assertIsNone(self.connection.connection)

    def test_autocommit_restore_failure_after_commit_preserves_commit_evidence(self):
        self.driver.autocommit.side_effect = [None, Database.OperationalError("cleanup error")]
        with self.assertRaises(PostCommitError) as caught, business_transaction() as receipt:
            pass
        self.assertIsInstance(caught.exception.__context__, DatabaseError)
        self.assertTrue(caught.exception.__suppress_context__)
        self._assert_confirmed_commit_without_retry(receipt)
        self.driver.close.assert_called_once_with()
        self.assertIsNone(self.connection.connection)

    def test_autocommit_restore_failure_after_rollback_preserves_rollback_evidence(self):
        self.driver.autocommit.side_effect = [None, Database.OperationalError("cleanup error")]
        with self.assertRaises(DatabaseError), business_transaction() as receipt:
            raise StateConflict()
        self.assertIs(receipt.outcome, TransactionOutcome.ROLLED_BACK)
        self.driver.rollback.assert_called_once_with()
        self.driver.commit.assert_not_called()
        self.driver.close.assert_called_once_with()

    def test_post_commit_callback_cannot_reenter_and_does_not_change_outcome(self):
        original_commit = Mock(wraps=self.connection.commit)
        original_rollback = Mock(wraps=self.connection.rollback)

        def callback():
            self.assertIsNone(receipt.outcome)
            self.assertIs(self.connection.commit, original_commit)
            self.assertIs(self.connection.rollback, original_rollback)
            with business_transaction():
                self.fail("外层退出前禁止重入")

        with (
            patch.object(self.connection, "commit", original_commit),
            patch.object(self.connection, "rollback", original_rollback),
        ):
            with self.assertRaises(PostCommitError) as caught, business_transaction() as receipt:
                transaction.on_commit(callback)
            self.assertIsInstance(caught.exception.__context__, TransactionManagementError)
            self.assertIs(self.connection.commit, original_commit)
            self.assertIs(self.connection.rollback, original_rollback)
        self._assert_confirmed_commit_without_retry(receipt)

    def test_post_commit_callback_service_unavailable_is_wrapped(self):
        failure = ServiceUnavailable()
        error = self._assert_post_commit_callback_error(failure, PostCommitError)
        self.assertIs(error.__context__, failure)

    def test_post_commit_callback_expected_rejection_is_wrapped(self):
        failure = StateConflict()
        error = self._assert_post_commit_callback_error(failure, PostCommitError)
        self.assertIs(error.__context__, failure)

    def test_post_commit_callback_keyboard_interrupt_propagates(self):
        failure = KeyboardInterrupt()
        error = self._assert_post_commit_callback_error(failure, KeyboardInterrupt)
        self.assertIs(error, failure)

    def test_post_commit_callback_system_exit_propagates(self):
        failure = SystemExit(2)
        error = self._assert_post_commit_callback_error(failure, SystemExit)
        self.assertIs(error, failure)

    def _assert_post_commit_callback_error(self, failure, error_type):
        callback = Mock(side_effect=failure)
        with self.assertRaises(error_type) as caught, business_transaction() as receipt:
            transaction.on_commit(callback)
        callback.assert_called_once_with()
        self._assert_confirmed_commit_without_retry(receipt)
        return caught.exception

    def _assert_confirmed_commit_without_retry(self, receipt):
        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)
        self.driver.commit.assert_called_once_with()
        self.driver.rollback.assert_not_called()
        self.locked_query.get.assert_called_once_with(pk=1)
        self.connect.assert_not_called()
        self.assertNotIn("commit", vars(self.connection))
        self.assertNotIn("rollback", vars(self.connection))


class ObservedOuterTransactionTests(_TransactionTestCase):
    def test_commit_publishes_receipt_only_after_callbacks_and_never_requests_global_lock(self):
        with observed_outer_transaction() as receipt:
            self.assertTrue(self.connection.in_atomic_block)
            self.assertIsNone(receipt.outcome)
            self.driver.commit.assert_not_called()
            callback = Mock(side_effect=lambda: self.assertIsNone(receipt.outcome))
            transaction.on_commit(callback)

        callback.assert_called_once_with()
        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)
        self.driver.commit.assert_called_once_with()
        self.driver.rollback.assert_not_called()
        self.using.assert_not_called()

    def test_body_database_error_rolls_back_and_propagates_unchanged(self):
        failure = DatabaseError("body failure")
        with self.assertRaises(DatabaseError) as caught, observed_outer_transaction() as receipt:
            raise failure

        self.assertIs(caught.exception, failure)
        self.assertIs(receipt.outcome, TransactionOutcome.ROLLED_BACK)
        self.driver.rollback.assert_called_once_with()
        self.driver.commit.assert_not_called()

    def test_rollback_only_never_reports_success(self):
        with self.assertRaises(ServiceUnavailable), observed_outer_transaction() as receipt:
            transaction.set_rollback(True)

        self.assertIs(receipt.outcome, TransactionOutcome.ROLLED_BACK)
        self.driver.rollback.assert_called_once_with()
        self.driver.commit.assert_not_called()

    def test_rejects_external_atomic(self):
        with transaction.atomic(), self.assertRaises(TransactionManagementError), observed_outer_transaction():
            self.fail("共享入口不能加入外部事务。")

        self.driver.commit.assert_called_once_with()
        self.using.assert_not_called()

    def test_rejects_disabled_autocommit(self):
        self.connection.autocommit = False
        with self.assertRaises(TransactionManagementError), observed_outer_transaction():
            self.fail("共享入口需要在进入前启用 autocommit。")

        self.driver.autocommit.assert_not_called()
        self.driver.commit.assert_not_called()

    def test_reentry_is_rejected_during_connection_preflight(self):
        def check_autocommit():
            self._assert_managed_entries_rejected()
            return True

        with patch("common.transactions.transaction.get_autocommit", side_effect=check_autocommit):
            with observed_outer_transaction() as receipt:
                pass

        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)
        self.using.assert_not_called()

    def test_autocommit_query_error_discards_connection_and_releases_ownership(self):
        failure = DatabaseError("preflight failure")
        with patch.object(self.connection, "get_autocommit", side_effect=failure):
            with self.assertRaises(DatabaseError) as caught, observed_outer_transaction():
                self.fail("连接检查失败时禁止执行事务体。")

        self.assertIs(caught.exception, failure)
        self.driver.close.assert_called_once_with()
        self.assertIsNone(self.connection.connection)
        self.driver.commit.assert_not_called()
        self.driver.rollback.assert_not_called()
        self.connection.connection = self.driver
        with observed_outer_transaction() as receipt:
            pass
        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)

    def test_both_managed_entries_reject_reentry_from_either_body_or_callback(self):
        for outer in (observed_outer_transaction, business_transaction):
            with self.subTest(outer=outer.__name__):
                callback = Mock(side_effect=lambda: Context().run(self._assert_managed_entries_rejected))
                with outer() as receipt:
                    self._assert_managed_entries_rejected()
                    transaction.on_commit(callback)
                callback.assert_called_once_with()
                self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)

        self.driver.rollback.assert_not_called()
        self.assertEqual(self.driver.commit.call_count, 2)
        self.locked_query.get.assert_called_once_with(pk=1)

    def test_direct_entry_never_grants_business_permissions(self):
        with observed_outer_transaction() as receipt:
            self._assert_business_helpers_rejected()

        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)
        self.using.assert_not_called()

    def test_business_permissions_are_revoked_even_in_copied_context_during_callback(self):
        def callback():
            self.assertIsNone(receipt.outcome)
            with transaction.atomic():
                business_context.run(self._assert_business_helpers_rejected)

        with business_transaction() as receipt:
            business_context = copy_context()
            self.assertEqual(business_context.run(lock_users, user_ids=()), {})
            transaction.on_commit(callback)

        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)
        self.assertEqual(self.driver.commit.call_count, 2)

    def test_unknown_commit_logs_only_safe_metadata_and_discards_connection(self):
        self.driver.commit.side_effect = Database.OperationalError("driver detail")
        for request_id, log_message in (
            ("req-42", "COMMIT_OUTCOME_UNKNOWN request_id=req-42"),
            ("req\nunsafe", "COMMIT_OUTCOME_UNKNOWN"),
        ):
            with self.subTest(request_id=request_id):
                self.connection.connection = self.driver
                self.driver.reset_mock()
                with self.assertLogs("common.transactions", "ERROR") as logs:
                    with self.assertRaises(CommitOutcomeUnknown), observed_outer_transaction(
                        request_id=request_id
                    ) as receipt:
                        pass

                self.assertIs(receipt.outcome, TransactionOutcome.UNKNOWN)
                self.assertEqual(logs.output, [f"ERROR:common.transactions:{log_message}"])
                self.assertIsNone(logs.records[0].exc_info)
                self.driver.commit.assert_called_once_with()
                self.driver.rollback.assert_called_once_with()
                self.driver.close.assert_called_once_with()
                self.assertIsNone(self.connection.connection)
                self.assertNotIn("commit", vars(self.connection))
                self.assertNotIn("rollback", vars(self.connection))

        self.connect.assert_not_called()
        self.using.assert_not_called()

    def test_connection_closed_in_body_does_not_commit(self):
        with self.assertRaises(ServiceUnavailable), observed_outer_transaction() as receipt:
            self.connection.close()

        self.assertIs(receipt.outcome, TransactionOutcome.ROLLED_BACK)
        self.assertIsNone(self.connection.connection)
        self.driver.commit.assert_not_called()
        self.assertNotIn("commit", vars(self.connection))
        self.assertNotIn("rollback", vars(self.connection))

    def test_autocommit_restore_failure_after_commit_reports_post_commit_error(self):
        self.driver.autocommit.side_effect = [None, Database.OperationalError("cleanup error")]
        with self.assertRaises(PostCommitError), observed_outer_transaction() as receipt:
            pass

        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)
        self.driver.commit.assert_called_once_with()
        self.driver.rollback.assert_not_called()
        self.driver.close.assert_called_once_with()
        self.assertIsNone(self.connection.connection)

    def test_autocommit_restore_failure_after_rollback_preserves_rollback(self):
        self.driver.autocommit.side_effect = [None, Database.OperationalError("cleanup error")]
        with self.assertRaises(DatabaseError), observed_outer_transaction() as receipt:
            raise StateConflict()

        self.assertIs(receipt.outcome, TransactionOutcome.ROLLED_BACK)
        self.driver.commit.assert_not_called()
        self.driver.rollback.assert_called_once_with()
        self.driver.close.assert_called_once_with()
        self.assertIsNone(self.connection.connection)

    def test_callback_business_error_does_not_become_transaction_failure(self):
        failure = ServiceUnavailable()
        callback = Mock(side_effect=failure)
        with self.assertRaises(PostCommitError) as caught, observed_outer_transaction() as receipt:
            transaction.on_commit(callback)

        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)
        self.assertIs(caught.exception.__context__, failure)
        callback.assert_called_once_with()
        self.driver.commit.assert_called_once_with()
        self.driver.rollback.assert_not_called()

    def test_callback_new_atomic_commit_failure_does_not_change_original_receipt(self):
        self.driver.commit.side_effect = [None, Database.OperationalError("callback commit error")]

        def callback():
            self.assertIsNone(receipt.outcome)
            self.assertNotIn("commit", vars(self.connection))
            self.assertNotIn("rollback", vars(self.connection))
            with transaction.atomic():
                self._assert_business_helpers_rejected()

        with self.assertRaises(PostCommitError) as caught, observed_outer_transaction() as receipt:
            transaction.on_commit(callback)

        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)
        self.assertIsInstance(caught.exception.__context__, DatabaseError)
        self.assertEqual(self.driver.commit.call_count, 2)
        self.driver.rollback.assert_called_once_with()

    def _assert_managed_entries_rejected(self):
        for entry in (observed_outer_transaction, business_transaction):
            with self.subTest(entry=entry.__name__):
                with self.assertRaises(TransactionManagementError), entry():
                    self.fail("外层退出前禁止重入。")

    def _assert_business_helpers_rejected(self):
        with self.assertRaises(TransactionManagementError):
            lock_users(user_ids=())
        with self.assertRaises(TransactionManagementError), business_savepoint():
            self.fail("必须持有当前事务的全局锁才可进入业务保存点。")

    def test_unknown_commit_survives_logging_handler_errors(self):
        self.driver.commit.side_effect = Database.OperationalError("driver detail")
        logger = logging.getLogger("common.transactions")
        handler = logging.Handler()
        for failure in (RuntimeError("logging failed"), OperationalError("logging backend unavailable")):
            with self.subTest(error=type(failure)):
                self.connection.connection = self.driver
                self.driver.reset_mock()
                with patch.object(logger, "handlers", [handler]), patch.object(
                    handler, "emit", side_effect=failure
                ) as emit:
                    with self.assertRaises(CommitOutcomeUnknown) as caught, observed_outer_transaction(
                        request_id="req-42"
                    ) as receipt:
                        pass

                self.assertIs(receipt.outcome, TransactionOutcome.UNKNOWN)
                self.assertNotIsInstance(caught.exception, (DatabaseError, ServiceUnavailable))
                emit.assert_called_once()
                record = emit.call_args.args[0]
                self.assertEqual(record.getMessage(), "COMMIT_OUTCOME_UNKNOWN request_id=req-42")
                self.assertIsNone(record.exc_info)
                self.driver.commit.assert_called_once_with()
                self.driver.rollback.assert_called_once_with()
                self.driver.close.assert_called_once_with()
                self.assertIsNone(self.connection.connection)
        self.connect.assert_not_called()

    def test_unknown_commit_does_not_suppress_logging_interrupt(self):
        self.driver.commit.side_effect = Database.OperationalError()
        logger = logging.getLogger("common.transactions")
        handler = logging.Handler()
        interrupt = KeyboardInterrupt()
        with patch.object(logger, "handlers", [handler]), patch.object(handler, "emit", side_effect=interrupt):
            with self.assertRaises(KeyboardInterrupt) as caught, observed_outer_transaction() as receipt:
                pass

        self.assertIs(caught.exception, interrupt)
        self.assertIs(receipt.outcome, TransactionOutcome.UNKNOWN)
        self.driver.commit.assert_called_once_with()
        self.driver.close.assert_called_once_with()
        self.assertIsNone(self.connection.connection)

    def test_robust_callback_error_caught_by_django_leaves_normal_commit(self):
        def optional_callback():
            raise RuntimeError("synthetic callback failure")

        next_callback = Mock()
        with self.assertLogs("django.db.backends.base", "ERROR") as logs:
            with observed_outer_transaction() as receipt:
                transaction.on_commit(optional_callback, robust=True)
                transaction.on_commit(next_callback)

        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)
        next_callback.assert_called_once_with()
        self.assertEqual(len(logs.records), 1)
        self.assertIs(logs.records[0].exc_info[0], RuntimeError)
        self.driver.commit.assert_called_once_with()
        self.driver.rollback.assert_not_called()
        self.assertIs(self.connection.connection, self.driver)


class TransactionReconnectTests(_TransactionTestCase):
    def setUp(self):
        super().setUp()
        # 此 wrapper 是独立替身，default 仍由基类的连接映射指向它。
        self.connection.alias = NO_DB_ALIAS
        self.new_driver = Mock(spec=["autocommit", "close", "commit", "cursor", "rollback"])
        self.connect.side_effect = [self.new_driver]
        self.initialize_sql = self.enterContext(patch.object(self.connection, "init_connection_state"))

    def test_interface_error_then_new_connection_commit_keeps_unknown(self):
        self._commit_on_reconnect()
        self.driver.commit.side_effect = Database.InterfaceError("original commit response lost")

        with self.assertLogs("common.transactions", "ERROR"), self.assertRaises(
            CommitOutcomeUnknown
        ), observed_outer_transaction() as receipt:
            pass

        self.assertIs(receipt.outcome, TransactionOutcome.UNKNOWN)
        self.driver.commit.assert_called_once_with()
        self.driver.rollback.assert_not_called()
        self._assert_reconnected_commit()
        self.new_driver.close.assert_called_once_with()
        self.assertIsNone(self.connection.connection)

    def test_failed_commit_and_rollback_then_new_connection_commit_keeps_unknown(self):
        self._commit_on_reconnect()
        self.driver.commit.side_effect = Database.OperationalError("original commit failed")
        self.driver.rollback.side_effect = Database.OperationalError("original rollback failed")

        with self.assertLogs("common.transactions", "ERROR"), self.assertRaises(
            CommitOutcomeUnknown
        ), observed_outer_transaction() as receipt:
            pass

        self.assertIs(receipt.outcome, TransactionOutcome.UNKNOWN)
        self.driver.commit.assert_called_once_with()
        self.driver.rollback.assert_called_once_with()
        self._assert_reconnected_commit()
        self.new_driver.close.assert_called_once_with()
        self.assertIsNone(self.connection.connection)

    def test_body_rejection_and_failed_rollback_then_new_connection_commit_keeps_rolled_back(self):
        self._commit_on_reconnect()
        self.driver.rollback.side_effect = Database.OperationalError("original rollback failed")
        rejection = StateConflict()

        with self.assertRaises(StateConflict) as caught, observed_outer_transaction() as receipt:
            raise rejection

        self.assertIs(caught.exception, rejection)
        self.assertIs(receipt.outcome, TransactionOutcome.ROLLED_BACK)
        self.driver.commit.assert_not_called()
        self.driver.rollback.assert_called_once_with()
        self._assert_reconnected_commit()
        self.new_driver.close.assert_not_called()
        self.assertIs(self.connection.connection, self.new_driver)

    def test_signal_failure_discards_partial_connection_and_reinitializes_on_next_entry(self):
        failure = RuntimeError("connection initialization receiver failed")
        self.connection.connection = None
        self.connect.side_effect = [self.driver, self.new_driver]
        self.driver.close.side_effect = Database.OperationalError("connection cleanup failed")
        initialized = []

        def receiver(sender, connection, **kwargs):
            initialized.append(connection.connection)
            if connection.connection is self.driver:
                raise failure

        self._listen_for_connection(receiver)
        with self.assertRaises(RuntimeError) as caught, observed_outer_transaction():
            self.fail("初始化失败时禁止执行事务体。")

        self.assertIs(caught.exception, failure)
        self.assertEqual(initialized, [self.driver])
        self.driver.close.assert_called_once_with()
        self.driver.commit.assert_not_called()
        self.driver.rollback.assert_not_called()
        self.assertIsNone(self.connection.connection)

        with observed_outer_transaction() as receipt:
            self.assertIs(self.connection.connection, self.new_driver)

        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)
        self.assertEqual(initialized, [self.driver, self.new_driver])
        self.assertEqual(self.connect.call_count, 2)
        self.assertEqual(self.initialize_sql.call_count, 2)
        self.new_driver.commit.assert_called_once_with()
        self.new_driver.close.assert_not_called()

    def _listen_for_connection(self, receiver):
        connection_created.connect(receiver, sender=DatabaseWrapper)
        self.addCleanup(connection_created.disconnect, receiver, sender=DatabaseWrapper)

    def _commit_on_reconnect(self):
        self.original_commit = Mock(wraps=self.connection.commit)
        self.original_rollback = Mock(wraps=self.connection.rollback)
        self.enterContext(patch.object(self.connection, "commit", self.original_commit))
        self.enterContext(patch.object(self.connection, "rollback", self.original_rollback))

        def receiver(sender, connection, **kwargs):
            self.assertIs(connection, self.connection)
            self.assertIs(connection.connection, self.new_driver)
            self.methods_on_reconnect = (connection.commit, connection.rollback)
            with transaction.atomic():
                pass

        self._listen_for_connection(receiver)

    def _assert_reconnected_commit(self):
        self.connect.assert_called_once()
        self.initialize_sql.assert_called_once_with()
        self.driver.close.assert_called_once_with()
        self.driver.autocommit.assert_called_once_with(False)
        self.new_driver.commit.assert_called_once_with()
        self.new_driver.rollback.assert_not_called()
        self.assertTrue(self.connection.autocommit)
        self.assertFalse(self.connection.in_atomic_block)
        self.assertEqual(self.methods_on_reconnect, (self.original_commit, self.original_rollback))
        self.assertIs(self.connection.commit, self.original_commit)
        self.assertIs(self.connection.rollback, self.original_rollback)
