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
GUIDE = REPO / "docs" / "deployment-guide.md"


def read_text(path):
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def section_between(text, start_marker, end_marker=None):
    start = text.index(start_marker)
    if end_marker is None:
        return text[start:]
    end = text.index(end_marker, start + len(start_marker))
    return text[start:end]


# Section 11 has carried the same 17 acceptance items in frozen 2ee8d02 and
# docs/m4-final-revision a7a6296. Adding/removing an item is a contract change
# and should update this explicit set rather than weakening the table check.
ACCEPTANCE_EXPECTED_NUMBERS = tuple(str(number) for number in range(1, 18))
ACCEPTANCE_EXPECTED_HEADERS = (
    "序号",
    "验收项",
    "命令/操作",
    "预期结果",
    "实际结果",
    "证据位置/时间",
)
ACCEPTANCE_STATUS_RULES = {
    "待执行": ("",),
    "通过": ("", "所测范围", "采样检查", "隔离恢复"),
    "部分通过": ("",),
    "未执行": ("", "真实跨版本回滚"),
    "未达最终合格标准": ("",),
}


def _unescaped_pipe_positions(line):
    positions = []
    index = 0
    while index < len(line):
        if line[index] == "\\" and index + 1 < len(line):
            index += 2
            continue
        if line[index] == "|":
            positions.append(index)
        index += 1
    return positions


def split_markdown_table_row(line):
    """Split a Markdown table row while respecting escaped pipes.

    Outer leading/trailing pipes are optional in common GFM-style tables.
    Remove them only when they are actual unescaped delimiters at the edge.
    """
    text = line.strip()
    positions = _unescaped_pipe_positions(text)
    if positions and positions[0] == 0:
        text = text[1:]

    positions = _unescaped_pipe_positions(text)
    if positions and positions[-1] == len(text) - 1:
        text = text[:-1]

    cells = []
    start = 0
    for position in _unescaped_pipe_positions(text):
        cells.append(text[start:position])
        start = position + 1
    cells.append(text[start:])
    return [cell.replace("\\|", "|").strip() for cell in cells]


def is_markdown_table_separator(line):
    return re.match(
        r"^\s{0,3}\|?\s*:?-{3,}:?\s*"
        r"(?:\|\s*:?-{3,}:?\s*){5}\|?\s*$",
        line,
    ) is not None


def is_markdown_table_list_start(line):
    """Recognize a GFM/CommonMark list block that can terminate a table."""
    return re.match(
        r"^ {0,3}(?:"
        r"[-*+](?:[ \t]+|$)"
        r"|\d{1,9}[.)](?:[ \t]+|$)"
        r")",
        line,
    ) is not None


def is_markdown_html_block_start(line):
    """Recognize HTML block start types that can interrupt a table body."""
    if re.match(r"^ {0,3}(?:<!--|<\?|<!\[CDATA\[|<![A-Z])", line):
        return True
    block_tags = (
        "address|article|aside|base|basefont|blockquote|body|caption|center|"
        "col|colgroup|dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|"
        "figure|footer|form|frame|frameset|h[1-6]|head|header|hr|html|iframe|"
        "legend|li|link|main|menu|menuitem|nav|noframes|ol|optgroup|option|p|"
        "param|section|source|summary|table|tbody|td|tfoot|th|thead|title|tr|"
        "track|ul"
    )
    return re.match(
        r"^ {0,3}</?(?:script|pre|style)(?:\s|>|$)"
        r"|^ {0,3}</?(?:" + block_tags + r")(?:\s|>|/>)",
        line,
    ) is not None


def is_markdown_table_block_boundary(line, next_line=None):
    """Recognize GFM table-ending blank lines and new block structures.

    ``next_line`` is accepted for compatibility with archived verification
    scripts, but a following delimiter alone is not a table boundary: without
    a blank line, GFM absorbs that header/delimiter-looking pair as body rows.
    """
    if not line.strip():
        return True
    # Table rows permit only 0-3 leading spaces; four spaces start an indented
    # code block and terminate the table.
    if re.match(r"^(?: {4,}|\t)", line):
        return True
    if re.match(r"^ {0,3}#{1,6}(?:[ \t]+|$)", line):
        return True
    if re.match(r"^ {0,3}(?:`{3,}|~{3,})", line):
        return True
    if re.match(r"^ {0,3}>", line):
        return True
    if re.match(r"^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$", line):
        return True
    if is_markdown_table_list_start(line):
        return True
    if is_markdown_html_block_start(line):
        return True
    return False


def parse_acceptance_status(cell):
    """Validate a controlled status prefix and optional explanation.

    Returns ``(status, explanation)``; returns ``(None, reason)`` for an
    unknown status or malformed explanation. Ordinary text after the status
    colon remains free-form, while the leading status/short qualifier is fixed.
    """
    value = cell.strip()
    for status in sorted(ACCEPTANCE_STATUS_RULES, key=len, reverse=True):
        if value == status:
            return status, ""
        if not value.startswith(status):
            continue

        tail = value[len(status):].strip()
        qualifiers = sorted(ACCEPTANCE_STATUS_RULES[status], key=len, reverse=True)
        for qualifier in qualifiers:
            if qualifier:
                if not tail.startswith(qualifier):
                    continue
                remainder = tail[len(qualifier):]
            else:
                remainder = tail

            if not remainder or remainder[0] not in "：:":
                continue
            explanation = remainder[1:].strip()
            if explanation:
                return status, explanation

    return None, "非法或缺少说明的验收结果状态: " + value[:80]


def normalize_markdown_cell(cell):
    """Remove only a complete outer inline Markdown emphasis/code wrapper."""
    text = cell.strip()
    wrappers = (
        ("**", "**"),
        ("__", "__"),
        ("`", "`"),
        ("*", "*"),
        ("_", "_"),
    )
    changed = True
    while changed:
        changed = False
        for left, right in wrappers:
            if (
                len(text) >= len(left) + len(right)
                and text.startswith(left)
                and text.endswith(right)
            ):
                text = text[len(left):len(text) - len(right)].strip()
                changed = True
                break
    return text.strip()


