# M4 安全证据链与课堂演示

正式发布 SHA `2ee8d02b046a26c7cae873c3d11bb9f010035cce`。冻结版 Ubuntu 1637/1637（EV-23）；目标ECS首发91/91 HTTPS黑盒、10组自动化浏览器（EV-27/28）均通过。云端验收无成功新业务写入，新增业务演示须由A授权并在适当环境执行。以下现场观察项是预期，实际历史及冻结版证据分别标明。在隔离演示库使用演示账号及设备，涉及真实 MySQL 双连接的场景使用测试库。演示页、测试输出和源代码应保留相同基线标识，隐藏会话标识、账号凭证与私人正文。[安全追溯矩阵](security-traceability.md) · [证据索引](verification/evidence-index.md) · [测试报告逐项定位](test-report.md)

## 主案例　故障上报、安全停用及恢复约束

**推荐优先展示，现场难度中等。** 一次演示可以同时呈现设备健康、预约开放与实际占用三种独立状态，以及恢复开放前的授权约束。

**安全问题。** 当地成员发现设备异常时，需要快速暂停新预约。重复上报可能造成重复开放事件和通知；若将维修完成误作实际停止，恢复预约可能让下一位使用者接触仍在占用的设备。必要通知写入失败或提交结果无法确认时，页面须如实反映已知事实。

**追溯。** MU-12（故障）、MU-06（占用）、MU-11（结果一致）；T-15、T-18、T-14；SEC-REQ-23/10/21/24；ST-12/15，CT-05/12/25/26。SDD §3.2、4.2–4.3、6。D102 要求服务最终授权，D104 要求审计从可信上下文及真实业务事实生成，D99 区分提交结果和提交后异常。[SDD](SDD.md) · [M1 设计决策](threat/decisions.json)

**展示顺序。**

1. 在隔离库准备一台已开放预约、已有真实使用记录的演示设备。成员报告故障，展示同一设备变为疑似故障、暂停预约，实际占用仍保留；适用时出现使用异常，停止继续使用授权。
2. 再次报告同一开放故障，展示原报告和首次通知、审计保留。负责人确认故障后，核对实际取消的未执行预约及该次处置回执；已开始的使用保持占用。
3. 展示维修后仍然关闭预约，或使用测试断言演示仍有实际占用时合并维修并开放被拒绝。现场确认实际停止并登记结束后，负责人按正常流程开放预约。核对恢复历史仅记录实际发生的重开，取消预约及旧使用授权保持终态。
4. 用冻结版测试断言展示失败分支。必要通知写入失败时，验证首报、停约、异常、成功审计和通知共同回滚，原实际占用保留，设备可能仍显示正常且预约继续开放。必须由现场人员安全停用并隔离；提交结果未知时查询状态，不盲目重放。

**代码选段。** 首报与重复上报的分流在 `report_fault_in_transaction`，同一保存点内继续执行停约、适用异常、成功审计和通知。截取开头，以及随后 `mark_equipment_suspected_fault` 到 `notify_fault_recipients` 的调用链作讲解。[workflows/fault.py](../workflows/fault.py)

```python
    with business_savepoint():
        result = faults.report_fault(
            equipment_id=equipment_id, description=description, occurrence_stage=occurrence_stage,
            ctx=ctx, usage_id=usage_id, delegated_usage_id=delegated_usage_id,
        )
        if not result.created:
            return result
```

故障决策入口 `apply_fault_decision` 通过 `lab_operation` 获取经校验的操作上下文，重新检查当地负责人和故障对象。恢复时 `reopen_equipment_booking` 验证最新关闭事件、无开放故障、设备健康及实际停止，`_record_actual_reopening` 只为实际开放动作记录历史。以下是恢复门禁截取，位于设备及故障绑定校验之后。[workflows/fault_lifecycle.py](../workflows/fault_lifecycle.py) · [equipment/services.py](../equipment/services.py) · [fault/lifecycle.py](../fault/lifecycle.py)

```python
        _require_latest_fault(equipment, fault)
        _require_no_open_fault_reports(equipment)
        _require_no_active_fault(equipment)
        if equipment.status == Equipment.Status.ARCHIVED:
            raise StateConflict("已归档设备不得重新开放预约。")
        if equipment.status != Equipment.Status.AVAILABLE:
            raise StateConflict("设备健康状态恢复前不得开放预约。")
        _require_no_active_usage(equipment)
        if equipment.booking_open:
            return None
        equipment.booking_open = True
        equipment.save(update_fields=("booking_open",))
        return equipment.pk
```

