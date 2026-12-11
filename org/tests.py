from datetime import UTC, datetime

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import migrations, models
from django.db.migrations.loader import MigrationLoader
from django.test import SimpleTestCase
from django.utils import timezone

from org.models import Lab, LabCreationRequest, LabJoinRequest, LabMembership


class OrgModelTests(SimpleTestCase):
    def test_field_names_and_primary_keys_follow_data_dictionary(self):
        fields = {
            Lab: "name description status created_by created_at archived_at",
            LabMembership: "user lab role status active_marker joined_at ended_at end_reason",
            LabCreationRequest: (
                "applicant proposed_name proposed_description status created_at reviewed_by "
                "reviewed_at review_reason created_lab"
            ),
            LabJoinRequest: (
                "applicant lab status created_at reviewed_by reviewed_at review_reason "
                "created_membership"
            ),
        }
        for model, names in fields.items():
            with self.subTest(model=model.__name__):
                self.assertEqual(
                    {field.name for field in model._meta.local_fields}, {"id", *names.split()}
                )
                self.assertIsInstance(model._meta.pk, models.BigAutoField)

    def test_relationships_are_protected_and_have_explicit_reverse_names(self):
        user = get_user_model()
        self.assertEqual(user._meta.label, settings.AUTH_USER_MODEL)
        self.assertEqual(user._meta.label, "accounts.User")
        relations = [
            (Lab, "created_by", user, "created_labs", False, False),
            (LabMembership, "user", user, "lab_memberships", False, False),
            (LabMembership, "lab", Lab, "memberships", False, False),
            (LabCreationRequest, "applicant", user, "lab_creation_requests", False, False),
            (LabCreationRequest, "reviewed_by", user, "reviewed_lab_creation_requests", True, False),
            (LabCreationRequest, "created_lab", Lab, "creation_request", True, True),
            (LabJoinRequest, "applicant", user, "lab_join_requests", False, False),
            (LabJoinRequest, "lab", Lab, "join_requests", False, False),
            (LabJoinRequest, "reviewed_by", user, "reviewed_lab_join_requests", True, False),
            (LabJoinRequest, "created_membership", LabMembership, "join_request", True, True),
        ]
        for model, name, target, reverse_name, nullable, one_to_one in relations:
            with self.subTest(model=model.__name__, field=name):
                field = model._meta.get_field(name)
                self.assertIsInstance(field, models.ForeignKey)
                self.assertEqual(field.one_to_one, one_to_one)
                self.assertEqual(field.unique, one_to_one)
                self.assertIs(field.remote_field.model, target)
                self.assertIs(field.remote_field.on_delete, models.PROTECT)
                self.assertEqual(field.remote_field.related_name, reverse_name)
                self.assertTrue(field.db_constraint)
                self.assertEqual(field.null, nullable)
                self.assertEqual(field.blank, nullable)
                self.assertFalse(field.has_default())

    def test_text_fields_validate_required_values_and_length(self):
        fields = [
            (Lab, "name", models.CharField, 100, False),
            (Lab, "description", models.TextField, 2000, True),
            (LabMembership, "end_reason", models.CharField, 64, True),
            (LabCreationRequest, "proposed_name", models.CharField, 100, False),
            (LabCreationRequest, "proposed_description", models.TextField, 2000, True),
            (LabCreationRequest, "review_reason", models.TextField, 500, True),
            (LabJoinRequest, "review_reason", models.TextField, 500, True),
        ]
        for model, name, field_type, limit, allow_blank in fields:
            with self.subTest(model=model.__name__, field=name):
                field = model._meta.get_field(name)
                self.assertIsInstance(field, field_type)
                self.assertEqual(field.max_length, limit)
                self.assertEqual(field.blank, allow_blank)
                self.assertFalse(field.null)
                self.assertFalse(field.unique)
                self.assertEqual(field.clean("x" * limit, None), "x" * limit)
                with self.assertRaises(ValidationError):
                    field.clean("x" * (limit + 1), None)
                if allow_blank:
                    self.assertEqual(field.default, "")
                    self.assertEqual(field.clean("", None), "")
                else:
                    self.assertFalse(field.has_default())
                    with self.assertRaises(ValidationError):
                        field.clean("", None)

    def test_enum_choices_and_defaults(self):
        request_states = ["PENDING", "APPROVED", "REJECTED", "INVALIDATED"]
        fields = [
            (Lab, "status", ["ACTIVE", "ARCHIVED"]),
            (LabMembership, "role", ["MEMBER", "LEADER"]),
            (LabMembership, "status", ["ACTIVE", "ENDED"]),
            (LabCreationRequest, "status", request_states),
            (LabJoinRequest, "status", request_states),
        ]
        for model, name, values in fields:
            with self.subTest(model=model.__name__, field=name):
                field = model._meta.get_field(name)
                self.assertIsInstance(field, models.CharField)
                self.assertEqual(field.max_length, 16)
                self.assertFalse(field.null)
                self.assertFalse(field.blank)
                self.assertEqual([value for value, _ in field.choices], values)
                self.assertEqual(field.default, values[0])
                for value in values:
                    self.assertEqual(field.clean(value, None), value)
                with self.assertRaises(ValidationError):
                    field.clean(values[0].lower(), None)

    def test_time_fields_use_aware_defaults_and_accept_explicit_service_time(self):
        service_time = datetime(2026, 12, 11, 8, 0, tzinfo=UTC)
        for model, name in [
            (Lab, "created_at"),
            (LabMembership, "joined_at"),
            (LabCreationRequest, "created_at"),
            (LabJoinRequest, "created_at"),
        ]:
            with self.subTest(model=model.__name__, field=name):
                field = model._meta.get_field(name)
                self.assertIsInstance(field, models.DateTimeField)
                self.assertIs(field.default, timezone.now)
                self.assertFalse(field.null)
                self.assertFalse(field.blank)
                self.assertFalse(field.auto_now)
                self.assertFalse(field.auto_now_add)
                self.assertTrue(timezone.is_aware(getattr(model(), name)))
                self.assertEqual(getattr(model(**{name: service_time}), name), service_time)
        for model, name in [
            (Lab, "archived_at"),
            (LabMembership, "ended_at"),
            (LabCreationRequest, "reviewed_at"),
            (LabJoinRequest, "reviewed_at"),
        ]:
            with self.subTest(model=model.__name__, field=name):
                field = model._meta.get_field(name)
                self.assertIsInstance(field, models.DateTimeField)
                self.assertTrue(field.null)
                self.assertTrue(field.blank)
                self.assertIsNone(getattr(model(), name))

    def test_active_marker_is_nullable_with_an_active_default(self):
        field = LabMembership._meta.get_field("active_marker")
        self.assertIsInstance(field, models.PositiveSmallIntegerField)
        self.assertTrue(field.null)
        self.assertTrue(field.blank)
        self.assertEqual(LabMembership().active_marker, 1)
        self.assertIsNone(field.clean(None, None))

    def test_membership_constraint_definitions(self):
        unique, check = LabMembership._meta.constraints
        self.assertIsInstance(unique, models.UniqueConstraint)
        self.assertEqual(unique.fields, ("user", "lab", "active_marker"))
        self.assertIsNone(unique.condition)
        self.assertIsNone(unique.nulls_distinct)
        self.assertIsInstance(check, models.CheckConstraint)
        self.assertEqual(
            check.condition,
            models.Q(active_marker=1, active_marker__isnull=False, status="ACTIVE")
            | models.Q(active_marker__isnull=True, status="ENDED"),
        )


