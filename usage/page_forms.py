from django import forms

from equipment.forms import StrictForm


class StartForm(StrictForm):
    fault_found = forms.BooleanField(label="发现设备故障", required=False)
    fault_description = forms.CharField(
        label="故障描述", required=False, max_length=2000, widget=forms.Textarea(attrs={"rows": 3}),
    )

    def clean(self):
        values = super().clean()
        if values.get("fault_found") and not values.get("fault_description"):
            self.add_error("fault_description", "请描述观察到的故障。")
        if not values.get("fault_found") and values.get("fault_description"):
            self.add_error("fault_found", "请确认是否发现故障。")
        return values


class FinishForm(StrictForm):
    confirmed_stopped = forms.BooleanField(label="我已确认设备实际安全停止")
    condition = forms.ChoiceField(label="设备状态", choices=(("NORMAL", "正常"), ("FAULT", "存在故障")))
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
        if values.get("condition") == "NORMAL" and values.get("fault_description"):
            self.add_error("condition", "已填写故障描述，请选择存在故障。")
        return values
