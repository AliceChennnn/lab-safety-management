from unittest.mock import Mock, patch

from django.db import DEFAULT_DB_ALIAS, OperationalError, connections, transaction
from django.db.backends.mysql.base import Database, DatabaseWrapper
from django.db.transaction import TransactionManagementError
from django.test import SimpleTestCase

from accounts.services import _account_transaction, register_business
from common.exceptions import CommitOutcomeUnknown, PostCommitError, ServiceUnavailable
from common.models import SystemWriteLock
from common.transactions import TransactionOutcome


class AccountOutcomeTests(SimpleTestCase):
    def setUp(self):
        self.wrapper = DatabaseWrapper(connections[DEFAULT_DB_ALIAS].settings_dict, DEFAULT_DB_ALIAS)
        self.driver = Mock(spec=["autocommit", "close", "commit", "rollback", "cursor"])
        self.wrapper.connection = self.driver
        self.wrapper.autocommit = True
        self.enterContext(patch("django.db.transaction.connections", {DEFAULT_DB_ALIAS: self.wrapper}))
        self.enterContext(patch("common.transactions.connections", {DEFAULT_DB_ALIAS: self.wrapper}))
        self.enterContext(patch("accounts.services.connection", self.wrapper))
        self.connect = self.enterContext(patch.object(
            self.wrapper, "get_new_connection", side_effect=Database.OperationalError("test reconnect"),
        ))
        self.global_lock = self.enterContext(patch.object(SystemWriteLock.objects, "using",
                                                        side_effect=AssertionError("AUTH acquired global lock")))

    def test_committed_receipt_without_global_lock(self):
        with _account_transaction("req-1") as receipt:
            self.assertIsNone(receipt.outcome)
        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)
        self.global_lock.assert_not_called()

    def test_confirmed_commit_then_autocommit_failure_is_post_commit(self):
        self.driver.autocommit.side_effect = [None, Database.OperationalError("cleanup")]
        with self.assertRaises(PostCommitError), _account_transaction("req-1") as receipt:
            pass
        self.assertIs(receipt.outcome, TransactionOutcome.COMMITTED)
        self.driver.commit.assert_called_once()

    def test_commit_interface_error_does_not_restore_original_connection(self):
        self.driver.commit.side_effect = Database.InterfaceError("lost acknowledgement")
        with self.assertLogs("common.transactions", "ERROR"):
            with self.assertRaises(CommitOutcomeUnknown), _account_transaction("req-1") as receipt:
                pass
        self.assertIs(receipt.outcome, TransactionOutcome.UNKNOWN)
        self.driver.autocommit.assert_called_once_with(False)

    def test_confirmed_rollback_maps_database_error(self):
        with self.assertRaises(ServiceUnavailable), _account_transaction("req-1") as receipt:
            raise OperationalError("query failed")
        self.assertIs(receipt.outcome, TransactionOutcome.ROLLED_BACK)
        self.driver.commit.assert_not_called()

    def test_nested_entry_preserves_transaction_management_error(self):
        with _account_transaction("req-1"):
            with self.assertRaises(TransactionManagementError):
                with _account_transaction("req-2"):
                    self.fail("Nested account entry was allowed")

    def test_successful_registration_callback_failure_never_adds_failed_audit(self):
        def create(**kwargs):
            with _account_transaction("req-1"):
                transaction.on_commit(Mock(side_effect=ServiceUnavailable()))

        with patch("accounts.services._create_account", side_effect=create), patch(
            "accounts.services._record_account_failure"
        ) as failure:
            with self.assertRaises(PostCommitError):
                register_business(username="sample", password="Sample-Example31!", request_ctx=Mock())
        failure.assert_not_called()
