from unittest.mock import patch
from urllib.parse import urlsplit

from django.template import Context
from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase
from django.urls import resolve, reverse

from accounts.models import User
from org.templatetags.navigation import workspace_navigation
from usage.page_forms import FinishForm, StartForm


class NavigationTests(SimpleTestCase):
    def setUp(self):
        self.user = User(pk=7)
        self.labs = self.enterContext(patch("org.templatetags.navigation.list_my_labs"))
        self.labs.return_value = [
            {"lab_id": 1, "lab__name": "<A>", "role": "LEADER"},
            {"lab_id": 2, "lab__name": "B", "role": "MEMBER"},
        ]

    def request(self, url):
        request = RequestFactory().get(url)
        request.user = self.user
        request.resolver_match = resolve(request.path)
        return request

    def sidebar(self, url):
        return render_to_string("components/workspace_sidebar.html", request=self.request(url))

    def test_tabs_keep_independent_path_scope(self):
        for url, leader in (("/labs/1/?lab_id=2", True), ("/labs/2/?lab_id=1", False), ("/labs/1/", True)):
            html = self.sidebar(url)
            self.assertEqual("实验室管理" in html, leader)
            self.assertIn("负责人" if leader else "普通成员", html)
            self.assertIn("&lt;A&gt;", html)
            self.assertNotIn('/labs/2/join-requests/', html)
        self.labs.assert_called_with(user_id=7)

    def test_global_context_is_optional_and_strict(self):
        for suffix in ("", "?lab_id=0", "?lab_id=-1", "?lab_id=01", "?lab_id=9",
                       "?lab_id=1&lab_id=2", "?lab_id=bad", "?lab_id=9223372036854775808"):
            html = self.sidebar("/" + suffix)
            self.assertNotIn("实验室事务", html)
            self.assertIn("我的加入申请", html)
        self.assertIn("实验室管理", self.sidebar("/?lab_id=1"))

    def test_new_membership_projection_replaces_old_role(self):
        self.assertIn("加入审批", self.sidebar("/?lab_id=1"))
        self.labs.return_value[0]["role"] = "MEMBER"
        self.assertNotIn("加入审批", self.sidebar("/?lab_id=1"))
        self.labs.return_value = []
        html = self.sidebar("/?lab_id=1")
        self.assertNotIn("lab-switch", html)
        self.assertNotIn("快速故障报告", html)
        self.assertIn("个人历史", html)
        self.assertIn("实验室发现", html)

    def test_platform_never_loads_memberships(self):
        self.user.account_type = "ADMIN"
        html = self.sidebar("/?lab_id=1")
        self.labs.assert_not_called()
        self.assertIn("平台治理", html)
        self.assertIn("平台公告管理", html)
        for label in ("我的当前使用", "本实验室使用记录", "使用历史", "实际占用"):
            self.assertNotIn(label, html)
        for text in ("lab-switch", "个人历史", "实验室管理", "我的资格", "请假审批"):
            self.assertNotIn(text, html)

    def test_menu_destinations_resolve_and_identify_one_active_item(self):
        for kind, url in (("BUSINESS", "/labs/1/"), ("BUSINESS", "/labs/2/"), ("ADMIN", "/")):
            self.user.account_type = kind
            menu = workspace_navigation(Context({"request": self.request(url)}))
            for group in menu["groups"]:
                for link in group["links"]:
                    with self.subTest(url=link["url"]):
                        resolve(urlsplit(link["url"]).path)
                        html = self.sidebar(link["url"])
                        self.assertEqual(html.count('aria-current="page"'), 1)
                        self.assertIn(f'data-group="{group["key"]}" open', html)

    def test_detail_highlights_parent_and_preserves_history_scope(self):
        html = self.sidebar("/labs/1/join-requests/8/")
        self.assertIn('aria-current="page">加入审批', html)
        self.assertIn('/me/history/reservations/?lab_id=1', html)
        self.assertIn('data-group="manage" open', html)

    def test_current_is_global_with_optional_navigation_context(self):
        url = reverse("usage:current")
        for query, local, leader in (("", False, False), ("?lab_id=1", True, True),
                                     ("?lab_id=2", True, False), ("?lab_id=99", False, False)):
            html = self.sidebar(url + query)
            self.assertEqual(html.count('data-group="equipment" open'), 1)
            self.assertEqual(html.count("我的当前使用"), 1)
            target = url + query if local else url
            self.assertIn(f'href="{target}" aria-current="page">我的当前使用', html)
            self.assertEqual("本实验室使用记录" in html, local)
            self.assertEqual("实际占用" in html, leader)
            self.assertIn("使用历史", html)
        self.labs.return_value = []
        self.assertIn("我的当前使用", self.sidebar("/"))
        self.assertNotIn("本实验室使用记录", self.sidebar(url + "?lab_id=1"))

    def test_current_page_links_back_to_each_records_own_lab(self):
        items = [{
            "id": n, "occupation_consistent": True,
            "reservation": {"membership": {"lab_id": n, "lab": {"name": f"Lab{n}"}},
                            "equipment": {"status": "AVAILABLE"}, "equipment_id": n},
        } for n in (1, 2)]
        html = render_to_string("usage/current.html", {"page_obj": items},
                                self.request(reverse("usage:current") + "?lab_id=1"))
        for n in (1, 2):
            self.assertIn(reverse("usage:my_detail", args=[n, n]), html)
            self.assertIn(reverse("fault:report", args=[n]) + f"?equipment_id={n}", html)
        self.assertIn(reverse("usage:my_history"), html)

    def test_usage_forms_and_notification_targets(self):
        lab = {"id": 1}
        start = reverse("usage:start", args=[1, 4])
        html = render_to_string("usage/start.html", {
            "lab": lab, "reservation": {"id": 4}, "form": StartForm(),
        }, self.request(start))
        self.assertIn('aria-current="page">我的预约', html)
        self.assertEqual(html.count('type="radio"'), 2)
        self.assertNotIn(" checked", html)
        self.assertIn(reverse("reservation:my_detail", args=[1, 4]), html)
        for manage, detail, back, label in (
            (False, "usage:my_detail", "usage:mine", "本实验室使用记录"),
            (True, "usage:manage_detail", "usage:manage_list", "本实验室实际占用"),
        ):
            target = reverse(detail, args=[1, 8])
            notice = render_to_string("notice/notification_detail.html", {
                "item": {"id": 7}, "target_url": target,
            }, self.request(reverse("notice:notification_detail", args=[7])))
            self.assertIn('aria-current="page">我的通知', notice)
            self.assertIn(f'href="{target}"', notice)
            html = render_to_string("usage/detail.html", {
                "lab": lab, "item": {"id": 8, "reservation": {"equipment_id": 1}},
                "manage": manage, "form": FinishForm(delegated=manage),
            }, self.request(target))
            self.assertIn('aria-current="page">' + label, html)
            self.assertInHTML(f'<a href="{reverse(back, args=[1])}">{label}</a>', html)
            for field in ("confirmed_stopped", "condition", "csrfmiddlewaretoken"):
                self.assertIn(f'name="{field}"', html)
            self.assertIn('<option value="" selected>请选择现场检查结果</option>', html)

    def test_edit_link_only_for_manual_announcement_with_management_scope(self):
        for source, allowed in (("SYSTEM", True), ("MANUAL", False), ("MANUAL", True)):
            data = {"row": {"id": 5, "source": source}, "lab": {"id": 1},
                    "manage_url": "/labs/1/announcements/manage/" if allowed else None}
            html = render_to_string("notice/announcement_detail.html", data,
                                    self.request("/labs/1/announcements/5/"))
            target = reverse("announcements:manage_detail", args=[1, 5])
            self.assertEqual(target in html, allowed and source == "MANUAL")
