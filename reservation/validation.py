from datetime import UTC, datetime, timedelta

from django.utils.timezone import is_aware

from common.exceptions import InvalidInput


SLOT_DURATION = timedelta(minutes=30)
START_GRACE_PERIOD = timedelta(minutes=15)
_MAX_DURATION = timedelta(hours=4)
_SUBMISSION_HORIZON = timedelta(days=14)


def _normalize_interval(
    start_at: datetime, end_at: datetime, now: datetime,
) -> tuple[datetime, datetime, datetime]:
    try:
        times = (start_at, end_at, now)
        if any(not isinstance(value, datetime) or not is_aware(value) for value in times):
            raise InvalidInput("预约时间须包含时区。")
        start_at, end_at, now = (value.astimezone(UTC) for value in times)
    except (OverflowError, ValueError) as error:
        raise InvalidInput("预约时间无效。") from error
    if end_at <= start_at:
        raise InvalidInput("结束时间须晚于开始时间。")
    return start_at, end_at, now


def validate_reservation_interval(*, start_at: datetime, end_at: datetime, now: datetime) -> None:
    """Validate a submission interval against the caller's trusted clock snapshot."""
    start_at, end_at, now = _normalize_interval(start_at, end_at, now)
    if any(value.minute % 30 or value.second or value.microsecond for value in (start_at, end_at)):
        raise InvalidInput("预约起止时间须对齐 30 分钟时段。")
    if not SLOT_DURATION <= end_at - start_at <= _MAX_DURATION:
        raise InvalidInput("预约时长须在 30 分钟至 4 小时之间。")
    if start_at < now or end_at - now > _SUBMISSION_HORIZON:
        raise InvalidInput("预约完整时段须在未来 14 天内。")
