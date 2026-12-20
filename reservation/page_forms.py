from urllib.parse import urlencode

from django import forms

from equipment.forms import StrictForm


class IntervalForm(StrictForm):
    start_at = forms.DateTimeField(
        label="开始时间", widget=forms.DateTimeInput(attrs={"type": "datetime-local", "step": 1800}),
    )
    end_at = forms.DateTimeField(
        label="结束时间", widget=forms.DateTimeInput(attrs={"type": "datetime-local", "step": 1800}),
    )

    @property
    def interval_query(self):
        """Only the interval may travel to another equipment or back to the search."""
        return urlencode({name: self.data[name] for name in self.fields if name in self.data})


class ReviewForm(StrictForm):
    reason = forms.CharField(label="驳回理由", max_length=500, widget=forms.Textarea(attrs={"rows": 3}))


class CancellationForm(StrictForm):
    reason = forms.CharField(label="取消理由", max_length=500, widget=forms.Textarea(attrs={"rows": 3}))
