from unittest import SkipTest

from django.db import DEFAULT_DB_ALIAS, connection
from django.test import TransactionTestCase

from common.models import SystemWriteLock


class MySQLTransactionTestCase(TransactionTestCase):
    """使用 Django 测试库和真实 MySQL 事务，不初始化业务数据。"""

    @classmethod
    def setUpClass(cls):
        if connection.vendor != "mysql" or connection.mysql_is_mariadb:
            raise SkipTest("本组测试需要真实 MySQL/InnoDB。")
        super().setUpClass()

    def assert_innodb_tables(self, *models):
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT TABLE_NAME, ENGINE FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_TYPE = 'BASE TABLE'"
            )
            engines = dict(cursor.fetchall())
        tables = [model._meta.db_table for model in models]
        self.assertEqual(
            {table: engines.get(table) for table in tables},
            {table: "InnoDB" for table in tables},
        )


class BusinessMySQLTestCase(MySQLTransactionTestCase):
    """为每个需要公共业务事务的测试初始化全局锁。"""

    def setUp(self):
        super().setUp()
        self.assert_innodb_tables(SystemWriteLock)
        # TransactionTestCase 的 flush 会清空数据迁移播种的记录。
        SystemWriteLock.objects.using(DEFAULT_DB_ALIAS).get_or_create(pk=1)
