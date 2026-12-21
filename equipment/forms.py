from django import forms

from .policy_fields import APPROVAL_CHOICES, FIELD_LABELS, QUALIFICATION_CHOICES


class StrictForm(forms.Form):
    def clean(self):
        cleaned = super().clean()
        extra = set(self.data) - set(self.fields) - {"csrfmiddlewaretoken"}
        if extra:
            raise forms.ValidationError("提交中包含不允许的字段。")
        return cleaned


class RequiredText(forms.CharField):
    def clean(self, value):
        value = super().clean(value).strip()
        if not value:
            raise forms.ValidationError("请填写有效内容。")
        return value


class CategoryCreateForm(StrictForm):
    name = RequiredText(label="类别名称", max_length=100, strip=False)
    description = forms.CharField(label="类别简介", max_length=2000, required=False, strip=False, widget=forms.Textarea)
    requires_qualification = forms.TypedChoiceField(label="是否要求资格", choices=(("true", "要求"), ("false", "不要求")), coerce=lambda v: v == "true")
    approval_mode = forms.ChoiceField(label="预约审核方式", choices=(("AUTO", "自动审核"), ("MANUAL", "人工审核")))
    training_requirement = forms.CharField(label="培训要求", max_length=2000, required=False, strip=False, widget=forms.Textarea)
    reason = RequiredText(label="新增理由", max_length=500, strip=False, widget=forms.Textarea)


class CategoryEditForm(StrictForm):
    name = RequiredText(label="类别名称", max_length=100, strip=False)
    description = forms.CharField(label="类别简介", max_length=2000, required=False, strip=False, widget=forms.Textarea)


class EquipmentCreateForm(StrictForm):
    name = RequiredText(label="设备名称", max_length=100, strip=False)
    asset_code = forms.CharField(label="资产编号", max_length=64, strip=False)
    model = forms.CharField(label="型号", max_length=100, required=False, strip=False)
    location = forms.CharField(label="位置", max_length=100, required=False, strip=False)
    description = forms.CharField(label="设备描述", max_length=2000, required=False, strip=False, widget=forms.Textarea)
    reason = RequiredText(label="新增理由", max_length=500, strip=False, widget=forms.Textarea)

    def clean_asset_code(self):
        value = self.cleaned_data["asset_code"]
        if not value or value != value.strip():
            raise forms.ValidationError("资产编号不能为空或包含首尾空白。")
        return value


class EquipmentEditForm(StrictForm):
    name = RequiredText(label="设备名称", max_length=100, strip=False)
    location = forms.CharField(label="位置", max_length=100, required=False, strip=False)
    description = forms.CharField(label="设备描述", max_length=2000, required=False, strip=False, widget=forms.Textarea)


class RejectionForm(StrictForm):
    reason = RequiredText(label="驳回原因", max_length=500, strip=False, widget=forms.Textarea)


class PolicyChangeForm(StrictForm):
    kind = forms.ChoiceField(label="策略变更类型", choices=(
        ("CHANGE_CATEGORY_APPROVAL_MODE", "预约审批方式变更"),
        ("CHANGE_CATEGORY_QUALIFICATION", "资格要求启用或取消"),
        ("CHANGE_CATEGORY_TRAINING", "培训要求变更"),
        ("CHANGE_EQUIPMENT_CATEGORY", "设备所属类别变更"),
        ("CHANGE_EQUIPMENT_MODEL", "设备型号变更"),
    ))
    target_id = forms.IntegerField(label="目标类别或设备编号", min_value=1)
    value = RequiredText(label="目标值", max_length=2000, strip=False)
    reason = RequiredText(label="变更理由", max_length=500, strip=False, widget=forms.Textarea)


class ArchiveEquipmentForm(StrictForm):
    confirm = forms.BooleanField(label="确认永久归档该设备", required=True)


class ScopedPolicyForm(StrictForm):
    reason = RequiredText(label="变更理由", max_length=500, widget=forms.Textarea)

    def __init__(self, *args, field, categories=(), **kwargs):
        super().__init__(*args, **kwargs)
        choose = [("", "请选择")]
        if field == "approval_mode":
            value = forms.ChoiceField(choices=choose + list(APPROVAL_CHOICES))
        elif field == "requires_qualification":
            value = forms.TypedChoiceField(choices=choose + list(QUALIFICATION_CHOICES), coerce=lambda raw: raw == "true")
        elif field == "category_id":
            value = forms.TypedChoiceField(choices=choose + [(c["id"], c["name"]) for c in categories], coerce=int)
        elif field == "training_requirement":
            value = RequiredText(max_length=2000, widget=forms.Textarea)
        else:
            value = forms.CharField(max_length=100, required=False, help_text="留空可清除型号。")
        value.label = "新的" + FIELD_LABELS[field]
        self.fields["value"] = value
        self.order_fields(("value", "reason"))
