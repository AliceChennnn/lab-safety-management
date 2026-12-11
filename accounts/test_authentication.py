from datetime import timedelta
from unittest.mock import MagicMock, Mock, patch

from django.db import DatabaseError
from django.db.utils import InterfaceError
from django.http import HttpResponse
from django.test import Client, SimpleTestCase
from django.test.client import RequestFactory
from django.utils import timezone

from accounts.middleware import AuthenticationSessionMiddleware
from accounts.models import User
from accounts.permissions import _validate_session
from accounts.services import LoginResult, _account_transaction, _login_denial, change_password
from common.context import RequestContext
from common.exceptions import AuthRequired, CommitOutcomeUnknown, ServiceUnavailable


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


class AccountTransactionTests(SimpleTestCase):
    @patch("accounts.services.connection")
    @patch("accounts.services.transaction.atomic")
    def test_commit_failure_is_unknown_and_discards_the_connection(self, atomic, connection):
        connection.in_atomic_block = connection.needs_rollback = False
        connection.get_autocommit.return_value = True
        atomic.return_value.__exit__.side_effect = InterfaceError()
        with self.assertLogs("accounts.services", "ERROR") as logs:
            with self.assertRaises(CommitOutcomeUnknown), _account_transaction("req-1"):
                pass
        self.assertIn("COMMIT_OUTCOME_UNKNOWN request_id=req-1", logs.output[0])
        connection.close.assert_called_once_with()

    @patch("accounts.services.connection")
    @patch("accounts.services.transaction.atomic", return_value=MagicMock())
    def test_body_failure_is_reported_separately_from_unknown_commit(self, atomic, connection):
        connection.in_atomic_block = connection.needs_rollback = False
        connection.get_autocommit.return_value = True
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

    @patch("accounts.views.authenticate_login", side_effect=CommitOutcomeUnknown)
    def test_unknown_commit_does_not_send_session_cookie(self, login):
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
        self.assertEqual(response.cookies["sessionid"]["max-age"], 0)
        self.assertEqual(logout.call_args.args[0].actor_id, 5)
