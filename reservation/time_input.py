"""Safe parsing and timezone conversion helpers for user-supplied dates."""

from datetime import UTC

from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime


MIN_USER_YEAR = 2000
MAX_USER_YEAR = 2100


def _valid_year(value):
    return value is not None and MIN_USER_YEAR <= value.year <= MAX_USER_YEAR


def parse_user_date(value):
    """Parse a user-supplied date without leaking ValueError/OverflowError."""
    if not isinstance(value, str):
        return None
    try:
        parsed = parse_date(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if _valid_year(parsed) else None


def parse_user_datetime(value):
    """Parse a user-supplied ISO datetime without leaking parser/conversion errors."""
    if not isinstance(value, str):
        return None
    try:
        parsed = parse_datetime(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if _valid_year(parsed) else None


def aware_local_datetime(value):
    """Return an aware datetime that survives conversion to UTC and local time."""
    if value is None:
        return None
    try:
        if timezone.is_naive(value):
            value = timezone.make_aware(value, timezone.get_current_timezone())
        utc_value = value.astimezone(UTC)
        local_value = timezone.localtime(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not _valid_year(utc_value) or not _valid_year(local_value):
        return None
    return value.astimezone(UTC)