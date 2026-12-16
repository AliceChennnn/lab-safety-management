from contextlib import nullcontext
from unittest.mock import patch

from django.core.paginator import Paginator
from django.http import QueryDict
from django.test import Client, SimpleTestCase
from django.urls import reverse

from accounts.models import User
from common.context import RequestContext

from .announcement_forms import EditAnnouncementForm, PublishAnnouncementForm, WithdrawAnnouncementForm


class AnnouncementFormTests(SimpleTestCase):
    data = {"title": "  标题 ", "content": " <text> "}
    current = {"title": "旧标题", "content": "正文", "revision_no": 3}

    def test_required_bounded_text(self):
        form = PublishAnnouncementForm(self.data)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data, {"title": "标题", "content": "<text>"})
        for key, limit in (("title", 100), ("content", 4000)):
            self.assertTrue(PublishAnnouncementForm(self.data | {key: "字" * limit}).is_valid())
            for value in (" ", "", "字" * limit + " ", "\x00"):
                self.assertFalse(PublishAnnouncementForm(self.data | {key: value}).is_valid())

    def test_multiline_content_limit_after_newline_normalization(self):
        expected = "甲\n乙\n" + "文" * 3996
        for newline in ("\r\n", "\r", "\n"):
            content = expected.replace("\n", newline)
            for form_class, kwargs in ((PublishAnnouncementForm, {}),
                                       (EditAnnouncementForm, {"announcement": self.current})):
                with self.subTest(newline=newline, form=form_class.__name__):
                    data = self.data | {"content": content}
                    if form_class is EditAnnouncementForm:
                        data["expected_revision_no"] = "3"
                    form = form_class(data, **kwargs)
                    self.assertTrue(form.is_valid(), form.errors)
                    self.assertEqual(form.cleaned_data["content"], expected)
                    too_long = form_class(data | {"content": content + "字"}, **kwargs)
                    self.assertTrue(too_long.has_error("content", "max_length"))

    def test_reject_overposting_duplicates_and_uploads(self):
        for field in ("lab_id", "published_by", "source", "status", "event_key", "expected_revision_no"):
            self.assertFalse(PublishAnnouncementForm(self.data | {field: "1"}).is_valid())
        self.assertFalse(PublishAnnouncementForm(QueryDict("title=a&title=b&content=c")).is_valid())
        self.assertFalse(PublishAnnouncementForm(self.data, files={"upload": object()}).is_valid())

    def test_edit_version_required_and_stale(self):
        def bind(value):
            return EditAnnouncementForm(self.data | {"expected_revision_no": value}, announcement=self.current)

        valid = bind("3")
        self.assertTrue(valid.is_valid(), valid.errors)
        self.assertEqual(valid.cleaned_data["expected_revision_no"], 3)
        self.assertTrue(bind("2").has_error("expected_revision_no", "stale"))
        for value in (None, "", "0", "-1", "3.5", "3.0", "03", str(2**32)):
            self.assertFalse(bind(value).is_valid())
        self.assertFalse(EditAnnouncementForm(QueryDict(
            "title=a&content=b&expected_revision_no=2&expected_revision_no=3",
        ), announcement=self.current).is_valid())

    def test_withdraw_requires_confirmation_only(self):
        self.assertTrue(WithdrawAnnouncementForm({"confirm": "on"}).is_valid())
        for data in ({}, {"confirm": "false"}, {"confirm": "no"}, {"confirm": "0"}, {"confirm": "on", "status": "PUBLISHED"}):
            self.assertFalse(WithdrawAnnouncementForm(data).is_valid())


class AnnouncementPageTests(SimpleTestCase):
    def test_read_only_routes(self):
        for prefix, ids in (("/announcements/", []), ("/labs/8/announcements/", [8])):
            for name, path, args in (("list", "", []), ("detail", "2/", [2]),
                                     ("manage", "manage/", []), ("manage_detail", "manage/2/", [2])):
                url = reverse("announcements:" + name, args=ids + args)
                self.assertEqual(url, prefix + path)
                self.assertEqual(self.client.post(url).status_code, 405)

    def test_manual_post_routes_reject_get_head_and_missing_csrf(self):
        client = Client(enforce_csrf_checks=True)
        for prefix in ([], [8]):
            for name, args in (("publish", []), ("edit", [2]), ("withdraw", [2])):
                url = reverse("announcements:" + name, args=prefix + args)
                self.assertEqual(client.get(url).status_code, 405)
                self.assertEqual(client.head(url).status_code, 405)
                self.assertEqual(client.post(url).status_code, 403)

    def test_global_render_escapes_text_and_uses_protected_forms(self):
        ctx = RequestContext(9, "a" * 32, "notice", None)
        admin = User(pk=9, account_type="ADMIN")
        row = dict(id=2, title="<Title>", content="<script>bad()</script>", source="MANUAL",
                   status="PUBLISHED", revision_no=3)
        for target in ("common.page_responses.request_context", "notice.announcement_views.request_context"):
            self.enterContext(patch(target, return_value=ctx))
        self.enterContext(patch("common.page_responses.read_session", return_value=nullcontext(admin)))
        self.enterContext(patch("notice.announcement_queries.announcement_page",
                                return_value=Paginator([row], 20).page(1)))
        self.enterContext(patch("notice.announcement_queries.get_manageable_announcement", return_value=row))
        self.enterContext(patch("notice.announcement_queries.get_announcement", return_value=row))
        listing = self.client.get("/announcements/manage/")
        self.assertContains(listing, "/announcements/manage/2/")
        self.assertContains(listing, "&lt;Title&gt;")
        self.assertContains(listing, 'method="post" action="/announcements/manage/publish/"')
        self.assertContains(listing, 'name="csrfmiddlewaretoken"')
        detail = self.client.get("/announcements/manage/2/")
        for operation in ("edit", "withdraw"):
            self.assertContains(detail, f'method="post" action="/announcements/manage/2/{operation}/"')
        self.assertNotContains(detail, "<fieldset disabled>")
        self.assertContains(detail, 'name="expected_revision_no" value="3"')
        self.assertNotContains(detail, "<script>bad()")
        public = self.client.get("/announcements/2/")
        self.assertContains(public, "&lt;script&gt;bad()&lt;/script&gt;")
        self.assertNotContains(public, "expected_revision_no")
        self.assertEqual(self.client.head("/announcements/").status_code, 200)
