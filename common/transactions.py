from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Iterator
from contextlib import ExitStack, contextmanager, suppress
from contextvars import ContextVar
from enum import Enum
from typing import TYPE_CHECKING

from django.contrib.auth import get_user_model
from django.db import (
    DEFAULT_DB_ALIAS,
    DatabaseError,
    Error,
    NotSupportedError,
    connections,
    transaction,
)
from django.db.transaction import TransactionManagementError

from common.exceptions import (
    CommitOutcomeUnknown,
    ExpectedBusinessError,
    InvalidInput,
    PostCommitError,
    ResourceNotFound,
    ServiceUnavailable,
)
from common.models import SystemWriteLock

if TYPE_CHECKING:
    from django.db.backends.base.base import BaseDatabaseWrapper

    from accounts.models import User


class _BusinessTransactionState:
    locked_connection: BaseDatabaseWrapper | None = None


logger = logging.getLogger(__name__)
_active: ContextVar[_BusinessTransactionState | None] = ContextVar(
    "business_transaction_active", default=None
)
_request_id_pattern = re.compile(r"[A-Za-z0-9_-]{1,64}")


class TransactionOutcome(Enum):
    COMMITTED = "COMMITTED"
    ROLLED_BACK = "ROLLED_BACK"
    UNKNOWN = "UNKNOWN"


class TransactionReceipt:
    """本次外层事务的结果。在事务入口退出前，outcome 始终为 None。"""

    _outcome: TransactionOutcome | None = None

    @property
    def outcome(self) -> TransactionOutcome | None:
        return self._outcome


def _discard_connection(connection):
    # Django 在 finally 中解除连接引用，关闭异常不能覆盖原事务结果。
    with suppress(Exception):
        connection.close()


def _observe_atomic_exit(connection, stack, record_commit):
    """仅在外层 atomic 退出时观察当前连接的方法。

    依赖 Django 5.2.20 的退出顺序：atomic 通过同一连接实例调用 commit()
    或 rollback()，随后恢复 autocommit，成功提交时再运行 on_commit 回调。
    Django 升级时须复核该顺序及对应测试。
    """
    commit = connection.commit
    rollback = connection.rollback

    def observe_commit():
        if connection.connection is None:
            raise ServiceUnavailable()
        record_commit(TransactionOutcome.UNKNOWN)
        try:
            commit()
        except DatabaseError:
            # atomic 会先尝试回滚。该回滚无法证明此前的 COMMIT 未生效。
            raise
        except BaseException:
            # 对 atomic 不会处理的异常，避免恢复 autocommit 时隐式提交。
            _discard_connection(connection)
            raise
        record_commit(TransactionOutcome.COMMITTED)
        # 恢复 autocommit 后可能运行回调。回调中的事务不属于本次观察。
        stack.close()

    def guard_rollback():
        try:
            rollback()
        except Error:
            # atomic 会关闭回滚失败的连接。
            raise
        except BaseException:
            _discard_connection(connection)
            raise

    for name, observer in (("commit", observe_commit), ("rollback", guard_rollback)):
        if name in vars(connection):
            stack.callback(setattr, connection, name, vars(connection)[name])
        else:
            stack.callback(vars(connection).pop, name, None)
        setattr(connection, name, observer)


def _log_unknown(request_id):
    if isinstance(request_id, str) and _request_id_pattern.fullmatch(request_id):
        logger.error("COMMIT_OUTCOME_UNKNOWN request_id=%s", request_id)
    else:
        logger.error("COMMIT_OUTCOME_UNKNOWN")


