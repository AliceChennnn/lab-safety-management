"""Canonical prefill contract for recommendation links into reservation:create."""

from urllib.parse import urlencode

from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from common.exceptions import InvalidInput


_PREFILL_KEYS = {"start_at", "end_at"}


def parse_prefill_query(query):
    if set(query.keys()) - _PREFILL_KEYS:
        raise InvalidInput()
    start_raw, end_raw = query.get("start_at"), query.get("end_at")
    if start_raw is None and end_raw is None:
        return None
    if not start_raw or not end_raw:
        raise InvalidInput()
    if len(query.getlist("start_at")) != 1 or len(query.getlist("end_at")) != 1:
        raise InvalidInput()
    start_at, end_at = parse_datetime(start_raw), parse_datetime(end_raw)
    if start_at is None or end_at is None:
        raise InvalidInput()
    if timezone.is_naive(start_at):
        start_at = timezone.make_aware(start_at, timezone.get_current_timezone())
    if timezone.is_naive(end_at):
        end_at = timezone.make_aware(end_at, timezone.get_current_timezone())
    if end_at <= start_at:
        raise InvalidInput("结束时间须晚于开始时间。")
    return start_at, end_at


def create_prefill_url(*, lab_id: int, equipment_id: int, start_at, end_at) -> str:
    """Build the official link C uses for both recommendation scenarios."""
    query = urlencode({
        "start_at": timezone.localtime(start_at).isoformat(),
        "end_at": timezone.localtime(end_at).isoformat(),
    })
    return f"{reverse('reservation:create', args=(lab_id, equipment_id))}?{query}"