from datetime import UTC, datetime, timedelta

from django.http import QueryDict
from django.test import SimpleTestCase

from common.exceptions import InvalidInput

from .page_forms import FinishForm, StartForm
from .selectors import (
    get_active_usage,
    has_active_usage_for_member,
    has_active_usage_in_lab,
    has_usage_leave_conflict,
)


class StartFormTests(SimpleTestCase):
    def test_requires_an_explicit_state(self):
        for data in ({}, {"fault_found": ""}, {"fault_found": "false"}):
            with self.subTest(data=data):
                form = StartForm(data)
                self.assertFalse(form.is_valid())
                self.assertIn("fault_found", form.errors)

    def test_unbound_form_does_not_select_normal_or_fault(self):
        widget = str(StartForm()["fault_found"])
        self.assertIn('type="radio"', widget)
        self.assertNotIn(" checked", widget)

    def test_normal_selection_and_fault_selection_are_distinct(self):
        normal = StartForm({"fault_found": "normal"})
        self.assertTrue(normal.is_valid(), normal.errors)
        self.assertIs(normal.cleaned_data["fault_found"], False)

        fault = StartForm({"fault_found": "on", "fault_description": " damaged cable "})
        self.assertTrue(fault.is_valid(), fault.errors)
        self.assertIs(fault.cleaned_data["fault_found"], True)
        self.assertEqual(fault.cleaned_data["fault_description"], "damaged cable")

    def test_fault_description_must_match_the_selected_state(self):
        for data, field in (
            ({"fault_found": "on", "fault_description": " "}, "fault_description"),
            ({"fault_found": "normal", "fault_description": "damaged cable"}, "fault_found"),
        ):
            with self.subTest(data=data):
                form = StartForm(data)
                self.assertFalse(form.is_valid())
                self.assertIn(field, form.errors)

    def test_conflicting_repeated_post_fields_are_rejected(self):
        for data, field in (
            ("fault_found=on&fault_found=normal", "fault_found"),
            ("fault_found=normal&fault_found=on&fault_description=cable", "fault_found"),
            ("fault_found=normal&fault_description=cable&fault_description=", "fault_description"),
            ("fault_found=on&fault_description=cable&fault_description=casing", "fault_description"),
        ):
            with self.subTest(data=data):
                form = StartForm(QueryDict(data))
                self.assertFalse(form.is_valid())
                self.assertIn(field, form.errors)


class FinishFormTests(SimpleTestCase):
    def test_finish_requires_both_an_observation_and_a_confirmed_stop(self):
        for data, invalid_field in (
            ("confirmed_stopped=on", "condition"),
            ("condition=NORMAL", "confirmed_stopped"),
            ("condition=NORMAL&confirmed_stopped=unchecked", "confirmed_stopped"),
            ("confirmed_stopped=on&condition=FAULT&condition=NORMAL", "condition"),
        ):
            with self.subTest(data=data):
                form = FinishForm(QueryDict(data))
                self.assertFalse(form.is_valid())
                self.assertIn(invalid_field, form.errors)


class UsageSelectorInputTests(SimpleTestCase):
    def test_occupation_queries_reject_invalid_ids(self):
        for selector in (get_active_usage, has_active_usage_for_member, has_active_usage_in_lab):
            for value in (True, "1", 0, -1, 2**63):
                with self.subTest(selector=selector.__name__, value=value), self.assertRaises(InvalidInput):
                    selector(value)

    def test_leave_query_rejects_invalid_id_and_interval_before_querying(self):
        start_at = datetime(2026, 12, 12, 10, tzinfo=UTC)
        valid = {
            "membership_id": 1, "start_at": start_at,
            "end_at": start_at + timedelta(hours=1), "now": start_at,
        }
        for changes in (
            {"membership_id": True},
            {"start_at": start_at.replace(tzinfo=None)},
            {"now": None},
            {"end_at": start_at},
            {"end_at": start_at - timedelta(hours=1)},
        ):
            with self.subTest(changes=changes), self.assertRaises(InvalidInput):
                has_usage_leave_conflict(**(valid | changes))
