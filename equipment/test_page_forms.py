from django.test import SimpleTestCase
from django.urls import reverse

from .forms import CategoryCreateForm, CategoryEditForm, EquipmentCreateForm, EquipmentEditForm, RejectionForm


class EquipmentFormsTests(SimpleTestCase):
    def test_routes_are_lab_scoped(self):
        self.assertEqual(reverse("equipment:category_list", args=[3]), "/labs/3/equipment/categories/")
        self.assertEqual(reverse("equipment:request_detail", args=[3, 9]), "/labs/3/equipment/requests/9/")

    def test_creation_requires_explicit_policy_and_reason(self):
        form = CategoryCreateForm({"name": " A ", "requires_qualification": "false", "approval_mode": "AUTO", "reason": "ok"})
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["name"], "A")
        self.assertIs(form.cleaned_data["requires_qualification"], False)
        self.assertFalse(CategoryCreateForm({"name": "A", "reason": "ok"}).is_valid())

    def test_asset_codes_reject_surrounding_whitespace(self):
        data = {"name": "A", "asset_code": " A ", "reason": "ok"}
        self.assertFalse(EquipmentCreateForm(data).is_valid())
        self.assertTrue(EquipmentCreateForm(data | {"asset_code": "A"}).is_valid())

    def test_unlisted_fields_are_rejected(self):
        for form, data in ((CategoryEditForm, {"name": "A", "requires_qualification": "false"}),
                           (EquipmentEditForm, {"name": "A", "status": "AVAILABLE"}),
                           (RejectionForm, {"reason": "no", "reviewed_by": "1"})):
            with self.subTest(form=form):
                self.assertFalse(form(data).is_valid())