| 对应测试 | 预期断言与证据边界 |
|---|---|
| FirstFaultWorkflowMySQLTests.test_first_report_closes_booking_and_repeat_preserves_all_first_writes；同类 test_failure_of_required_notice_rolls_back_entire_report。[测试文件](../workflows/test_fault_mysql.py) | 首报停约与必要事件原子提交，重复报告保留第一次事实；注入必要通知失败回滚业务写入。 |
| FirstReportResultsMySQLTests.test_before_use_report_keeps_approved_booking_without_starting。[测试文件](../fault/test_first_report_results_mysql.py) | 开始前发现故障的分支保留故障首报，保持待执行预约事实，没有正常使用记录；后续故障确认才处理取消。 |
| FaultRepairLifecycleMySQLTests.test_confirmed_safe_stop_is_required_to_reopen_after_repair；同类 test_separate_repair_and_reopening_preserve_each_operator。[测试文件](../fault/test_repair_lifecycle_mysql.py) | 未结束使用阻止恢复开放；分步维修与实际开放各自保留正确操作者。 |
| FaultReportServiceMySQLTests.test_two_connections_report_the_same_open_event。[测试文件](../fault/test_report_fault_mysql.py) | 双连接服务层仅生成一条开放故障；完整双入口竞争及全部首报通知、审计的组合缺少直接执行证据。 |

**已有执行证据。** EV-23 full.txt：L1456首报、L1455必要通知回滚、L530开始前异常、L549恢复门禁、L555分步恢复、L561双连接首报均为ok。H4 的 M4 §09 历史实库定向 157/157，包含前三行所列模块。当时记录MySQL环境值 REPEATABLE-READ；Django配置 READ COMMITTED，应用连接未独立实测。H5 的负责人流程走查另有实际浏览器证据。现场可展示已有观察和测试输出，现场引用已归档日志时注明执行版本与时间。应用记录实际停止确认，物理状态由现场人员核实。[PROGRESS](PROGRESS.md)

## 辅助案例　跨实验室对象级越权

**推荐作为简短对照，现场难度低。** 展示本实验室预约详情或使用入口，以及同一对象在不匹配实验室范围下的拒绝结果。

**安全问题。** 登录且在两个实验室都有成员关系的用户，仍可能尝试把实验室路径与另一实验室的预约混用。只检查登录状态或单独检查成员关系，会留下对象查询和故障写操作的越权风险。退出后保留的本人历史也只允许读取必要事实。

**追溯。** MU-03；T-03、T-13；SEC-REQ-04/05/15；ST-03/11，CT-27。SDD §3.3、4.1.1、5.2。D102 要求在服务侧保持最终授权，D105 对历史和私人数据最小化。该用例使用当前成员和对象的双重绑定，越权具体对象与缺失对象均隐藏为 404。[SDD](SDD.md) · [M1 设计决策](threat/decisions.json)

**代码选段。** `_start_scope` 先经 `require_lab_member` 确认当前当地成员，再在同一实验室、本人成员关系和预约主键下取对象。关键 POST 的正常流程还经过 `start_usage` 与 `lab_operation` 的锁内校验。[usage/views.py](../usage/views.py) · [org/permissions.py](../org/permissions.py) · [workflows/usage.py](../workflows/usage.py)

```python
def _start_scope(*, user_id, lab_id, reservation_id):
    member = require_lab_member(user_id, lab_id)
    if not 0 < reservation_id < 2**63:
        raise ResourceNotFound()
    reservation = _reservations_in_lab(lab_id).select_related("equipment").filter(
        pk=reservation_id, membership_id=member.pk,
    ).first()
    if reservation is None:
        raise ResourceNotFound()
    return {"lab": member.lab, "reservation": reservation, "membership": member}
```

| 对应测试 | 预期断言与证据边界 |
|---|---|
| StartUsagePagesMySQLTests.test_cross_lab_start_url_cannot_report_through_a_foreign_reservation。[测试文件](../usage/test_start_pages_mysql.py) | 同一用户在另一实验室有成员关系，范围与预约不匹配时读写均为 404，未增加故障报告或使用记录。 |
| LeaveWorkflowTests.test_rejoin_between_page_scope_and_rebooking_read_cannot_expose_a_live_link。[测试文件](../leave/test_workflows_mysql.py) | 退出并重入的新成员关系不能用旧历史恢复当前重新预约链接。 |

**展示及已有证据。** 准备合法归属下的入口作为对照，再展示隔离测试的 404 与记录数断言；不要在共享或生产站点操作。H4 的 M4 §09 定向回归包含使用入口测试模块；H3 的 #84 定向复验 109/109 包含请假及周视图用例。EV-23 full.txt L1315跨实验室对象归属、L632旧成员历史链接及L759跨账号通知均为ok；EV-27/28云端真实越权拒绝及授权对照已验证。聚合统计与所有角色、对象、会话组合仍缺专项证据。[PROGRESS](PROGRESS.md)

## 辅助案例　设备搜索 SQL 注入专项

**推荐优先作为辅助案例，现场难度低。** 使用课堂隧道已授权设备列表展示普通搜索、带引号和通配符样式字符的字面搜索、健康与预约开放复合筛选，再用非当地成员进行跨实验室访问反例与本人实验室正向对照。不需要任何成功业务写入。

**追溯。** UC-13 → MU-07 → SEC-REQ-12 → T-09 → SDD §4.1.2/5.3 → ST-07/S03 → SQLI-01～04 → EV-22/23。`equipment/views.py:equipment_list` 先调用 `_member`，以 Form 解析 q/category/status/booking，在 `equipment/selectors.py:list_equipment_in_lab` 限定范围，再执行 `Q(name__icontains=query) | Q(asset_code__icontains=query) | Q(model__icontains=query) | Q(location__icontains=query)`。Django ORM绑定参数，组合筛选取交集。

