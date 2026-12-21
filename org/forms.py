from django import forms


class RequiredText(forms.CharField):
    """先由 CharField 校验原始长度，再去除首尾空白。"""

    def clean(self, value):
        value = super().clean(value).strip()
        if not value:
            raise forms.ValidationError("请填写有效内容。")
        return value


class LabCreationRequestForm(forms.Form):
    proposed_name = RequiredText(label="实验室名称", max_length=100, strip=False)
    proposed_description = forms.CharField(
        label="实验室简介", required=False, max_length=2000, strip=False,
        widget=forms.Textarea(attrs={"rows": 6}), help_text="批准后，其他业务账号可查看名称和简介。",
    )


class ReviewRejectionForm(forms.Form):
    review_reason = RequiredText(
        label="驳回原因", max_length=500, strip=False, widget=forms.Textarea(attrs={"rows": 4}),
    )


class LabDescriptionForm(forms.Form):
    description = forms.CharField(
        label="实验室简介", required=False, max_length=2000, strip=False,
        widget=forms.Textarea(attrs={"rows": 6}), help_text="其他业务账号可查看简介，最多 2000 字符。",
    )
