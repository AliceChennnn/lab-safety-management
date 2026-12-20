from datetime import UTC

from django import forms
from django.utils.dateparse import parse_datetime
from django.utils.timezone import get_current_timezone, is_naive, make_aware

from common.exceptions import InvalidInput
from equipment.forms import StrictForm

from .validation import SLOT_DURATION


class IntervalForm(StrictForm):
    start_at = forms.DateTimeField(
        label="开始时间",
        widget=forms.DateTimeInput(format="%Y-%m-%dT%H:%M", attrs={"type": "datetime-local", "step": 1800}),
    )
    end_at = forms.DateTimeField(
        label="结束时间",
        widget=forms.DateTimeInput(format="%Y-%m-%dT%H:%M", attrs={"type": "datetime-local", "step": 1800}),
    )


def _parse_slot_starts(raw: str):
    parts = [part.strip() for part in raw.split(",")]
    if not parts or any(not part for part in parts) or len(parts) > 8:
        raise InvalidInput("请选择连续的 30 分钟时段。")
    starts = []
    for part in parts:
        parsed = parse_datetime(part)
        if parsed is None:
            raise InvalidInput("请选择连续的 30 分钟时段。")
        if is_naive(parsed):
            parsed = make_aware(parsed, get_current_timezone())
        parsed = parsed.astimezone(UTC)
        if parsed.minute % 30 or parsed.second or parsed.microsecond:
            raise InvalidInput("请选择连续的 30 分钟时段。")
        starts.append(parsed)
    if len(set(starts)) != len(starts):
        raise InvalidInput("请选择连续的 30 分钟时段。")
    starts.sort()
    for previous, current in zip(starts, starts[1:]):
        if current - previous != SLOT_DURATION:
            raise InvalidInput("请选择连续的 30 分钟时段。")
    return starts


class ReservationForm(IntervalForm):
    slot_starts = forms.CharField(
        required=False, max_length=1000, widget=forms.HiddenInput(attrs={"autocomplete": "off"}),
    )

    def clean_slot_starts(self):
        raw = self.cleaned_data.get("slot_starts", "").strip()
        if not raw:
            return ""
        try:
            starts = _parse_slot_starts(raw)
        except InvalidInput as error:
            raise forms.ValidationError(error.safe_message) from None
        return ",".join(start.isoformat() for start in starts)

    def clean(self):
        cleaned = super().clean()
        start_at, end_at = cleaned.get("start_at"), cleaned.get("end_at")
        raw = cleaned.get("slot_starts")
        if raw and start_at and end_at:
            starts = _parse_slot_starts(raw)
            try:
                expected_count = int((end_at - start_at) / SLOT_DURATION)
            except (TypeError, ValueError, OverflowError):
                expected_count = 0
            if (expected_count <= 0 or end_at <= start_at or end_at - start_at != SLOT_DURATION * expected_count
                    or len(starts) != expected_count
                    or starts[0] != start_at.astimezone(UTC)
                    or starts[-1] + SLOT_DURATION != end_at.astimezone(UTC)):
                self.add_error("slot_starts", "所选时段与预约起止时间不一致。")
        return cleaned


class ReviewForm(StrictForm):
    reason = forms.CharField(label="驳回理由", max_length=500, widget=forms.Textarea(attrs={"rows": 3}))


class CancellationForm(StrictForm):
    reason = forms.CharField(label="取消理由", max_length=500, widget=forms.Textarea(attrs={"rows": 3}))
