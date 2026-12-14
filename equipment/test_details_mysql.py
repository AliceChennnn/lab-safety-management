from dataclasses import replace

from django.db import transaction
from django.db.transaction import TransactionManagementError
from django.utils import timezone

from accounts.models import User
from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, InvalidInput, ResourceNotFound, StateConflict
from common.transactions import business_transaction
from org.models import Lab, LabMembership
from tests.mysql import BusinessMySQLTestCase

from .models import Equipment, EquipmentCategory
from .services import edit_category_details, edit_equipment_details


class OrdinaryDetailsMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.user = User.objects.create(username="editor")
        self.lab = Lab.objects.create(name="Lab", created_by=self.user)
        self.membership = LabMembership.objects.create(user=self.user, lab=self.lab, role=LabMembership.Role.LEADER)
        self.category = EquipmentCategory.objects.create(lab=self.lab, name="Category", training_version=5)
        self.equipment = Equipment.objects.create(
            lab=self.lab, category=self.category, asset_code="ORD-1", name="Original", policy_version=7,
        )
        self.ctx = OperationContext(
            self.user.pk, ActorRole.LEADER, Scope.LAB, self.lab.pk, timezone.now(), "edit", "edit", None,
        )

    def edit(self, **changes):
        return edit_equipment_details(**{
            "ctx": self.ctx, "equipment_id": self.equipment.pk, "name": "Updated",
            "location": "Room 1", "description": "Description", **changes,
        })

    def test_edit_writes_only_ordinary_fields(self):
        before = Equipment.objects.values().get(pk=self.equipment.pk)
        with business_transaction():
            self.edit()
        after = Equipment.objects.values().get(pk=self.equipment.pk)
        self.assertEqual(after, before | {"name": "Updated", "location": "Room 1", "description": "Description"})

    def test_category_edit_preserves_policy_and_training(self):
        before = EquipmentCategory.objects.values().get(pk=self.category.pk)
        with business_transaction():
            edit_category_details(ctx=self.ctx, category_id=self.category.pk, name="New category", description="New")
        self.assertEqual(
            EquipmentCategory.objects.values().get(pk=self.category.pk),
            before | {"name": "New category", "description": "New"},
        )

    def test_current_leader_and_scope_required(self):
        with business_transaction(), self.assertRaises(AccessDenied):
            self.edit(ctx=replace(self.ctx, actor_role=ActorRole.MEMBER))
        self.membership.role = LabMembership.Role.MEMBER
        self.membership.save(update_fields=["role"])
        with business_transaction(), self.assertRaises(AccessDenied):
            self.edit()
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])
        with business_transaction(), self.assertRaises(ResourceNotFound):
            self.edit()

    def test_cross_lab_and_archived_targets_rejected(self):
        foreign = Lab.objects.create(name="Foreign", created_by=self.user)
        category = EquipmentCategory.objects.create(lab=foreign, name="Foreign category")
        equipment = Equipment.objects.create(lab=foreign, category=category, asset_code="ORD-2", name="Foreign")
        with business_transaction(), self.assertRaises(ResourceNotFound):
            self.edit(equipment_id=equipment.pk)
        with business_transaction(), self.assertRaises(ResourceNotFound):
            edit_category_details(ctx=self.ctx, category_id=category.pk, name="Changed", description="")
        self.equipment.status = Equipment.Status.ARCHIVED
        self.equipment.booking_open = False
        self.equipment.save(update_fields=["status", "booking_open"])
        with business_transaction(), self.assertRaises(StateConflict):
            self.edit()

    def test_text_validation_preserves_database_on_rejection(self):
        for changes in ({"name": " "}, {"location": "x" * 101}, {"description": "x" * 2001}):
            with self.subTest(changes=changes), business_transaction(), self.assertRaises(InvalidInput):
                self.edit(**changes)
        self.equipment.refresh_from_db()
        self.assertEqual(self.equipment.name, "Original")

    def test_public_transaction_and_outer_rollback(self):
        with transaction.atomic(), self.assertRaises(TransactionManagementError):
            self.edit()
        with self.assertRaises(StateConflict), business_transaction():
            self.edit()
            edit_category_details(ctx=self.ctx, category_id=self.category.pk, name="New", description="")
            raise StateConflict()
        self.equipment.refresh_from_db()
        self.category.refresh_from_db()
        self.assertEqual(self.equipment.name, "Original")
        self.assertEqual(self.category.name, "Category")
