from django import forms


class IntervalForm(forms.Form):
    start_at = forms.DateTimeField(
        label="开始时间", widget=forms.DateTimeInput(attrs={"type": "datetime-local", "step": 1800}),
    )
    end_at = forms.DateTimeField(
        label="结束时间", widget=forms.DateTimeInput(attrs={"type": "datetime-local", "step": 1800}),
    )


class ReviewForm(forms.Form):
    reason = forms.CharField(label="驳回理由", max_length=500, widget=forms.Textarea(attrs={"rows": 3}))



class CancellationForm(forms.Form):
    reason = forms.CharField(label="取消理由", max_length=500, widget=forms.Textarea(attrs={"rows": 3}))
