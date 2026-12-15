from datetime import datetime

from django.test import SimpleTestCase
from django.urls import reverse

from qualification.forms import QualificationGrantForm, QualificationRequestForm


class QualificationPageFormsTests(SimpleTestCase):
    CATEGORIES = [{"id": 1, "name": "激光设备", "training_version": 3}]
    MEMBERS = [{"id": 10, "role": "MEMBER", "user__username": "member"}]

    def test_routes_are_registered(self):
        self.assertEqual(reverse("qualification:mine", args=[7]),
                         "/labs/7/my-qualifications/")
        self.assertEqual(reverse("qualification:request_create", args=[7]),
                         "/labs/7/qualification-requests/new/")
        self.assertEqual(reverse("qualification:request_detail", args=[7, 9]),
                         "/labs/7/qualification-requests/9/")
        self.assertEqual(reverse("qualification:grant", args=[7]),
                         "/labs/7/qualifications/grant/")
        self.assertEqual(reverse("qualification:my_history"),
                         "/me/history/qualifications/")

    def test_request_form_accepts_minimal_fields_and_parses_datetime(self):
        form = QualificationRequestForm(
            {
                "category_id": "1", "trainer": "王老师", "training_date": "2026-12-01",
                "training_evidence": "线下签到表编号 A-1",
                "requested_expires_at": "2027-01-01T09:30",
            },
            categories=self.CATEGORIES,
        )
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["category_id"], 1)
        self.assertTrue(form.cleaned_data["requested_expires_at"].tzinfo)

    def test_request_form_rejects_extra_and_unknown_category(self):
        base = {
            "category_id": "1", "trainer": "王老师", "training_date": "2026-12-01",
            "training_evidence": "证明",
        }
        self.assertFalse(QualificationRequestForm(base | {"status": "APPROVED"},
                                                 categories=self.CATEGORIES).is_valid())
        self.assertFalse(QualificationRequestForm(base | {"category_id": "999"},
                                                 categories=self.CATEGORIES).is_valid())
        self.assertFalse(QualificationRequestForm(base | {"training_date": "not-a-date"},
                                                 categories=self.CATEGORIES).is_valid())

    def test_grant_form_requires_beneficiary_and_category(self):
        valid = {
            "beneficiary_membership_id": "10", "category_id": "1", "trainer": "王老师",
            "training_date": "2026-12-01", "training_evidence": "证明",
        }
        form = QualificationGrantForm(valid, members=self.MEMBERS, categories=self.CATEGORIES)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["beneficiary_membership_id"], 10)
        self.assertFalse(QualificationGrantForm(
            valid | {"beneficiary_membership_id": "999"},
            members=self.MEMBERS, categories=self.CATEGORIES).is_valid())
        self.assertFalse(QualificationGrantForm(
            valid | {"reviewed_by": "1"},
            members=self.MEMBERS, categories=self.CATEGORIES).is_valid())
