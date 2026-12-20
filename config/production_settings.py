"""生产环境设置入口。

由 systemd 通过 ``DJANGO_SETTINGS_MODULE=config.production_settings`` 加载。
本文件只补充生产安全约束，不替代 ``config/settings.py`` 中的基础配置，
也不改变开发/测试默认入口。真实凭据只能通过进程环境变量提供。
"""

import os
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlsplit

from django.core.exceptions import ImproperlyConfigured

from .settings import *  # noqa: F401,F403


def _env_bool(name, default=False):
    raw = os.environ.get(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    raise ImproperlyConfigured(f"{name} must be a boolean value.")


def _env_list(name):
    return [item.strip() for item in os.environ.get(name, "").split(",") if item.strip()]


def _validate_secret(value):
    if len(value) < 32 or value != value.strip() or any(char.isspace() for char in value):
        raise ImproperlyConfigured(
            "DJANGO_SECRET_KEY must be a generated production secret without whitespace (32+ characters)."
        )
    upper = value.upper()
    placeholder_markers = (
        "CHANGE_ME",
        "CHANGEME",
        "REPLACE_ME",
        "YOUR_SECRET",
        "INSECURE",
        "DEV_SECRET",
        "TEST_SECRET",
        "EXAMPLE_SECRET",
    )
    if any(marker in upper for marker in placeholder_markers):
        raise ImproperlyConfigured("DJANGO_SECRET_KEY must not use a placeholder or development secret.")


def _validate_host(host):
    if (
        not host
        or "*" in host
        or host.startswith(".")
        or "://" in host
        or "/" in host
        or any(char.isspace() for char in host)
    ):
        raise ImproperlyConfigured(
            "DJANGO_ALLOWED_HOSTS must explicitly list production hostnames without wildcards."
        )


def _validate_csrf_origin(origin):
    if not origin.startswith("https://") or origin.endswith("/"):
        raise ImproperlyConfigured(
            "Each CSRF trusted origin must be an HTTPS origin without a trailing slash."
        )
    parsed = urlsplit(origin)
    try:
        parsed.port
    except ValueError as error:
        raise ImproperlyConfigured("Each CSRF trusted origin must have a valid port.") from error
    if (
        parsed.scheme != "https"
        or not parsed.netloc
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or "*" in parsed.netloc
        or parsed.path
        or parsed.query
        or parsed.fragment
    ):
        raise ImproperlyConfigured(
            "Each CSRF trusted origin must be an exact HTTPS origin without path, query, userinfo or wildcard."
        )


# 生产设置强制关闭 DEBUG，拒绝 1/true/yes/on 等任意启用写法。
if _env_bool("DJANGO_DEBUG", False):
    raise ImproperlyConfigured("DJANGO_DEBUG must not be enabled in production.")
DEBUG = False

_validate_secret(SECRET_KEY)

if not ALLOWED_HOSTS:
    raise ImproperlyConfigured("DJANGO_ALLOWED_HOSTS must explicitly list production hostnames.")
for _host in ALLOWED_HOSTS:
    _validate_host(_host)

CSRF_TRUSTED_ORIGINS = _env_list("DJANGO_CSRF_TRUSTED_ORIGINS")
if not CSRF_TRUSTED_ORIGINS:
    raise ImproperlyConfigured("DJANGO_CSRF_TRUSTED_ORIGINS must list HTTPS origins.")
for _origin in CSRF_TRUSTED_ORIGINS:
    _validate_csrf_origin(_origin)

# Nginx 在回环代理层清洗并设置 X-Forwarded-Proto；Gunicorn 只监听回环地址。
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

# 只信任显式配置的单层代理地址；默认空列表表示不解析任何转发客户端 IP 头。
TRUSTED_PROXY_IPS = []
for _proxy in _env_list("DJANGO_TRUSTED_PROXY_IPS"):
    try:
        TRUSTED_PROXY_IPS.append(str(ip_address(_proxy)))
    except ValueError as error:
        raise ImproperlyConfigured(
            "DJANGO_TRUSTED_PROXY_IPS must contain only valid IPv4/IPv6 addresses."
        ) from error
TRUSTED_PROXY_IPS = tuple(TRUSTED_PROXY_IPS)
if not _env_bool("DJANGO_SECURE_SSL_REDIRECT", True):
    raise ImproperlyConfigured("DJANGO_SECURE_SSL_REDIRECT must remain enabled in production.")
SECURE_SSL_REDIRECT = True

SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"

# 首次 HTTPS 验证通过前保持 0；确认证书和全部子域可用后再逐步调高。
try:
    SECURE_HSTS_SECONDS = int(os.environ.get("DJANGO_SECURE_HSTS_SECONDS", "0"))
except ValueError as error:
    raise ImproperlyConfigured("DJANGO_SECURE_HSTS_SECONDS must be an integer.") from error
if not 0 <= SECURE_HSTS_SECONDS <= 63072000:
    raise ImproperlyConfigured("DJANGO_SECURE_HSTS_SECONDS must be between 0 and 63072000.")
SECURE_HSTS_INCLUDE_SUBDOMAINS = _env_bool("DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS", False)
SECURE_HSTS_PRELOAD = _env_bool("DJANGO_SECURE_HSTS_PRELOAD", False)
if (SECURE_HSTS_INCLUDE_SUBDOMAINS or SECURE_HSTS_PRELOAD) and SECURE_HSTS_SECONDS == 0:
    raise ImproperlyConfigured(
        "HSTS include_subdomains/preload require DJANGO_SECURE_HSTS_SECONDS to be positive."
    )

SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
SECURE_REFERRER_POLICY = "same-origin"
SECURE_CROSS_ORIGIN_OPENER_POLICY = "same-origin"

# collectstatic 输出目录；Nginx 以独立 location 读取，不把生成物放进仓库。
static_root = os.environ.get("DJANGO_STATIC_ROOT", "/var/lib/lab-safety/static")
static_root_path = Path(static_root)
if not static_root_path.is_absolute() or ".." in static_root_path.parts:
    raise ImproperlyConfigured("DJANGO_STATIC_ROOT must be an absolute path without '..'.")
static_root_resolved = static_root_path.resolve(strict=False)
if static_root_resolved == Path(static_root_resolved.anchor):
    raise ImproperlyConfigured("DJANGO_STATIC_ROOT must not be the filesystem root.")
base_dir_resolved = BASE_DIR.resolve()
if static_root_resolved == base_dir_resolved or static_root_resolved.is_relative_to(base_dir_resolved):
    raise ImproperlyConfigured("DJANGO_STATIC_ROOT must be outside the project source tree.")
STATIC_ROOT = static_root_resolved


def _validate_database_settings():
    for required_name in ("MYSQL_DATABASE", "MYSQL_USER", "MYSQL_PASSWORD", "MYSQL_HOST", "MYSQL_PORT"):
        if not os.environ.get(required_name, "").strip():
            raise ImproperlyConfigured(
                f"Set the {required_name} environment variable for production database access."
            )

    database = DATABASES.get("default", {})
    db_name = str(database.get("NAME", ""))
    if db_name != "lab_safety_prod":
        raise ImproperlyConfigured(
            "MYSQL_DATABASE must be 'lab_safety_prod' in production; refusing development or Lab4 databases."
        )

    db_user = str(database.get("USER", ""))
    if db_user not in {"lab_safety_app", "lab_safety_migrator"}:
        raise ImproperlyConfigured(
            "MYSQL_USER must be 'lab_safety_app' for the application (or 'lab_safety_migrator' only for explicit migrations)."
        )

    db_host = str(database.get("HOST", ""))
    if db_host not in {"127.0.0.1", "localhost", "::1"}:
        raise ImproperlyConfigured(
            "MYSQL_HOST must point to the local loopback MySQL instance in production."
        )

    db_port = str(database.get("PORT", ""))
    if not db_port.isdigit() or not 1 <= int(db_port) <= 65535:
        raise ImproperlyConfigured("MYSQL_PORT must be a valid TCP port in production.")

    db_password = str(database.get("PASSWORD", ""))
    placeholder_markers = (
        "CHANGE_ME",
        "CHANGEME",
        "REPLACE_ME",
        "YOUR_PASSWORD",
        "EXAMPLE_PASSWORD",
        "TEST_PASSWORD",
        "DEV_PASSWORD",
        "INSECURE",
    )
    upper_password = db_password.upper()
    if (
        len(db_password) < 16
        or db_password != db_password.strip()
        or any(char.isspace() for char in db_password)
        or any(marker in upper_password for marker in placeholder_markers)
    ):
        raise ImproperlyConfigured(
            "MYSQL_PASSWORD must be a strong non-placeholder secret without whitespace (16+ characters)."
        )


_validate_database_settings()