@contextmanager
def business_transaction(
    *, lab_ids: Iterable[int] = (), request_id: str | None = None
) -> Iterator[TransactionReceipt]:
    """仅支持同步 Django/MySQL，持有默认库的全局写锁。

    lab_ids 预留，request_id 由可信入口提供。在 with 退出后读取事务回执。
    提交结果不确定时抛出 CommitOutcomeUnknown。确认提交后的普通异常
    抛出 PostCommitError，调用方按已提交处理，不记录业务失败或回滚审计。
    进入 with 失败且未取得回执时，本次未提交业务写入。
    必要业务通知和成功审计须在事务内完成，禁止委托给 on_commit。
    """
    connection = connections[DEFAULT_DB_ALIAS]
    if _active.get() or connection.in_atomic_block:
        raise TransactionManagementError("业务事务必须拥有最外层事务。")
    if connection.vendor != "mysql" or not connection.features.has_select_for_update:
        raise NotSupportedError("业务事务需要支持行锁的 MySQL 连接。")
    try:
        autocommit = transaction.get_autocommit()
    except Error:
        _discard_connection(connection)
        raise
    if not autocommit:
        raise TransactionManagementError("进入业务事务前必须启用 autocommit。")

    receipt = TransactionReceipt()
    outcome = TransactionOutcome.ROLLED_BACK
    body_error = None

    def record_commit(value):
        nonlocal outcome
        outcome = value

    state = _BusinessTransactionState()
    token = _active.set(state)
    try:
        with ExitStack() as atomic_exit, transaction.atomic(durable=True):
            try:
                try:
                    locked_rows = SystemWriteLock.objects.using(DEFAULT_DB_ALIAS)
                    locked_rows.select_for_update().get(pk=1)
                except SystemWriteLock.DoesNotExist:
                    raise ServiceUnavailable() from None
                state.locked_connection = connection
                yield receipt
                if transaction.get_rollback():
                    raise ServiceUnavailable()
            except BaseException as error:
                body_error = error
                raise
            finally:
                state.locked_connection = None
                _observe_atomic_exit(connection, atomic_exit, record_commit)
        if outcome is TransactionOutcome.ROLLED_BACK:
            raise ServiceUnavailable()
    except BaseException as error:
        if outcome is TransactionOutcome.UNKNOWN:
            _discard_connection(connection)
            _log_unknown(request_id)
            raise CommitOutcomeUnknown() from None
        if error is not body_error:
            _discard_connection(connection)
        if outcome is TransactionOutcome.COMMITTED and isinstance(error, Exception):
            raise PostCommitError() from None
        raise
    finally:
        receipt._outcome = outcome
        _active.reset(token)


def _require_locked_business_transaction(*, error_message: str) -> None:
    connection = connections[DEFAULT_DB_ALIAS]
    state = _active.get()
    if state is None or state.locked_connection is not connection or not connection.in_atomic_block:
        raise TransactionManagementError(error_message)
    if transaction.get_rollback():
        raise ServiceUnavailable()


def lock_users(*, user_ids: Iterable[int]) -> dict[int, User]:
    """在公共写锁内取得本次操作所需的全部账号行锁，调用方另行认证和授权。"""
    _require_locked_business_transaction(error_message="账号行锁必须位于已取得全局锁的公共业务事务内。")

    try:
        requested_ids = iter(user_ids)
    except TypeError:
        raise InvalidInput() from None

    ids = set()
    for user_id in requested_ids:
        if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id <= 0:
            raise InvalidInput()
        ids.add(user_id)
    if not ids:
        return {}

    user_model = get_user_model()
    locked_rows = user_model._base_manager.using(DEFAULT_DB_ALIAS).select_for_update()
    try:
        # 逐行查询使加锁顺序由主键顺序决定，不依赖批量查询的执行计划。
        return {user_id: locked_rows.get(pk=user_id) for user_id in sorted(ids)}
    except user_model.DoesNotExist:
        raise ResourceNotFound() from None


@contextmanager
def business_savepoint() -> Iterator[None]:
    """在业务事务内使用 Django 保存点。调用方在 with 外捕获预期拒绝。"""
    _require_locked_business_transaction(error_message="业务保存点必须位于公共业务事务内。")
    try:
        with transaction.atomic():
            yield
            if transaction.get_rollback():
                raise ServiceUnavailable()
    except ExpectedBusinessError:
        if transaction.get_rollback():
            raise ServiceUnavailable() from None
        raise
