from datetime import timedelta
from unittest.mock import MagicMock, Mock, patch

from django.contrib.auth.models import AnonymousUser
from django.core.management import call_command, get_commands
from django.core.management.base import CommandError
from django.db import DatabaseError
from django.db.transaction import TransactionManagementError
from django.db.utils import InterfaceError
from django.http import HttpResponse
from django.test import Client, SimpleTestCase
from django.test.client import RequestFactory
from django.utils import timezone

from accounts.middleware import AuthenticationSessionMiddleware
from accounts.models import User
from accounts import permissions, services
from accounts.permissions import _validate_session
from accounts.services import LoginResult, _account_transaction, _login_denial, change_password
from common.context import RequestContext
from common.exceptions import AuthRequired, CommitOutcomeUnknown, PostCommitError, ServiceUnavailable


class SessionPolicyTests(SimpleTestCase):
    def setUp(self):
        self.now = timezone.now()
        self.user = User(id=3, username="researcher", session_version=2)
        self.session = Mock(expire_date=self.now + timedelta(minutes=30))
        self.session.get_decoded.return_value = {
            "user_id": 3, "session_version": 2, "last_activity_at": self.now.isoformat(),
        }

    def test_idle_boundary_is_half_open(self):
        self.assertEqual(_validate_session(self.user, self.session, self.now), self.now)
        with self.assertRaises(AuthRequired):
            _validate_session(self.user, self.session, self.now + timedelta(minutes=30))

    def test_temporary_lock_does_not_invalidate_current_session(self):
        self.user.locked_until = self.now + timedelta(minutes=10)
        self.assertEqual(_validate_session(self.user, self.session, self.now), self.now)

    def test_disabled_changed_version_or_different_owner_rejected(self):
        for field, value in (("is_active", False), ("session_version", 3), ("pk", 4)):
            with self.subTest(field=field):
                original = getattr(self.user, field)
                setattr(self.user, field, value)
                with self.assertRaises(AuthRequired):
                    _validate_session(self.user, self.session, self.now)
                setattr(self.user, field, original)

    @patch("accounts.services._account_transaction")
    @patch("accounts.services.check_password", return_value=True)
    def test_password_change_rechecks_idle_deadline_after_hashing(self, check, atomic):
        ctx = RequestContext(self.user.pk, "a" * 32, "req-1", None)
        before_deadline = self.now + timedelta(minutes=29)
        with (
            patch("accounts.services._locked_identity",
                  return_value=(self.user, self.session, before_deadline, self.now)),
            patch("accounts.services.timezone.now", return_value=self.now + timedelta(minutes=30)),
            patch.object(self.user, "set_password") as hash_password,
            patch.object(self.user, "save") as save,
            self.assertRaises(AuthRequired),
        ):
            change_password(ctx, old_password="Sample-Example23!", new_password="Different-Example91!")
        hash_password.assert_called_once()
        save.assert_not_called()
        self.session.delete.assert_not_called()


class LoginPolicyTests(SimpleTestCase):
    def test_fifth_failure_locks_without_extending_and_expiry_restarts_count(self):
        user = User(username="researcher", failed_login_count=4)
        now = timezone.now()
        with patch.object(user, "save"):
            self.assertEqual(_login_denial(user, False, User.AccountType.BUSINESS, now), "LOGIN_REJECTED")
            lock_end = now + timedelta(minutes=10)
            self.assertEqual(user.locked_until, lock_end)
            self.assertEqual(_login_denial(user, True, User.AccountType.BUSINESS, now), "LOGIN_LOCKED")
            self.assertEqual(user.locked_until, lock_end)
            self.assertEqual(_login_denial(user, False, User.AccountType.BUSINESS, lock_end), "LOGIN_REJECTED")
            self.assertEqual(user.failed_login_count, 1)
            self.assertIsNone(user.locked_until)


