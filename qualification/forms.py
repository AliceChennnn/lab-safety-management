"""B12 page forms.

Only field parsing and whitelist validation live here. All business rules,
approval separation, locking, audit and notifications stay in B11 workflows.
"""
from django import forms

from equipment.forms import RequiredText, StrictForm

_DATE_FORMATS = ["%Y-%m-%d"]
_DATETIME_FORMATS = [
    "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M",
    "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M",
]


class QualificationRequestForm(StrictForm):
    category_id = forms.TypedChoiceField(label="设备类别", choices=(), coerce=int)
    trainer = RequiredText(label="培训人员／确认人", max_length=100, strip=False)
    training_date = forms.DateField(
        label="培训完成日期", input_formats=_DATE_FORMATS,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    training_evidence = RequiredText(
        label="培训证明引用或确认信息", max_length=500, strip=False,
        widget=forms.Textarea(attrs={"maxlength": "500", "rows": 3}),
    )
    requested_expires_at = forms.DateTimeField(
        label="申请的临时资格截止时间（留空表示永久资格）", required=False,
        input_formats=_DATETIME_FORMATS,
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}),
    )

    def __init__(self, *args, categories=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category_id"].choices = [
            (row["id"], f'{row["name"]}（当前培训版本 {row["training_version"]}）')
            for row in categories
        ]


class QualificationRejectForm(StrictForm):
    review_reason = RequiredText(
        label="驳回原因", max_length=500, strip=False,
        widget=forms.Textarea(attrs={"maxlength": "500", "rows": 3}),
    )


class QualificationRegrantForm(StrictForm):
    expected_state = forms.CharField(widget=forms.HiddenInput)
    trainer = RequiredText(label="培训人员／确认人", max_length=100, strip=False)
    training_date = forms.DateField(
        label="培训完成日期", input_formats=_DATE_FORMATS,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    training_evidence = RequiredText(
        label="培训证明引用或确认信息", max_length=500, strip=False,
        widget=forms.Textarea(attrs={"maxlength": "500", "rows": 3}),
    )
    expires_at = forms.DateTimeField(
        label="临时资格截止时间（留空表示永久资格）", required=False,
        input_formats=_DATETIME_FORMATS,
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}),
    )


class QualificationGrantForm(StrictForm):
    beneficiary_membership_id = forms.TypedChoiceField(label="受益成员", choices=(), coerce=int)
    category_id = forms.TypedChoiceField(label="设备类别", choices=(), coerce=int)
    trainer = RequiredText(label="培训人员／确认人", max_length=100, strip=False)
    training_date = forms.DateField(
        label="培训完成日期", input_formats=_DATE_FORMATS,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    training_evidence = RequiredText(
        label="培训证明引用或确认信息", max_length=500, strip=False,
        widget=forms.Textarea(attrs={"maxlength": "500", "rows": 3}),
    )
    expires_at = forms.DateTimeField(
        label="临时资格截止时间（留空表示永久资格）", required=False,
        input_formats=_DATETIME_FORMATS,
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}),
    )

    def __init__(self, *args, members=(), categories=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["beneficiary_membership_id"].choices = [
            (row["id"], f'{row["user__username"]}（{"负责人" if row["role"] == "LEADER" else "成员"}）')
            for row in members
        ]
        self.fields["category_id"].choices = [
            (row["id"], f'{row["name"]}（当前培训版本 {row["training_version"]}）')
            for row in categories
        ]
