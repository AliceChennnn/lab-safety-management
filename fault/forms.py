from django import forms

from equipment.forms import StrictForm
from equipment.models import Equipment
from workflows.fault_lifecycle import Decision

from .models import FaultReport


class FaultDecisionForm(StrictForm):
    decision = forms.ChoiceField(label="处理方式", choices=(
        ("", "请选择处理方式"),
        (Decision.CONFIRM, "确认故障并取消未执行预约"),
        (Decision.DISMISS, "未发现故障，关闭报告"),
        (Decision.REPAIR, "维修完成，暂不开放预约"),
        (Decision.REPAIR_AND_REOPEN, "维修完成并恢复预约"),
        (Decision.SCRAP, "确认报废并归档设备"),
        (Decision.REOPEN, "确认设备可安全使用，恢复预约"),
    ))
    note = forms.CharField(label="处理说明", max_length=500, required=False, widget=forms.Textarea(attrs={"rows": 3}))

    def __init__(self, *args, decisions=None, **kwargs):
        super().__init__(*args, **kwargs)
        if decisions is not None:
            field = self.fields["decision"]
            field.choices = [(value, label) for value, label in field.choices if not value or value in decisions]
            if Decision.REOPEN in decisions:
                del self.fields["note"]
            else:
                self.fields["note"].required = True

    def clean(self):
        values = super().clean()
        if hasattr(self.data, "getlist") and len(self.data.getlist("decision")) > 1:
            raise forms.ValidationError("每次只能提交一种处理方式。")
        if values.get("decision") == Decision.REOPEN and values.get("note"):
            raise forms.ValidationError("恢复预约不修改历史处理说明。")
        return values


class EquipmentChoice(forms.ModelChoiceField):
    def label_from_instance(self, equipment):
        return f"{equipment.name}（{equipment.asset_code}）"


class FaultReportForm(StrictForm):
    equipment_id = EquipmentChoice(queryset=Equipment.objects.none(), label="设备")
    occurrence_stage = forms.ChoiceField(
        label="发生阶段",
        choices=(
            (FaultReport.OccurrenceStage.BEFORE, "使用前"),
            (FaultReport.OccurrenceStage.DURING, "使用中"),
            (FaultReport.OccurrenceStage.AFTER, "使用后"),
            (FaultReport.OccurrenceStage.OTHER, "其他"),
        ),
    )
    description = forms.CharField(label="故障现象", max_length=2000, widget=forms.Textarea)

    def __init__(self, *args, lab_id, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["equipment_id"].queryset = (
            Equipment.objects.filter(lab_id=lab_id, category__lab_id=lab_id)
            .exclude(status=Equipment.Status.ARCHIVED).order_by("name", "pk")
        )
