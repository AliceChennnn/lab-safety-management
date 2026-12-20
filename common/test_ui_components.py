"""Public template contracts without database access."""

from unittest.mock import patch

from django import forms
from django.contrib.messages import constants
from django.contrib.messages.storage.base import Message
from django.core.paginator import Paginator
from django.template.loader import render_to_string
from django.test import Client, RequestFactory, SimpleTestCase
from django.urls import reverse

from accounts.forms import BusinessRegistrationForm
from accounts.services import LoginResult
from accounts.views import LoginForm, PasswordChangeForm


class PublicComponentTests(SimpleTestCase):
    def test_result_preserves_optional_links_and_escapes_details(self):
        context = {"message": "<script>bad()</script>"}
        template = "components/operation_result.html"
        html = render_to_string(template, context)
        self.assertIn('role="alert"', html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn(reverse("accounts:home"), html)
        self.assertNotIn('href=""', html)
        context.update(result_url="/items/", result_label="查看列表", result_hint="<详情>")
        html = render_to_string(template, context)
        self.assertIn('href="/items/">查看列表', html)
        self.assertIn("&lt;详情&gt;", html)

    def test_confirmation_is_read_only_and_escaped(self):
        html = render_to_string("components/confirmation.html", {"consequence": "<影响>"})
        self.assertIn("&lt;影响&gt;", html)
        self.assertNotIn("<form", html)
        self.assertNotIn("<button", html)

    def test_breadcrumb_requires_both_parent_values(self):
        template = "components/page_header.html"
        context = {"heading": "详情", "parent_url": "/items/"}
        self.assertNotIn("<nav", render_to_string(template, context))
        context["parent_label"] = "列表"
        html = render_to_string(template, context)
        self.assertIn('aria-current="page">详情', html)
        self.assertIn('href="/items/">列表', html)

    def test_messages_have_text_and_escape_content(self):
        request = RequestFactory().get("/")
        messages = [Message(constants.ERROR, "<错误>"), Message(constants.SUCCESS, "保存完成")]
        html = render_to_string("components/messages.html", {"messages": messages}, request)
        self.assertIn('aria-live="polite"', html)
        self.assertIn("<strong>错误</strong>", html)
        self.assertIn("&lt;错误&gt;", html)
        self.assertIn("<strong>成功</strong>", html)

    def test_invalid_field_retains_label_error_and_help(self):
        class ExampleForm(forms.Form):
            name = forms.CharField(label="名称", help_text="填写名称")

        html = render_to_string("components/form_fields.html", {"form": ExampleForm({})})
        for fragment in ('for="id_name"', 'aria-invalid="true"', 'id="id_name_error"',
                         'id="id_name_helptext"', 'name="name"'):
            self.assertIn(fragment, html)

    def test_pagination_retains_filters(self):
        request = RequestFactory().get("/?state=pending&page=2")
        page = Paginator(range(3), 1).page(2)
        html = render_to_string("components/pagination.html", {"page_obj": page}, request)
        self.assertIn("state=pending&amp;page=1", html)
        self.assertIn("state=pending&amp;page=3", html)
        self.assertIn('aria-current="page"', html)

    def test_workspace_retains_keyboard_and_logout_controls(self):
        request = RequestFactory().get("/")
        html = render_to_string("workspace.html", request=request)
        for fragment in ('href="#main-content"', 'id="main-content" tabindex="-1"',
                         'aria-controls="site-sidebar-nav"', 'id="site-sidebar-nav"',
                         'name="csrfmiddlewaretoken"', 'method="post"'):
            self.assertIn(fragment, html)


class AccountTemplateTests(SimpleTestCase):
    def test_four_forms_keep_post_target_fields_and_entry_links(self):
        for name, form_class, passwords in (
            ("login", LoginForm, ("password",)),
            ("platform_login", LoginForm, ("password",)),
            ("register", BusinessRegistrationForm, ("password1", "password2")),
            ("password_change", PasswordChangeForm, ("old_password", "new_password", "confirmation")),
        ):
            with self.subTest(name=name):
                request = RequestFactory().get(reverse("accounts:" + name))
                form = form_class()
                html = render_to_string("accounts/form.html", {"form": form, "title": name}, request)
                self.assertIn('<form method="post">', html)
                self.assertIn('name="csrfmiddlewaretoken"', html)
                self.assertEqual(html.count('type="password"'), len(passwords))
                for field in form:
                    self.assertIn(f'name="{field.name}"', html)
                for field in passwords:
                    self.assertIn(f'type="password" name="{field}"', html)
                for entry in ("login", "platform_login", "register"):
                    self.assertIn(f'href="{reverse("accounts:" + entry)}"', html)

    def test_form_retains_hidden_help_errors_and_escaping(self):
        class ExampleForm(forms.Form):
            value = forms.CharField(help_text="填写内容")
            marker = forms.CharField(widget=forms.HiddenInput)

        form = ExampleForm({"marker": '"><script>bad()</script>'})
        form.add_error(None, "非字段错误")
        html = render_to_string("accounts/form.html", {"form": form}, RequestFactory().get("/"))
        self.assertIn('type="hidden" name="marker"', html)
        self.assertIn("填写内容", html)
        self.assertIn("非字段错误", html)
        self.assertIn('id="id_value_error"', html)
        self.assertNotIn("<script>bad()", html)

    def test_no_form_error_escapes_and_has_no_submit(self):
        html = render_to_string("accounts/form.html", {
            "title": "操作提示", "error": "<消息>", "error_code": "<CODE>",
        })
        self.assertIn("<h1>操作提示</h1>", html)
        self.assertIn('role="alert"', html)
        self.assertIn("<code>&lt;CODE&gt;</code>", html)
        self.assertIn("&lt;消息&gt;", html)
        self.assertNotIn("<form", html)
        self.assertNotIn('type="submit"', html)
        self.assertIn('aria-label="账号入口"', html)

    def test_missing_csrf_rejected_on_all_four_routes(self):
        client = Client(enforce_csrf_checks=True)
        for name in ("login", "platform_login", "register", "password_change"):
            with self.subTest(name=name):
                response = client.post(reverse("accounts:" + name), {})
                self.assertEqual(response.status_code, 403)

    @patch("accounts.views.authenticate_login", return_value=LoginResult())
    def test_login_failures_keep_generic_alert_and_clear_password(self, authenticate):
        client = Client(enforce_csrf_checks=True)
        for name in ("login", "platform_login"):
            url = reverse("accounts:" + name)
            token = client.get(url).cookies["csrftoken"].value
            response = client.post(url, {
                "csrfmiddlewaretoken": token, "username": "example", "password": "test-input-only",
            })
            self.assertContains(response, 'role="alert"', status_code=400)
            self.assertContains(response, "无法登录，请检查账号或密码。", status_code=400)
            self.assertNotContains(response, "test-input-only", status_code=400)
            self.assertNotIn("sessionid", response.cookies)
        self.assertEqual(authenticate.call_count, 2)
