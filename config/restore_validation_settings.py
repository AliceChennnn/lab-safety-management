"""Read-only restore validation settings.

Only accepts a temporary ``lab_safety_restore_YYYYMMDD(_HHMM)`` database and the
dedicated read-only ``lab_safety_restore_verify`` account. It never permits the
production or Lab4 database, and is intended only for ``manage.py
showmigrations`` / read-only checks, not for serving requests or migrations.
"""

import os
import re
from urllib.parse import urlsplit

from django.core.exceptions import ImproperlyConfigured

from .settings import *  # noqa: F401,F403

RESTORE_VALIDATION_ONLY = True
DEBUG = False

_RESTORE_DB_PATTERN = re.compile(r"^lab_safety_restore_[0-9]{8}(_[0-9]{4})?$")


def _validate_restore_database():
    for required_name in ("MYSQL_DATABASE", "MYSQL_USER", "MYSQL_PASSWORD", "MYSQL_HOST", "MYSQL_PORT"):
        if not os.environ.get(required_name, "").strip():
            raise ImproperlyConfigured(
                f"Set the {required_name} environment variable for restore validation."
            )
    database = DATABASES.get("default", {})
    db_name = str(database.get("NAME", ""))
    if (
        db_name in {"lab_safety_prod", "lab_safety", "lab4", "lab4_prod"}
        or "lab4" in db_name.lower()
        or not _RESTORE_DB_PATTERN.fullmatch(db_name)
    ):
        raise ImproperlyConfigured(
            "Restore validation only permits temporary lab_safety_restore_YYYYMMDD(_HHMM) databases; "
            "refusing production and Lab4 databases."
        )
    db_user = str(database.get("USER", ""))
    if db_user != "lab_safety_restore_verify":
        raise ImproperlyConfigured(
            "Restore validation must use the dedicated read-only lab_safety_restore_verify account."
        )
    db_host = str(database.get("HOST", ""))
    if db_host not in {"127.0.0.1", "localhost", "::1"}:
        raise ImproperlyConfigured("Restore validation must use the local loopback MySQL instance.")
    db_port = str(database.get("PORT", ""))
    if not db_port.isdigit() or not 1 <= int(db_port) <= 65535:
        raise ImproperlyConfigured("MYSQL_PORT must be a valid TCP port for restore validation.")
    db_password = str(database.get("PASSWORD", ""))
    upper_password = db_password.upper()
    placeholder_markers = (
        "CHANGE_ME", "CHANGEME", "REPLACE_ME", "YOUR_PASSWORD",
        "EXAMPLE_PASSWORD", "TEST_PASSWORD", "DEV_PASSWORD", "INSECURE",
    )
    if (
        len(db_password) < 16
        or db_password != db_password.strip()
        or any(c.isspace() for c in db_password)
        or any(marker in upper_password for marker in placeholder_markers)
    ):
        raise ImproperlyConfigured("MYSQL_PASSWORD must be a strong non-placeholder secret without whitespace.")


_validate_restore_database()