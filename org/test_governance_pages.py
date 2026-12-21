from contextlib import nullcontext
from unittest.mock import patch

from django.test import Client, SimpleTestCase
from django.urls import reverse

from accounts.models import User
from common.context import RequestContext
from common.exceptions import AccessDenied
from org.models import Lab


class GovernancePages(SimpleTestCase):
    def setUp(self):
        self.ctx = RequestContext(7, "session", "request", None)
        for module in ("common.page_responses", "org.governance_views"):
            self.enterContext(patch(module + ".request_context", return_value=self.ctx))
        self.auth = self.enterContext(patch("common.page_responses.require_platform_admin"))
        self.enterContext(patch("common.page_responses.record_denial"))
        self.enterContext(patch("notice.selectors.get_unread_count", return_value=0))
        self.enterContext(patch("common.page_responses.read_session", return_value=nullcontext(User(pk=7))))
        self.enterContext(patch("org.governance_views.require_active_lab", return_value=Lab(pk=2, name="Local")))

    def test_writes_post_only_and_csrf(self):
        for name in ("appoint_leader", "dismiss_leader", "remove_member", "exit_lab", "dissolve_lab"):
            url = reverse("org:" + name, args=[2] if name == "dissolve_lab" else [2, 3])
            self.assertEqual(self.client.get(url).status_code, 405)
            self.assertEqual(Client(enforce_csrf_checks=True).post(url, {"confirm": "on"}).status_code, 403)

    @patch("org.governance_views.governance.dissolve_lab")
    def test_dissolve_requires_admin_and_explicit_confirmation(self, run):
        url = reverse("org:dissolve_lab", args=[2])
        self.auth.side_effect = AccessDenied()
        self.assertEqual(self.client.post(url, {"confirm": "on"}).status_code, 403)
        self.auth.side_effect = None
        for data in ({}, {"confirm": "off"}, {"confirm": ["on", "on"]}, {"confirm": "on", "lab_id": 4}):
            self.assertEqual(self.client.post(url, data).status_code, 400)
        run.assert_not_called()
        self.assertEqual(self.client.post(url, {"confirm": "on"}).status_code, 302)
        run.assert_called_once_with(request_ctx=self.ctx, lab_id=2, confirmed=True)

    @patch("org.governance_views.queries.list_current_members")
    @patch("org.governance_views.queries.get_my_current_membership")
    def test_member_only_sees_own_exit_and_leader_only_removes_members(self, mine, roster):
        url = reverse("org:members", args=[2])
        mine.return_value = {"id": 3, "role": "MEMBER"}
        self.assertContains(self.client.get(url), reverse("org:exit_lab", args=[2, 3]))
        roster.assert_not_called()
        mine.return_value = {"id": 3, "role": "LEADER"}
        roster.return_value = [mine.return_value, {"id": 4, "role": "MEMBER"}]
        response = self.client.get(url)
        self.assertContains(response, reverse("org:remove_member", args=[2, 4]))
        self.assertNotContains(response, reverse("org:remove_member", args=[2, 3]))
        self.assertNotContains(response, reverse("org:exit_lab", args=[2, 3]))

    @patch("org.governance_views.queries.list_my_membership_history")
    def test_history_no_internal_links(self, history):
        history.return_value = [{"lab__name": "<past>", "lab_id": 2, "end_reason": "LEFT"}]
        response = self.client.get(reverse("org:membership_history"))
        self.assertContains(response, "&lt;past&gt;")
        self.assertNotContains(response, reverse("org:lab_home", args=[2]))

    @patch("org.governance_views.active_labs_with_leader_counts")
    def test_governance_table_filter_pagination_and_escape(self, source):
        query = source.return_value
        rows = [{"id": n, "name": "<lab>", "effective_leader_count": 0} for n in range(1, 22)]
        query.filter.return_value.order_by.return_value.values.return_value = rows
        url = reverse("org:governance_labs")
        response = self.client.get(url, {"leaders": "unstaffed"})
        query.filter.assert_called_once_with(effective_leader_count=0)
        self.assertContains(response, 'class="data-table"')
        self.assertContains(response, 'value="unstaffed" selected')
        self.assertContains(response, 'class="status status--warning">无有效负责人')
        self.assertContains(response, "&lt;lab&gt;")
        self.assertContains(response, reverse("org:leaders", args=[1]))
        self.assertContains(response, "?leaders=unstaffed&amp;page=2")
        self.assertNotContains(response, reverse("org:leaders", args=[21]))
        query.filter.reset_mock()
        self.client.get(url, {"leaders": "staffed"})
        query.filter.assert_called_once_with(effective_leader_count__gt=0)
        query.filter.reset_mock()
        query.order_by.return_value.values.return_value = []
        response = self.client.get(url, {"leaders": "unknown"})
        query.filter.assert_not_called()
        self.assertContains(response, 'value="all" selected')
        self.assertContains(response, "暂无符合筛选条件的实验室")
