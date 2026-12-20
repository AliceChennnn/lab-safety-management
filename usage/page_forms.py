from django import forms

from equipment.forms import StrictForm


class UsageCheckForm(StrictForm):
    def clean(self):
        values = super().clean()
        if hasattr(self.data, "getlist"):
            for field in self.fields:
                if len(self.data.getlist(field)) > 1:
                    self.add_error(field, "请勿重复提交同一字段。")
        return values


class StartForm(UsageCheckForm):
    fault_found = forms.TypedChoiceField(
        label="现场设备状态确认",
        choices=(("normal", "已检查，设备正常（开始使用）"), ("on", "发现故障（报告故障）")),
        coerce=lambda value: value == "on", empty_value=None, widget=forms.RadioSelect,
        error_messages={"required": "请先在现场检查设备并选择设备状态。"},
    )
    fault_description = forms.CharField(
        label="故障描述（发现故障时填写）", required=False, max_length=2000,
        widget=forms.Textarea(attrs={"rows": 3}),
    )

    def clean(self):
        values = super().clean()
        if values.get("fault_found") and not values.get("fault_description"):
            self.add_error("fault_description", "请描述观察到的故障。")
        if values.get("fault_found") is False and values.get("fault_description"):
            self.add_error("fault_found", "已填写故障描述，请选择发现故障。")
        return values


class FinishForm(UsageCheckForm):
    confirmed_stopped = forms.BooleanField(label="我已确认设备实际安全停止")
    condition = forms.ChoiceField(
        label="结束时的设备状态", choices=(("", "请选择现场检查结果"), ("NORMAL", "正常"), ("FAULT", "存在故障")),
        error_messages={"required": "请先检查并选择结束时的设备状态。"},
    )
    remark = forms.CharField(label="备注", required=False, max_length=500,
                             widget=forms.Textarea(attrs={"rows": 3}))
    fault_description = forms.CharField(
        label="新故障描述", required=False, max_length=2000, widget=forms.Textarea(attrs={"rows": 3}),
        help_text="已有开放故障时可以留空。",
    )

    def __init__(self, *args, delegated=False, **kwargs):
        super().__init__(*args, **kwargs)
        if delegated:
            self.fields["reason"] = forms.CharField(
                label="代结束理由", max_length=500, widget=forms.Textarea(attrs={"rows": 3}),
            )

    def clean(self):
        values = super().clean()
        if values.get("confirmed_stopped") and self.data.get("confirmed_stopped") != "on":
            self.add_error("confirmed_stopped", "请勾选确认设备已实际安全停止。")
        if values.get("condition") == "NORMAL" and values.get("fault_description"):
            self.add_error("condition", "已填写故障描述，请选择存在故障。")
        return values
