from dataclasses import FrozenInstanceError
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import OperationalError
from django.test import SimpleTestCase

from common.exceptions import InvalidInput, ResourceNotFound, StateConflict
from org.models import Lab

from .models import Equipment, EquipmentCategory
from .selectors import get_equipment_in_lab, get_equipment_policy, require_booking_open


def example_equipment():
    lab = Lab(pk=1, name="Lab one")
    category = EquipmentCategory(pk=2, lab=lab, name="Optics")
    return Equipment(pk=3, lab=lab, category=category, asset_code="OPT-01", name="Microscope")


class EquipmentModelTests(SimpleTestCase):
    def test_asset_code_does_not_inherit_the_database_collation(self):
        self.assertEqual(Equipment._meta.get_field("asset_code").db_collation, "utf8mb4_0900_bin")

    def test_equipment_and_category_start_with_separate_policy_versions(self):
        equipment = example_equipment()
        self.assertEqual(equipment.status, Equipment.Status.AVAILABLE)
        self.assertTrue(equipment.booking_open)
        self.assertTrue(equipment.category.requires_qualification)
        self.assertEqual(equipment.category.approval_mode, EquipmentCategory.ApprovalMode.AUTO)
        self.assertEqual((equipment.policy_version, equipment.category.policy_version,
                          equipment.category.training_version), (1, 1, 1))

    def test_category_from_another_lab_fails_model_validation(self):
        equipment = example_equipment()
        equipment.lab_id = 8
        with self.assertRaises(ValidationError) as caught:
            equipment.clean()
        self.assertIn("category", caught.exception.message_dict)

    def test_category_in_same_lab_passes_model_validation(self):
        example_equipment().clean()

    def test_long_text_fields_enforce_the_data_dictionary_limit(self):
        for model, names in (
            (EquipmentCategory, ("description", "training_requirement")),
            (Equipment, ("description",)),
        ):
            for name in names:
                field = model._meta.get_field(name)
                with self.subTest(model=model.__name__, field=name), self.assertRaises(ValidationError):
                    field.clean("字" * 2001, model())


class EquipmentSelectorTests(SimpleTestCase):
    @patch("equipment.selectors._get_equipment")
    def test_available_equipment_still_needs_booking_open(self, read):
        equipment = read.return_value = example_equipment()
        self.assertIs(require_booking_open(3), equipment)
        equipment.booking_open = False
        with self.assertRaises(StateConflict):
            require_booking_open(3)

    @patch("equipment.selectors._get_equipment")
    def test_only_available_status_can_take_bookings(self, read):
        equipment = read.return_value = example_equipment()
        for status in (Equipment.Status.SUSPECTED_FAULT, Equipment.Status.FAULTED, Equipment.Status.ARCHIVED):
            with self.subTest(status=status), self.assertRaises(StateConflict):
                equipment.status = status
                require_booking_open(3)

    @patch("equipment.selectors._get_equipment")
    def test_archived_lab_has_no_booking_access(self, read):
        equipment = read.return_value = example_equipment()
        equipment.lab.status = Lab.Status.ARCHIVED
        with self.assertRaises(ResourceNotFound):
            require_booking_open(3)

    @patch("equipment.selectors._get_equipment")
    def test_policy_snapshot_uses_both_versions_and_does_not_change_in_place(self, read):
        equipment = read.return_value = example_equipment()
        equipment.booking_open = False
        equipment.policy_version = 3
        equipment.category.policy_version = 4
        equipment.category.training_version = 5
        equipment.category.approval_mode = EquipmentCategory.ApprovalMode.MANUAL
        before = get_equipment_policy(3)
        self.assertEqual((before.lab_id, before.category_id), (1, 2))
        self.assertTrue(before.requires_qualification)
        self.assertEqual(before.approval_mode, EquipmentCategory.ApprovalMode.MANUAL)
        self.assertEqual((before.policy_version, before.training_version), ((3, 4), 5))
        with self.assertRaises(FrozenInstanceError):
            before.training_version = 8
        equipment.category.training_version = 8
        self.assertEqual(get_equipment_policy(3).training_version, 8)
        self.assertEqual(before.training_version, 5)

    def test_invalid_ids_are_rejected_before_any_query(self):
        for identifier in (True, "3", 0, -1, 2**63):
            for reader, params in (
                (get_equipment_in_lab, (identifier, 3)),
                (get_equipment_in_lab, (1, identifier)),
                (require_booking_open, (identifier,)),
                (get_equipment_policy, (identifier,)),
            ):
                with self.subTest(reader=reader.__name__, params=params), self.assertRaises(InvalidInput):
                    reader(*params)

    @patch("equipment.selectors.Equipment.objects.select_related")
    def test_database_failure_is_not_reported_as_resource_not_found(self, select_related):
        select_related.side_effect = OperationalError("test disconnect")
        with self.assertRaises(OperationalError):
            get_equipment_in_lab(1, 3)