class SharedSessionInterfaceTests(SimpleTestCase):
    def setUp(self):
        self.ctx = RequestContext(3, "a" * 32, "req-1", None)
        self.start = timezone.now()
        self.user = User(pk=3, session_version=2)
        self.row = Mock(expire_date=self.start + timedelta(minutes=30))
        self.row.get_decoded.return_value = {
            "user_id": self.user.pk, "session_version": self.user.session_version,
            "last_activity_at": self.start.isoformat(),
        }

    @patch("accounts.permissions._session_for_key")
    def test_lock_requires_transaction_then_locks_and_verifies_owner(self, read):
        with self.assertRaises(TransactionManagementError):
            permissions.lock_session(self.ctx)
        read.assert_not_called()
        read.return_value = self.row
        with patch("accounts.permissions.connection.in_atomic_block", True):
            self.assertIsNone(permissions.lock_session(self.ctx))
            read.assert_called_once_with(self.ctx.session_key, lock=True)
            for other in (None, Mock(get_decoded=Mock(return_value={"user_id": 9}))):
                with self.subTest(row=other), self.assertRaises(AuthRequired):
                    read.return_value = other
                    permissions.lock_session(self.ctx)

    @patch("accounts.services._session_for_key")
    @patch("accounts.services.User.objects.filter")
    def test_interactive_refresh_uses_fresh_identity_and_updates_only_existing_row(self, users, rows):
        users.return_value.first.return_value = self.user
        rows.return_value = self.row
        with patch("accounts.services.connection.in_atomic_block", True):
            now = self.start + timedelta(minutes=29)
            self.assertIs(services.refresh_locked_session(self.ctx, now=now), self.user)
        self.assertEqual(self.row.expire_date, now + timedelta(minutes=30))
        self.row.save.assert_called_once_with(update_fields=["session_data", "expire_date"], force_update=True)

    @patch("accounts.services._session_for_key")
    @patch("accounts.services.User.objects.filter")
    def test_interactive_refresh_rejects_idle_cutoff_and_deleted_session(self, users, rows):
        users.return_value.first.return_value = self.user
        self.row.expire_date = self.start + timedelta(minutes=60)
        with patch("accounts.services.connection.in_atomic_block", True):
            rows.return_value = self.row
            with self.assertRaises(AuthRequired):
                services.refresh_locked_session(self.ctx, now=self.start + timedelta(minutes=30))
            rows.return_value = None
            with self.assertRaises(AuthRequired):
                services.refresh_locked_session(self.ctx, now=self.start + timedelta(minutes=29))
        self.row.save.assert_not_called()

    @patch("accounts.services._session_for_key")
    @patch("accounts.services.User.objects.filter")
    def test_delayed_activity_sample_does_not_move_last_activity_backwards(self, users, rows):
        users.return_value.first.return_value = self.user
        rows.return_value = self.row
        with patch("accounts.services.connection.in_atomic_block", True):
            services.refresh_locked_session(self.ctx, now=self.start - timedelta(seconds=1))
        self.row.save.assert_not_called()


class ManagementCommandTests(SimpleTestCase):
    def test_createsuperuser_resolves_to_project_and_rejects_both_modes(self):
        self.assertEqual(get_commands()["createsuperuser"], "accounts")
        for args in ((), ("--noinput", "--username", "operator")):
            with self.subTest(args=args), self.assertRaisesMessage(CommandError, "create_platform_admin"):
                call_command("createsuperuser", *args)

    def test_django_resolves_changepassword_to_the_blocked_project_command(self):
        self.assertEqual(get_commands()["changepassword"], "accounts")
        with self.assertRaisesMessage(CommandError, "请使用项目的改密流程"):
            call_command("changepassword", "researcher", skip_checks=True)


