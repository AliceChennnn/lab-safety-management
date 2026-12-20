from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Iterator
from contextlib import ExitStack, contextmanager, suppress
from contextvars import ContextVar
from enum import Enum
from threading import local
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
# 同步事务占用整个线程的默认连接，回调切换 Context 也不能重入。
_outer_transaction_owner = local()
_locked_business: ContextVar[_BusinessTransactionState | None] = ContextVar(
    "locked_business_transaction", default=None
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


def attach_rollback_receipt(error, *, receipt, request_id):
    """Preserve the workflow's exception type while carrying a verified rollback to its caller."""
    if receipt is not None and receipt.outcome is TransactionOutcome.ROLLED_BACK:
        error.rolled_back_request_id = request_id


def _discard_connection(connection):
    # Django 在 finally 中解除连接引用，关闭异常不能覆盖原事务结果。
    with suppress(Exception):
        connection.close()


def _observe_atomic_exit(connection, original_driver, stack, record_commit):
    """仅观察本次外层 atomic 在原物理连接上的提交。

    依赖 Django 5.2.20 的退出顺序：atomic 通过同一连接实例调用 commit()
    或 rollback()，随后恢复 autocommit，期间可能重连或执行 on_commit 回调。
    Django 升级时须复核该顺序及对应测试。
    """
    commit = connection.commit
    rollback = connection.rollback

    def observe_commit():
        driver = connection.connection
        if driver is None or driver is not original_driver:
            stack.close()
            if driver is None:
                raise ServiceUnavailable()
            return commit()
        record_commit(TransactionOutcome.UNKNOWN)
        try:
            commit()
        except DatabaseError:
            # atomic 会先尝试回滚。该回滚无法证明此前的 COMMIT 未生效。
            raise
        except BaseException:
            # 对 atomic 不会处理的异常，避免恢复 autocommit 时隐式提交。
            stack.close()
            _discard_connection(connection)
            raise
        record_commit(TransactionOutcome.COMMITTED)
        # 恢复 autocommit 后可能运行回调。回调中的事务不属于本次观察。
        stack.close()

    def guard_rollback():
        # 回滚后 Django 可能在恢复 autocommit 时重连。此时原结果已定。
        stack.close()
        if connection.connection is not original_driver:
            return rollback()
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
    # 尽力记录，普通日志异常不能替换事务结果。
    with suppress(Exception):
        if isinstance(request_id, str) and _request_id_pattern.fullmatch(request_id):
            logger.error("COMMIT_OUTCOME_UNKNOWN request_id=%s", request_id)
        else:
            logger.error("COMMIT_OUTCOME_UNKNOWN")


@contextmanager
def observed_outer_transaction(
    *, request_id: str | None = None
) -> Iterator[TransactionReceipt]:
    """观察默认库的最外层事务，适用于同步 Django/MySQL 调用。

    调用方负责自身需要的行锁。本入口不获取全局锁或授予业务辅助函数权限。
    request_id 由可信入口提供。在 with 退出后读取事务回执。
    提交结果不确定时抛出 CommitOutcomeUnknown。确认提交后从 Django
    退出流程传播的普通异常抛出 PostCommitError，调用方按已提交处理。
    进入 with 失败且未取得回执时，本次未提交业务写入。
    必要写入须在事务内完成。on_commit 回调及其异常不得携带敏感数据。
    """
    connection = connections[DEFAULT_DB_ALIAS]
    if getattr(_outer_transaction_owner, "active", False) or connection.in_atomic_block:
        raise TransactionManagementError("事务入口必须拥有最外层事务。")

    receipt = TransactionReceipt()
    outcome = TransactionOutcome.ROLLED_BACK
    body_error = None

    def record_commit(value):
        nonlocal outcome
        outcome = value

    _outer_transaction_owner.active = True
    try:
        if connection.vendor != "mysql" or not connection.features.has_select_for_update:
            raise NotSupportedError("事务入口需要支持行锁的 MySQL 连接。")
        try:
            autocommit = transaction.get_autocommit()
        except BaseException:
            # 初始化可能已挂接驱动连接，随后才在连接信号或初始化步骤中失败。
            _discard_connection(connection)
            raise
        if not autocommit:
            raise TransactionManagementError("进入事务前必须启用 autocommit。")

        try:
            with ExitStack() as atomic_exit, transaction.atomic(durable=True):
                original_driver = connection.connection
                try:
                    yield receipt
                    if transaction.get_rollback():
                        raise ServiceUnavailable()
                except BaseException as error:
                    body_error = error
                    raise
                finally:
                    _observe_atomic_exit(connection, original_driver, atomic_exit, record_commit)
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
        del _outer_transaction_owner.active


@contextmanager
def business_transaction(
    *, lab_ids: Iterable[int] = (), request_id: str | None = None
) -> Iterator[TransactionReceipt]:
    """在默认库的最外层事务持有全局写锁。

    lab_ids 预留。回执和异常语义同 observed_outer_transaction。
    必要业务通知和成功审计须在事务内完成，禁止委托给 on_commit。
    """
    with observed_outer_transaction(request_id=request_id) as receipt:
        connection = connections[DEFAULT_DB_ALIAS]
        try:
            locked_rows = SystemWriteLock.objects.using(DEFAULT_DB_ALIAS)
            locked_rows.select_for_update().get(pk=1)
        except SystemWriteLock.DoesNotExist:
            raise ServiceUnavailable() from None
        state = _BusinessTransactionState()
        state.locked_connection = connection
        token = _locked_business.set(state)
        try:
            yield receipt
        finally:
            # 已复制的 Context 也持有该状态对象，先撤销权限再重置当前绑定。
            state.locked_connection = None
            _locked_business.reset(token)


def _require_locked_business_transaction(*, error_message: str) -> None:
    connection = connections[DEFAULT_DB_ALIAS]
    state = _locked_business.get()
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
