# 公共接口约定 v0.1-review

AI 辅助内部实现契约候选；D83–D92 与一致性修正。先由 A/B/C 核对后冻结；下列为 Python 类型/签名约定，不是现有代码。不要复制成无校验 stub。

## 1 通用规则

- `ID = int`，`datetime` 带时区，时间以服务端锁后值为准。输入仅业务允许字段；ID 不是权限。内部查询辅助不得直接暴露 HTTP。
- `RequestContext`：actor_id、session_key（敏感，repr=False）、request_id、source_ip；仅由受信请求入口构造。`OperationContext`：actor_id 或 SYSTEM、actor_role、scope、lab_id 或 None、now、request_id、event_key、source_ip；在锁内验证后产生，不接受客户端赋值。跨实验室平台操作按每个事件派生范围，系统事件不冒充原操作者。另设 `AnonymousAuditContext`：actor_id=None、actor_role=ANONYMOUS、scope=PLATFORM、lab_id=None、now、request_id、source_ip；由可信认证入口/服务构造，专用于未建立认证身份的失败或拒绝认证审计，不是 OperationContext，不授予业务操作权限。已查到候选账号也不能把未认证请求者标记为该账号；目标账号 ID 仅在确已服务端解析且审计白名单允许时记录，否则为 None。不得记录原始用户名输入、口令、哈希、Session 或请求正文。
- `BusinessError(code, safe_message)`，子类 AuthRequired、AccessDenied、ResourceNotFound、InvalidInput、StateConflict、ResourceConflict、ServiceUnavailable。状态映射见 SDD；无权具体对象先404。`require_` 返回校验后的对象或抛异常，`has_`/`is_` 返回 bool。所有内部读接口无状态变更；结果不一定可直接展示。
- 外层 workflow/单模块入口取得公共锁，锁 User 升序，重验 Session，获取当前时间，重验当前业务范围，处理到期，再执行内层保存点。底层写接口必须在已授权事务内调用，禁止自行 commit 或 reacquire 不合规的锁；失败日志在外层结束后写。所有批量 ID 必须来自已授权/锁内重新选出的范围。

## 2 common（A）

| 函数候选 | 返回 | 约束 |
|---|---|---|
| `business_transaction(*, lab_ids: Iterable[int]=())` | context manager | 最外层 atomic，获取 SystemWriteLock id=1；缺失拒绝；参数为未来优化预留，不承诺实际分锁 |
| `lock_users(*, user_ids: Iterable[int])` | `dict[int, User]` | 公共锁后升序锁定；认证单独流程可不取公共锁，但不得反向获取 |
| `prepare_operation_context(request_ctx, *, scope, lab_id=None, user_ids=())` | OperationContext | 由 workflow 协调 B 的认证及 A 的权限；先确定并锁全部必要账号；重验会话和当前状态；不可由客户端直接构造 |
| `system_context(*, now, scope, lab_id=None, event_key)` | OperationContext | 仅内部定时/到期事件，真实系统角色 |

共同枚举和 reason_code 由 owner 协调，不在多个模块复制；event_key 稳定且区分独立事件发生次数。

## 3 accounts（B）

`accounts/services.py` / `permissions.py` / `middleware.py`。

| 函数候选 | 返回 | 约束 |
|---|---|---|
| `require_authenticated(ctx: RequestContext)` | User | 当前账号/DB Session/版本/空闲有效 |
| `require_business_account(ctx)` | User | 前者 + BUSINESS |
| `require_platform_admin(ctx)` | User | 前者 + ADMIN |
| `revalidate_session(ctx, *, now: datetime)` | User | 关键写事务中已锁操作者；重新读当前 session、账号、版本及空闲，不依赖 request.user 缓存 |
| `authenticate_login(*, username, password, expected_type, request_ctx)` | 登录结果 | 账号行锁，5次10min、统一提示；锁定不延长；成功 Session 持久化/成功审计受控；失败计数独立可靠；未建立认证身份的失败使用 AnonymousAuditContext，未知账号无 User 行可锁/计数，仍做适用模拟哈希及统一响应 |
| `logout_current(ctx)` | None | User 锁协调关键业务；删除当前 Session；不可撤销其他设备 Session |
| `change_password(ctx, *, old_password, new_password)` | None | 统一校验、版本递增、所有旧会话失效；重新登录 |

禁用/恢复由 workflows/accounts.py 组织，禁用前保护最后有效 ADMIN 和禁止自禁用；不在认证服务内直接调用全局 workflow。

