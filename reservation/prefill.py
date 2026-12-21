"""Canonical prefill contract for reservation interval links.

Generated links always use timezone-aware ISO 8601 values. Incoming
``datetime-local`` style naive values remain accepted and are interpreted in
the current timezone for backwards compatibility.
"""

from urllib.parse import urlencode

from django.urls import reverse
from django.utils import timezone

from common.exceptions import InvalidInput

from .time_input import aware_local_datetime, parse_user_datetime


_PREFILL_KEYS = {"start_at", "end_at"}


def _normalize_interval(start_at, end_at):
    """Return a timezone-aware, ordered interval or raise InvalidInput."""
    if start_at is None or end_at is None:
        raise InvalidInput("预约时间无效。")
    start_at = aware_local_datetime(start_at)
    end_at = aware_local_datetime(end_at)
    if start_at is None or end_at is None:
        raise InvalidInput("预约时间无效。")
    if end_at <= start_at:
        raise InvalidInput("结束时间须晚于开始时间。")
    return start_at, end_at


def parse_prefill_query(query):
    """Strictly parse the only query parameters allowed for prefill."""
    if set(query.keys()) - _PREFILL_KEYS:
        raise InvalidInput()
    getlist = getattr(query, "getlist", None)
    for key in _PREFILL_KEYS:
        values = getlist(key) if getlist is not None else ([query[key]] if key in query else [])
        if len(values) > 1:
            raise InvalidInput()
    start_raw, end_raw = query.get("start_at"), query.get("end_at")
    if start_raw is None and end_raw is None:
        return None
    if not start_raw or not end_raw:
        raise InvalidInput()
    start_at, end_at = parse_user_datetime(start_raw), parse_user_datetime(end_raw)
    if start_at is None or end_at is None:
        raise InvalidInput("预约时间无效。")
    return _normalize_interval(start_at, end_at)


def prefill_query(*, start_at, end_at) -> str:
    """Build the canonical query string carrying only the explicit-timezone interval."""
    start_at, end_at = _normalize_interval(start_at, end_at)
    try:
        query = {
            "start_at": timezone.localtime(start_at).isoformat(),
            "end_at": timezone.localtime(end_at).isoformat(),
        }
    except (ValueError, OverflowError) as error:
        raise InvalidInput("预约时间无效。") from error
    return urlencode(query)


def create_prefill_url(*, lab_id: int, equipment_id: int, start_at, end_at) -> str:
    """Build the official link for recommendation and availability prefill."""
    query = prefill_query(start_at=start_at, end_at=end_at)
    return f"{reverse('reservation:create', args=(lab_id, equipment_id))}?{query}"