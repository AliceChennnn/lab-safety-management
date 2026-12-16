import re

from django import forms

from equipment.forms import RequiredText, StrictForm


class LocalMinute(forms.DateTimeField):
    widget = forms.DateTimeInput(attrs={"type": "datetime-local", "step": 60}, format="%Y-%m-%dT%H:%M")

    def to_python(self, value):
        if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}", value):
            raise forms.ValidationError("请选择精确到分钟的日期和时间。")
        return super().to_python(value)


class LeaveForm(StrictForm):
    start_at = LocalMinute(label="开始时间")
    end_at = LocalMinute(label="结束时间")
    reason = RequiredText(label="请假原因", strip=False, max_length=500, widget=forms.Textarea(attrs={"rows": 4}))


class RejectForm(StrictForm):
    review_reason = RequiredText(
        label="驳回原因", strip=False, max_length=500, widget=forms.Textarea(attrs={"rows": 3}),
    )
