from .services import FaultReportResult


DUPLICATE_REPORT_MESSAGE = (
    "设备已有未关闭的故障报告，本次沿用原记录。"
    "本次未追加或发送新的故障描述，也未向负责人发送新的故障通知。"
)
FAULT_ESCALATION_HINT = "如果现场情况有变化，请当面告知值守人员，或按实验室公布的联系方式直接联系负责人。"


def first_report_facts(result: FaultReportResult, *, usage_finished=False) -> list[str]:
    """Expose only the effects of this submission, without another member's report details."""
    if not result.created:
        facts = [DUPLICATE_REPORT_MESSAGE, FAULT_ESCALATION_HINT]
    elif result.effects is None:
        facts = ["故障报告已登记。"]
    else:
        effects = result.effects
        facts = [
            ("设备已标记为疑似故障，已暂停接受新预约。" if effects.booking_was_open else
             "设备已标记为疑似故障，预约入口此前已关闭。"),
            "首报不会取消已有预约，负责人确认故障时再处理未执行预约。",
            "已记录故障首报审计。",
        ]
        if effects.had_active_usage:
            if effects.anomaly_created:
                facts.append("本次新增设备故障使用异常，已写入异常审计。")
            else:
                facts.append("该次使用已有设备故障异常记录。")
            facts.append("继续使用授权已终止。")
            if not usage_finished:
                facts.append("实际占用仍保留，请由使用者或实验室负责人在现场确认安全停止后登记结束。")
        else:
            facts.append("首报时未查到实际占用标记。")
        if effects.leader_notice_written:
            facts.append("已写入实验室负责人的首报站内通知。")
        else:
            facts.append("当前没有可接收首报通知的有效负责人，请按现场规程联系值守人员。")
        if effects.anomaly_notice_written:
            facts.append("已写入使用异常站内通知。")
    if usage_finished:
        facts.append("已登记设备实际安全停止，该次使用已结束，实际占用已释放。")
    return facts