## 4 org（A）

| 函数候选 | 返回 | 约束 |
|---|---|---|
| `require_active_lab(lab_id: int)` | Lab | ACTIVE；先由调用者验证适用范围 |
| `require_lab_member(user_id: int, lab_id: int)` | LabMembership | BUSINESS，当前有效账号、实验室与成员关系 |
| `require_lab_leader(user_id, lab_id)` | LabMembership | 上述且 LEADER |
| `get_formal_leader_count(lab_id)` | int | ACTIVE 成员关系的 LEADER；不排除账号禁用/登录锁定 |
| `get_effective_leader_count(lab_id)` | int | 另要求账号/实验室有效；登录锁不影响 |
| `require_cross_approval(*, lab_id, reviewer_user_id, beneficiary_membership_id=None, requester_user_id=None, action)` | None | 具体 action allowlist；对本人预约/请假/资格判断受益人，策略判断申请人；多正式负责人需要另一有效负责人；单正式且有效仅适用规定免审批 |

正常退出/移除前查 C 实际占用；角色变化、实验室解散与重新加入走协调层，历史查询专用 selector，ADMIN 不能建立成员关系。

## 5 equipment / qualification（B）

| 函数候选 | 返回 | 约束 |
|---|---|---|
| `get_equipment_in_lab(lab_id, equipment_id)` | Equipment | scoped 读取；调用者须已经验证该 lab 授权 |
| `require_booking_open(equipment_id)` | Equipment | 实验室 ACTIVE、设备 AVAILABLE、booking_open=True；不等于当前无实际占用 |
| `get_equipment_policy(equipment_id)` | PolicySnapshot | lab_id、category_id、requires_qualification、approval_mode、policy_version（设备/类别）、training_version；当前读取、不可用于陈旧授权 |
| `require_qualification_for_interval(*, membership_id, equipment_id, start_at, end_at, now)` | None | 同 lab、当前有效成员、资格覆盖完整原预约区间且当前有效、培训版本匹配；不要求资格时仍须其他校验 |
| `is_qualification_requirement_satisfied(*, membership_id, equipment_id, now)` | bool | 当前时刻是否满足资格要求；无要求可 true，失效不恢复；旧名 has_current_qualification 不再作为公共名 |

开始使用必须校验完整预约区间及当前资格；实际继续使用的动态检查按当前要求和真实时间，已经终止不恢复。策略申请须校验申请人与审批人的当前权限及所有相关版本，不因重新获得权限复活。重新授予允许缩短，锁内重新评估未执行预约和当前使用。

## 6 leave / notice（A）

| 函数候选 | 返回 | 约束 |
|---|---|---|
| `has_approved_leave_conflict(*, membership_id, start_at, end_at, now)` | bool | 同成员同 lab；APPROVED 且适用有效区间与目标重叠，包含未来批准；PENDING 不限制 |
| `create_notification(*, recipient_id, event_type, event_key, data, ctx, target_type=None, target_id=None)` | Notification | 事件模板及字段 allowlist；唯一 recipient+event_key；不泄露私人正文；同一事务 |
| `create_notifications(*, recipient_ids, event_type, event_key, data, ctx, target_type=None, target_id=None)` | list[Notification] | 去重接收人；接收人及内容范围由调用者与 NOTICE 双方验证 |
| `publish_system_announcement(*, lab_id, event_type, event_key, data, ctx)` | Announcement | 仅内部合法事件；唯一键；初始 Revision；禁止手动编辑 |
| `get_unread_count(user_id)` | int | 内部查询，页面从当前认证用户推导 ID |

提前结束请假保留原始时间和实际有效截止，未执行旧预约不恢复；请假审批 workflow 使用 C 实际使用冲突检查及预约取消服务。

## 7 reservation / usage / fault（C）

