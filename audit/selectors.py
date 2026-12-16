"""Read-only selectors for authorized audit tracing (M3.B04).

The query layer never returns free-text detail fields. Successful access is
recorded separately by :func:`audit.access.record_query_access`.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, time

from django.core import signing
from django.db.models import Q, QuerySet
from django.utils import timezone

from audit.models import AuditLog, Result
from audit.services import Action
from common.exceptions import InvalidInput

MAX_ACTOR_TEXT_LENGTH = 150
MAX_PAGE_SIZE = 100
DEFAULT_PAGE_SIZE = 20
_CURSOR_SALT = "audit-query-cursor-v1"
_MAX_BIGINT = 2**63

_ALLOWED_OUTPUT_FIELDS = (
    "id",
    "occurred_at",
    "actor_id",
    "actor__username",
    "actor_role",
    "scope",
    "lab_id",
    "lab__name",
    "action",
    "target_type",
    "target_id",
    "result",
    "reason_code",
    "source_ip",
    "before_data",
    "after_data",
)


def _parse_datetime(value: str, *, end_of_day: bool = False):
    text = value.strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as error:
        raise InvalidInput("时间筛选格式不正确。") from error

    if len(text) == 10:
        day = parsed.date()
        parsed = datetime.combine(day, time.max if end_of_day else time.min)

    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, timezone.get_current_timezone())
    return parsed


def _parse_positive_id(text: str | None, message: str) -> int:
    """Parse a strict positive BIGINT identifier from ASCII digits only."""
    value = (text or "").strip()
    if not value or not value.isascii() or not value.isdigit() or len(value) > 19:
        raise InvalidInput(message)
    number = int(value)
    if not 0 < number < _MAX_BIGINT:
        raise InvalidInput(message)
    return number


def _looks_like_actor_id(text: str) -> bool:
    """Distinguish numeric-ID intent from normal username fuzzy searches."""
    digits = text[1:] if text[:1] in "+-" else text
    return bool(digits) and (digits.isdigit() or digits.isnumeric())


def _apply_actor_filter(queryset: QuerySet, actor: str | None) -> QuerySet:
    text = "" if actor is None else str(actor).strip()
    if not text:
        return queryset
    if len(text) > MAX_ACTOR_TEXT_LENGTH:
        raise InvalidInput("操作者筛选长度超出限制。")
    if _looks_like_actor_id(text):
        return queryset.filter(actor_id=_parse_positive_id(text, "操作者 ID 无效。"))
    return queryset.filter(actor__username__icontains=text)


def parse_datetime(value: str | None):
    """Parse a user-supplied filter or pagination snapshot timestamp."""
    return _parse_datetime(value or "")


def normalize_filters(
    *,
    occurred_from: str | None = None,
    occurred_to: str | None = None,
    action: str | None = None,
    actor: str | None = None,
    result: str | None = None,
    lab: str | int | None = None,
) -> dict:
    """Validate user filters and return ORM-ready values plus safe raw labels."""
    start = _parse_datetime(occurred_from or "")
    end = _parse_datetime(occurred_to or "", end_of_day=True)
    if start and end and start > end:
        raise InvalidInput("开始时间不能晚于结束时间。")

    action_value = (action or "").strip()
    if action_value:
        try:
            action_enum = Action(action_value)
        except ValueError as error:
            raise InvalidInput("审计事件类型无效。") from error
    else:
        action_enum = None

    result_value = (result or "").strip()
    if result_value:
        try:
            result_enum = Result(result_value)
        except ValueError as error:
            raise InvalidInput("审计结果无效。") from error
    else:
        result_enum = None

    actor_text = "" if actor is None else str(actor).strip()
    if len(actor_text) > MAX_ACTOR_TEXT_LENGTH:
        raise InvalidInput("操作者筛选长度超出限制。")

    lab_text = "" if lab is None else str(lab).strip()
    lab_id = _parse_positive_id(lab_text, "实验室筛选无效。") if lab_text else None

    return {
        "occurred_from": start,
        "occurred_to": end,
        "action": action_enum.value if action_enum else "",
        "actor": actor_text,
        "result": result_enum.value if result_enum else "",
        "lab_id": lab_id,
    }


def _filter_queryset(queryset: QuerySet, filters: dict) -> QuerySet:
    if filters["occurred_from"]:
        queryset = queryset.filter(occurred_at__gte=filters["occurred_from"])
    if filters["occurred_to"]:
        queryset = queryset.filter(occurred_at__lte=filters["occurred_to"])
    if filters["action"]:
        queryset = queryset.filter(action=filters["action"])
    if filters["result"]:
        queryset = queryset.filter(result=filters["result"])
    if filters.get("lab_id") is not None:
        queryset = queryset.filter(lab_id=filters["lab_id"])
    queryset = _apply_actor_filter(queryset, filters["actor"])
    return queryset


def _filter_fingerprint(filters: dict, *, scope_key: str) -> str:
    payload = {
        "occurred_from": filters["occurred_from"].isoformat() if filters["occurred_from"] else "",
        "occurred_to": filters["occurred_to"].isoformat() if filters["occurred_to"] else "",
        "action": filters["action"],
        "actor": filters["actor"],
        "result": filters["result"],
        "lab_id": filters["lab_id"],
        "scope": scope_key,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(raw.encode("ascii")).hexdigest()


def _decode_cursor(token: str, *, filters: dict, scope_key: str) -> tuple[datetime, int]:
    try:
        payload = signing.loads(token, salt=_CURSOR_SALT)
    except signing.BadSignature as error:
        raise InvalidInput("分页游标无效。") from error
    if not isinstance(payload, dict) or set(payload) != {"v", "t", "p", "f"} or payload["v"] != 1:
        raise InvalidInput("分页游标无效。")
    timestamp, primary_key, fingerprint = payload["t"], payload["p"], payload["f"]
    if (not isinstance(timestamp, str) or type(primary_key) is not int
            or not 0 < primary_key < _MAX_BIGINT
            or not isinstance(fingerprint, str)
            or fingerprint != _filter_fingerprint(filters, scope_key=scope_key)):
        raise InvalidInput("分页游标无效。")
    try:
        occurred_at = datetime.fromisoformat(timestamp)
    except ValueError as error:
        raise InvalidInput("分页游标无效。") from error
    if timezone.is_naive(occurred_at):
        raise InvalidInput("分页游标无效。")
    return occurred_at, primary_key


def _encode_cursor(*, occurred_at: datetime, primary_key: int, filters: dict, scope_key: str) -> str:
    return signing.dumps(
        {
            "v": 1,
            "t": occurred_at.isoformat(),
            "p": primary_key,
            "f": _filter_fingerprint(filters, scope_key=scope_key),
        },
        salt=_CURSOR_SALT,
        compress=True,
    )


def _fetch_page(queryset: QuerySet, filters: dict, *, scope_key: str, cursor: str | None) -> tuple[list[dict], str]:
    """Return one stable keyset page ordered by ``occurred_at`` and ``pk`` descending.

    Consistency boundary: every page reads currently committed rows; rows
    inserted after a page was read never shift existing rows because the next
    cursor is the last returned ``(occurred_at, pk)`` pair. New rows ordered
    before the cursor are skipped for the remainder of the traversal, while
    late-committed rows ordered after the cursor remain visible on later pages.
    """
    queryset = _filter_queryset(queryset, filters)
    token = (cursor or "").strip()
    if token:
        occurred_at, primary_key = _decode_cursor(token, filters=filters, scope_key=scope_key)
        queryset = queryset.filter(
            Q(occurred_at__lt=occurred_at)
            | Q(occurred_at=occurred_at, pk__lt=primary_key)
        )
    rows = list(queryset.order_by("-occurred_at", "-pk").values(*_ALLOWED_OUTPUT_FIELDS)[:DEFAULT_PAGE_SIZE + 1])
    has_next = len(rows) > DEFAULT_PAGE_SIZE
    rows = rows[:DEFAULT_PAGE_SIZE]
    next_cursor = ""
    if has_next and rows:
        next_cursor = _encode_cursor(
            occurred_at=rows[-1]["occurred_at"],
            primary_key=rows[-1]["id"],
            filters=filters,
            scope_key=scope_key,
        )
    return rows, next_cursor


def list_platform_audit_logs(filters: dict, *, cursor: str | None = None) -> tuple[list[dict], str]:
    """All platform and laboratory logs for a verified PLATFORM_ADMIN."""
    queryset = AuditLog.objects.select_related("actor", "lab").all()
    return _fetch_page(queryset, filters, scope_key="platform", cursor=cursor)


def list_lab_audit_logs(*, lab_id: int, filters: dict, cursor: str | None = None) -> tuple[list[dict], str]:
    """Current-lab logs only. Caller must verify active LEADER membership."""
    if type(lab_id) is not int or not 0 < lab_id < _MAX_BIGINT:
        raise InvalidInput("实验室 ID 无效。")
    scoped_filters = {**filters, "lab_id": lab_id}
    queryset = AuditLog.objects.select_related("actor", "lab").filter(
        scope="LAB", lab_id=lab_id,
    ).exclude(action=Action.AUDIT_QUERIED)
    return _fetch_page(queryset, scoped_filters, scope_key=f"lab:{lab_id}", cursor=cursor)


def action_choices() -> list[tuple[str, str]]:
    return [(action.value, action.value) for action in Action]


def result_choices() -> list[tuple[str, str]]:
    return [(result.value, result.label) for result in Result]
