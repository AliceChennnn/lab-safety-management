"""Read-only restore validation settings, isolated from production settings.

This module intentionally does not import ``config.settings`` or
``config.production_settings`` and never depends on ``DJANGO_*`` or ``MYSQL_*``
production variables to build its configuration. It reads only dedicated
``RESTORE_VALIDATION_*`` variables from an independent temporary environment
file; the only optional production variable it inspects is
``DJANGO_SECRET_KEY``, solely to refuse accidental key reuse when present.
It accepts only a
temporary ``lab_safety_restore_YYYYMMDD(_HHMM)`` database and the dedicated
read-only ``lab_safety_restore_verify`` account, and is intended only for
``manage.py showmigrations`` / read-only checks—not for serving requests or
running migrations.
"""

import os
import re
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent
RESTORE_VALIDATION_ONLY = True
DEBUG = False
ALLOWED_HOSTS = []

_RESTORE_DB_PATTERN = re.compile(r"^lab_safety_restore_[0-9]{8}(_[0-9]{4})?$")
_PLACEHOLDER_MARKERS = (
    "CHANGE_ME", "CHANGEME", "REPLACE_ME", "YOUR_PASSWORD", "YOUR_SECRET",
    "EXAMPLE_PASSWORD", "EXAMPLE_SECRET", "TEST_PASSWORD", "TEST_SECRET",
    "DEV_PASSWORD", "DEV_SECRET", "INSECURE",
)


def _required_env(name):
    value = os.environ.get(name, "")
    if not value.strip():
        raise ImproperlyConfigured(
            f"Set the {name} environment variable for restore validation."
        )
    return value


def _validate_restore_secret(value):
    upper = value.upper()
    production_secret = os.environ.get("DJANGO_SECRET_KEY", "")
    if production_secret and production_secret == value:
        raise ImproperlyConfigured(
            "RESTORE_VALIDATION_SECRET_KEY must not reuse the production DJANGO_SECRET_KEY."
        )
    if (
        len(value) < 32
        or value != value.strip()
        or any(char.isspace() for char in value)
        or any(marker in upper for marker in _PLACEHOLDER_MARKERS)
    ):
        raise ImproperlyConfigured(
            "RESTORE_VALIDATION_SECRET_KEY must be an independently generated temporary secret "
            "without whitespace (32+ characters) and without placeholder values."
        )


def _validate_restore_database():
    db_name = _required_env("RESTORE_VALIDATION_MYSQL_DATABASE")
    db_user = _required_env("RESTORE_VALIDATION_MYSQL_USER")
    db_password = _required_env("RESTORE_VALIDATION_MYSQL_PASSWORD")
    db_host = _required_env("RESTORE_VALIDATION_MYSQL_HOST")
    db_port = _required_env("RESTORE_VALIDATION_MYSQL_PORT")

    # Retain legacy lab4/dev names as defense-in-depth deny-list entries, not as
    # an assertion that such a database exists on the target server.
    if (
        db_name in {"lab_safety_prod", "lab_safety", "lab4", "lab4_prod"}
        or "lab4" in db_name.lower()
        or not _RESTORE_DB_PATTERN.fullmatch(db_name)
    ):
        raise ImproperlyConfigured(
            "Restore validation only permits temporary lab_safety_restore_YYYYMMDD(_HHMM) databases; "
            "refusing production database names and legacy lab4/dev names."
        )
    if db_user != "lab_safety_restore_verify":
        raise ImproperlyConfigured(
            "Restore validation must use the dedicated read-only lab_safety_restore_verify account."
        )
    if db_host not in {"127.0.0.1", "localhost", "::1"}:
        raise ImproperlyConfigured("Restore validation must use the local loopback MySQL instance.")
    if not db_port.isdigit() or not 1 <= int(db_port) <= 65535:
        raise ImproperlyConfigured("RESTORE_VALIDATION_MYSQL_PORT must be a valid TCP port for restore validation.")
    upper_password = db_password.upper()
    if (
        len(db_password) < 16
        or db_password != db_password.strip()
        or any(char.isspace() for char in db_password)
        or any(marker in upper_password for marker in _PLACEHOLDER_MARKERS)
    ):
        raise ImproperlyConfigured(
            "RESTORE_VALIDATION_MYSQL_PASSWORD must be a strong non-placeholder secret without whitespace."
        )
    return db_name, db_user, db_password, db_host, db_port


SECRET_KEY = _required_env("RESTORE_VALIDATION_SECRET_KEY")
_validate_restore_secret(SECRET_KEY)
_db_name, _db_user, _db_password, _db_host, _db_port = _validate_restore_database()

INSTALLED_APPS = [
    "accounts.apps.AccountsConfig",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "org.apps.OrgConfig",
    "equipment.apps.EquipmentConfig",
    "qualification.apps.QualificationConfig",
    "reservation.apps.ReservationConfig",
    "usage.apps.UsageConfig",
    "fault.apps.FaultConfig",
    "leave.apps.LeaveConfig",
    "notice.apps.NoticeConfig",
    "audit.apps.AuditConfig",
    "common.apps.CommonConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.mysql",
        "NAME": _db_name,
        "USER": _db_user,
        "PASSWORD": _db_password,
        "HOST": _db_host,
        "PORT": _db_port,
        "ATOMIC_REQUESTS": False,
        "OPTIONS": {
            "charset": "utf8mb4",
            "isolation_level": "read committed",
        },
    },
}

AUTH_USER_MODEL = "accounts.User"
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
MESSAGE_STORAGE = "django.contrib.messages.storage.cookie.CookieStorage"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "accounts.validators.PasswordPolicyValidator"},
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

TIME_ZONE = "Asia/Shanghai"
USE_TZ = True

STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"