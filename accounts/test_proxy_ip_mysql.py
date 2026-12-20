"""Targeted MySQL tests: audit source IP uses trusted proxy header only when configured."""

from django.test import TransactionTestCase, override_settings
from django.urls import reverse

from audit.models import AuditLog
from common.client_ip import resolve_client_ip


class TrustedProxyAuditSourceIpTests(TransactionTestCase):
    def _post_failed_login(self, remote_addr, proxy_header=None):
        extra = {"REMOTE_ADDR": remote_addr}
        if proxy_header is not None:
            extra["HTTP_X_LAB_SAFETY_CLIENT_IP"] = proxy_header
        return self.client.post(
            reverse("accounts:login"),
            {"username": "nobody-audit-ip", "password": "wrong-password"},
            **extra,
        )

    def test_trusted_proxy_client_ip_is_recorded_in_audit(self):
        with override_settings(TRUSTED_PROXY_IPS=("127.0.0.1", "::1")):
            response = self._post_failed_login("127.0.0.1", "203.0.113.42")
        self.assertEqual(response.status_code, 400, response.content.decode("utf-8", "replace")[-1500:])
        event = AuditLog.objects.filter(action="AUTH_LOGIN").order_by("-id").first()
        self.assertIsNotNone(event)
        self.assertEqual(event.source_ip, "203.0.113.42")

    def test_trusted_proxy_ipv6_client_ip_is_recorded_in_audit(self):
        with override_settings(TRUSTED_PROXY_IPS=("::1",)):
            self._post_failed_login("::1", "2001:db8::7")
        event = AuditLog.objects.filter(action="AUTH_LOGIN").order_by("-id").first()
        self.assertEqual(event.source_ip, "2001:db8::7")

    def test_untrusted_peer_cannot_spoof_audit_source_ip(self):
        with override_settings(TRUSTED_PROXY_IPS=("127.0.0.1", "::1")):
            self._post_failed_login("198.51.100.8", "203.0.113.99")
        event = AuditLog.objects.filter(action="AUTH_LOGIN").order_by("-id").first()
        self.assertEqual(event.source_ip, "198.51.100.8")

    def test_missing_or_invalid_or_multivalue_header_falls_back_to_peer(self):
        for header in (None, "", "not-an-ip", "203.0.113.9, 198.51.100.4"):
            with self.subTest(header=header), override_settings(TRUSTED_PROXY_IPS=("127.0.0.1",)):
                AuditLog.objects.all().delete()
                self._post_failed_login("127.0.0.1", header)
                event = AuditLog.objects.filter(action="AUTH_LOGIN").order_by("-id").first()
                self.assertEqual(event.source_ip, "127.0.0.1")

    def test_default_settings_do_not_trust_forwarded_client_ip(self):
        from django.conf import settings
        self.assertEqual(list(getattr(settings, "TRUSTED_PROXY_IPS", [])), [])
        self.assertEqual(resolve_client_ip("127.0.0.1", "203.0.113.9", []), "127.0.0.1")