class AccountTransactionTests(SimpleTestCase):
    @patch("accounts.services.observed_outer_transaction")
    def test_commit_failure_is_unknown_and_discards_the_connection(self, atomic):
        atomic.return_value.__enter__.side_effect = CommitOutcomeUnknown()
        with self.assertRaises(CommitOutcomeUnknown), _account_transaction("req-1"):
            pass
        atomic.assert_called_once_with(request_id="req-1")

    @patch("accounts.services.observed_outer_transaction", return_value=MagicMock())
    def test_body_failure_is_reported_separately_from_unknown_commit(self, atomic):
        with self.assertRaises(ServiceUnavailable), _account_transaction("req-1"):
            raise DatabaseError()


class SessionMiddlewareTests(SimpleTestCase):
    @patch("accounts.middleware.SessionStore")
    def test_response_never_saves_a_modified_session(self, store):
        def endpoint(request):
            request.session.modified = True
            return HttpResponse()

        response = AuthenticationSessionMiddleware(endpoint)(RequestFactory().get("/"))
        store.return_value.save.assert_not_called()
        self.assertNotIn("sessionid", response.cookies)
        self.assertIn("Cookie", response.headers["Vary"])

    @patch("accounts.middleware._request_user", return_value=AnonymousUser())
    def test_lazy_invalidation_respects_failed_responses_and_replacement_cookies(self, user):
        for status, replacement in ((200, None), (503, None), (200, "b" * 32)):
            with self.subTest(status=status, replacement=bool(replacement)):
                def endpoint(request):
                    self.assertFalse(request.user.is_authenticated)
                    response = HttpResponse(status=status)
                    if replacement is not None:
                        response.set_cookie("sessionid", replacement)
                    return response

                request = RequestFactory().get("/")
                request.COOKIES["sessionid"] = "a" * 32
                response = AuthenticationSessionMiddleware(endpoint)(request)
                if status == 503:
                    self.assertNotIn("sessionid", response.cookies)
                elif replacement is not None:
                    self.assertEqual(response.cookies["sessionid"].value, replacement)
                else:
                    self.assertNotIn("sessionid", response.cookies)


