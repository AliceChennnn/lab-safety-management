"""Read-only selectors for authorized audit tracing (M3.B04).

The query layer never returns free-text detail fields. Successful access is
recorded separately by :func:`audit.access.record_query_access`.
"""
from __future__ import annotations

from datetime import datetime, time

from django.db.models import QuerySet
from django.utils import timezone

from audit.models import AuditLog, Result
from audit.services import Action
from common.exceptions import InvalidInput

MAX_ACTOR_TEXT_LENGTH = 150
MAX_PAGE_SIZE = 100
DEFAULT_PAGE_SIZE = 20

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


def _apply_actor_filter(queryset: QuerySet, actor: str | None) -> QuerySet:
    text = (actor or "").strip()
    if not text:
        return queryset
    if len(text) > MAX_ACTOR_TEXT_LENGTH:
        raise InvalidInput("操作者筛选长度超出限制。")
    if text.isdigit():
        actor_id = int(text)
        if not 0 < actor_id < 2**63:
            raise InvalidInput("操作者 ID 无效。")
        return queryset.filter(actor_id=actor_id)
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

    actor_text = (actor or "").strip()
    if len(actor_text) > MAX_ACTOR_TEXT_LENGTH:
        raise InvalidInput("操作者筛选长度超出限制。")

    lab_text = str(lab or "").strip()
    lab_id = None
    if lab_text:
        if not lab_text.isdigit() or not 0 < int(lab_text) < 2**63:
            raise InvalidInput("实验室筛选无效。")
        lab_id = int(lab_text)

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


def list_platform_audit_logs(filters: dict) -> QuerySet:
    """All platform and laboratory logs for a verified PLATFORM_ADMIN."""
    queryset = AuditLog.objects.select_related("actor", "lab").all()
    return _filter_queryset(queryset, filters).order_by("-occurred_at", "-pk").values(
        *_ALLOWED_OUTPUT_FIELDS
    )


def list_lab_audit_logs(*, lab_id: int, filters: dict) -> QuerySet:
    """Current-lab logs only. Caller must verify active LEADER membership."""
    if type(lab_id) is not int or not 0 < lab_id < 2**63:
        raise InvalidInput("实验室 ID 无效。")
    scoped_filters = {**filters, "lab_id": lab_id}
    queryset = AuditLog.objects.select_related("actor", "lab").filter(
        scope="LAB", lab_id=lab_id,
    ).exclude(action=Action.AUDIT_QUERIED)
    return _filter_queryset(queryset, scoped_filters).order_by("-occurred_at", "-pk").values(
        *_ALLOWED_OUTPUT_FIELDS
    )


def action_choices() -> list[tuple[str, str]]:
    return [(action.value, action.value) for action in Action]


def result_choices() -> list[tuple[str, str]]:
    return [(result.value, result.label) for result in Result]
