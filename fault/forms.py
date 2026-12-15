from django import forms

from equipment.models import Equipment

from .models import FaultReport


class EquipmentChoice(forms.ModelChoiceField):
    def label_from_instance(self, equipment):
        return f"{equipment.name}（{equipment.asset_code}）"


class FaultReportForm(forms.Form):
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

    def clean(self):
        cleaned = super().clean()
        if set(self.data) - self.fields.keys() - {"csrfmiddlewaretoken"}:
            raise forms.ValidationError("提交中包含不允许的字段。")
        return cleaned