class AuthenticationEndpointTests(SimpleTestCase):
    def setUp(self):
        self.client = Client()
        self.credentials = {"username": "researcher", "password": "Sample123-example!"}

    @patch("accounts.views.authenticate_login", return_value=LoginResult())
    def test_login_endpoints_use_fixed_account_types_and_same_error(self, login):
        bodies = []
        for url, kind in (("/login/", User.AccountType.BUSINESS), ("/platform/login/", User.AccountType.ADMIN)):
            response = self.client.post(url, {**self.credentials, "account_type": "CUSTOM"})
            self.assertEqual(response.status_code, 400)
            self.assertNotIn("sessionid", response.cookies)
            self.assertEqual(login.call_args.kwargs["expected_type"], kind)
            bodies.append(response.context["error"])
        self.assertEqual(*bodies)

    def assert_login_error(self, error, status, code, message):
        self.client.cookies["sessionid"] = "a" * 32
        with patch("accounts.views.authenticate_login", side_effect=error) as login:
            response = self.client.post("/login/", self.credentials)
        login.assert_called_once()
        self.assertContains(response, f"<code>{code}</code>", status_code=status)
        self.assertContains(response, message, status_code=status)
        self.assertNotContains(response, "private-database-detail", status_code=status)
        self.assertNotIn("sessionid", response.cookies)
        return response

    def test_unknown_commit_prompts_for_status_check(self):
        self.assert_login_error(CommitOutcomeUnknown(), 503, "COMMIT_OUTCOME_UNKNOWN",
                                "请先查询当前状态，不要重复提交。")

    def test_post_commit_error_reports_confirmed_commit(self):
        self.assert_login_error(PostCommitError(), 503, "POST_COMMIT_ERROR",
                                "操作已提交，但后续处理失败。请不要重复提交。")

    def test_service_unavailable_reports_no_commit(self):
        for error in (ServiceUnavailable(), InterfaceError("private-database-detail")):
            with self.subTest(error=type(error)):
                self.assert_login_error(error, 503, "SERVICE_UNAVAILABLE", "本次操作未提交。")

    def test_transaction_management_error_does_not_claim_rollback(self):
        response = self.assert_login_error(TransactionManagementError("private-database-detail"),
                                           500, "TRANSACTION_MANAGEMENT_ERROR", "系统内部错误")
        self.assertNotContains(response, "SERVICE_UNAVAILABLE", status_code=500)
        self.assertNotContains(response, "未提交", status_code=500)

    @patch("accounts.views.authenticate_login", side_effect=CommitOutcomeUnknown)
    def test_unknown_commit_does_not_send_session_cookie(self, login):
        self.client.cookies["sessionid"] = "a" * 32
        response = self.client.post("/login/", self.credentials)
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("sessionid", response.cookies)

    @patch("accounts.views.authenticate_login", return_value=LoginResult(session_key="a" * 32))
    def test_confirmed_login_sets_secure_cookie_and_rotates_csrf(self, login):
        response = self.client.post("/login/", self.credentials, secure=True)
        self.assertEqual(response.status_code, 302)
        cookie = response.cookies["sessionid"]
        self.assertTrue(cookie["httponly"])
        self.assertTrue(cookie["secure"])
        self.assertEqual(cookie["samesite"], "Lax")
        self.assertIn("csrftoken", response.cookies)

    def test_post_requires_csrf_and_logout_get_is_disallowed(self):
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(client.post("/login/", self.credentials).status_code, 403)
        self.assertEqual(client.get("/logout/").status_code, 405)

    @patch("accounts.views.logout_current")
    @patch("accounts.middleware._request_user")
    def test_platform_logout_redirects_to_platform_login(self, current_user, logout):
        current_user.return_value = User(pk=5, account_type=User.AccountType.ADMIN)
        self.client.cookies["sessionid"] = "a" * 32
        response = self.client.post("/logout/")
        self.assertRedirects(response, "/platform/login/", fetch_redirect_response=False)
        self.assertNotIn("sessionid", response.cookies)
        self.assertEqual(logout.call_args.args[0].actor_id, 5)

    @patch("accounts.views.record_denial")
    @patch("accounts.middleware._session_for_key", return_value=None)
    def test_confirmed_missing_session_does_not_delete_concurrent_login_cookie(self, session, audit):
        for value in ("a" * 32, ""):
            with self.subTest(value=value):
                self.client.cookies["sessionid"] = value
                response = self.client.get("/")
                self.assertRedirects(response, "/login/", fetch_redirect_response=False)
                self.assertNotIn("sessionid", response.cookies)

    @patch("accounts.middleware._session_for_key", side_effect=DatabaseError)
    def test_session_database_failure_preserves_cookie(self, session):
        self.client.cookies["sessionid"] = "a" * 32
        response = self.client.get("/")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("sessionid", response.cookies)

    @patch("accounts.views.authenticate_login", return_value=LoginResult(session_key="b" * 32))
    @patch("accounts.views.record_denial")
    @patch("accounts.middleware._request_user", return_value=AnonymousUser())
    def test_late_invalid_response_keeps_the_browser_new_login(self, user, audit, login):
        stale = self.client.get("/", HTTP_COOKIE="sessionid=" + "a" * 32)
        logged_in = self.client.post("/login/", self.credentials)
        self.assertEqual(logged_in.cookies["sessionid"].value, "b" * 32)
        self.client.cookies.update(stale.cookies)
        self.assertEqual(self.client.cookies["sessionid"].value, "b" * 32)

    @patch("accounts.views.authenticate_login", return_value=LoginResult(session_key="b" * 32))
    @patch("accounts.views.logout_current")
    @patch("accounts.middleware._request_user")
    def test_late_logout_response_keeps_the_browser_new_login(self, user, logout, login):
        user.return_value = User(pk=5)
        self.client.cookies["sessionid"] = "a" * 32
        logged_out = self.client.post("/logout/")
        self.client.post("/login/", self.credentials)
        self.client.cookies.update(logged_out.cookies)
        self.assertEqual(self.client.cookies["sessionid"].value, "b" * 32)
