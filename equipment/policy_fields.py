from .models import EquipmentPolicyRequest


Kind = EquipmentPolicyRequest.Kind

# These are the editable fields of each target, not fields supplied by the browser.
CATEGORY_POLICIES = {
    "approval_mode": Kind.CHANGE_APPROVAL_MODE,
    "requires_qualification": Kind.CHANGE_QUALIFICATION,
    "training_requirement": Kind.CHANGE_TRAINING,
}
EQUIPMENT_POLICIES = {
    "category_id": Kind.CHANGE_EQUIPMENT_CATEGORY,
    "model": Kind.CHANGE_EQUIPMENT_MODEL,
}
FIELD_FOR_KIND = {kind: field for field, kind in (CATEGORY_POLICIES | EQUIPMENT_POLICIES).items()}
FIELD_LABELS = {
    "approval_mode": "预约审批方式", "requires_qualification": "资格要求", "training_requirement": "培训要求",
    "category_id": "所属类别", "model": "设备型号",
}
APPROVAL_CHOICES = (("AUTO", "自动审批"), ("MANUAL", "人工审批"))
QUALIFICATION_CHOICES = (("true", "要求资格"), ("false", "无需资格"))


def policy_value_label(field, value):
    if field == "approval_mode":
        return dict(APPROVAL_CHOICES).get(value, "暂无法确认")
    if field == "requires_qualification":
        if type(value) is not bool:
            return "暂无法确认"
        return "要求资格" if value else "无需资格"
    if field == "category_id":
        return f"类别 #{value}" if type(value) is int else "暂无法确认"
    return value or "未填写"
