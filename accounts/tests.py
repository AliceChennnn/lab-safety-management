from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import identify_hasher
from django.core.exceptions import ValidationError
from django.db import models
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.operations.models import CreateModel
from django.test import SimpleTestCase
from django.utils import timezone


class UserModelTests(SimpleTestCase):
    def test_auth_resolves_custom_user(self):
        self.assertEqual(get_user_model()._meta.label, "accounts.User")

    def test_new_user_has_business_defaults(self):
        user = get_user_model()(username="member")
        self.assertEqual(user.account_type, "BUSINESS")
        self.assertTrue(user.is_active)
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)
        self.assertEqual(user.failed_login_count, 0)
        self.assertIsNone(user.locked_until)
        self.assertEqual(user.session_version, 1)
        self.assertIsNone(user.last_login)
        self.assertTrue(timezone.is_aware(user.date_joined))

    def test_admin_type_does_not_grant_framework_privileges(self):
        user = get_user_model()(username="administrator", account_type="ADMIN")
        user.full_clean(exclude=["password"], validate_unique=False)
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)

    def test_invalid_account_type_is_rejected(self):
        field = get_user_model()._meta.get_field("account_type")
        for value in ("LEADER", "", "business"):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                field.clean(value, None)

    def test_counter_fields_reject_negative_values(self):
        for name in ("failed_login_count", "session_version"):
            field = get_user_model()._meta.get_field(name)
            with self.subTest(field=name), self.assertRaises(ValidationError):
                field.clean(-1, None)

    def test_fields_follow_data_dictionary(self):
        user_model = get_user_model()
        self.assertIsInstance(user_model._meta.pk, models.BigAutoField)
        username = user_model._meta.get_field("username")
        self.assertTrue(username.unique)
        self.assertEqual(username.max_length, 150)
        self.assertEqual(user_model._meta.get_field("password").max_length, 128)
        self.assertEqual(user_model._meta.get_field("account_type").max_length, 16)
        self.assertIsInstance(
            user_model._meta.get_field("failed_login_count"), models.PositiveIntegerField
        )
        self.assertIsInstance(
            user_model._meta.get_field("session_version"), models.PositiveBigIntegerField
        )
        locked_until = user_model._meta.get_field("locked_until")
        self.assertTrue(locked_until.null)
        self.assertTrue(locked_until.blank)

    def test_username_length_and_required_value_are_validated(self):
        field = get_user_model()._meta.get_field("username")
        self.assertEqual(field.clean("a" * 150, None), "a" * 150)
        for value in ("a" * 151, ""):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                field.clean(value, None)

    def test_password_uses_django_hashing(self):
        user = get_user_model()(username="member")
        password = "example-test-password-123"
        user.set_password(password)
        self.assertNotEqual(user.password, password)
        self.assertEqual(identify_hasher(user.password).algorithm, "pbkdf2_sha256")
        self.assertTrue(user.check_password(password))
        self.assertFalse(user.check_password("incorrect-password"))

    def test_unusable_password_cannot_authenticate(self):
        user = get_user_model()(username="member")
        user.set_unusable_password()
        self.assertFalse(user.has_usable_password())
        self.assertFalse(user.check_password("example-test-password-123"))


class UserMigrationTests(SimpleTestCase):
    def test_user_is_created_in_initial_migration(self):
        loader = MigrationLoader(None)
        migration = loader.get_migration("accounts", "0001_initial")
        self.assertTrue(migration.initial)
        self.assertEqual(loader.graph.leaf_nodes("accounts"), [("accounts", "0001_initial")])
        self.assertEqual(len(migration.operations), 1)
        operation = migration.operations[0]
        self.assertIsInstance(operation, CreateModel)
        self.assertEqual(operation.name, "User")

    def test_initial_migration_preserves_custom_user_fields_and_defaults(self):
        loader = MigrationLoader(None)
        historical_user = loader.project_state().apps.get_model("accounts", "User")
        user = historical_user(username="member")
        self.assertEqual(user.account_type, "BUSINESS")
        self.assertEqual(user.failed_login_count, 0)
        self.assertEqual(user.session_version, 1)
        self.assertIsNone(user.locked_until)
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)
        self.assertTrue(historical_user._meta.get_field("username").unique)
        self.assertEqual(
            historical_user._meta.get_field("groups").remote_field.model._meta.label,
            "auth.Group",
        )
