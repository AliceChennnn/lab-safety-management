"""Week projection for the normal reservation entry page."""

from datetime import datetime, time, timedelta

from django.db import DatabaseError
from django.utils import timezone

from common.exceptions import InvalidInput

from .selectors import conflicting_slot_starts
from .time_input import parse_user_date
from .validation import SLOT_DURATION, _SUBMISSION_HORIZON


_WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
_SLOTS_PER_DAY = 48
_STATUS_TEXT = {
    "available": "可预约",
    "occupied": "已占用",
    "past": "已过去",
    "unavailable": "不可预约",
}
_STATUS_CLASS = {
    "available": "status--success",
    "occupied": "status--warning",
    "past": "status--history",
    "unavailable": "status--danger",
}


def current_week_start(*, now):
    local_day = timezone.localtime(now).date()
    monday = local_day - timedelta(days=local_day.weekday())
    return timezone.make_aware(datetime.combine(monday, time.min), timezone.get_current_timezone())


def parse_week_start(value: str | None, *, now):
    if value is None:
        return current_week_start(now=now)
    parsed = parse_user_date(value)
    if parsed is None:
        raise InvalidInput("周日期参数无效。")
    monday = parsed - timedelta(days=parsed.weekday())
    try:
        return timezone.make_aware(datetime.combine(monday, time.min), timezone.get_current_timezone())
    except (ValueError, OverflowError) as error:
        raise InvalidInput("周日期参数无效。") from error


def week_label(week_start):
    try:
        first = timezone.localtime(week_start).date()
        last = first + timedelta(days=6)
    except (ValueError, OverflowError) as error:
        raise InvalidInput("周日期参数无效。") from error
    return f"{first.isoformat()} 至 {last.isoformat()}"


def build_week_projection(*, equipment_id: int, week_start, now, open_for_booking):
    """Build 48 half-hour rows x 7 local days without reading any reservation owner."""
    week_end = week_start + timedelta(days=7)
    try:
        conflicts = conflicting_slot_starts(
            equipment_id=equipment_id, start_at=week_start, end_at=week_end, now=now,
        )
        conflict_error = False
    except DatabaseError:
        conflicts = set()
        conflict_error = True

    local_now = timezone.localtime(now)
    today = local_now.date()
    days = []
    day_slots = []
    for offset in range(7):
        day_start = week_start + timedelta(days=offset)
        day_date = timezone.localtime(day_start).date()
        days.append({
            "date": day_date,
            "weekday": _WEEKDAYS[day_date.weekday()],
            "is_today": day_date == today,
        })
        day_slots.append([])

    for slot_index in range(_SLOTS_PER_DAY):
        for day_index in range(7):
            start = week_start + timedelta(days=day_index, minutes=slot_index * 30)
            end = start + SLOT_DURATION
            local_start = timezone.localtime(start)
            local_end = timezone.localtime(end)
            if start < now:
                status = "past"
            elif conflict_error:
                status = "unavailable"
            elif start in conflicts:
                status = "occupied"
            elif open_for_booking is not True or end - now > _SUBMISSION_HORIZON:
                status = "unavailable"
            else:
                status = "available"
            day_slots[day_index].append({
                "status": status,
                "label": _STATUS_TEXT[status],
                "status_class": _STATUS_CLASS[status],
                "start_at": start,
                "start_value": local_start.strftime("%Y-%m-%dT%H:%M"),
                "end_value": local_end.strftime("%Y-%m-%dT%H:%M"),
                "start_iso": local_start.isoformat(),
                "end_iso": local_end.isoformat(),
                "time_label": local_start.strftime("%H:%M"),
            })

    rows = []
    for slot_index in range(_SLOTS_PER_DAY):
        hour, minute = divmod(slot_index * 30, 60)
        rows.append({
            "time_label": f"{hour:02d}:{minute:02d}",
            "cells": [day_slots[day_index][slot_index] for day_index in range(7)],
        })
    return {
        "days": days,
        "rows": rows,
        "conflict_error": conflict_error,
        "has_available": any(
            cell["status"] == "available" for row in rows for cell in row["cells"]
        ),
    }