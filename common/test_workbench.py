import re
from contextlib import nullcontext
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from django.core.paginator import Paginator
from django.db import OperationalError
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase
from django.urls import resolve, reverse
from django.utils import timezone

from accounts.models import User
from common.context import RequestContext
from common.workbench import platform_home


class WorkbenchTests(SimpleTestCase):
    def setUp(self):
        self.user = User(pk=8, username="<reader>")
        self.request = RequestFactory().get("/")
        self.request.resolver_match = resolve("/")
        self.request.user = self.user
        self.request.unread_count = 4
        self.ctx = RequestContext(8, uuid4().hex, uuid4().hex, None)
        self.labs = self.enterContext(patch("org.templatetags.navigation.list_my_labs", return_value=[]))

    def render(self, **data):
        html = render_to_string("accounts/home.html", {"account": self.user, **data}, self.request)
        for url in re.findall(r'(?:href|action)="([^"]*)"', html):
            self.assertTrue(url)
            path = urlsplit(url).path
            if path and not path.startswith("/static/"):
                resolve(path)
        return html

    def test_empty_account_keeps_personal_routes(self):
        html = self.render(waiting=0, recent_count=0, grants={"total": 0, "expiring": 0}, usage={"total": 0})
        for text in ("尚未加入实验室", "暂无近期预约", "暂无等待审批", "暂无未读", "未读通知 4",
                     reverse("usage:current"), reverse("org:my_join_requests"), "&lt;reader&gt;"):
            self.assertIn(text, html)
        for text in ("实验室管理工作台", "平台治理", "快速故障报告", "选择设备并预约"):
            self.assertNotIn(text, html)

    def test_separate_open_sections_keep_alerts_in_summary(self):
        lab = {"lab_id": 3, "role": "LEADER", "lab__name": "<lab>"}
        self.labs.return_value = [lab]
        html = self.render(
            current=lab, management={"pending": 2, "usage": {"attention": 1, "overdue": 1}, "faults": 3},
            announcements=[{"id": 2, "title": "<script>secret</script>"}],
            reminders=[{"id": 9, "title": "<提醒>"}],
            recent=[{"id": 7, "membership__lab_id": 8, "equipment__name": "<device>", "visible_status": "PENDING"}],
        )
        summaries = re.findall(r'<details class="card" open>\s*<summary>(.*?)</summary>', html, re.S)
        self.assertEqual(len(summaries), 2)
        self.assertIn("个人工作台", summaries[0])
        for label in ("使用异常 1，其中超时 1", "待处理故障 3", "待我审批 2"):
            self.assertIn(label, summaries[1])
        for label in ("&lt;script&gt;", "&lt;device&gt;", "&lt;提醒&gt;", "待审核",
                      reverse("reservation:my_detail", args=[8, 7]), reverse("notice:notification_detail", args=[9]),
                      reverse("announcements:detail", args=[3, 2]), 'href="/?lab_id=3"'):
            self.assertIn(label, html)
        self.assertNotIn("<script>secret", html)

    def test_more_preserves_filters_even_when_empty(self):
        self.request.GET = RequestFactory().get("/?recent=1&lab_id=3").GET
        items = [{"id": n, "membership__lab_id": 8, "visible_status": "APPROVED"} for n in range(1, 22)]
        html = self.render(recent_page=Paginator(items, 20).page(1))
        self.assertIn("?recent=1&amp;lab_id=3&amp;page=2", html)
        self.assertEqual(html.count("已批准</span>"), 20)
        self.assertIn("返回个人工作台", self.render(recent_page=Paginator([], 20).page(1)))

    def test_admin_whitelist_and_access_record(self):
        self.user.account_type = "ADMIN"
        row = dict(occurred_at=timezone.now(), action="AUDIT_QUERIED", result="SUCCESS",
                   detail="private", source_ip="192.0.2.1", before_data={"private": True})
        with patch("common.workbench.require_platform_admin", return_value=self.user) as auth, \
                patch("common.workbench.org.active_lab_counts", return_value={"running": 3, "unstaffed": 1}), \
                patch("common.workbench.User.objects.filter") as accounts, \
                patch("common.workbench.audit.list_platform_audit_logs", return_value=([row] * 8, "")), \
                patch("common.workbench.record_query_access") as record:
            accounts.return_value.count.return_value = 4
            data = platform_home(self.ctx)
        auth.assert_called_once_with(self.ctx)
        accounts.assert_called_once_with(account_type="BUSINESS", is_active=True)
        record.assert_called_once_with(request_ctx=self.ctx, actor_id=8, platform=True, lab_id=None, returned_count=5)
        html = self.render(**data, pending_count=1)
        self.assertIn(reverse("org:governance_labs") + "?leaders=all", html)
        self.assertIn(reverse("org:governance_labs") + "?leaders=unstaffed", html)
        self.assertEqual(html.count("AUDIT_QUERIED"), 5)
        self.labs.assert_not_called()
        for text in ("private", "192.0.2.1", "个人工作台", "加入审批", "我的当前使用"):
            self.assertNotIn(text, html)
        self.assertNotIn("private", str(data))

    def test_query_error_never_reports_zero_or_exposes_data(self):
        with patch("accounts.views.request_context", return_value=self.ctx), \
                patch("accounts.views.read_session", return_value=nullcontext(self.user)), \
                patch("accounts.views.business_home", side_effect=OperationalError("private")):
            response = self.client.get("/")
        self.assertEqual(response.status_code, 503)
        self.assertNotContains(response, "private", status_code=503)
        self.assertNotContains(response, "暂无近期预约", status_code=503)