def parse_acceptance_table(section):
    """Parse every data row of the section 11 Markdown table.

    Rows are not pre-filtered by a numeric first cell, mandatory outer pipes,
    or the presence of an internal pipe. Following GFM table semantics, the
    body continues through nonblank lines until the first blank line or a
    genuinely new block-level structure. Pipe-free and incomplete rows are
    still collected so the six-column acceptance contract can reject them.
    """
    lines = section.splitlines()
    header_index = None
    for index, line in enumerate(lines):
        if index + 1 >= len(lines):
            continue
        if not is_markdown_table_separator(lines[index + 1]):
            continue
        header_cells = [
            normalize_markdown_cell(cell)
            for cell in split_markdown_table_row(line)
        ]
        if header_cells == list(ACCEPTANCE_EXPECTED_HEADERS):
            header_index = index
            break

    if header_index is None:
        return None, "未找到第 11 节验收清单表头"

    separator_index = header_index + 1
    if (
        separator_index >= len(lines)
        or not is_markdown_table_separator(lines[separator_index])
    ):
        return None, "验收清单表头后缺少合法的六列 Markdown 分隔行"

    data_lines = []
    for index in range(separator_index + 1, len(lines)):
        line = lines[index]
        next_line = lines[index + 1] if index + 1 < len(lines) else None
        if is_markdown_table_block_boundary(line, next_line):
            break
        # Do not stop for a missing pipe, a non-numeric first cell, or too few
        # columns. GFM treats such a contiguous line as table body content
        # (autocompleting missing display cells), while this strict acceptance
        # parser preserves its raw cell count and reports the contract error.
        data_lines.append(line)

    if not data_lines:
        return None, "验收清单没有数据行"

    return [split_markdown_table_row(line) for line in data_lines], None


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
                "MYSQL_PASSWORD": "not-a-real-password-1234",
                "MYSQL_HOST": "127.0.0.1",
                "MYSQL_PORT": "3306",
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

    def test_missing_required_environment_variables_fail_explicitly(self):
        for name in (
            "DJANGO_SECRET_KEY",
            "DJANGO_ALLOWED_HOSTS",
            "DJANGO_CSRF_TRUSTED_ORIGINS",
            "MYSQL_DATABASE",
            "MYSQL_USER",
            "MYSQL_PASSWORD",
            "MYSQL_HOST",
            "MYSQL_PORT",
        ):
            with self.subTest(missing=name):
                result = self.run_settings(remove=(name,))
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("ImproperlyConfigured", result.stderr)
                self.assertIn(name, result.stderr)

    def test_rejects_development_or_lab4_database_and_unsafe_accounts(self):
        for value in ("lab4", "lab4_prod", "lab_safety_dev", "lab_safety_management", ""):
            with self.subTest(database=value):
                self.assert_rejected({"MYSQL_DATABASE": value})
        for value in ("root", "lab4_app", "lab_safety_backup", "lab_safety_restore", "dev"):
            with self.subTest(user=value):
                self.assert_rejected({"MYSQL_USER": value})
        result = self.run_settings({"MYSQL_USER": "lab_safety_migrator"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        for value in ("10.0.0.5", "db.example.com", "0.0.0.0", "127.0.0.1 ", ""):
            with self.subTest(host=value):
                self.assert_rejected({"MYSQL_HOST": value})
        for value in ("localhost", "::1"):
            with self.subTest(valid_host=value):
                result = self.run_settings({"MYSQL_HOST": value})
                self.assertEqual(result.returncode, 0, result.stderr)

        for value in ("", "3306x", "0", "70000"):
            with self.subTest(port=value):
                self.assert_rejected({"MYSQL_PORT": value})

        for value in (
            "short-password",
            "CHANGE_ME_SET_IN_MAINTENANCE_WINDOW",
            "EXAMPLE_PASSWORD_1234567890",
            "has whitespace in password",
            " " + "x" * 20,
        ):
            with self.subTest(password=value):
                self.assert_rejected({"MYSQL_PASSWORD": value})



    def test_trusted_proxy_setting_rejects_invalid_addresses(self):
        result = self.run_settings({"DJANGO_TRUSTED_PROXY_IPS": "127.0.0.1,not-an-ip"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ImproperlyConfigured", result.stderr)
        result = self.run_settings({"DJANGO_TRUSTED_PROXY_IPS": "127.0.0.1,::1"})
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_settings({"DJANGO_TRUSTED_PROXY_IPS": ""})
        self.assertEqual(result.returncode, 0, result.stderr)

    def restore_clean_env(self):
        """Only minimal OS variables + dedicated restore-validation variables."""
        env = {
            key: os.environ[key]
            for key in ("SYSTEMROOT", "WINDIR", "PATH", "LANG", "LC_ALL")
            if key in os.environ
        }
        env.update(
            {
                "RESTORE_VALIDATION_SECRET_KEY": "R1s2T3u4V5w6X7y8Z9a0B1c2D3e4F5g6H7i8J9k0",
                "RESTORE_VALIDATION_MYSQL_DATABASE": "lab_safety_restore_20261220_1230",
                "RESTORE_VALIDATION_MYSQL_USER": "lab_safety_restore_verify",
                "RESTORE_VALIDATION_MYSQL_PASSWORD": "not-a-real-password-1234",
                "RESTORE_VALIDATION_MYSQL_HOST": "127.0.0.1",
                "RESTORE_VALIDATION_MYSQL_PORT": "3306",
            }
        )
        return env

    def run_restore_settings(self, overrides=None, remove=()):
        env = self.restore_clean_env()
        for key in remove:
            env.pop(key, None)
        if overrides:
            env.update(overrides)
        code = (
            "import config.restore_validation_settings as s; "
            "print(s.RESTORE_VALIDATION_ONLY, s.DATABASES['default']['NAME'], "
            "s.DATABASES['default']['USER'], s.DATABASES['default']['HOST'], "
            "s.DATABASES['default']['PORT'])"
        )
        return subprocess.run(
            [sys.executable, "-c", code], cwd=REPO, env=env,
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        )

    def test_restore_validation_settings_load_in_clean_environment(self):
        accepted = self.run_restore_settings()
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        self.assertIn(
            "True lab_safety_restore_20261220_1230 lab_safety_restore_verify 127.0.0.1 3306",
            accepted.stdout,
        )
        # 即使继承环境中存在生产变量，也不得改变恢复配置的方向或密钥。
        with_prod = self.run_restore_settings(
            overrides={
                "DJANGO_SETTINGS_MODULE": "config.production_settings",
                "DJANGO_SECRET_KEY": "P1r2O3d4U5c6T7i8O9n0K1e2Y3x4Y5z6A7b8C9d0E1f2G3h4",
                "MYSQL_DATABASE": "lab_safety_prod",
                "MYSQL_USER": "lab_safety_app",
                "MYSQL_HOST": "10.0.0.5",
            }
        )
        self.assertEqual(with_prod.returncode, 0, with_prod.stderr)
        self.assertIn(
            "True lab_safety_restore_20261220_1230 lab_safety_restore_verify 127.0.0.1 3306",
            with_prod.stdout,
        )

    def test_restore_validation_settings_require_dedicated_variables(self):
        for name in (
            "RESTORE_VALIDATION_SECRET_KEY",
            "RESTORE_VALIDATION_MYSQL_DATABASE",
            "RESTORE_VALIDATION_MYSQL_USER",
            "RESTORE_VALIDATION_MYSQL_PASSWORD",
            "RESTORE_VALIDATION_MYSQL_HOST",
            "RESTORE_VALIDATION_MYSQL_PORT",
        ):
            with self.subTest(missing=name):
                rejected = self.run_restore_settings(remove=(name,))
                self.assertNotEqual(rejected.returncode, 0, rejected.stdout)
                self.assertIn("ImproperlyConfigured", rejected.stderr)
                self.assertIn(name, rejected.stderr)

    def test_restore_validation_settings_reject_secret_reuse_and_placeholders(self):
        for value in (
            "short-secret",
            "x" * 31,
            "x" * 32 + " ",
            "CHANGE_ME_" + "x" * 40,
            "EXAMPLE_SECRET_" + "x" * 40,
            "RESTORE_SECRET_12345678901234567890"[:39] + " ",
        ):
            with self.subTest(secret=value):
                rejected = self.run_restore_settings(
                    {"RESTORE_VALIDATION_SECRET_KEY": value}
                )
                self.assertNotEqual(rejected.returncode, 0, rejected.stdout)
                self.assertIn("ImproperlyConfigured", rejected.stderr)
        production_secret = "P1r2O3d4U5c6T7i8O9n0K1e2Y3x4Y5z6A7b8C9d0E1f2G3h4"
        rejected = self.run_restore_settings(
            {
                "DJANGO_SECRET_KEY": production_secret,
                "RESTORE_VALIDATION_SECRET_KEY": production_secret,
            }
        )
        self.assertNotEqual(rejected.returncode, 0, rejected.stdout)
        self.assertIn("DJANGO_SECRET_KEY", rejected.stderr)

    def test_restore_validation_settings_are_isolated(self):
        for overrides in (
            {"RESTORE_VALIDATION_MYSQL_DATABASE": "lab_safety_prod"},
            {"RESTORE_VALIDATION_MYSQL_DATABASE": "lab4_prod"},
            {"RESTORE_VALIDATION_MYSQL_DATABASE": "lab4"},
            {"RESTORE_VALIDATION_MYSQL_DATABASE": "lab_safety_restore_bad"},
            {"RESTORE_VALIDATION_MYSQL_DATABASE": "lab_safety_restore_2026122"},
            {"RESTORE_VALIDATION_MYSQL_USER": "lab_safety_app"},
            {"RESTORE_VALIDATION_MYSQL_USER": "lab_safety_restore"},
            {"RESTORE_VALIDATION_MYSQL_HOST": "10.0.0.5"},
            {"RESTORE_VALIDATION_MYSQL_PORT": "0"},
            {"RESTORE_VALIDATION_MYSQL_PORT": "70000"},
            {"RESTORE_VALIDATION_MYSQL_PASSWORD": "CHANGE_ME_PLACEHOLDER_PASSWORD"},
            {"RESTORE_VALIDATION_MYSQL_PASSWORD": "short"},
        ):
            with self.subTest(overrides=overrides):
                rejected = self.run_restore_settings(overrides)
                self.assertNotEqual(rejected.returncode, 0, rejected.stdout)
                self.assertIn("ImproperlyConfigured", rejected.stderr)

    def test_restore_validation_settings_do_not_import_production_settings(self):
        source = read_text(REPO / "config" / "restore_validation_settings.py")
        self.assertNotIn("from .settings", source)
        self.assertNotIn("from .production_settings", source)
        self.assertNotIn("import config.settings", source)
        self.assertNotIn("import config.production_settings", source)
        self.assertIn("RESTORE_VALIDATION_", source)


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
                self.assertIn("WorkingDirectory=/opt/lab-safety/current/app", text)

        web = read_text(DEPLOY / "systemd" / "lab-safety-web.service")
        for fragment in (
            "ExecStart=/opt/lab-safety/current/venv/bin/gunicorn",
            "config.wsgi:application",
            "--bind 127.0.0.1:8001",
            "--workers 2",
            "--forwarded-allow-ips 127.0.0.1",
            "--no-control-socket",
            "EnvironmentFile=/etc/lab-safety/lab-safety.env",
            "Environment=DJANGO_SETTINGS_MODULE=config.production_settings",
        ):
            self.assertIn(fragment, web)
        self.assertNotIn("/opt/lab-safety/venv", web)
        self.assertNotIn("current/app/app", web)

        due = read_text(DEPLOY / "systemd" / "lab-safety-due-events.service")
        self.assertIn(
            "ExecStart=/opt/lab-safety/current/venv/bin/python "
            "/opt/lab-safety/current/app/manage.py process_due_events "
            "--batch-size 25 --max-batches 10 --settings=config.production_settings",
            due,
        )
        self.assertIn("TimeoutStartSec=50", due)
        self.assertIn("EnvironmentFile=/etc/lab-safety/lab-safety.env", due)
        self.assertIn("Environment=DJANGO_SETTINGS_MODULE=config.production_settings", due)

        reminders = read_text(DEPLOY / "systemd" / "lab-safety-reminders.service")
        self.assertIn(
            "ExecStart=/opt/lab-safety/current/venv/bin/python "
            "/opt/lab-safety/current/app/manage.py send_business_reminders "
            "--batch-size 25 --settings=config.production_settings",
            reminders,
        )
        self.assertIn("TimeoutStartSec=50", reminders)
        self.assertIn("EnvironmentFile=/etc/lab-safety/lab-safety.env", reminders)
        self.assertIn("Environment=DJANGO_SETTINGS_MODULE=config.production_settings", reminders)

        backup = read_text(DEPLOY / "systemd" / "lab-safety-backup.service")
        self.assertIn(
            "ExecStart=/bin/bash /opt/lab-safety/current/app/deploy/scripts/backup-mysql.sh",
            backup,
        )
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

    def test_release_directory_and_current_symlink_contract_is_consistent(self):
        guide = read_text(GUIDE)
        self.assertIn(
            'ln -sfn "${release_root}" /opt/lab-safety/current.new',
            guide,
        )
        self.assertNotIn("current/app/app", guide)
        self.assertNotIn("/opt/lab-safety/venv", guide)
        self.assertNotIn('ln -sfn "${release_root}/app" /opt/lab-safety/current.new', guide)
        self.assertIn(
            'python3.13 -m venv "${release_root}/venv"',
            guide,
        )
        self.assertIn(
            '-r "${release_root}/app/deploy/requirements-production.txt"',
            guide,
        )
        self.assertIn("/opt/lab-safety/current/app/manage.py", guide)
        self.assertIn("/opt/lab-safety/current/venv/bin/", guide)

        deployment_files = [
            *sorted((DEPLOY / "systemd").glob("*")),
            *sorted((DEPLOY / "scripts").glob("*.sh")),
            *sorted((DEPLOY / "nginx").glob("*")),
        ]
        for path in deployment_files:
            if not path.is_file():
                continue
            text = read_text(path)
            with self.subTest(path=path.relative_to(REPO)):
                self.assertNotIn("current/app/app", text)
                self.assertNotIn("/opt/lab-safety/venv/", text)
                if path.suffix == ".service":
                    for match in re.finditer(r"/opt/lab-safety/current(?:/[^\s\\\"']*)?", text):
                        token = match.group(0)
                        self.assertTrue(
                            token.startswith(
                                (
                                    "/opt/lab-safety/current/app",
                                    "/opt/lab-safety/current/venv",
                                )
                            ),
                            f"unexpected current path in {path.name}: {token}",
                        )

    def test_release_venv_current_systemd_and_rollback_paths_match_contract(self):
        guide = read_text(GUIDE)
        self.assertIn('release_root="/opt/lab-safety/releases/${release_sha}"', guide)
        self.assertIn(
            'git archive --prefix=app/ "${release_sha}" | tar -x -C "${release_root}"',
            guide,
        )
        self.assertIn('python3.13 -m venv "${release_root}/venv"', guide)
        self.assertIn(
            '-r "${release_root}/app/deploy/requirements-production.txt"',
            guide,
        )
        for fragment in (
            'ln -sfn "${release_root}" /opt/lab-safety/current.new',
            "mv -Tf /opt/lab-safety/current.new /opt/lab-safety/current",
        ):
            with self.subTest(guide_fragment=fragment):
                self.assertEqual(guide.count(fragment), 2, fragment)
        self.assertNotIn('ln -sfn "${release_root}/app"', guide)
        self.assertNotIn("current/app/app", guide)

        rollback = section_between(
            guide,
            "### 9.3 版本回滚与依赖恢复",
            "## 10. 既有应用隔离与复测方案",
        )
        for fragment in (
            "将 `/opt/lab-safety/current` 原子切回旧 `/opt/lab-safety/releases/<旧SHA>`",
            "旧的 `current/venv` 随旧 release 保持不变",
            "旧版本 `current/app/manage.py` 与 `current/venv/bin/python`",
        ):
            with self.subTest(rollback_fragment=fragment):
                self.assertIn(fragment, rollback)

        requirements = read_text(DEPLOY / "requirements-production.txt")
        self.assertIn("gunicorn==27.0.1", requirements)
        self.assertIn("-r ../requirements.txt", requirements)

        expected_python_entrypoints = {
            "lab-safety-web.service": (
                "ExecStart=/opt/lab-safety/current/venv/bin/gunicorn",
                "WorkingDirectory=/opt/lab-safety/current/app",
            ),
            "lab-safety-due-events.service": (
                "ExecStart=/opt/lab-safety/current/venv/bin/python "
                "/opt/lab-safety/current/app/manage.py process_due_events",
                "WorkingDirectory=/opt/lab-safety/current/app",
            ),
            "lab-safety-reminders.service": (
                "ExecStart=/opt/lab-safety/current/venv/bin/python "
                "/opt/lab-safety/current/app/manage.py send_business_reminders",
                "WorkingDirectory=/opt/lab-safety/current/app",
            ),
            "lab-safety-backup.service": (
                "ExecStart=/bin/bash /opt/lab-safety/current/app/deploy/scripts/backup-mysql.sh",
                "WorkingDirectory=/opt/lab-safety/current/app",
            ),
        }
        for name, fragments in expected_python_entrypoints.items():
            text = read_text(DEPLOY / "systemd" / name)
            for fragment in fragments:
                with self.subTest(unit=name, fragment=fragment):
                    self.assertIn(fragment, text)
            with self.subTest(unit=name, path_tokens=True):
                for match in re.finditer(r"/opt/lab-safety/current(?:/[^\s\\\"']*)?", text):
                    token = match.group(0)
                    self.assertTrue(
                        token.startswith(
                            (
                                "/opt/lab-safety/current/app",
                                "/opt/lab-safety/current/venv",
                            )
                        ),
                        f"unexpected current path in {name}: {token}",
                    )
                self.assertNotIn("/opt/lab-safety/current/app/app", text)
                self.assertNotIn("/opt/lab-safety/venv", text)
                if name == "lab-safety-backup.service":
                    self.assertNotIn("current/venv/bin/gunicorn", text)
                else:
                    self.assertIn("/opt/lab-safety/current/venv/bin/", text)
                    self.assertIn("/opt/lab-safety/current/app", text)
                    self.assertNotIn("current/app/app", text)
                    self.assertNotIn("/opt/lab-safety/venv", text)

    def test_first_deploy_and_upgrade_order_are_static_checked(self):
        guide = read_text(GUIDE)
        section4 = section_between(
            guide,
            "## 4. 准备固定 SHA 发布版本与运行环境（不切换 current）",
            "## 5. 数据库初始化、发布前备份与迁移",
        )
        section5 = section_between(
            guide,
            "## 5. 数据库初始化、发布前备份与迁移",
            "## 6. systemd 与 Gunicorn（先启动 Web，不同时启用定时器）",
        )
        first = section_between(section5, "### 5.3 首次部署操作顺序", "### 5.4 后续升级操作顺序")
        upgrade = section_between(section5, "### 5.4 后续升级操作顺序", "### 5.5 环境变量加载与 settings 约定")
        section6 = section_between(
            guide,
            "## 6. systemd 与 Gunicorn（先启动 Web，不同时启用定时器）",
            "## 7. Nginx 反向代理与 HTTPS（Web 启动后、定时任务前）",
        )
        section7 = section_between(
            guide,
            "## 7. Nginx 反向代理与 HTTPS（Web 启动后、定时任务前）",
            "## 8. 启用定时任务与发布后只读核验",
        )
        section8 = section_between(
            guide,
            "## 8. 启用定时任务与发布后只读核验",
            "## 9. 备份、隔离恢复与版本回滚",
        )

        # 先导出固定 SHA 代码，再从显式 release 路径创建 venv 并安装依赖。
        release_export = section4.index("git archive --prefix=app/")
        venv_install = section4.index("pip install \\")
        self.assertLess(release_export, venv_install)
        self.assertLess(
            section4.index("python3.13 -m venv"),
            section4.index("pip install \\"),
        )
        self.assertNotIn("/opt/lab-safety/current/app/deploy/requirements-production.txt", section4)

        # 首次部署：显式 release 配置检查 -> 切换 current -> 基线备份 -> 迁移 -> 应用检查 -> 静态资源。
        first_check = first.index("check --deploy")
        first_switch = first.index('ln -sfn "${release_root}" /opt/lab-safety/current.new')
        first_backup = first.index("backup-mysql.sh")
        first_migrate = first.index("migrate --noinput")
        first_db_check = first.index("check --database default")
        first_static = first.index("collectstatic --noinput --clear")
        self.assertLess(first_check, first_switch)
        self.assertLess(first_switch, first_backup)
        self.assertLess(first_backup, first_migrate)
        self.assertLess(first_migrate, first_db_check)
        self.assertLess(first_db_check, first_static)

        # 后续升级：先验证新 release，再停服务 -> 备份旧库 -> 新版本迁移/检查/静态 -> 最后切 current。
        upgrade_check = upgrade.index("check --deploy")
        upgrade_stop = upgrade.index("stop-services-safe.sh")
        upgrade_backup = upgrade.index("backup-mysql.sh")
        upgrade_migrate = upgrade.index("migrate --noinput")
        upgrade_db_check = upgrade.index("check --database default", upgrade_migrate)
        upgrade_static = upgrade.index("collectstatic --noinput --clear", upgrade_db_check)
        upgrade_switch = upgrade.index('ln -sfn "${release_root}" /opt/lab-safety/current.new')
        self.assertLess(upgrade_check, upgrade_stop)
        self.assertLess(upgrade_stop, upgrade_backup)
        self.assertLess(upgrade_backup, upgrade_migrate)
        self.assertLess(upgrade_migrate, upgrade_db_check)
        self.assertLess(upgrade_db_check, upgrade_static)
        self.assertLess(upgrade_static, upgrade_switch)
        self.assertNotIn("systemctl enable --now lab-safety-web", upgrade)

        # 服务启动 -> Nginx 验证 -> 启用定时任务，顺序不得提前。
        self.assertIn("systemctl enable --now lab-safety-web.service", section6)
        self.assertNotIn("lab-safety-due-events.timer", section6)
        self.assertIn("nginx -t", section7)
        self.assertIn("curl ", section7)
        self.assertNotIn("systemctl enable --now", section7)
        self.assertIn(
            "systemctl enable --now lab-safety-due-events.timer "
            "lab-safety-reminders.timer lab-safety-backup.timer",
            section8,
        )

    def test_management_commands_use_production_env_and_settings(self):
        guide = read_text(GUIDE)
        systemd_dir = DEPLOY / "systemd"
        combined = {
            "guide": guide,
            "due": read_text(systemd_dir / "lab-safety-due-events.service"),
            "reminders": read_text(systemd_dir / "lab-safety-reminders.service"),
        }
        for label, text in combined.items():
            with self.subTest(label=label):
                if label != "guide":
                    self.assertNotIn("config.settings", text)
                self.assertNotIn("--settings=config.settings", text)
                self.assertNotIn("DJANGO_SETTINGS_MODULE=config.settings", text)
                for match in re.finditer(
                    r"manage\.py[\\\"]?\s+(migrate|check --database default|collectstatic|"
                    r"check --deploy|process_due_events|send_business_reminders)",
                    text,
                ):
                    command = match.group(1)
                    window = text[match.start() : match.start() + 260]
                    self.assertIn(
                        "--settings=config.production_settings",
                        window,
                        f"{label}: {command} missing explicit production settings",
                    )

        self.assertIn("set -a; . /etc/lab-safety/lab-safety.env; set +a", guide)
        self.assertIn("export MYSQL_USER=lab_safety_migrator", guide)
        self.assertIn("check --database default", guide)
        self.assertIn("--settings=config.production_settings", guide)

    def test_environment_template_is_systemd_and_shell_compatible(self):
        env_text = read_text(DEPLOY / "env" / "lab-safety.env.example")
        required = {
            "DJANGO_SETTINGS_MODULE": "config.production_settings",
            "DJANGO_DEBUG": "0",
            "DJANGO_ALLOWED_HOSTS": "lab-safety.example.com",
            "DJANGO_CSRF_TRUSTED_ORIGINS": "https://lab-safety.example.com",
            "DJANGO_SECURE_SSL_REDIRECT": "1",
            "DJANGO_STATIC_ROOT": "/opt/lab-safety/current/staticfiles",
            "DJANGO_TRUSTED_PROXY_IPS": "127.0.0.1,::1",
            "MYSQL_DATABASE": "lab_safety_prod",
            "MYSQL_USER": "lab_safety_app",
            "MYSQL_HOST": "127.0.0.1",
            "MYSQL_PORT": "3306",
        }
        line_pattern = re.compile(r"^[A-Z][A-Z0-9_]*=[^\s'\"`$\\]*$")
        values = {}
        for line in env_text.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            with self.subTest(line=stripped):
                self.assertRegex(stripped, line_pattern)
                key, value = stripped.split("=", 1)
                self.assertNotIn("export ", stripped)
                self.assertNotIn("$", value)
                self.assertNotIn("`", value)
                values[key] = value
        for key, expected in required.items():
            self.assertEqual(values.get(key), expected, key)
        self.assertIn("CHANGE_ME", values["DJANGO_SECRET_KEY"])
        self.assertIn("CHANGE_ME", values["MYSQL_PASSWORD"])
        self.assertEqual(values["DJANGO_TRUSTED_PROXY_IPS"], "127.0.0.1,::1")

    def test_restore_environment_template_is_independent_and_clean(self):
        env_text = read_text(DEPLOY / "env" / "restore-verify.env.example")
        line_pattern = re.compile(r"^[A-Z][A-Z0-9_]*=[^\s'\"`$\\]*$")
        values = {}
        for line in env_text.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            with self.subTest(line=stripped):
                self.assertRegex(stripped, line_pattern)
                key, value = stripped.split("=", 1)
                self.assertTrue(key.startswith("RESTORE_VALIDATION_"), key)
                values[key] = value
        self.assertEqual(
            set(values),
            {
                "RESTORE_VALIDATION_SECRET_KEY",
                "RESTORE_VALIDATION_MYSQL_DATABASE",
                "RESTORE_VALIDATION_MYSQL_USER",
                "RESTORE_VALIDATION_MYSQL_PASSWORD",
                "RESTORE_VALIDATION_MYSQL_HOST",
                "RESTORE_VALIDATION_MYSQL_PORT",
            },
        )
        self.assertNotRegex(env_text, r"(?m)^(?:DJANGO_SECRET_KEY|MYSQL_PASSWORD)=")
        self.assertNotRegex(env_text, r"(?m)^DJANGO_SECRET_KEY=")
        self.assertNotRegex(env_text, r"(?m)^MYSQL_PASSWORD=")
        self.assertNotIn("lab-safety.env", "\n".join(
            line for line in env_text.splitlines() if not line.strip().startswith("#")
        ))
        self.assertIn("CHANGE_ME", values["RESTORE_VALIDATION_SECRET_KEY"])
        self.assertIn("CHANGE_ME", values["RESTORE_VALIDATION_MYSQL_PASSWORD"])
        self.assertEqual(values["RESTORE_VALIDATION_MYSQL_USER"], "lab_safety_restore_verify")
        self.assertEqual(values["RESTORE_VALIDATION_MYSQL_HOST"], "127.0.0.1")
        self.assertEqual(values["RESTORE_VALIDATION_MYSQL_PORT"], "3306")
        self.assertIn("secrets.token_urlsafe(32)", env_text)
        self.assertIn("RESTORE_VALIDATION_SECRET_KEY", env_text)

    def test_trusted_proxy_ip_resolution_security_cases(self):
        sys.path.insert(0, str(REPO))
        from common.client_ip import resolve_client_ip

        trusted = ("127.0.0.1", "::1")
        self.assertEqual(resolve_client_ip("127.0.0.1", "203.0.113.9", trusted), "203.0.113.9")
        self.assertEqual(resolve_client_ip("::1", "2001:db8::1", trusted), "2001:db8::1")
        self.assertEqual(resolve_client_ip("198.51.100.7", "203.0.113.9", trusted), "198.51.100.7")
        self.assertEqual(resolve_client_ip("198.51.100.7", "203.0.113.9", ()), "198.51.100.7")
        for bad in ("", "not-an-ip", "203.0.113.9, 198.51.100.1", "203.0.113.9 198.51.100.1", None, "fe80::1%eth0"):
            with self.subTest(bad=bad):
                self.assertEqual(resolve_client_ip("127.0.0.1", bad, trusted), "127.0.0.1")
        self.assertIsNone(resolve_client_ip("invalid", "203.0.113.9", trusted))

    def test_versioned_static_and_background_quiesce_contract(self):
        guide = read_text(GUIDE)
        nginx = read_text(DEPLOY / "nginx" / "lab-safety.conf")
        env_template = read_text(DEPLOY / "env" / "lab-safety.env.example")
        self.assertNotIn("/var/lib/lab-safety/static", guide)
        self.assertNotIn("/var/lib/lab-safety/static", nginx)
        self.assertNotIn("/var/lib/lab-safety/static", env_template)
        self.assertIn('export DJANGO_STATIC_ROOT="${RELEASE_ROOT}/staticfiles"', guide)
        self.assertIn('alias /opt/lab-safety/current/staticfiles/;', nginx)
        self.assertIn("旧 `current/staticfiles/` 随旧 release 一并恢复", guide)
        self.assertIn("stop-services-safe.sh", guide)
        self.assertIn("不得继续备份或迁移", guide)
        self.assertIn("config.restore_validation_settings", guide)
        self.assertIn("lab_safety_restore_verify", guide)
        self.assertIn("RESTORE_VALIDATION_SECRET_KEY", guide)
        self.assertIn("/etc/lab-safety/restore-verify.env", guide)
        self.assertIn("env -i", guide)
        self.assertIn("独立临时密钥", guide)
        self.assertNotIn("showmigrations（显式加载 `/etc/lab-safety/lab-safety.env` 与 `--settings=config.production_settings`）", guide)
        self.assertNotIn("## 10. Lab4 隔离与复测方案", guide)
        self.assertIn("### 2.4 既有应用处置决策流程", guide)
        self.assertIn("未经明确确认不得覆盖、删除、卸载既有应用或数据库", guide)
        self.assertIn("停用不等于删除", guide)
        # Do not lock parenthesis placement, “若存在” word order, or one
        # historical sentence. The stable contract is that a pre-existing /
        # legacy app is identified, isolated, and handled through the decision
        # flow rather than overwritten or deleted.
        self.assertIn("既有应用", guide)
        self.assertRegex(guide, r"旧\s*(?:课程\s*)?Demo|旧实验项目")
        self.assertRegex(guide, r"隔离|共存方案|不得复用")
        self.assertIn("旧实验项目", guide)
        self.assertIn("不删除数据库或账号", guide)
        self.assertNotIn("Lab4 的实际 systemd 单元名", guide)
        self.assertNotIn("不复用 Lab4 目录", guide)
        self.assertNotIn("复测 Lab4", guide)

    def test_guide_contains_deployment_acceptance_checklist(self):
        guide = read_text(GUIDE)
        section_match = re.search(
            r"(?ms)^## 11\.\s+部署验收清单[^\n]*\n(?P<body>.*?)"
            r"(?=^## 12\.\s+本地可重复检查)",
            guide,
        )
        self.assertIsNotNone(
            section_match,
            "missing section 11 deployment acceptance checklist",
        )
        checklist = section_match.group("body")
        required_terms = (
            "注册",
            "登录",
            "退出",
            "Session",
            "普通成员",
            "实验室负责人",
            "平台管理员",
            "EQUIP",
            "QUAL",
            "RES",
            "USAGE",
            "FAULT",
            "AUDIT",
            "NOTICE",
            "无网页访问",
            "定时任务幂等性",
            "资源",
            "既有应用",
            "旧 Demo",
            "应用版本回滚",
            "数据库恢复",
        )
        for term in required_terms:
            with self.subTest(term=term):
                self.assertIn(term, checklist)
        rows, table_error = parse_acceptance_table(checklist)
        self.assertIsNone(table_error, table_error)

        numbers = []
        for row_index, cells in enumerate(rows, start=1):
            with self.subTest(row=row_index):
                self.assertEqual(
                    len(cells),
                    6,
                    f"验收清单第 {row_index} 行必须保持 6 列",
                )
                number = normalize_markdown_cell(cells[0])
                self.assertRegex(
                    number,
                    r"^\d+$",
                    f"验收清单第 {row_index} 行编号必须为数字，实际为 {number!r}",
                )
                numbers.append(number)

                for column_index in range(1, 4):
                    self.assertTrue(
                        normalize_markdown_cell(cells[column_index]),
                        f"验收项 {number} 第 {column_index + 1} 列不得为空",
                    )

                status_text = normalize_markdown_cell(cells[4])
                status, explanation = parse_acceptance_status(status_text)
                self.assertIsNotNone(status, explanation)

                evidence = normalize_markdown_cell(cells[5])
                self.assertTrue(
                    evidence,
                    f"验收项 {number} 的证据位置不得为空",
                )
                # 初始文档允许“待填写”占位；执行后应替换为真实证据位置。
                # 归一化外围 Markdown 格式，避免 **待填写** 或 `待填写` 绕过检查。
                if status != "待执行":
                    self.assertNotEqual(
                        evidence,
                        "待填写",
                        f"已填写结果的验收项 {number} 必须给出实际证据位置",
                    )

        self.assertEqual(
            len(numbers),
            len(ACCEPTANCE_EXPECTED_NUMBERS),
            "验收编号数量与已核查的 17 项契约不一致",
        )
        self.assertEqual(
            len(numbers),
            len(set(numbers)),
            f"验收编号不得重复: {numbers}",
        )
        self.assertEqual(
            set(numbers),
            set(ACCEPTANCE_EXPECTED_NUMBERS),
            "验收编号集合必须完整，不得缺号或出现非法编号",
        )
        self.assertEqual(
            numbers,
            list(ACCEPTANCE_EXPECTED_NUMBERS),
            "验收清单应按 1–17 的稳定顺序排列",
        )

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
        self.assertIn("alias /opt/lab-safety/current/staticfiles/;", text)
        self.assertIn("autoindex off;", text)
        self.assertGreaterEqual(text.count("proxy_set_header X-Lab-Safety-Client-IP $remote_addr;"), 3)
        self.assertGreaterEqual(text.count("proxy_set_header X-Forwarded-For $remote_addr;"), 3)
        self.assertNotIn("$proxy_add_x_forwarded_for", text)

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
            "'lab_safety_restore_verify'@'127.0.0.1'",
        ):
            self.assertIn(account, sql)
        self.assertIn("GRANT SELECT, SHOW VIEW\n  ON `lab\\_safety\\_restore\\_%`.* TO 'lab_safety_restore_verify'", sql)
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

    def test_deployment_config_version_binding_and_rollback_contract(self):
        guide = read_text(GUIDE)
        scripts = DEPLOY / "scripts"
        for name in (
            "snapshot-deployment-config.sh",
            "verify-config-snapshot.sh",
            "restore-deployment-config.sh",
            "capture-incident-config.sh",
            "rollback-release.sh",
            "withdraw-first-deployment.sh",
            "lib/backup-verify.sh",
        ):
            with self.subTest(script=name):
                path = scripts / name
                self.assertTrue(path.is_file(), path)
                text = read_text(path)
                self.assertIn("set -euo pipefail", text)
                self.assertNotIn("BEGIN " + "PRIVATE KEY", text)

        snapshot = read_text(scripts / "snapshot-deployment-config.sh")
        for fragment in (
            "lab-safety-web.service",
            "lab-safety-due-events.service",
            "lab-safety-due-events.timer",
            "lab-safety-reminders.service",
            "lab-safety-reminders.timer",
            "lab-safety-backup.service",
            "lab-safety-backup.timer",
            "nginx/sites-available/lab-safety.conf",
            "SHA256SUMS",
        ):
            self.assertIn(fragment, snapshot)
        self.assertNotIn("/etc/lab-safety/lab-safety.env", snapshot)
        self.assertNotIn("privkey.pem", snapshot)
        self.assertIn("不记录任何生产凭据", snapshot)

        rollback = read_text(scripts / "rollback-release.sh")
        ordered_fragments = (
            "1/17 核对当前 release SHA 与目标回滚 SHA",
            "2/17 确认数据库迁移兼容性及必要备份",
            "3/17 停止 Web 服务与 timer",
            "4/17 已等待已启动 oneshot",
            "5/17 保存当前配置与状态",
            "6/17 再次校验目标 release 与匹配的配置快照",
            "7/17 恢复目标版本对应的 systemd 配置",
            "8/17 恢复目标版本对应的 Nginx 站点配置",
            "9/17 原子切换 current 软链接",
            "10/17 执行 systemctl daemon-reload",
            "11/17 执行 systemd 配置检查与 nginx -t",
            "12/17 显式 reload Nginx 使目标版本配置实际生效",
            "13/17 启动目标版本 Web 服务",
            "14/17 检查实际 Gunicorn 版本、进程、监听端口与 journal",
            "15/17 验证 HTTP/HTTPS、静态资源及应用基础冒烟",
            "16/17 验证通过后恢复回滚前已启用的 timer",
            "17/17 记录回滚结果",
        )
        positions = [rollback.index(fragment) for fragment in ordered_fragments]
        self.assertEqual(positions, sorted(positions))
        self.assertIn("verify-config-snapshot.sh", rollback)
        self.assertIn("restore-deployment-config.sh", rollback)
        self.assertIn("--db-compatible-confirmed", rollback)
        self.assertIn("--no-pager", rollback)
        self.assertIn("lib/backup-verify.sh", rollback)
        self.assertIn('verify_backup_file_integrity "$DB_BACKUP"', rollback)
        self.assertLess(
            rollback.index('verify_backup_file_integrity "$DB_BACKUP"'),
            rollback.index('echo "3/17 停止 Web 服务与 timer，进入维护静默状态"'),
        )
        self.assertIn('"$SYSTEMCTL_CMD" reload nginx.service', rollback)
        self.assertLess(
            rollback.index('"$NGINX_CMD" -t'),
            rollback.index('"$SYSTEMCTL_CMD" reload nginx.service'),
        )
        self.assertLess(
            rollback.index('"$SYSTEMCTL_CMD" reload nginx.service'),
            rollback.index('echo "15/17 验证 HTTP/HTTPS'),
        )
        self.assertIn("capture-incident-config.sh", rollback)
        self.assertIn("nginx_reloaded=yes", rollback)
        self.assertIn("missing.txt", read_text(scripts / "capture-incident-config.sh"))
        self.assertIn("capture_type=incident", read_text(scripts / "capture-incident-config.sh"))
        restore_verify = read_text(scripts / "restore-verify.sh")
        self.assertIn("lib/backup-verify.sh", restore_verify)
        self.assertIn('verify_backup_checksum_binding "$backup_file"', restore_verify)
        self.assertNotIn("verify_backup_digest;", restore_verify)

        withdraw = read_text(scripts / "withdraw-first-deployment.sh")
        for fragment in (
            "--confirm",
            "停止 Web/timer",
            "保留 release、venv、staticfiles、env 与数据库",
            "未虚构旧版本，未恢复 timer",
        ):
            self.assertIn(fragment, withdraw)

        rollback_guide = section_between(guide, "### 9.3 版本回滚与依赖恢复", "## 10. 既有应用隔离与复测方案")
        for fragment in (
            "/var/lib/lab-safety/deploy-configs/",
            "rollback-release.sh",
            "withdraw-first-deployment.sh",
            "--db-compatible-confirmed",
            "配置快照缺失/损坏",
            "仅切换 `current`",
            "不得虚构可回滚的历史版本",
            "capture-incident-config.sh",
            "systemctl reload nginx.service",
            "17 步",
            "unit/timer/drop-in/Nginx",
        ):
            with self.subTest(section="9.3", fragment=fragment):
                self.assertIn(fragment, rollback_guide)

        # Dependency assessment and independent-environment evidence may live
        # in 9.4 or an appendix after final documentation reorganization. Check
        # stable identifiers across the whole guide instead of locking them to
        # one historical subsection title or Markdown emphasis placement.
        normalized_guide = guide.replace("**", "")
        for fragment in (
            "9.4",
            "Gunicorn 27.0.1",
            "pip-audit",
            "CVE-2026-134820",
            "CVE-2026-134821",
            "不替代正式云端验收",
        ):
            with self.subTest(section="dependency-evidence", fragment=fragment):
                self.assertIn(fragment, normalized_guide)

    def test_deployment_files_are_lf_and_contain_no_real_secrets(self):
        files = [
            REPO / "config" / "production_settings.py",
            GUIDE,
            REPO / "docs" / "PLAN.md",
            REPO / "docs" / "PROGRESS.md",
            *(
                path
                for path in DEPLOY.rglob("*")
                if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc"
            ),
            REPO / "config" / "restore_validation_settings.py",
            REPO / "common" / "client_ip.py",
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
                        if re.match(
                            r"^(DJANGO_SECRET_KEY|MYSQL_PASSWORD|RESTORE_VALIDATION_SECRET_KEY|RESTORE_VALIDATION_MYSQL_PASSWORD)=",
                            stripped,
                        ):
                            self.assertIn("CHANGE_ME", stripped)


if __name__ == "__main__":
    unittest.main()