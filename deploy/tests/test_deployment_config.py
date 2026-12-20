"""部署模板与生产配置的本地静态/子进程检查。

这些检查不连接 MySQL、不启动 systemd/Nginx/Gunicorn，不能替代云端维护窗口验收。
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DEPLOY = REPO / "deploy"


def read_text(path):
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


class ProductionSettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.static_dir = tempfile.mkdtemp(prefix="lab-safety-static-")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.static_dir, ignore_errors=True)

    def base_env(self):
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("DJANGO_", "MYSQL_"))
        }
        env.update(
            {
                "DJANGO_SETTINGS_MODULE": "config.production_settings",
                "DJANGO_DEBUG": "0",
                "DJANGO_SECRET_KEY": "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8S9t0U1v2W3x4",
                "DJANGO_ALLOWED_HOSTS": "lab-safety.example.com",
                "DJANGO_CSRF_TRUSTED_ORIGINS": "https://lab-safety.example.com",
                "DJANGO_SECURE_SSL_REDIRECT": "1",
                "DJANGO_SECURE_HSTS_SECONDS": "0",
                "DJANGO_STATIC_ROOT": self.static_dir,
                "MYSQL_DATABASE": "lab_safety_prod",
                "MYSQL_USER": "lab_safety_app",
                "MYSQL_PASSWORD": "not-a-real-password",
            }
        )
        return env

    def run_settings(self, overrides=None, remove=()):
        env = self.base_env()
        for key in remove:
            env.pop(key, None)
        if overrides:
            env.update(overrides)
        code = (
            "import config.production_settings as s; "
            "print(s.DEBUG, s.SECURE_SSL_REDIRECT, s.STATIC_ROOT)"
        )
        return subprocess.run(
            [sys.executable, "-c", code],
            cwd=REPO,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )

    def assert_rejected(self, overrides=None, remove=()):
        result = self.run_settings(overrides=overrides, remove=remove)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("ImproperlyConfigured", result.stderr)

    def test_valid_production_settings_load(self):
        result = self.run_settings()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        first_line = result.stdout.strip().splitlines()[0]
        self.assertTrue(first_line.startswith("False True "), first_line)

    def test_rejects_any_enabled_debug_value(self):
        for value in ("1", "true", "TRUE", "yes", "on", " 1 ", "maybe", " "):
            with self.subTest(value=value):
                self.assert_rejected({"DJANGO_DEBUG": value})
        for value in ("0", "false", "off"):
            with self.subTest(valid_value=value):
                result = self.run_settings({"DJANGO_DEBUG": value})
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_rejects_weak_or_placeholder_secret(self):
        for value in (
            "short-secret",
            "x" * 31,
            "x" * 32 + " ",
            "CHANGE_ME_" + "x" * 40,
            "django-insecure-" + "x" * 40,
            "YOUR_SECRET_" + "x" * 40,
            "A" * 20 + " " + "B" * 20,
        ):
            with self.subTest(value=value):
                self.assert_rejected({"DJANGO_SECRET_KEY": value})

    def test_rejects_unsafe_allowed_hosts(self):
        for value in (
            "",
            "*",
            "*.example.com",
            ".example.com",
            "example.com/path",
            "http://example.com",
            "example.com, *.example.com",
            "example.com, bad host",
        ):
            with self.subTest(value=value):
                self.assert_rejected({"DJANGO_ALLOWED_HOSTS": value})
        result = self.run_settings({"DJANGO_ALLOWED_HOSTS": "lab-safety.example.com,127.0.0.1"})
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_rejects_unsafe_csrf_origins(self):
        for value in (
            "",
            "http://lab-safety.example.com",
            "https://lab-safety.example.com/",
            "https://lab-safety.example.com/path",
            "https://lab-safety.example.com?x=1",
            "https://lab-safety.example.com#fragment",
            "https://*.example.com",
            "https://user@example.com",
            "https://example.com:bad",
        ):
            with self.subTest(value=value):
                self.assert_rejected({"DJANGO_CSRF_TRUSTED_ORIGINS": value})
        result = self.run_settings(
            {"DJANGO_CSRF_TRUSTED_ORIGINS": "https://lab-safety.example.com,https://example.com:8443"}
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_rejects_unsafe_transport_and_hsts_settings(self):
        for value in ("0", "false", "off", "maybe"):
            with self.subTest(ssl_redirect=value):
                self.assert_rejected({"DJANGO_SECURE_SSL_REDIRECT": value})
        for value in ("-1", "63072001", "not-an-int"):
            with self.subTest(hsts_seconds=value):
                self.assert_rejected({"DJANGO_SECURE_HSTS_SECONDS": value})
        self.assert_rejected(
            {
                "DJANGO_SECURE_HSTS_SECONDS": "0",
                "DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS": "1",
            }
        )
        self.assert_rejected(
            {
                "DJANGO_SECURE_HSTS_SECONDS": "0",
                "DJANGO_SECURE_HSTS_PRELOAD": "1",
            }
        )
        result = self.run_settings(
            {
                "DJANGO_SECURE_HSTS_SECONDS": "3600",
                "DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS": "1",
            }
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_rejects_unsafe_static_root(self):
        for value in (
            "relative/static",
            "/var/lib/../etc/lab-safety",
            "/",
            str(REPO / "static"),
            str(REPO),
        ):
            with self.subTest(value=value):
                self.assert_rejected({"DJANGO_STATIC_ROOT": value})
        result = self.run_settings({"DJANGO_STATIC_ROOT": self.static_dir})
        self.assertEqual(result.returncode, 0, result.stderr)


class DeploymentTemplateTests(unittest.TestCase):
    def test_systemd_services_are_non_root_hardened_and_use_real_commands(self):
        services = [
            "lab-safety-web.service",
            "lab-safety-due-events.service",
            "lab-safety-reminders.service",
            "lab-safety-backup.service",
        ]
        for name in services:
            with self.subTest(unit=name):
                text = read_text(DEPLOY / "systemd" / name)
                self.assertIn("User=lab-safety", text)
                self.assertIn("Group=lab-safety", text)
                self.assertNotIn("User=root", text)
                self.assertIn("NoNewPrivileges=true", text)
                self.assertIn("ProtectSystem=strict", text)
                self.assertIn("PrivateTmp=true", text)

        web = read_text(DEPLOY / "systemd" / "lab-safety-web.service")
        for fragment in (
            "gunicorn",
            "config.wsgi:application",
            "--bind 127.0.0.1:8001",
            "--workers 2",
            "--forwarded-allow-ips 127.0.0.1",
        ):
            self.assertIn(fragment, web)

        due = read_text(DEPLOY / "systemd" / "lab-safety-due-events.service")
        self.assertIn(
            "manage.py process_due_events --batch-size 25 --max-batches 10",
            due,
        )
        self.assertIn("TimeoutStartSec=50", due)
        reminders = read_text(DEPLOY / "systemd" / "lab-safety-reminders.service")
        self.assertIn("manage.py send_business_reminders --batch-size 25", reminders)
        self.assertIn("TimeoutStartSec=50", reminders)
        backup = read_text(DEPLOY / "systemd" / "lab-safety-backup.service")
        self.assertIn("backup-mysql.sh", backup)
        self.assertIn("ReadWritePaths=/var/backups/lab-safety", backup)
        self.assertIn("Environment=BACKUP_MY_CNF=/etc/lab-safety/backup-my.cnf", backup)

        self.assertTrue((REPO / "common/management/commands/process_due_events.py").exists())
        self.assertTrue((REPO / "common/management/commands/send_business_reminders.py").exists())
        due_source = read_text(REPO / "common/management/commands/process_due_events.py")
        reminder_source = read_text(REPO / "common/management/commands/send_business_reminders.py")
        self.assertIn("--batch-size", due_source)
        self.assertIn("--max-batches", due_source)
        self.assertIn("--batch-size", reminder_source)

        for name, expected in (
            ("lab-safety-due-events.timer", "lab-safety-due-events.service"),
            ("lab-safety-reminders.timer", "lab-safety-reminders.service"),
        ):
            timer = read_text(DEPLOY / "systemd" / name)
            self.assertIn("OnCalendar=*-*-* *:*:00", timer)
            self.assertIn("Persistent=false", timer)
            self.assertIn(f"Unit={expected}", timer)
        backup_timer = read_text(DEPLOY / "systemd" / "lab-safety-backup.timer")
        self.assertIn("OnCalendar=*-*-* 03:30:00", backup_timer)
        self.assertIn("Persistent=true", backup_timer)

    def test_nginx_has_isolated_server_security_headers_and_login_limits(self):
        text = read_text(DEPLOY / "nginx" / "lab-safety.conf")
        self.assertIn("server_name lab-safety.example.com;", text)
        self.assertNotIn("default_server", text)
        self.assertIn("return 301 https://$host$request_uri;", text)
        self.assertIn("listen 443 ssl", text)
        self.assertIn("ssl_protocols TLSv1.2 TLSv1.3;", text)
        self.assertIn("limit_req_zone $binary_remote_addr zone=lab_safety_login:10m rate=20r/m;", text)
        self.assertGreaterEqual(text.count("limit_req zone=lab_safety_login burst=10 nodelay;"), 2)
        self.assertGreaterEqual(text.count("proxy_set_header X-Forwarded-Proto $scheme;"), 3)
        self.assertIn("proxy_pass http://127.0.0.1:8001;", text)
        self.assertIn("alias /var/lib/lab-safety/static/;", text)
        self.assertIn("autoindex off;", text)

        static_block = text.split("location /static/ {", 1)[1].split("}", 1)[0]
        for header in (
            'add_header X-Content-Type-Options "nosniff" always;',
            'add_header X-Frame-Options "DENY" always;',
            'add_header Referrer-Policy "same-origin" always;',
        ):
            self.assertIn(header, static_block)

    def test_mysql_templates_follow_least_privilege(self):
        sql = read_text(DEPLOY / "mysql" / "create-database-and-users.sql.example")
        for account in (
            "'lab_safety_app'@'127.0.0.1'",
            "'lab_safety_migrator'@'127.0.0.1'",
            "'lab_safety_backup'@'127.0.0.1'",
            "'lab_safety_restore'@'127.0.0.1'",
        ):
            self.assertIn(account, sql)
        self.assertIn("ON `lab\\_safety\\_restore\\_%`.*", sql)
        grant_lines = [line for line in sql.splitlines() if "GRANT " in line.upper()]
        for line in grant_lines:
            lowered = line.lower()
            self.assertNotIn("lab4", lowered)
            self.assertNotIn("all privileges", lowered)
            self.assertNotIn("with grant option", lowered)

        restore_cnf = read_text(DEPLOY / "mysql" / "restore-admin-my.cnf.example")
        self.assertIn("user=lab_safety_restore", restore_cnf)
        backup_cnf = read_text(DEPLOY / "mysql" / "backup-my.cnf.example")
        self.assertIn("user=lab_safety_backup", backup_cnf)
        self.assertIn("0640 root:lab-safety", backup_cnf)

    def test_deployment_files_are_lf_and_contain_no_real_secrets(self):
        files = [
            REPO / "config" / "production_settings.py",
            *(
                path
                for path in DEPLOY.rglob("*")
                if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc"
            ),
        ]
        forbidden = [
            re.compile(r"BEGIN [A-Z ]*PRIVATE KEY"),
            re.compile(r"ssh-(rsa|ed25519) [A-Za-z0-9+/]{40,}"),
            re.compile(r"AKIA[0-9A-Z]{16}"),
        ]
        for path in files:
            with self.subTest(path=path.relative_to(REPO)):
                data = path.read_bytes()
                self.assertNotIn(b"\r\n", data)
                text = data.decode("utf-8")
                for pattern in forbidden:
                    self.assertIsNone(pattern.search(text), path)
                if path.name.endswith(".example") and path.suffix != ".sql":
                    for line in text.splitlines():
                        stripped = line.strip()
                        if stripped.lower().startswith(("password=", "user=")):
                            self.assertNotIn("password=real", stripped.lower())


if __name__ == "__main__":
    unittest.main()