class OrgInitialMigrationTests(SimpleTestCase):
    def test_initial_migration_depends_on_custom_user_without_a_cycle(self):
        loader = MigrationLoader(None)
        key = ("org", "0001_initial")
        migration = loader.get_migration(*key)
        self.assertTrue(migration.initial)
        self.assertEqual(migration.dependencies, [migrations.swappable_dependency(settings.AUTH_USER_MODEL)])
        self.assertEqual(migration.dependencies[0].setting, settings.AUTH_USER_MODEL)
        loader.graph.ensure_not_cyclic()
        self.assertIn(("accounts", "0001_initial"), loader.graph.forwards_plan(key))

    def test_initial_migration_creates_org_models_and_constraints(self):
        loader = MigrationLoader(None)
        key = ("org", "0001_initial")
        migration = loader.get_migration(*key)
        org_models = (Lab, LabMembership, LabCreationRequest, LabJoinRequest)
        self.assertCountEqual(
            [op.name for op in migration.operations if isinstance(op, migrations.CreateModel)],
            [model.__name__ for model in org_models],
        )
        state = loader.project_state([key])
        for model in org_models:
            with self.subTest(model=model.__name__):
                historical = state.apps.get_model("org", model.__name__)
                self.assertEqual(
                    {field.name: field.deconstruct() for field in historical._meta.local_fields},
                    {field.name: field.deconstruct() for field in model._meta.local_fields},
                )
                self.assertEqual(historical._meta.constraints, model._meta.constraints)
