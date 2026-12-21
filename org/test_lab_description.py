from dataclasses import replace
from unittest.mock import patch

from django.template.loader import render_to_string
from django.test import SimpleTestCase
from django.urls import resolve, reverse
from django.utils import timezone

from audit.models import Result
from audit.services import Action, record_event
from common.context import OperationContext
from common.enums import ActorRole, Scope
from org.forms import LabCreationRequestForm, LabDescriptionForm


class LabDescriptionTests(SimpleTestCase):
    def test_form_matches_creation_rules(self):
        for value in ("", "  \n文字  ", " " * 2000, "x" * 2001, "\x00"):
            with self.subTest(length=len(value)):
                create = LabCreationRequestForm({"proposed_name": "Lab", "proposed_description": value})
                edit = LabDescriptionForm({"description": value})
                self.assertEqual(create.is_valid(), edit.is_valid())
                if edit.is_valid():
                    self.assertEqual(edit.cleaned_data, {"description": value})
        self.assertEqual(set(LabDescriptionForm().fields), {"description"})

    def test_route_and_template_controls(self):
        url = reverse("org:edit_lab_description", args=[3])
        self.assertEqual(url, "/labs/3/description/edit/")
        self.assertEqual(resolve(url).view_name, "org:edit_lab_description")
        lab = {"id": 3, "name": "Lab", "description": "<script>test</script>\nsecond"}
        with patch("org.templatetags.navigation.list_my_labs", return_value=[]):
            for role in ("LEADER", "MEMBER"):
                html = render_to_string("org/lab_home.html", {"lab": lab, "role": role})
                self.assertEqual(url in html, role == "LEADER")
                self.assertIn("&lt;script&gt;test&lt;/script&gt;<br>second", html)
            html = render_to_string("org/lab_description_form.html", {
                "lab": lab, "form": LabDescriptionForm(initial={"description": lab["description"]}),
                "csrf_token": "test-token",
            })
        self.assertIn("&lt;script&gt;test&lt;/script&gt;\nsecond", html)
        self.assertIn('href="/labs/3/"', html)
        self.assertIn("保存修改", html)
        self.assertIn("取消", html)

    def test_audit_payload_and_scope_whitelist(self):
        ctx = OperationContext(1, ActorRole.LEADER, Scope.LAB, 3, timezone.now(), "req", "event", None)
        event = dict(ctx=ctx, action=Action.LAB_DESCRIPTION_EDITED, target_type="LAB", target_id=3,
                     result=Result.SUCCESS, after_data={"changed_fields": ["description"]})
        for changes in (
            {"ctx": replace(ctx, actor_role=ActorRole.MEMBER)},
            {"ctx": replace(ctx, actor_role=ActorRole.PLATFORM_ADMIN)},
            {"target_id": 4}, {"target_type": "USER"},
            {"before_data": {"description": "old"}},
            {"after_data": {"description": "new"}},
            {"after_data": {"changed_fields": []}},
            {"after_data": {"changed_fields": ["name"]}},
            {"after_data": {"changed_fields": ["description", "description"]}},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                record_event(**(event | changes))
