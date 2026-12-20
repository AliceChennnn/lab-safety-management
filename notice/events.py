from dataclasses import dataclass
from enum import Enum, auto
from types import MappingProxyType

from common.enums import Scope
from equipment.models import EquipmentPolicyRequest
from org.models import LabRequestStatus


class RecipientKind(Enum):
    PLATFORM_ADMIN = auto()
    LAB_LEADER = auto()
    LAB_MEMBER = auto()
    SUBJECT = auto()


@dataclass(frozen=True, slots=True)
class Event:
    recipient_kind: RecipientKind
    target_type: str
    title: str
    content: str
    scope: Scope = Scope.LAB
    request_status: LabRequestStatus | EquipmentPolicyRequest.Status | None = None


# All A4 templates have an empty data allowlist and require the listed target ID.
EVENTS = MappingProxyType({
    "ACCOUNT_DISABLED": Event(
        RecipientKind.SUBJECT, "USER", "账号已禁用", "你的账号已被禁用。", scope=Scope.PLATFORM,
    ),
    "ACCOUNT_RESTORED": Event(
        RecipientKind.SUBJECT, "USER", "账号已恢复", "你的账号已恢复使用。", scope=Scope.PLATFORM,
    ),
    "LAB_CREATION_SUBMITTED": Event(
        RecipientKind.PLATFORM_ADMIN, "LAB_CREATION_REQUEST",
        "实验室创建申请待审", "有一项实验室创建申请等待审核。",
        scope=Scope.PLATFORM, request_status=LabRequestStatus.PENDING,
    ),
    "LAB_CREATION_APPROVED": Event(
        RecipientKind.SUBJECT, "LAB_CREATION_REQUEST",
        "实验室创建申请已批准", "你的创建申请已批准，实验室已创建。",
        request_status=LabRequestStatus.APPROVED,
    ),
    "LAB_CREATION_REJECTED": Event(
        RecipientKind.SUBJECT, "LAB_CREATION_REQUEST",
        "实验室创建申请已拒绝", "你的实验室创建申请未获批准。",
        scope=Scope.PLATFORM, request_status=LabRequestStatus.REJECTED,
    ),
    "LAB_JOIN_SUBMITTED": Event(
        RecipientKind.LAB_LEADER, "LAB_JOIN_REQUEST",
        "实验室加入申请待审", "有一项实验室加入申请等待审核。",
        request_status=LabRequestStatus.PENDING,
    ),
    "LAB_JOIN_APPROVED": Event(
        RecipientKind.SUBJECT, "LAB_JOIN_REQUEST",
        "实验室加入申请已批准", "你的实验室加入申请已批准。",
        request_status=LabRequestStatus.APPROVED,
    ),
    "LAB_JOIN_INVALIDATED": Event(
        RecipientKind.SUBJECT, "LAB_JOIN_REQUEST",
        "加入申请已失效", "因实验室解散，你的加入申请已失效。",
        request_status=LabRequestStatus.INVALIDATED,
    ),
    "LAB_JOIN_REJECTED": Event(
        RecipientKind.SUBJECT, "LAB_JOIN_REQUEST",
        "实验室加入申请已拒绝", "你的实验室加入申请未获批准。",
        request_status=LabRequestStatus.REJECTED,
    ),
    "EQUIPMENT_POLICY_SUBMITTED": Event(
        RecipientKind.LAB_LEADER, "EQUIPMENT_POLICY_REQUEST",
        "设备策略申请待审", "有一项设备策略申请等待审核。",
        request_status=EquipmentPolicyRequest.Status.PENDING,
    ),
    "EQUIPMENT_POLICY_APPROVED": Event(
        RecipientKind.SUBJECT, "EQUIPMENT_POLICY_REQUEST",
        "设备策略申请已批准", "你的设备策略申请已批准。",
        request_status=EquipmentPolicyRequest.Status.APPROVED,
    ),
    "EQUIPMENT_POLICY_REJECTED": Event(
        RecipientKind.SUBJECT, "EQUIPMENT_POLICY_REQUEST",
        "设备策略申请已拒绝", "你的设备策略申请未获批准。",
        request_status=EquipmentPolicyRequest.Status.REJECTED,
    ),
    "EQUIPMENT_POLICY_INVALIDATED": Event(
        RecipientKind.SUBJECT, "EQUIPMENT_POLICY_REQUEST",
        "设备策略申请已失效", "你的设备策略申请已失效。",
        request_status=EquipmentPolicyRequest.Status.INVALIDATED,
    ),
    "QUALIFICATION_SUBMITTED": Event(
        RecipientKind.LAB_LEADER, "QUALIFICATION_REQUEST",
        "资格申请待审", "有一项资格申请等待审核。",
    ),
    "QUALIFICATION_APPROVED": Event(
        RecipientKind.SUBJECT, "QUALIFICATION_REQUEST",
        "资格申请已批准", "你的资格申请已批准。",
    ),
    "QUALIFICATION_REJECTED": Event(
        RecipientKind.SUBJECT, "QUALIFICATION_REQUEST",
        "资格申请已拒绝", "你的资格申请未获批准。",
    ),
    "QUALIFICATION_REQUEST_INVALIDATED": Event(
        RecipientKind.SUBJECT, "QUALIFICATION_REQUEST",
        "资格申请已失效", "你的一项设备使用资格申请已失效。",
    ),
    "QUALIFICATION_GRANTED": Event(
        RecipientKind.LAB_MEMBER, "QUALIFICATION",
        "已获授资格", "你已获得一项设备使用资格。",
    ),
    "QUALIFICATION_REVOKED": Event(
        RecipientKind.SUBJECT, "QUALIFICATION",
        "资格已撤销", "你的一项设备使用资格已撤销。",
    ),
    "QUALIFICATION_EXPIRED": Event(
        RecipientKind.SUBJECT, "QUALIFICATION",
        "资格已到期", "你的一项设备使用资格已到期。",
    ),
    "QUALIFICATION_EXPIRING_WEEK": Event(
        RecipientKind.SUBJECT, "QUALIFICATION",
        "设备资格到期提醒", "你的一项设备资格临近有效期，请查看截止时间并安排后续使用。",
    ),
    "QUALIFICATION_EXPIRING_DAY": Event(
        RecipientKind.SUBJECT, "QUALIFICATION",
        "设备资格即将到期", "请核对这项设备资格的截止时间，以及接下来的预约是否仍有资格覆盖。",
    ),
    "QUALIFICATION_INVALIDATED": Event(
        RecipientKind.SUBJECT, "QUALIFICATION",
        "资格已失效", "你的一项设备使用资格已失效。",
    ),
    "MANUAL_RESERVATION_SUBMITTED": Event(
        RecipientKind.LAB_LEADER, "RESERVATION",
        "预约申请待审", "有一项人工预约申请等待审核。",
    ),
    "MANUAL_RESERVATION_APPROVED": Event(
        RecipientKind.SUBJECT, "RESERVATION",
        "预约申请已批准", "你的人工预约申请已批准。",
    ),
    "MANUAL_RESERVATION_REJECTED": Event(
        RecipientKind.SUBJECT, "RESERVATION",
        "预约申请已拒绝", "你的人工预约申请未获批准。",
    ),
    "RESERVATION_CANCELLED": Event(
        RecipientKind.SUBJECT, "RESERVATION",
        "预约已取消", "你的一项预约因业务条件变化已取消。",
    ),
    "RESERVATION_CANCELLED_BY_FAULT": Event(
        RecipientKind.SUBJECT, "RESERVATION",
        "预约因设备故障取消", "设备已确认故障，你的相关预约已取消。",
    ),
    "RESERVATION_EXPIRED": Event(
        RecipientKind.SUBJECT, "RESERVATION",
        "预约已过期", "你的一项预约已过期。",
    ),
    "RESERVATION_STARTING_SOON": Event(
        RecipientKind.SUBJECT, "RESERVATION",
        "预约即将开始", "请查看预约的开始时间和地点，到场后先检查设备状态。",
    ),
    "LEAVE_SUBMITTED": Event(
        RecipientKind.LAB_LEADER, "LEAVE_REQUEST",
        "请假申请待审", "有一项请假申请等待审核。",
    ),
    "LEAVE_APPROVED": Event(
        RecipientKind.SUBJECT, "LEAVE_REQUEST",
        "请假申请已批准", "你的请假申请已批准。",
    ),
    "LEAVE_REJECTED": Event(
        RecipientKind.SUBJECT, "LEAVE_REQUEST",
        "请假申请已拒绝", "你的请假申请未获批准。",
    ),
    "LEAVE_EXPIRED": Event(
        RecipientKind.SUBJECT, "LEAVE_REQUEST",
        "请假申请已过期", "你的一项请假申请已过期。",
    ),
    "LAB_LEADER_APPOINTED": Event(
        RecipientKind.SUBJECT, "LAB_MEMBERSHIP", "负责人任命", "你已被任命为实验室负责人。",
    ),
    "LAB_LEADER_REMOVED": Event(
        RecipientKind.SUBJECT, "LAB_MEMBERSHIP", "负责人免职", "你已被免去实验室负责人职务，成员身份保留。",
    ),
    "LAB_DISSOLVED": Event(
        RecipientKind.SUBJECT, "LAB", "实验室已解散", "你所在的一个实验室已解散，相关成员关系已结束。",
    ),
    "MEMBER_REMOVED": Event(
        RecipientKind.SUBJECT, "LAB_MEMBERSHIP",
        "实验室成员关系已结束", "你已被移出一个实验室。",
    ),
    "LEAVE_ENDED_EARLY": Event(
        RecipientKind.LAB_LEADER, "LEAVE_REQUEST",
        "请假已提前结束", "本实验室一项已批准请假已提前结束。",
    ),
    "LEAVE_TERMINATED": Event(
        RecipientKind.SUBJECT, "LEAVE_REQUEST",
        "请假已终止", "因成员关系结束或实验室解散，你的一项请假已终止。",
    ),
    "LEAVE_CANCELLED_BY_DISABLE": Event(
        RecipientKind.SUBJECT, "LEAVE_REQUEST",
        "待审请假已取消", "因账号禁用，你的一项待审请假已取消。",
    ),
    "FAULT_SUSPECTED": Event(
        RecipientKind.LAB_LEADER, "FAULT_REPORT",
        "设备疑似故障", "有一项设备疑似故障报告待处理。",
    ),
    "FAULT_DISMISSED": Event(
        RecipientKind.SUBJECT, "FAULT_REPORT",
        "故障报告已处理", "与你相关的一项故障报告已确认未发现故障。",
    ),
    "USAGE_ANOMALY_USER": Event(
        RecipientKind.SUBJECT, "USAGE_RECORD",
        "设备使用异常",
        "你的继续使用授权已终止。请按安全流程停止使用，确认实际安全停止后，由有权人员完成结束登记。",
    ),
    "USAGE_ENDING_SOON": Event(
        RecipientKind.SUBJECT, "USAGE_RECORD",
        "即将到达预约结束时间", "请安排安全停止设备，实际停止后再登记结束使用。",
    ),
    "USAGE_ANOMALY_LEADER": Event(
        RecipientKind.LAB_LEADER, "USAGE_RECORD",
        "设备使用异常待处理",
        "有一项设备使用异常，请协调安全停止。确认实际安全停止后，由有权人员完成结束登记。",
    ),
})
