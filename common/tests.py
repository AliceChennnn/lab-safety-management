from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock

from django.db import models
from django.test import SimpleTestCase

from common.exceptions import (
    AccessDenied,
    AuthRequired,
    BusinessError,
    CommitOutcomeUnknown,
    ExpectedBusinessError,
    InvalidInput,
    ResourceConflict,
    ResourceNotFound,
    ServiceUnavailable,
    StateConflict,
)
from common.models import SystemWriteLock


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