| 专项 | 冻结版证据（EV-23 full.txt） | 课堂证据 |
|---|---|---|
| SQLI-01 特殊字符字面匹配 | L414 ok | EV-27 SQLI-SPECIAL-LITERAL-200；EV-28截图03 |
| SQLI-02 绑定参数 | L413 ok | 黑盒不观察SQL参数，展示 `execute_wrapper` 测试断言即可 |
| SQLI-03 组合筛选精确交集 | L418–419 ok | EV-27 SQLI03-HEALTH-FILTER-ONE-ROW及排除反例；EV-28截图02 |
| SQLI-04 跨实验室拒绝及正向对照 | L420–421 ok | EV-27 SQLI04-CROSS-LAB-LIST/DETAIL-404；EV-28截图07/08 |

源代码与测试：[equipment/views.py](../equipment/views.py)、[equipment/test_discovery_mysql.py](../equipment/test_discovery_mysql.py)。历史C/B专项20/20、27/27及2/2各自执行版本见EV-21/22。结论限设备搜索入口，其他查询入口需独立专项。跨账号通知与跨实验室对象归属另见测试报告 S01a/b（EV-23 L759、L1315）；课堂证书有效期至2026-12-28 16:27:51（UTC+8）。

## 备用案例　并发预约及实际占用一致性

**推荐用测试输出与两张数据状态截图，现场难度较高。** 预约时段与实际占用分开观察。演示中若无法稳定同步两个连接，使用已归档历史结果及测试断言。

**安全问题。** 两个合法 Session 同时提交同设备相同时段，旧周视图可能都显示可预约；前序预约时间已结束时，设备也可能仍被实际占用。系统需要使一个时段只能有一个有效预约，同时把实际占用保留到确认停止。

**追溯。** MU-06；T-07、T-19；SEC-REQ-09/10；CT-01～04、CT-10、ST-16。SDD §3.2–3.3、4.2。D102 的服务事务前置条件和 D106 对公共写锁记录的保护，共同支撑锁内重验；MySQL 唯一约束落实持久化互斥。[SDD](SDD.md) · [M1 设计决策](threat/decisions.json)

**代码选段。** `workflows.reservation.submit_reservation` 在 `lab_operation` 中进入 `business_transaction`，由 `reservation.services.allocate_reservation_slots` 分配连续时段。以下摘录保留 `ReservationSlot` 约束和实际占用模型。[workflows/reservation.py](../workflows/reservation.py) · [common/transactions.py](../common/transactions.py) · [reservation/services.py](../reservation/services.py)

```python
class ReservationSlot(models.Model):
    reservation = models.ForeignKey(Reservation, on_delete=models.PROTECT, related_name="slots")
    equipment = models.ForeignKey("equipment.Equipment", on_delete=models.PROTECT)
    slot_start = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["equipment", "slot_start"], name="res_equipment_slot_uniq"),
        ]
```

实际使用由 `require_normal_usage_start` 校验占用，`start_usage_state` 记录后由 `finish_usage_state` 在确认实际停止时释放。设备实际占用的 OneToOne 约束独立于时段约束。[usage/services.py](../usage/services.py)

```python
class ActiveUsage(models.Model):
    """Actual occupation, held until the workflow confirms a safe stop."""

    equipment = models.OneToOneField("equipment.Equipment", on_delete=models.PROTECT)
    usage = models.OneToOneField(UsageRecord, on_delete=models.PROTECT)
```

| 对应测试 | 预期断言与证据边界 |
|---|---|
| ConcurrentAuditedReservationTests.test_conflicting_real_sessions_only_commit_one_booking_and_one_audit。[测试文件](../workflows/test_reservation_c13_parallel_mysql.py) | 两个独立 MySQL 连接及真实 Session，只有一条 APPROVED、两条半小时时段、一次成功审计；另一请求冲突并记录拒绝。 |
| UsageMySQLTests.test_same_equipment_occupation_is_unique_across_connections。[测试文件](../usage/test_usage_mysql.py) | 双连接针对同设备的实际占用记录只能保留一条，覆盖数据库约束。 |
| UsageLifecycleMySQLTests.test_prior_use_blocks_next_start_even_after_its_reservation_ends。[测试文件](../usage/test_usage_lifecycle_mysql.py) | 预约时间结束但前序仍占用时，下一次正常开始被拒绝。 |

**已有执行证据。** EV-23 full.txt L1631、L1339、L1324逐项ok。H4 的 C13 定向 18/18 与合成 NOTICE 回归 201/201 分别记录在当时基线上，扩展批次包含使用模块。数据库唯一性测试、顺序开始门禁及双连接预约测试分别验证不同性质。两条独立待审预约并发批准、两个开始使用 workflow 竞争与提前结束后的并发再预约缺少专项执行证据。[PROGRESS](PROGRESS.md)