| 函数候选 | 返回 | 约束 |
|---|---|---|
| `has_reservation_conflict(*, equipment_id, start_at, end_at)` | bool | 有效 slot 冲突；须先处理相关到期，读路径仅按有效事实判断，不以实际占用替代预约区间 |
| `allocate_reservation_slots(reservation_id, *, ctx)` | list[ReservationSlot] | 已授权 APPROVED 状态，同 txn 全部占用创建，DB unique 防重叠 |
| `release_reservation_slots(reservation_id, *, from_at=None, ctx)` | int | 未执行取消/过期全部释放；提前结束仅 ceil30 及之后、原 end 之前 |
| `cancel_unstarted_reservations(*, reservation_ids, reason_code, ctx)` | list[int] | 仅锁内已验证范围 PENDING/APPROVED；先处理真实到期，原子转换、释放、通知和审计；终态幂等不变，IN_USE 不取消 |
| `expire_reservations(*, now, reservation_ids, ctx)` | list[int] | SYSTEM；待审 start、已批准 start+15min；去重且释放 |
| `get_active_usage(equipment_id)` | UsageRecord or None | 内部读取，不授权页面访问 |
| `has_active_usage_in_lab(lab_id)` | bool | 判断实验室解散前置条件 |
| `has_active_usage_for_member(membership_id)` | bool | 判断成员正常退出/移除前置条件 |
| `has_usage_leave_conflict(*, membership_id, start_at, end_at, now)` | bool | 同成员同 lab 的未结束实际使用，预约区间重叠或存在未结束超时使用 |
| `mark_usage_anomaly(*, usage_id, anomaly_type, occurred_at, ctx)` | UsageAnomaly | (usage,type) 唯一；首次终止授权时间/原因不可复活；通知/审计；不得释放 ActiveUsage |
| `finish_usage(*, usage_id, condition, remark, reason, ctx)` | UsageRecord | 本人有效身份或当地负责人、确认实际安全停止；处理此前到期/超时；释放实际与完整剩余 slot；发现故障由 workflow 协调 |
| `get_open_fault(equipment_id)` | FaultReport or None | 通过 ActiveFault，内部范围查询 |
| `report_fault(*, equipment_id, description, occurrence_stage, usage_id=None, ctx)` | FaultReport | 有效当地成员（或合法代结束流程），锁内校验有效实验室、设备同 lab 且非 ARCHIVED；不要求资格、有效预约、开始窗口、无请假冲突或空闲；可选 usage_id 必须由服务端核实关联及授权，不允许借此读他人记录；同设备开放事件唯一；重复提示、原报告不覆盖；首次停用并标异常，通知与审计同事务 |
| `close_fault_for_archiving(*, equipment_id, reason, ctx)` | None | 有权归档且无未结束实际使用；报废非修复 |
| `close_fault_for_lab_dissolution(*, equipment_id, ctx)` | None | 已授权解散协调；关闭为 LAB_CLOSED，设备不开放 |

`report_fault` 可由开始/结束使用 workflow 调用。开始入口先重验当前会话、成员、本人预约与设备范围，处理相关到期事实，再根据是否发现故障分支：发现故障按 report_fault 的独立授权条件处理；正常开始才校验 APPROVED、窗口、资格、请假、健康、开放、实际占用。普通报告入口无需预约。归档或无权目标拒绝报告；报告成功或已有开放事件均不创建使用记录，不得作为一般开始失败抛异常导致报告回滚。重复报告不新增成功上报通知。结束发现新故障时先按报告和实际停止事实协调，确认结束后仍不得自动恢复预约开放。

## 8 audit（B）

`record_event(*, ctx, action, target_type, target_id, result, reason_code=None, before_data=None, after_data=None) -> AuditLog`。event_id 服务端生成，ctx 提供真实角色/时间/范围/IP/request_id；ctx 为已验证 OperationContext 或仅限未认证登录失败/拒绝的 AnonymousAuditContext。匿名上下文固定 actor=None、ANONYMOUS、PLATFORM、lab=None，不允许 SUCCESS 或业务写入；候选账号仅能作为受控 target，不作为 actor。每种 action 的 before/after/detail 允许列表，禁止密码、哈希、Session、Token、凭证、私人正文。成功事件同事务；失败外层回滚后独立尽力写入，不递归。读取范围按当前账号/成员授权。

## 9 workflows 与实现顺序

按触发业务 org/accounts/equipment/qualification/reservation/usage/fault/leave/maintenance 拆文件。底层 service 不反向调用 workflow。典型 approve_leave：锁→重验→到期→savepoint→检查审批/实际使用冲突→选出重叠未执行预约→批准→C取消→通知/审计→提交；失败回滚保存点并保留独立到期事实。禁用、退出、解散、策略、资格、故障同理；明确操作权限、影响范围及通知接收人。

先 common/User/配置与首批迁移，后 A 成员和 B 认证审计及 C 占用公共能力，再走 M2 闭环、M3 完整联动。测试替身只在测试使用，集成必须真实 MySQL/真实模块。候选签名中的具体枚举、DTO、异常代码与事件模板由 owner 评审统一；不得假定已有实现。
