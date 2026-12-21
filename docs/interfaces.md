# 公共接口工程协作与历史记录（v0.1-review）

保留 D83–D92 及协作期间的接口约定、候选签名和当时评审状态，供工程追溯。正式发布接口摘要见 [SDD §4.1.2](SDD.md#412-关键接口摘要)，实际契约以冻结代码 `2ee8d02b046a26c7cae873c3d11bb9f010035cce` 的 URL、View、Form、Workflow、Service 和测试为准。历史条目不作为正式交付接口规范。

## 1 通用规则

- `ID = int`，`datetime` 带时区，时间以服务端锁后值为准。输入仅业务允许字段；ID 不是权限。内部查询辅助不得直接暴露 HTTP。
- `RequestContext`：actor_id、session_key（敏感，repr=False）、request_id、source_ip；仅由受信请求入口构造。`OperationContext`：actor_id 或 SYSTEM、actor_role、scope、lab_id 或 None、now、request_id、event_key、source_ip；在锁内验证后产生，不接受客户端赋值。跨实验室平台操作按每个事件派生范围，系统事件不冒充原操作者。另设 `AnonymousAuditContext`：actor_id=None、actor_role=ANONYMOUS、scope=PLATFORM、lab_id=None、now、request_id、source_ip；由可信认证入口/服务构造，专用于未建立认证身份的失败或拒绝认证审计，不是 OperationContext，不授予业务操作权限。已查到候选账号也不能把未认证请求者标记为该账号；目标账号 ID 仅在确已服务端解析且审计白名单允许时记录，否则为 None。不得记录原始用户名输入、口令、哈希、Session 或请求正文。
- `BusinessError(code, safe_message)`，子类 AuthRequired、AccessDenied、ResourceNotFound、InvalidInput、StateConflict、ResourceConflict、ServiceUnavailable。状态映射见 SDD；无权具体对象先404。`require_` 返回校验后的对象或抛异常，`has_`/`is_` 返回 bool。所有内部读接口无状态变更；结果不一定可直接展示。
- 入口先检查请求格式、CSRF、初步身份与对象范围。关键写入在外层事务中依次获取公共锁、必要 User 行锁（含操作者，按主键升序）和必要 Session 等记录锁，再取得服务端当前时间。依次重验当前 Session、账号、业务范围。若仍有锁等待或可能跨过安全截止时间，在决定前重新取时并重验相关条件。空闲超时、审批期限及开始窗口均使用锁后时间。
- 身份或范围拒绝时，不处理该范围的到期事实。验证通过后，先以 SYSTEM 处理授权范围内的到期事实、审计和必要通知，再建立内层保存点执行业务。批量 ID 仅取自锁内已授权范围。底层写服务只使用调用者的事务。
- 预期业务拒绝须退出内层 atomic，使本次修改回滚，再在保存点外捕获。外层健康时提交独立到期事实。例如审批请求等锁期间到达开始时间，先记 EXPIRED 及其通知、审计，再拒绝审批。保存点外仅捕获约定的业务拒绝。ServiceUnavailable、数据库、成功审计或必要通知写入异常须向外传播，禁止在损坏的事务中继续查询或提交。业务事务结束后才独立尽力记录已证实的拒绝或失败。

## 2 common（A）

### M4 A-3 工作台（#79 集成）

沿用 `accounts:home` 的 GET / HEAD 和 `read_session`。以下为 `common.workbench` 的页面内部查询，身份取自认证会话。业务账号仅接受单个与本人有效实验室匹配的规范 `lab_id` 作为当地上下文。选择失效时仍可看本人全局事务。管理员忽略实验室选择。查询失败沿用原错误处理，不回填零。

| 首页内容 | 复用接口及范围 | A 增量与跳转 |
| --- | --- | --- |
| 近期预约 | `list_my_labs(user_id=…)` 的当前关系主键、`visible_reservations(rows, now=…)` | 设备和类别同实验室、无使用记录。开始早于 now + 14 天，待审到开始时失效，已批准到宽限期末失效。按开始时间、主键升序取 5 条，`?recent=1&page=…` 按同条件每页 20 条，跳各自 `reservation:my_detail` |
| 有效资格、到期、提醒 | `current_qualification_rows(now=…)` 与本人当前关系，`REMINDER_RULES` 的 7 天窗口。未读数取 `read_session`，提醒取 `list_my_notifications` | 仅展示本人未读提醒的最近 3 个标题，进入 `notice:notification_detail` 后重验目标。资格进度专页待 B |
| 本人待审 | `list_my_creation_requests`、`list_my_join_requests`、`pending_leaves`、预约可见状态 | 创建、加入、请假、预约、本人资格和本人作为当地负责人提交的设备策略分开计数。待审总数不受近期预约窗口限制 |
| 当前实验室 | `selected_lab`、`recent_announcements`、`require_lab_leader` | 已发布公告取最近 3 条，负责人通过当地重验后才查管理区 |
| 待我审批 | `pending_join_count`、`list_qualification_requests_in_lab`、`visible_reservations`、`list_policy_requests_in_lab`、`pending_reviews` | 链接五个原列表，只数待审子集。交叉审批排除本人，资格按有效受益关系、培训版本及申请期限筛选，策略发起人须仍是有效负责人。审批操作仍由各模块复核 |
| 设备、故障、使用 | `booking_open_equipment_in_lab`、`confirmed_actual_occupation_count_in_lab`（见 §7）、`local_fault_reports`、`my_current_usage_rows`、`lab_usage_monitor_rows` | 开放设备指标链接到同实验室已开放设备筛选。实际占用独立计数，授权终止后仍占用；证据矛盾或指标读取失败显示“暂无法确认”。设备按健康状态另计，待处理故障取 `OPEN_STATUSES`，使用异常按 `needs_attention` 去重，超时为子集。 |
| 平台治理 | `pending_creation_count`、`active_lab_counts`、`require_platform_admin`、`list_platform_audit_logs`、`record_query_access` | ACTIVE 实验室用有效负责人相关子查询，账号只数启用 BUSINESS。最近 5 条审计只传时间、动作、结果，按摘要实际展示数留痕，沿用 §8 的审计写入边界 |

### 事务接口

| 函数候选 | 返回 | 约束 |
|---|---|---|
| `observed_outer_transaction(*, request_id: str \| None = None)` | context manager，yield `TransactionReceipt` | 同步 Django/MySQL 默认库。要求 autocommit 开启，独占最外层 `atomic(durable=True)`，从进入检查到退出回调均拒绝两个受管入口重入。不查询或取得 `SystemWriteLock`，由调用方取得自身需要的行锁。 |
| `business_transaction(*, lab_ids: Iterable[int] = (), request_id: str \| None = None)` | context manager，yield `TransactionReceipt` | 包装共享入口，在事务内获取 `SystemWriteLock(pk=1)`。锁记录缺失时抛出 `ServiceUnavailable`，不自动补种。`lab_ids` 为未来优化预留。 |
| `lock_users(*, user_ids: Iterable[int])` | `dict[int, User]` | 仅限持有当前连接全局业务锁的事务，按 User 主键升序加锁。 |
| `business_savepoint()` | context manager | 仅限持有当前连接全局业务锁的事务。预期业务拒绝须先退出保存点、完成回滚，再由外层捕获。 |
| `workflows.org_context.prepare_operation_context` | context manager，yield `PreparedOperation` | A6.2/A7.2 内部实现见第 4 节。操作类型决定角色、目标和所需的账号集合。 |
| `system_context(*, now, scope, lab_id=None, event_key)` | OperationContext | 仅内部定时/到期事件，真实系统角色 |

业务权限在全局锁取得后授予，在外层 `atomic` 退出前撤销。独立 AUTH 事务使用共享入口，按 User → Session 的顺序取锁，不能调用 `lock_users` 或 `business_savepoint`。回调中新开的普通事务也不能取得原事务的业务权限。必要业务写入、成功审计和必要通知须在事务体内完成。提交后回调及其异常不得携带可能被 Django 记录的敏感数据。

两个入口在事务体和 `on_commit` 回调期间的 `receipt.outcome` 均为 `None`，退出时才发布最终值。进入失败时，调用方可能未取得回执。结果仅描述本次数据库事务，不存入业务状态字段。

| 结果 | 判定与响应 |
|---|---|
| `COMMITTED` | 原事务的 `commit()` 正常返回。按实际业务结果响应，包括用户操作被拒绝而独立到期事件提交的情形。提交确认后，恢复 autocommit 传播的普通异常，或传播出 Django 的普通回调异常，包装为 `PostCommitError`。若 `on_commit(robust=True)` 的普通回调异常由 Django 捕获，外层可正常返回 `COMMITTED`。提交后的 `KeyboardInterrupt`、`SystemExit` 原样传播。 |
| `ROLLED_BACK` | 确认未提交或已整体回滚。保留原有业务拒绝及数据库异常传播规则。rollback-only 即使未抛出事务体异常也会报告失败。到期事实可由后续调度或合法写请求重新处理。 |
| `UNKNOWN` | 已尝试提交但无法确认结果。丢弃该连接并抛出 `CommitOutcomeUnknown`。HTTP 返回 503 / `COMMIT_OUTCOME_UNKNOWN`，提示“操作结果暂时无法确认，请先查询当前状态，不要重复提交”。不得自动重放请求。 |

结果未知时，安全 Application Log 尽力记录该错误码和通过格式校验的服务端 `request_id`。日志处理器的普通异常不改变结果，`KeyboardInterrupt` 等控制流异常仍传播。禁止写入凭据或虚构业务成功、失败或回滚审计。具备核实条件时，先通过新连接按当前权限查询，用已有业务记录、稳定事件标识或成功审计唯一关联原操作。未命中、无权读取或关联不唯一时保持 UNKNOWN。重验条件通过也不能证明先前未提交。

AUTH 薄层由 B 接入，只有确认本次未提交的基础设施故障才映射为 `ServiceUnavailable`。薄层须透传 `CommitOutcomeUnknown` 和 `PostCommitError`，保留重入等事务管理错误的独立语义。

退出观察绑定本次外层事务的原始物理连接，方法在 Django 可能重连或进入回调前恢复。重连后 `connection_created` 中的独立提交不会改变原回执。预检初始化失败时丢弃该连接，保留原异常。升级 Django 时须核对 `atomic` 退出、autocommit 恢复、连接信号和回调顺序，并复跑相应回归。

共同枚举和 reason_code 由 owner 协调，不在多个模块复制；event_key 稳定且区分独立事件发生次数。

## 3 accounts（B）

`accounts/services.py` / `permissions.py` / `middleware.py`。

| 函数候选 | 返回 | 约束 |
|---|---|---|
| `require_authenticated(ctx: RequestContext)` | User | 当前账号/DB Session/版本/空闲有效 |
| `require_business_account(ctx)` | User | 前者 + BUSINESS |
| `require_platform_admin(ctx)` | User | 前者 + ADMIN |
| `accounts.permissions.lock_session(ctx: RequestContext)` | None | 在调用方事务内，取得必要 User 行锁后，锁定当前 Session 行并确认归属。缺失或归属不符抛出 `AuthRequired`。 |
| `revalidate_session(ctx, *, now: datetime)` | User | 必要 User、Session 等记录已锁定，now 取自锁后；重新读当前 session、账号、版本及空闲，不依赖 request.user 缓存 |
| `accounts.services.refresh_session(ctx: RequestContext)` | User | 无外层事务的前台交互显式调用。内部按 User → Session 加锁，锁后取时并重验、更新活动时间。 |
| `accounts.services.refresh_locked_session(ctx: RequestContext, *, now: datetime)` | User | 已持必要 User 和 Session 行锁的前台业务流程调用。now 由调用方锁后取值，重验有效性后仅更新现有 Session，随调用方一起提交。 |
| `authenticate_login(*, username, password, expected_type, request_ctx)` | 登录结果 | 账号行锁，5次10min、统一提示；锁定不延长；新 Session 与成功审计确认提交后才返回登录成功及新认证 Cookie。提交结果未知时禁发新认证 Cookie、禁响应阶段保存 Session。失败计数与失败审计独立，计数提交结果未知时不重复增加；未建立认证身份的失败使用 AnonymousAuditContext，未知账号无 User 行可锁/计数，仍做适用模拟哈希及统一响应 |
| `logout_current(ctx)` | None | User 锁协调关键业务；删除当前 Session；不可撤销其他设备 Session |
| `change_password(ctx, *, old_password, new_password)` | None | 统一校验、版本递增、所有旧会话失效；重新登录 |

禁用/恢复由 workflows/accounts.py 组织，禁用前保护最后有效 ADMIN 和禁止自禁用；不在认证服务内直接调用全局 workflow。

B01 账号管理页已开放：启用的平台管理员可从平台导航「账号管理」进入列表并执行禁用或恢复，写操作经过 `workflows/accounts.py` 的完整安全联动与权限、CSRF 校验。禁用后目标账号旧 Session 失效，全部实验室待审安全策略申请转为 `INVALIDATED`，未执行预约按 `ACCOUNT_DISABLED` 取消并通知原预约人，实际占用保留并写使用异常；恢复只切回启用状态，不复活历史申请、预约或旧会话。

业务写入口按公共锁 → 必要 User 行锁 → `lock_session(ctx)` → 其余必要行锁的顺序进入，锁后取时并调用 `revalidate_session(ctx, now=now)`。当前操作通过授权后，前台交互可以在同一事务内显式调用 `refresh_locked_session`。临近截止或经过其他锁等待时，使用重新采样的时间。静态资源、后台轮询和普通响应处理不刷新空闲时间。

AUTH 的独立写入口使用 `observed_outer_transaction`，只将已确认未提交的数据库错误映射为 `ServiceUnavailable`，透传 `CommitOutcomeUnknown`、`PostCommitError` 及事务管理错误。提交后异常不补写失败审计，登录成功响应只在入口正常返回后发出。

AUTH 错误页面仅显示安全错误码及提示，不返回数据库异常或调用栈，不设置或删除 Session Cookie。

| 异常 | HTTP | 错误码 | 提示语义 |
|---|---|---|---|
| `CommitOutcomeUnknown` | 503 | `COMMIT_OUTCOME_UNKNOWN` | 结果未知，先查询当前状态，不要重复提交。 |
| `PostCommitError` | 503 | `POST_COMMIT_ERROR` | 已提交，后续处理失败，不要重复提交。 |
| `ServiceUnavailable` | 503 | `SERVICE_UNAVAILABLE` | 确认本次操作未提交，可稍后重试。 |
| `TransactionManagementError` | 500 | `TRANSACTION_MANAGEMENT_ERROR` | 内部事务管理错误，提示联系管理员，不推断提交或回滚结果。 |

Session Cookie 仅在成功登录时设置新值。失效重定向、退出和改密依赖服务端撤销，不在旧响应中发送同名 Cookie 删除指令，防止迟到响应清除并发登录的新 Cookie。浏览器可能暂留已失效的会话标识，后续请求仍须查询数据库并重验；下一次成功登录覆盖它。并发两个成功登录响应仍按浏览器收到的先后顺序选用其中一个有效会话。

A 于 2026-12-12 确认上述 Cookie 决议。自定义认证中间件的响应阶段不保存 Session，也不设置或删除 Session Cookie；其他响应入口遵循相同约定。注销删除当前服务端 Session，改密删除当前 Session 并递增账号会话版本，失效请求只拒绝授权。旧标识不能恢复已删除的会话，也不能绕过当前账号状态、版本和空闲期限校验。响应乱序回归分别覆盖旧失效响应、旧注销响应在新登录响应后到达的情况。

## 4 org（A）

A2 已实现前三项权限接口和两项计数接口。A 确认按 [独立账号开发决议](business-rules.md#账号权限开发决议2026-12-11) 推进，并提出以下接口细化，待 B/C 人工确认。

| 函数 | 返回 | 约束 |
|---|---|---|
| `org.permissions.require_active_lab(lab_id: int)` | Lab | 调用者先确认适用范围。仅检查目标存在且为 `ACTIVE`，缺失或归档抛出 `ResourceNotFound`。 |
| `org.permissions.require_lab_member(user_id: int, lab_id: int)` | LabMembership | 联查启用的 `BUSINESS` 账号、`ACTIVE` 实验室及当地 `ACTIVE` 成员关系。缺失账号或实验室、禁用、`ADMIN`、非成员、仅有历史关系及归档均抛出 `ResourceNotFound`。临时登录锁定不影响当前成员身份。 |
| `org.permissions.require_lab_leader(user_id: int, lab_id: int)` | LabMembership | 复用成员校验，再检查当地 `LEADER` 角色。已确认有效当地成员但缺少该角色时抛出 `AccessDenied`。 |
| `org.selectors.get_formal_leader_count(lab_id: int)` | int | 统计指定实验室的 `ACTIVE` / `LEADER` 成员记录，包含禁用账号的正式负责人记录。临时登录锁定不影响结果。 |
| `org.selectors.get_effective_leader_count(lab_id: int)` | int | 在正式身份基础上要求账号启用、类型为 `BUSINESS` 且实验室为 `ACTIVE`。临时登录锁定不影响结果。 |
| `org.selectors.get_effective_leader_user_ids(lab_id: int)` | list[int] | 与有效负责人数共享筛选逻辑，返回按 User 主键升序排列的已求值列表；缺失、归档或无有效负责人返回 `[]`。 |
| `org.permissions.require_cross_approval(*, lab_id: int, reviewer_user_id: int, beneficiary_membership_id: int \| None = None, requester_user_id: int \| None = None, action: ReviewAction)` | None | A3 人工授权。由另一位当前有效的当地负责人办理，成功正常返回，自批抛出 `AccessDenied`。 |
| `org.permissions.is_sole_leader_exception_applicable(*, lab_id: int, actor_user_id: int, beneficiary_membership_id: int \| None = None, requester_user_id: int \| None = None, action: SoleLeaderAction)` | bool | A3 新提交或直接执行。操作者具有当前当地负责人资格、与业务主体为同一人，且正式数与有效数均为 1 时返回 `True`。 |

A2 接口为内部只读查询，读取数据库当前状态，数据库异常向调用方传播。关键写操作由调用者在公共事务中持必要行锁重验当前 Session 和账号，再重新执行适用的范围、角色、对象及业务条件校验，并重新读取所需计数。

实验室缺失时两种计数均可返回 `0`。归档实验室的有效数为 `0`，残留 `ACTIVE` / `LEADER` 记录仍按正式计数口径统计，且不授予任何业务权限。异常 `ADMIN` 成员关系同样不授予权限，暂保留其 `ACTIVE` / `LEADER` 记录的正式计数，防止异常数据导致正式数被低估。两个计数仅供内部业务条件判断，授权须通过相应范围、账号及角色校验。

### 有效负责人通知接收人查询（TESTED，独立 AI 评审通过，待 B/C 人工评审）

A 提供的真实 MySQL 全量验收为 214/214 通过，31.949 秒，含 125 项普通测试和 89 项真实 MySQL 测试，0 失败、0 错误、0 跳过。Bandit 扫描 4444 行，High=0、Medium=0、Low=1，唯一告警为既有 `accounts/tests.py:72` 的 B105 测试口令，0 跳过文件、0 抑制行。独立 AI 评审结论为 P0=0、P1=0、P2=0、P3=1；唯一 P3 为本节及 PROGRESS.md 验收状态未同步，本次已补录并整改。实际通知 workflow 的并发及业务、成功审计、必要通知原子性联调仍待完成，查询验收不替代该项验证。详见 [工程验收记录](PROGRESS.md#m2-org-公共接口补充有效负责人通知接收人查询)。

- 供 QUAL、RES、USAGE、FAULT、LEAVE 及 ORG 的内部通知 workflow 复用。仅包含 `ACTIVE` 实验室内 `ACTIVE` / `LEADER` 成员关系且当前启用的 `BUSINESS` 账号，排除禁用账号、异常 `ADMIN`、普通成员、历史 `ENDED` 关系及其他实验室负责人；临时登录锁定不影响结果。返回 User 主键，不是 LabMembership 主键。
- 与 `get_effective_leader_count` 共用 `_effective_lab_leaders` 内部 QuerySet 辅助函数，不改变正式数、有效数及单负责人例外语义。不增加不同于既有选择器的 ID 校验规则；数据库异常原样传播，不转换为空列表。
- 查询不缓存、不写入、不自行取得行锁、不发送通知；不提供新的 HTTP 入口，不等同于调用者身份认证或对象级授权。返回结果本身不保证后续写操作期间身份不变。
- 通知 workflow 须在公共 `business_transaction` 内确定实际接收人范围，遵循全局锁 → 必要 User（含操作者及接收人，按主键升序）→ 其他必要记录的既定锁顺序；锁后重新查询确认接收人集合，并完成适用的 Session、账号、范围、角色、对象及业务校验，再将业务、成功审计及必要通知原子提交。调用方不得直接将事务外查询结果视为最终接收人集合。
- BR-USAGE-18 的特殊规则由具体 workflow 处理：使用者同时为当地负责人时，从负责人通知批次排除该使用者，向其使用本人模板。本公共查询不实现事件特定过滤。

正常退出/移除前查 C 实际占用；角色变化、实验室解散与重新加入走协调层，历史查询专用 selector，ADMIN 不能建立成员关系。

### A3 调用契约（已实现，待 B/C 确认）

两种 action 枚举均从 `org.permissions` 导入。表中为各枚举的成员名。调用方按当前服务操作与锁内业务对象的阶段固定选择入口及枚举成员。

| 业务 | 人工授权 `ReviewAction` | 新提交 / 直接执行 `SoleLeaderAction` | 唯一主体参数 |
|---|---|---|---|
| 人工审核预约 | `RESERVATION` | `SUBMIT_MANUAL_RESERVATION` | `beneficiary_membership_id` |
| 请假 | `LEAVE` | `SUBMIT_LEAVE` | `beneficiary_membership_id` |
| 资格授予、扩大或续期按授予或重新授予流程办理 | `QUALIFICATION_GRANT`、`QUALIFICATION_REGRANT` | `GRANT_QUALIFICATION`、`REGRANT_QUALIFICATION` | `beneficiary_membership_id` |
| 批准待审资格申请 | `QUALIFICATION_APPLICATION` | 无 | `beneficiary_membership_id` |
| EQUIP-11 规定的策略变更 | `POLICY_CHANGE` | `CHANGE_POLICY` | `requester_user_id` |
| 新建不要求资格的类别 | `CREATE_NO_QUALIFICATION_CATEGORY` | `CREATE_NO_QUALIFICATION_CATEGORY` | `requester_user_id` |
| 向不要求资格的类别新增设备 | `ADD_EQUIPMENT_TO_NO_QUALIFICATION_CATEGORY` | `ADD_EQUIPMENT_TO_NO_QUALIFICATION_CATEGORY` | `requester_user_id` |

- 所有 ID 为正的有符号 BIGINT 主键。action 类型或阶段错误、未知值、缺失或混用主体、非法 ID 抛出 `InvalidInput`。传入表中指定的枚举实例，字符串和枚举的数值均无效。
- 人工授权先校验审批人是有效当地负责人。预约、请假和资格按目标实验室内**这一条**当前有效成员关系解析受益账号。策略及两种特殊新增按实际申请人账号比较，并重验其当前当地负责人资格。范围无效抛出 `ResourceNotFound`，当地角色不足或人工自批抛出 `AccessDenied`。其他负责人向受益人授予或重新授予资格时也使用此职责分离校验。
- 例外判断先校验操作者及主体范围。对于范围内的合法参数，普通成员提交本人请假或人工预约、本人以外的受益人、负责人计数不满足要求均返回 `False`。策略申请人失去当地负责人资格时按上述权限异常拒绝。`False` 仅表示本人例外不适用，调用方按相应业务规则继续或拒绝。临时登录锁定不改变计数。另一正式负责人被禁用或是异常 ADMIN 记录时，剩余有效负责人仍无法取得例外。
- 关键写操作由 workflow 进入 `business_transaction`，按序取得必要 User、Session 和目标行锁，锁后取时重验当前 Session、账号、范围、对象归属和状态。实验室、受益成员记录或申请人须从锁内实际对象读取；新建时从已验证的目标关系、设备/类别及当前身份确定。服务端绑定 action，不接受客户端声明或无关成员 ID。A3 只按传入标识重查 ORG 数据，单靠 ID 无法证明它与另一模块的业务对象关联。
- common 的持锁断言目前为私有实现。持锁与 Session 重验是调用方前置条件。两接口在调用方事务内只读，不缓存计数，不启动事务；数据库错误原样传播。业务模块负责校验状态、时间、资格、培训、策略版本、冲突等条件，并将业务变更、成功审计及必要通知原子提交。
- C 在人工审核模式的新预约提交时检查例外，旧待审预约始终使用人工授权，即使负责人数量或审核模式改变。A 的请假、B 的资格及策略模块对既有待审申请同样拒绝本人批准。其后续处置待主责确认。B 须校验策略申请的失效记录及原版本，权限恢复不复活旧申请。真正的对象绑定、Session 重验及联动结果由各模块集成测试验收。

追踪：BR-AUTH-06/07/10/12、BR-EQUIP-11～15、BR-QUAL-03/04/07～09、BR-RES-02/03/15/17/34/35、BR-LEAVE-09～13；UC-08/09/11/13/14/22；SEC-REQ-04～07。A3 实现 SEC-REQ-07 的职责分离和本人例外判断，其余业务条件及审计由触发方落实。

### A6.2 / A7.2 共享事务协调基础

`workflows.org_context` 提供以下内部接口。由受信 workflow 选择 `OrgOperation` 和是否为合法前台交互，从 AUTH 的 `request_context(request)` 获取 `RequestContext`。外部输入只可作为经过校验的目标 ID，角色、时间、会话状态和收件人均由服务端确定。

```python
@contextmanager
def prepare_operation_context(
    request_ctx: RequestContext, *, operation: OrgOperation, lab_id: int | None = None,
    request_id: int | None = None, foreground: bool = False,
    evidence: OperationEvidence | None = None,
) -> Iterator[PreparedOperation]
```

| OrgOperation | 必传目标 | 业务 ctx 范围 / 角色 | recipient_ids |
|---|---|---|---|
| `SUBMIT_CREATION` | 无 | PLATFORM / BUSINESS_USER | 当前全部启用的 ADMIN |
| `REVIEW_CREATION` | request_id | PLATFORM / PLATFORM_ADMIN | 实际申请人 |
| `SUBMIT_JOIN` | lab_id | PLATFORM / BUSINESS_USER | 目标实验室全部当前有效负责人 |
| `REVIEW_JOIN` | lab_id、request_id | LAB / LEADER | 当地实际申请人 |

- 目标参数须为正的有符号 BIGINT，未列出的参数须为 `None`。业务申请主键为 `prepared.request_id`，服务端请求关联号为 `prepared.ctx.request_id`。加入提交使用 `prepared.lab_id`，业务上下文保持平台范围。业务入口仍须完成前置身份和范围检查。
- 上下文管理器进入 `business_transaction` 后，仅为规划账号锁预读候选接收人或限定范围的申请人 ID。一次调用 `lock_users` 按主键升序锁齐操作者及候选账号，再调用 `lock_session`。加入业务锁实验室和相关当前成员关系，加入提交还锁本人的当地待审记录。审批锁目标申请，加入审批始终按目标实验室过滤。取得必要行锁后才取服务器时间，调用 `revalidate_session`，按当前账号类型和 `require_active_lab` 或 `require_lab_leader` 重验适用范围。缺失或跨范围的审批目标在授权后统一抛出 `ResourceNotFound`。
- 提交锁后重查最终集合，加入复用 `get_effective_leader_user_ids`。若增加未纳入锁计划的接收人或审批申请人绑定变化，抛出 `StateConflict`，由外层回滚。正式 workflow 在无必要收件人时抛出 `StateConflict`，按 BR-AUTH-12 暂停依赖负责人的操作，创建申请也须有可接收待审通知的有效管理员。通过授权后，仅 `foreground=True` 调用 `refresh_locked_session`，续期与外层事务一同提交或回滚。后续若再等待锁或临近时限，须重新取时并重验。
- `with` 内使用 `prepared.ctx` 调用 ORG。业务 `event_key` 初值为请求关联号。`prepared.notification_context(result: LabCreationRequest | LabJoinRequest) -> OperationContext` 按本次操作、实际申请主键、主体、时间和范围重读结果，派生下表约定的通知范围及稳定键。保留原角色和操作者，派生值仅供 NOTICE，不能据此取得成员或审批权限。结果绑定错误抛出 `NotificationContractError`。通知目标访问另行授权。
- `prepared.receipt` 直接沿用公共回执。每次 workflow 创建独立的 `OperationEvidence`，保存本次回执及 Session 重验通过后的平台基础身份，用于角色或范围校验失败时的独立审计。该对象仅承载审计依据。

### A6.2 / A7.2 正式 ORG workflow

A6.2/A7.2 均为 `TESTED`。A 的真实 MySQL 联合专项 15/15 通过，耗时 21.532 秒。`UNKNOWN` 采用受控故障注入，真实网络层 COMMIT 确认丢失仍待验收。[专项记录](PROGRESS.md#a-的-a62a72-真实-mysql-联合验收)

`workflows.org` 提供六个前台业务入口。仅受信调用方传入 AUTH 的 `RequestContext`。各函数在外层成功退出后返回本次重读的申请对象。创建返回 `LabCreationRequest`，加入返回 `LabJoinRequest`。

| 函数签名 | 业务身份 | 成功审计范围 | 通知范围及接收人 |
|---|---|---|---|
| `submit_lab_creation_request(*, request_ctx: RequestContext, proposed_name: str, proposed_description: str = "")` | PLATFORM / BUSINESS_USER | PLATFORM | PLATFORM，全部启用的 ADMIN |
| `approve_lab_creation_request(*, request_ctx: RequestContext, request_id: int)` | PLATFORM / PLATFORM_ADMIN | PLATFORM | 新建 LAB，申请人 |
| `reject_lab_creation_request(*, request_ctx: RequestContext, request_id: int, review_reason: str)` | PLATFORM / PLATFORM_ADMIN | PLATFORM | PLATFORM，申请人 |
| `submit_lab_join_request(*, request_ctx: RequestContext, lab_id: int)` | PLATFORM / BUSINESS_USER | 实际 LAB / BUSINESS_USER | 实际 LAB，全部有效当地负责人 |
| `approve_lab_join_request(*, request_ctx: RequestContext, lab_id: int, request_id: int)` | LAB / LEADER | 实际 LAB | 实际 LAB，申请人 |
| `reject_lab_join_request(*, request_ctx: RequestContext, lab_id: int, request_id: int, review_reason: str)` | LAB / LEADER | 实际 LAB | 实际 LAB，申请人 |

- 六个入口固定使用 `foreground=True`。在公共事务内续期，在同一业务保存点完成 ORG 写入、`record_event` 和 `create_notifications`。用 `prepared.persisted_outcome(result)` 一次重读已持久化申请及其结果，构造通知上下文。审计上下文按实际业务范围独立确定，目标和批准结果 ID 均取自重读记录。正式驳回记 `SUCCESS`，业务快照及拒绝原因码遵循第 8 节。通知使用下面两组稳定键及空数据白名单。必要写入异常或返回的收件人集合不完整会使外层事务整体回滚，包括本次续期。
- 退出事务后，预期业务拒绝记 `DENIED`，确认未提交的基础设施失败记 `FAILED`。无法核实 Session 时使用匿名平台范围。已核实身份但未完成对象授权时只保留基础身份和平台范围。仅已通过授权和锁内绑定的审批可带原申请目标，其中加入审批可带已验证的 LAB。提交回滚时省略新申请目标。独立审计异常不覆盖原异常。`CommitOutcomeUnknown` 和 `PostCommitError` 原样透传，禁止补记失败和自动重放。

- B 已在 [PR #19 评论 7666946011](https://github.com/AliceChennnn/lab-safety-management/pull/19#issuecomment-7666946011) 确认 P04 增量。仅当 ORG workflow 已取得回执且结果为 `ROLLED_BACK` 时，才在退出事务后为 `TransactionManagementError` 独立尽力记录 `FAILED / TRANSACTION_MANAGEMENT_ERROR`。无回执或未确认回滚时直接传播该异常。保留原异常供页面按 500 处理。其他已确认未提交的基础设施失败沿用 `SERVICE_UNAVAILABLE`。

### M4.A-3.5 实验室简介维护（#83 幂等契约）

- `org:edit_lab_description`，`/labs/<int:lab_id>/description/edit/`，GET/HEAD 读取当前简介，POST 仅接收单个 `description` 和 CSRF Token。成功重定向 `org:lab_home` 并提示已保存。缺少字段、重复字段、额外字段或文件返回 400，有效授权下的表单校验失败保留输入并返回 400。未认证跳转登录，当地普通成员及平台 ADMIN 返回 403，非成员、归档或缺失实验室返回 404。
- `workflows.org.edit_lab_description(*, request_ctx: RequestContext, lab_id: int, description: str) -> Lab` 独占公共事务，按全局锁 → 操作者 User → Session → Lab → 当前成员关系取锁，锁后采样时间并重验会话、有效业务账号、当地 LEADER 及 ACTIVE 实验室。事务内调用 `org.services.edit_lab_description(*, ctx: OperationContext, description: str) -> Lab`，从 LAB 上下文确定实验室，再校验当前负责人，只保存 `description`。原始长度最多 2000 字符，允许空串，保留首尾空白，拒绝非字符串及 NUL 字符。发现、公开简介和成员首页沿用原授权查询。
- 锁内完成身份、Session、实验室状态、负责人权限及输入合法性校验后，按原始字符串精确比较简介（含空格及换行）。新旧内容相同时正常返回并按原机制续期，不执行简介 UPDATE，不新增成功修改审计。
- `LAB_DESCRIPTION_EDITED` 成功审计仅表示真实简介变更，LAB / LEADER，`target_type=LAB`，`target_id=lab_id`，`before_data=None`，`after_data` 严格为 `{"changed_fields":["description"]}`，空原因码。业务写入、续期和成功审计同事务；拒绝及已确认失败沿用 ORG 独立审计，未核实目标时平台范围、无目标。无需额外通知或审批。

### A8 页面接口交接（B 已确认，待实施）

P03 公共接口已 MERGED（PR #8）。A 侧 ORG 真实 Session 调用、锁内重验和续期已通过分支专项。正式 ORG workflow 与注销的多连接动态撤权待 A9 验收，C 侧真实调用按自身任务跟踪。以下四项沿用 PR #19 评论 7666946011 的确认口径。

1. 两个登录入口当前均跳转 `accounts:home`，A8 可先沿用。接入 `/platform/`（`accounts:platform_home`）时同步实现 ADMIN 登录分流及导航，平台首页由服务端重验 ADMIN 权限。
2. 页面前置拒绝在业务事务外用 `record_denial` 记录 `PROTECTED_ACCESS / DENIED`，固定 `PLATFORM`，省略实验室和目标，仅使用当前核实的身份。未认证或会话失效记匿名 `AUTH_REQUIRED`。功能权限不足和已确认对象越权均记 `PERMISSION_DENIED`，分别返回 403 和 404。普通查无对象返回 404，禁止越范围探查。已有 workflow 审计时页面免重复记录。
3. 通知标已读使用 POST 和 CSRF，按公共业务事务 → User 锁 → Session 锁 → 锁后重验处理。仅更新接收人为当前账号的未读通知，本人历史通知同样按接收人判断。重复操作保留首次 `read_at`。普通成功免新增审计，拒绝沿用第 2 项。
4. 会话失效时，共享通知入口默认跳转业务登录并提供平台登录链接，平台专属页按路由进入平台登录。沿用现有失效请求的 Session Cookie 处理约定。

### A6.1 创建实验室申请内部写接口

以下函数均在 `org.services`，返回本次写入的 `LabCreationRequest`。`request_id` 指业务申请主键，`ctx.request_id` 指服务端请求关联号。函数返回后由调用方继续协调同一事务，提交结果以公共事务回执为准。

| 函数 | 锁内校验与写入 |
|---|---|
| `submit_lab_creation_request(*, ctx: OperationContext, proposed_name: str, proposed_description: str = "")` | `PLATFORM` 范围，角色 `BUSINESS_USER`，当前账号为启用的 `BUSINESS`。名称原始长度至多 100 字符，去首尾空白后须非空。描述至多 2000 字符，可为空并保留原文。以数据库核实的操作者为申请人，创建 `PENDING` 申请。 |
| `approve_lab_creation_request(*, ctx: OperationContext, request_id: int)` | `PLATFORM` 范围，角色 `PLATFORM_ADMIN`，当前账号为启用的 `ADMIN`。重读 `PENDING` 申请及实际申请人，要求申请人仍为启用的 `BUSINESS`。按申请名称和描述创建 `ACTIVE` 实验室，`created_by` 为申请人。随后为该申请人建立 `ACTIVE` / `LEADER` 关系（`active_marker=1`），最后标记 `APPROVED` 并写入实际审批人、时间和 `created_lab`。 |
| `reject_lab_creation_request(*, ctx: OperationContext, request_id: int, review_reason: str)` | 同批准的审批人和范围校验。原因原始长度至多 500 字符，去首尾空白后须非空。将 `PENDING` 更新为 `REJECTED` 并记录实际审批人、时间和原因。 |

- 提交仅写申请，驳回仅更新申请。建档、加入和审批时间均使用锁后的 `ctx.now`。平台角色按实际账号类型判定。审批接口从数据库取得所需的申请字段，签名仅接受申请 ID 和适用的驳回原因。申请人、审批人、审批结果、实验室和首任角色由服务固定赋值。平台审批按账号判断。
- 调用方先取得 `business_transaction` 的 `SystemWriteLock`。审批可在全局锁内先普通读取目标的 `applicant_id`，仅用于确定账号锁集合。用 `lock_users` 按主键升序一次锁齐本操作涉及的 User（提交至少操作者，审批应包含审批人和实际申请人，提交的联动再包含待通知管理员）。随后锁定当前 Session 等需要的记录及审批申请行，并核对锁定申请的主体与已锁的账号一致。锁齐后采样时间，真实重验当前 Session、账号和平台授权后构造 `OperationContext`。提前读取的对象信息仅在授权后可用于业务响应。ORG 在调用方已持锁的前提下重读当前账号和申请，职责限于本模块业务检查，Session 重验及行锁顺序由调用方保证。
- `business_savepoint()` 要求当前连接持有公共事务，事务外和普通 `atomic()` 调用均抛出 `TransactionManagementError`。功能角色、平台范围或当前操作者校验失败抛出 `AccessDenied`。文本、上下文类型或非正的有符号 BIGINT 申请 ID 无效时抛出 `InvalidInput`。授权通过后目标缺失抛出 `ResourceNotFound`。终态、已有结果或评审记录的异常待审数据、批准时申请人无效均抛出 `StateConflict`。业务拒绝经保存点回滚后传播，数据库异常原样向外传播。
- 调用方在同一外层事务及同一业务保存点内组合 ORG、必要 NOTICE 和成功 AUDIT。基础设施或必要写入失败时让异常传出外层事务，由 common 提供 `COMMITTED`、`ROLLED_BACK` 或 `UNKNOWN`。请求不自动重放。
- 当前名称为显示名，现有规则与模型未规定平台名称唯一、名称冲突处理或同一账号待审申请数量限制。按现有规则接受独立提交，上述口径待全组确认。禁用 BUSINESS 账号时全部实验室的待审设备策略申请（含全部策略变更类型）自动转为 `INVALIDATED`，恢复不复活；仍为 `PENDING` 的记录可以由有效管理员正式驳回。`INVALIDATED` 终态拒绝任何再次审批。

### A6.2 创建申请联动

下表为 A6.2 使用的稳定通知键。`{id}` 使用实际持久化的 `LabCreationRequest.pk`，`1` 表示提交，`2` 表示终态审批。通知目标一律为 `LAB_CREATION_REQUEST`，`target_id={id}`，`data={}`。

| A4 通知事件 | 接收人 | 通知范围 | 候选 `event_key` |
|---|---|---|---|
| `LAB_CREATION_SUBMITTED` | 锁内确定的有效平台管理员 | `PLATFORM`，`lab_id=None` | `lab_creation_request:{id}:1:submitted` |
| `LAB_CREATION_APPROVED` | 实际申请人 | `LAB`，`lab_id=result.created_lab_id` | `lab_creation_request:{id}:2:approved` |
| `LAB_CREATION_REJECTED` | 实际申请人 | `PLATFORM`，`lab_id=None` | `lab_creation_request:{id}:2:rejected` |

ORG 使用平台 `OperationContext`。为 NOTICE 从平台上下文派生事件上下文，保留经过验证的 actor、角色、时间、请求关联号及适用 IP，以表中稳定键替换 `event_key`。批准后从 ORG 返回结果派生 `LAB` 范围，提交与驳回沿用平台范围。提交的稳定键在取得真实申请 ID 后生成。通知目标每次访问仍须重验授权。

- AUTH 的锁内重验与交互续期已接入上述共享协调层，A 的真实 MySQL 协调层专项 11/11 通过。
- PR #16 已交付 P04 的 ORG 创建批。入口使用 `LAB_CREATION_SUBMITTED`、`LAB_CREATION_APPROVED`、`LAB_CREATION_REJECTED`，成功记录使用 `PLATFORM` 范围、`LAB_CREATION_REQUEST` 目标及实际申请 ID。按动作仅允许结构化合法状态转换及必要的批准结果实验室 ID，保留已核验的操作者、角色、时间、请求关联号和适用 IP。驳回操作执行成功时记 `SUCCESS`。拒绝或异常使用约定的 `DENIED` / `FAILED` 及稳定原因码，只有服务端已验证且该动作允许时才记录目标。实验室名称、描述、驳回自由文本、原始请求、密码、哈希、Session、CSRF 和其他凭证均排除在审计数据白名单外。
- 创建申请三个 workflow 已接入 AUTH、AUDIT 及 NOTICE。真实模块组合及回滚专项已通过，UC-03 页面由 A8 接入。

### A7.1 加入实验室申请内部写接口

| `org.services` 接口 | 锁内校验与写入 |
|---|---|
| `submit_lab_join_request(*, ctx: OperationContext, lab_id: int) -> LabJoinRequest` | `PLATFORM` 范围、`BUSINESS_USER` 角色，重读当前启用的 `BUSINESS` 账号。`ctx.lab_id` 为 `None`，显式 `lab_id` 是唯一目标，须指向 `ACTIVE` 实验室。检查实际操作者在当地没有 `ACTIVE` 成员关系及 `PENDING` 加入申请后，仅创建 `PENDING` 申请。其他实验室的记录、当地 `ENDED` 成员关系和终态申请均不参与查重。 |
| `approve_lab_join_request(*, ctx: OperationContext, request_id: int) -> LabJoinRequest` | `LAB` 范围、`LEADER` 角色。先用 `require_lab_leader` 验证当前有效当地负责人及实验室，再按 `ctx.lab_id` 和主键重读申请。要求仍为 `PENDING`、无审批或结果痕迹，并核对实际申请人仍为启用的 `BUSINESS` 且尚无当地 `ACTIVE` 关系。按实际申请人和实验室新建 `ACTIVE` / `MEMBER` 关系（`active_marker=1`），再写 `APPROVED`、实际审批人、审批时间及 `created_membership`。 |
| `reject_lab_join_request(*, ctx: OperationContext, request_id: int, review_reason: str) -> LabJoinRequest` | 同批准的范围、负责人、待审及无审批痕迹校验。原因原始长度至多 500 字符，去首尾空白后须非空。写 `REJECTED`、实际审批人、审批时间及原因。 |

- 提交使用业务账号的基础身份，未加入者可主动申请，且只有批准创建的新成员关系才提供当地成员身份。审批从实际申请取得申请人和实验室。`request_id` 指申请主键，`ctx.request_id` 指请求关联号。提交、入会及审批时间均用锁后 `ctx.now`。重新加入使用新成员关系主键，保留历史成员关系及申请。
- 调用方进入 `business_transaction`。审批可在公共锁内按已确定的实验室范围先普通读取 `applicant_id` 以确定锁集合。按主键升序一次锁齐必要 User（提交含操作者，审批含审批人和实际申请人，联动时含本次所需的通知接收人），再锁当前 Session、实验室、审批申请及其他必要业务记录，并重验申请绑定。锁齐后采样时间，重验 Session、实际账号和业务范围并构造 `OperationContext`。服务接受可信内部调用并重读账号、范围及申请。上下文构造只检查元数据，Session 重验和行锁顺序由调用方保证。
- 事务外及普通 `atomic()` 调用抛出 `TransactionManagementError`。上下文类型、目标 ID（正的有符号 BIGINT）或文本无效抛出 `InvalidInput`。上下文范围或功能角色不符、提交者账号无效、当地有效成员缺少审批角色抛出 `AccessDenied`。实验室缺失或归档、审批人在该范围内无有效成员关系，以及申请缺失或跨实验室均按 `ResourceNotFound` 处理。只有通过范围授权后才在该范围内查询申请。重复待审、已有当地 `ACTIVE` 关系、终态、带审批或结果痕迹的待审申请及批准时申请人资格失效均抛出 `StateConflict`。数据库异常原样传播。成员关系创建和批准更新位于同一 `business_savepoint()`。最终提交结果以外层回执为准，结果未知时按公共事务契约处理。
- 禁用申请人无法获批，业务拒绝保留 `PENDING`。沿用 A6.1 的候选口径，当地有权负责人可正式驳回仍为 `PENDING` 的禁用申请人的申请。禁用时是否批量转为 `INVALIDATED` 及账号恢复后尚待审申请的最终处理待全组确认。

#### A7.2 加入申请联动

- NOTICE 使用实际实验室 `LAB` 范围及 `LAB_JOIN_REQUEST` 目标、实际申请 ID 和 `data={}`。提交工作流由同一个已锁定的实验室派生事件上下文，在锁内确定当前当地有效负责人集合。批准和驳回通知实际申请人。稳定键为 `lab_join_request:{id}:1:submitted`、`lab_join_request:{id}:2:approved`、`lab_join_request:{id}:2:rejected`，均符合 A4 键格式。通知导航访问时重新授权。
- 采用 PR #16 的 AUDIT 动作 `LAB_JOIN_SUBMITTED`、`LAB_JOIN_APPROVED`、`LAB_JOIN_REJECTED` 及 `LAB_JOIN_REQUEST` 目标白名单。成功记录使用实际 `LAB` 范围和申请 ID，业务字段仅允许创建后的 `PENDING`、`PENDING` 到批准或驳回的状态变化，批准时追加 `created_membership_id`。使用已核验的标准审计元数据，排除驳回自由文本、请求正文及凭证。正式驳回记 `SUCCESS`，已证实的操作拒绝和基础设施失败按 `DENIED` / `FAILED` 及稳定原因码独立尽力记录。
- 加入申请三个 workflow 已接入 AUTH、AUDIT 及 NOTICE。真实模块组合及回滚专项已通过，UC-04 加入页面由 A8 接入。

追踪范围为 UC-04 的加入申请与审批、BR-ORG-01～04/08/10/11、BR-AUTH-03～05 及 SEC-REQ-04/05/06/10/12/15/17/20/21/24 的相关部分。退出、移除、实际占用及旧资格、预约、请假的流程由对应后续任务验收。

### M3.A01 治理接口（2026-12-17，A 线实施口径）

UC-04/05/07、BR-ORG-07～12/14/18、BR-AUTH-06/07/09～12。O01/O06 中禁用只影响目标账号，入库 SRS UC-05 的已有有效成员前置条件在免职时按有效成员关系理解，任命仍要求启用账号。此细化待全组核对。未调整公共权限定义。

`org.governance` 的四个写接口由 ORG 协调层传可信 RequestContext。外层 business_transaction 取得 SystemWriteLock，组合业务按 User 主键升序锁齐账号，再锁 Session、Lab 和成员记录，锁后取时和重验。任免包含正式负责人集合。服务只使用保存点，返回修改后的 LabMembership。无公共锁 TransactionManagementError，参数错误 InvalidInput，失效身份 AuthRequired，角色不符 AccessDenied，对象越界或历史关系 ResourceNotFound，重复任免、占用或不合法转换 StateConflict。不会提交或发送消息。

| 完整调用 | 条件和效果 |
| --- | --- |
| `appoint_lab_leader(*, ctx, lab_id, membership_id)` | 有效 ADMIN 任命本地启用 BUSINESS 的 ACTIVE 普通成员，允许从零有效负责人恢复 |
| `dismiss_lab_leader(*, ctx, lab_id, membership_id)` | 有效 ADMIN 可免职禁用负责人。写后复查正式及有效人数，须至少一名有效负责人。保留普通成员权益 |
| `exit_lab(*, ctx, lab_id, membership_id)` | 启用 BUSINESS 本人普通成员退出，LEFT。负责人须先免职 |
| `remove_lab_member(*, ctx, lab_id, membership_id)` | 当前当地有效负责人移除普通成员，含禁用目标，REMOVED |

后两项按确切 membership_id 调用 C 的 has_active_usage_for_member，实际占用未解除拒绝。成功保留 joined_at、设 ENDED、active_marker=NULL、ended_at=锁后时间。重新加入走原审批。交接按先任命再免职两个操作。触发 workflow 须同事务组合失权策略失效、相应资格失效、预约取消及到期、请假终止、待办、审计和必要通知。正常免职保护不适用于 AUTH 紧急禁用。HTTP 治理写入口仅调用下述协调层，不提供恢复授权操作。

#### A01 协调层与解散边界（5fb1765）

- `workflows.governance` 的 appoint_lab_leader、dismiss_lab_leader、exit_lab、remove_lab_member 接收关键字 request_ctx、lab_id、membership_id。dissolve_lab 接收 request_ctx、lab_id 和 confirmed，须显式传 True。页面写入仅限 CSRF 保护的 POST，目标来自路径，表单只接受一次 confirm=on 和 CSRF 字段。由协调层开启公共事务，按主键升序一次锁齐操作人和相关账号，包括任免涉及的正式负责人、解散涉及的当前成员和待办申请人。Session、Lab、成员关系及关联业务记录锁定后重验，最终决定不再补锁 User。
- 退出、移除、解散在用户保存点外处理所涉 QUAL、RES、LEAVE 独立到期。每次处理后重新采时，跨越已锁对象的新截止时间时再次处理，轮数上限为不同截止时间数加一。用户保存点内按最终时间重验身份、权限并决定。可预期的决定拒绝保留 SYSTEM 事实，必要写入失败则外层回滚。提交未知、提交后异常均不自动重试或补记失败。
- 免职先写 LAB_LEADER_REMOVED 成功审计，再调用 invalidate_demoted_leader_requests。退出或移除先结束关系，再按本次关系撤权，调用 QUAL、EQUIP、RES、LEAVE 接口并按实际变化 ID 写审计和通知。移除复用 MEMBER_REMOVED。任免、解散复用 #55 治理通知，任免键绑定真实审计 ID。预约取消按实际触发分别使用 #52 的 MEMBER_EXIT、MEMBER_REMOVED、LAB_DISSOLVED。
- `org.governance.archive_lab_memberships(*, ctx, lab_id)` 是公共事务内的 ORG 局部服务。仅当前有效 ADMIN 可用，has_active_usage_in_lab 为真则拒绝。返回归档 Lab 和本次结束的成员关系元组。归档、结束时间一致，含禁用成员及负责人，保留 joined_at，清空 active_marker，end_reason 为 LAB_DISSOLVED。该局部结果不能单独作为解散成功。
- 解散协调先归档并结束关系，再撤权，全部联动完成后才写 LAB_DISSOLVED 成功审计并发送必要通知。待审加入申请逐条失效并按 #52 写成功审计、通知申请人。设备调用 close_dissolved_lab_booking，核对实际关闭 ID，由 EQUIP 逐台审计。解散通知通过 notify_lab_dissolved 发送给本次结束关系的用户，含禁用当事人。归档前按实验室检查实际占用。归档和成员关系结束后、设备停止开放前，按主键升序对全部设备调用 `fault.services.close_fault_for_lab_dissolution`，含已停约设备。按设备核对返回的实际关闭 ID 与锁内开放故障，允许无故障返回 `None`。故障与标记一致性由 FAULT 校验，`FAULT_CLOSED` 仅由该服务记录。回执不符或必要联动失败时回滚，不提交部分解散。

`org.governance_queries` 以下只读接口均先验证 RequestContext，权限异常同上，无业务锁、状态写入或审计通知副作用。查询结果不可作写授权。

| 完整调用 | 返回与范围 |
| --- | --- |
| `list_leader_targets(*, ctx, lab_id)` | ADMIN，list[dict]，启用普通成员及免职后仍有有效负责人的负责人，含可免职禁用目标 |
| `get_my_current_membership(*, ctx, lab_id)` | BUSINESS 本人当前有效关系 dict |
| `list_current_members(*, ctx, lab_id)` | 当地有效负责人，list[dict]，当前 BUSINESS 成员关系，含禁用目标。名单仅展示关系 ID、用户名及角色 |
| `list_my_membership_history(*, ctx)` | 有效 BUSINESS 本人 ENDED 摘要 list[dict]，关系和实验室 ID、保留 Lab 的名称、加入/结束时间与原因，无内部详情授权 |

## 5 equipment / qualification（B）

| 函数候选 | 返回 | 约束 |
|---|---|---|
| `get_equipment_in_lab(lab_id, equipment_id)` | Equipment | scoped 读取；调用者须已经验证该 lab 授权 |
| `require_booking_open(equipment_id)` | Equipment | 实验室 ACTIVE、设备 AVAILABLE、booking_open=True；不等于当前无实际占用 |
| `mark_equipment_suspected_fault(*, equipment_id, ctx)` | Equipment | 仅首次故障 workflow 在已授权事务内调用。B 锁内重验有效实验室、设备同范围及非归档，置 SUSPECTED_FAULT、booking_open=False。无通用状态参数，不提交事务。 |
| `get_equipment_policy(equipment_id)` | PolicySnapshot | lab_id、category_id、requires_qualification、approval_mode、policy_version（设备/类别）、training_version；当前读取、不可用于陈旧授权 |
| `require_qualification_for_interval(*, membership_id, equipment_id, start_at, end_at, now)` | None | 同 lab、当前有效成员、资格覆盖完整原预约区间且当前有效、培训版本匹配；不要求资格时仍须其他校验 |
| `is_qualification_requirement_satisfied(*, membership_id, equipment_id, now)` | bool | 当前时刻是否满足资格要求；无要求可 true，失效不恢复；旧名 has_current_qualification 不再作为公共名 |
| `list_current_qualifications(*, user_id, lab_id, now)` | list[QualificationSummary] | 当前有效成员本人，按当前资格与类别培训版本筛选，范围失效时抛出 `ResourceNotFound` |
| `list_own_qualification_history(*, user_id)` | list[QualificationSummary] | 有效 BUSINESS 账号的本人有限历史。展示已保存的状态、期限、类别和实验室名称快照等摘要 |

EQUIP 的三个只读接口位于 `equipment.selectors`。调用 `get_equipment_in_lab` 前须核验实验室访问权限。调用 `require_booking_open` 和 `get_equipment_policy` 前须从已授权范围或已核验的业务对象绑定真实设备 ID。

- 在调用方已验证相应历史权限的场景，`get_equipment_in_lab` 可返回归档设备或归档实验室下的设备供内部处理。历史页面按各业务快照及权限规则展示。`get_equipment_policy` 可读取这些设备的当前配置，不授予操作权限，`policy_version` 固定为 `(设备策略版本, 类别策略版本)`。
- `require_booking_open` 对归档实验室抛出 `ResourceNotFound`；在有效实验室中对归档、其他非可用或未开放预约的设备抛出 `StateConflict`。三个接口对不存在的设备或设备与类别归属不一致均抛出 `ResourceNotFound`，范围查询对非指定实验室设备也返回同样异常。
- 关键写流程在持锁并重验身份后重新查询设备及策略。预约开放检查只判断实验室和设备的开放状态。

QUAL 的只读接口位于 `qualification.selectors`。调用方从已核实的业务对象绑定成员关系与设备。写流程在公共事务内重验当前 Session，传入锁后采样的 `now`。本人查询的 `user_id` 来自当前认证账号。

- 区间接口要求资格当前生效，并覆盖完整原预约的半开区间 `[start_at, end_at)`。到期时间等于 `end_at` 可覆盖区间，到期时间等于 `now` 时资格当前已失效。适用永久资格无需截止时间。非法 ID、无时区时间或倒置/空区间抛出 `InvalidInput`。
- 设备、有效成员或同实验室绑定无效时，区间接口抛出 `ResourceNotFound`，当前时刻判断返回 `False`。资格不足或培训版本过时时，区间接口抛出 `StateConflict`。类别免资格时仍重验当前成员和设备范围，设备状态、预约窗口、实际占用与其他业务条件由各自入口校验。
- 本人历史仅返回白名单摘要，不读取原实验室内部详情。资格到期即按时间拒绝授权，即使存储状态仍是 `ACTIVE`。取消资格要求、实质培训变更时失效原资格由策略写流程在事务内负责。

开始使用必须校验完整预约区间及当前资格；实际继续使用的动态检查按当前要求和真实时间，已经终止不恢复。策略申请须校验申请人与审批人的当前权限及所有相关版本，不因重新获得权限复活。重新授予允许缩短，锁内重新评估未执行预约和当前使用。

### EQUIP 普通信息编辑内部服务（B06 子批）

`equipment.services.edit_equipment_details(*, ctx, equipment_id, name, location, description)` 返回 Equipment。`edit_category_details(*, ctx, category_id, name, description)` 返回 EquipmentCategory。调用方先在公共业务事务内按序锁定必要账号、Session 和业务对象，锁后重验身份并传入当地 LEADER 上下文。服务重验当前当地负责人及目标归属，只更新签名中的普通展示字段。名称须为非空文本，所有文本按模型长度校验。设备归档后拒绝编辑。类别、型号、资产编号、资格要求、培训要求、审核方式、状态、开放标记和版本字段由各自专门入口控制。

数据库异常向调用方传播，外层失败时一起回滚。业务审计、必要通知及真实表单入口由 B07/B08 的 workflow 接入验收。

### EQUIP 类别、设备新增与特殊审批（B06）

以下内部服务位于 `equipment.services`。B07 调用方按公共锁序在业务事务内锁定实际相关账号、Session 及业务对象，重验会话和权限，传入当地 LEADER 的 `OperationContext`。服务使用公共保存点，不独立提交。审批对象、申请人及动作由服务从同实验室申请确定。

| 接口（仅关键字参数） | 返回和约束 |
|---|---|
| `create_category(*, ctx, name, requires_qualification, reason, approval_mode="AUTO", description="", training_requirement="")` | 资格要求须为布尔值，审核模式仅 AUTO/MANUAL。直接创建返回 EquipmentCategory，待审返回 EquipmentPolicyRequest。 |
| `add_equipment(*, ctx, category_id, name, asset_code, reason, model="", location="", description="")` | 同实验室类别。直接创建返回 Equipment，待审返回 EquipmentPolicyRequest。编号不能为空或含首尾空白，按精确值查重，包含已归档设备。 |
| `approve_creation_request(*, ctx, request_id)` | 返回处理后的申请。APPROVED 时 target_id 指向同一保存点内新建的目标；若申请人当前成员关系与申请创建时间不匹配，则按 INVALIDATED 返回。 |
| `reject_creation_request(*, ctx, request_id, reason)` | 与批准共享审批前核验。正常 REJECTED 要求非空驳回理由且不建目标；若申请属于上一段已结束成员关系，则优先转换为 INVALIDATED，不产生新的驳回理由或审批人。 |
| `invalidate_creation_requests(*, lab_id, requester_user_id)` | 仅供受信任的撤权流程在权限变更后、同事务内逐实验室调用。重查已失权才失效该申请人的待审记录，返回更新行数。 |

M3.B02 成员、负责人及解散失权受限入口（本地增量，待评审）：

- `equipment.lifecycle.invalidate_ended_membership_requests(*, ctx, membership_id) -> list[int]`：调用方持全局写锁、必要 User 锁及 Session 锁后重验，在同一事务完成成员终止后调用。LAB 下的本人 MEMBER 退出要求 `LEFT`；实际当地 LEADER 移除要求 `REMOVED`。重验实际成员范围、`ENDED`、`active_marker=None`、`ended_at=ctx.now`、目标原角色 MEMBER 及实验室 ACTIVE。
- `equipment.lifecycle.invalidate_demoted_leader_requests(*, ctx, membership_id) -> list[int]`：A01 已确认在同事务先写真实 `LAB_LEADER_REMOVED` 成功审计后调用。服务核验启用的实际 PLATFORM_ADMIN、LAB、当前 ACTIVE/MEMBER 成员，以及审计操作者、角色、目标成员、实验室、时间、request_id 和角色快照。调用方确保该事实与审计由本次实际免职产生；仅检查记录字段不能单独证明跨事务来源。
- `equipment.lifecycle.invalidate_dissolved_lab_requests(*, ctx, lab_id) -> list[int]`：A01 完成实际占用门禁及其他解散前置后，在同一外层业务事务内调用。仅接受启用 PLATFORM_ADMIN 的 LAB 上下文，`lab_id` 必须等于 `ctx.lab_id`，并锁内核验实验室为 `ARCHIVED` 且 `archived_at == ctx.now`。本入口不检查或要求预先存在 `LAB_DISSOLVED` 审计行；与已合并的 LEAVE/QUAL 解散入口一致，归档事实和锁后时间是服务内触发条件，`LAB_DISSOLVED` 成功审计仍由 A01 workflow 按正式 ORG 契约编排。若 A 确认设备入口必须改为“先写 `LAB_DISSOLVED` 审计再调用”，需另行冻结审计顺序并补绑定校验。
- 三个 `equipment.lifecycle` 入口均按主键升序返回本次实际由 `PENDING` 改为 `INVALIDATED` 的创建类申请 ID；重复调用、终态申请、其他实验室、其他申请人/成员关系区间外申请均不进入结果。成员退出/移除只处理该成员关系 `joined_at` 至本次锁后时刻内的申请；解散处理该实验室全部两类待审创建申请。权限恢复、负责人重新任命、成员重新加入或解散后的新成员关系均不复活旧申请。
- 既有 `equipment.services.invalidate_creation_requests(*, lab_id, requester_user_id) -> int` 的签名和更新行数返回保持不变，供旧调用方兼容；新 workflow 应使用返回实际 ID 的受限 lifecycle 入口。`equipment.services.invalidate_disabled_user_creation_requests(*, ctx, user_id) -> list[int]` 保持“跨实验室、仅已禁用 BUSINESS 账号、覆盖全部待审设备策略申请类型、返回实际 ID”的专用契约，不放宽成通用权限入口。
- 触发 workflow 按返回 ID 逐条写 `EQUIPMENT_POLICY_INVALIDATED`：本人退出为 MEMBER、负责人移除为实际 LEADER、负责人免职和实验室解散为 PLATFORM_ADMIN，账号禁用为 PLATFORM_ADMIN，均为 LAB 范围、真实申请目标，快照仅 `{"status":"PENDING"} → {"status":"INVALIDATED"}`，不附加客户端原因。通知沿用 `EQUIPMENT_POLICY_INVALIDATED`、`equipment_policy_request:{id}:2:invalidated`、真实申请人为接收人；业务、成功审计、必要通知位于同一业务保存点。内部 lifecycle 服务不写审计或通知。
- B02 策略审批发现申请人失权或策略/培训版本过期时，由当前实际当地 LEADER 对实际转为 INVALIDATED 的待审申请写同一 EQUIPMENT_POLICY_INVALIDATED 审计（LAB、真实申请、PENDING → INVALIDATED、空原因码）；成功白名单允许 MEMBER / LEADER / PLATFORM_ADMIN，不记录审批自由文本。


- 新增理由非空，最多 500 字。要求资格时直接创建。免资格时仅正式且有效负责人均为一人且为本人可直接执行，其他场景仅写 PENDING。直接执行不造审批单，由 B07 携带理由、审批方式及安全属性写审计。
- 待审记录保存明确字段白名单，新设备的类别 ID 在 proposed_changes.category_id，原类别策略版本在 expected_category_version。待审不占用编号。人工处理始终要求另一有效当地负责人，即便之后只剩一位负责人也不可自批。批准前重验字段及编号，重号抛 StateConflict，不自动驳回。
- 批准和驳回共用 `equipment.services._review_creation`。锁内先验证审批人，再锁定 PENDING 申请并解析申请人当前有效 LEADER 成员关系；除当前失权外，还必须满足 `membership.joined_at <= request.created_at <= ctx.now`（若成员记录带 `ended_at`，同时不得晚于该结束时间）。退出后重新加入会产生新的成员关系区间，上一段区间遗留的 PENDING 申请在批准或驳回入口均直接转为 `INVALIDATED`，不进入交叉审批、驳回写入或实际设备/类别创建。已终态申请仍先由状态检查拒绝，不被覆盖。
- 审批发现申请人失权、申请不属于当前成员关系区间、类别不再属于本实验室、资格要求变化或策略版本不匹配时返回 INVALIDATED，无人工审批结果。调用方须按实际状态处理，不能当作批准或驳回成功，也不能通过抛错撤销失效。恢复权限、重新任命负责人或重新加入均不复活旧申请。撤权 lifecycle 入口仍负责成员终止、免职和解散时的批量失效，审批兜底不替代这些主动入口。
- B07 负责绑定实际对象、Session 重验、成功审计和必要通知的原子性，B08 接入页面。此批不开放存量设备或类别安全策略变更。

### A01 最终公共契约（RES 取消扩展、EQUIP 解散预约关闭、LAB_JOIN 失效，待评审）

- `equipment.lifecycle.close_dissolved_lab_booking(*, ctx: OperationContext, lab_id: int) -> list[int]`：仅供已持公共业务事务、必要锁并完成 Session 重验及实际占用门禁的 A01 解散流程调用。要求实际启用的 `PLATFORM_ADMIN`、`ctx.scope=LAB`、`ctx.lab_id == lab_id`；在公共业务保存点内锁定目标实验室并核验真实 `ARCHIVED` 且 `archived_at == ctx.now`，不要求预先存在 `LAB_DISSOLVED` 审计行。按主键升序锁定该实验室设备，仅将 `booking_open=True` 的设备改为 `False`，其余设备不变；重复调用或已关闭设备不进入结果，返回实际变化设备 ID 的升序列表。不改设备状态、类别、策略版本及其他字段，不关闭故障、不改预约、不结束实际使用或释放 `ActiveUsage`，不追加 User 锁；内部服务不提交事务。
- 新增 AUDIT `EQUIPMENT_BOOKING_CLOSED`：由 `close_dissolved_lab_booking` 对每台实际发生 `True → False` 变化的设备在同一业务保存点内写入一条成功审计，与设备变更原子完成；单台审计失败时整批回滚。契约为 `actor_role=PLATFORM_ADMIN`、`scope=LAB`、`target_type=EQUIPMENT`、`target_id=实际变化设备 ID`、`result=SUCCESS`、`reason_code=LAB_DISSOLVED`、`before_data={"booking_open":true}`、`after_data={"booking_open":false}`，严格校验布尔值且拒绝额外字段或值类型伪造。不复用 `EQUIPMENT_EDITED`，不为未变化设备写成功审计，重复调用无新增变化及审计。A01 只消费返回 ID，不重复写该审计；本接口不生成逐台通知，解散通知由 A01 编排。
- 扩展 `RESERVATION_CANCELLED` 成功审计原因与角色映射：新增 `MEMBER_EXIT → MEMBER`、`MEMBER_REMOVED → LEADER`、`LAB_DISSOLVED → PLATFORM_ADMIN`；统一要求 `scope=LAB`、`target_type=RESERVATION`、`target_id=实际取消预约 ID`、`result=SUCCESS`、原因写入独立 `reason_code` 而非状态快照，`before_data` 为 `{"status":"PENDING"}` 或 `{"status":"APPROVED"}`、`after_data={"status":"CANCELLED"}`。原有 `LEAVE_APPROVED`（LEADER）、`OWNER_CANCELLED`（MEMBER/LEADER）、`LEADER_CANCELLED`（LEADER）及自然到期 `RESERVATION_EXPIRED`（SYSTEM/LAB、空原因码、用户保存点之前独立处理）保持不变；其他预约动作及 `DENIED`/`FAILED` 契约不放宽。A01 按实际取消 ID 写 `RESERVATION_CANCELLED`，不修改 RES 生产服务。
- 解散加入申请失效通知使用 `lab_join_request:{id}:2:invalidated`、`data={}`。首次投递须核对同一 ADMIN、LAB、请求、时间、真实成功审计、归档及申请失效状态，接收人仅为该申请人。重放沿用原回执，详情重新校验本人权限。
- 新增 AUDIT `LAB_JOIN_INVALIDATED`：完整契约为 `actor_role=PLATFORM_ADMIN`、`scope=LAB`、`target_type=LAB_JOIN_REQUEST`、`target_id=实际失效加入申请 ID`、`result=SUCCESS`、`reason_code=None`、`before_data={"status":"PENDING"}`、`after_data={"status":"INVALIDATED","invalidated_reason":"LAB_DISSOLVED"}`；仅允许上述状态转换与字段，不复用 `LAB_JOIN_REJECTED`，不允许平台管理员借此执行实验室内部审批，不记录自由文本或私人信息。A01 负责实际 `PENDING → INVALIDATED` 变更、调用本审计、向实际申请人发送必要通知并保留历史终态；原 `LAB_JOIN_APPROVED`/`LAB_JOIN_REJECTED` 白名单保持兼容。B 仅负责 AUDIT 注册及严格白名单，不修改 ORG 业务生产代码。
- 解散事务顺序：公共事务与真实身份/Session 重验 → 用户业务保存点前独立处理自然到期 → 解散保存点内实际占用门禁 → 实验室归档及成员关系结束事实 → 各模块撤权、预约取消、加入申请失效及设备预约关闭 → 实际变化对应的成功审计及必要通知 → 最终 `LAB_DISSOLVED`。任一必要状态、审计或通知失败整体回滚解散保存点；独立自然到期按外层事务实际提交结果处理。审计职责：`RESERVATION_CANCELLED`、`LAB_JOIN_INVALIDATED`、`EQUIPMENT_POLICY_INVALIDATED`、`LAB_DISSOLVED` 由 A01 写入，`EQUIPMENT_BOOKING_CLOSED` 由 B 受限服务逐台写入，不重复记录。
- BR-ORG-16 解散关闭使用独立成功动作 `FAULT_CLOSED`。审计范围为实际 `PLATFORM_ADMIN / LAB`，目标为 `FAULT_REPORT` 和实际关闭的故障 ID，原因码为 `LAB_DISSOLVED`。快照仅含锁内真实旧状态 `REPORTED` 或 `CONFIRMED` 到 `LAB_CLOSED`，排除故障描述、关闭备注及额外字段。C 的 `close_fault_for_lab_dissolution` 在同一保存点写入审计、关闭故障并删除开放标记，A01 只消费实际关闭 ID 或 `None`。

### QUAL 成员关系失效首批（M3.B03，待评审）

- `qualification.lifecycle.expire_membership_qualifications(*, ctx, membership_id) -> frozenset[int]`：可信 SYSTEM / LAB 上下文，指定真实成员关系；在公共锁和必要账号锁内、用户决定保存点前物化截至锁后时间到期的 ACTIVE 资格，返回实际变化 ID。失效时间为原 `expires_at`，原因 `EXPIRED`，清除 `active_marker`。触发 workflow 在外层事务逐条写 SYSTEM 审计和必要通知，后续预期拒绝不应丢失已发生的到期事实。
- `qualification.lifecycle.invalidate_ended_membership_qualifications(*, ctx, membership_id) -> MembershipQualificationChanges`：仅供已持公共事务、必要 User 锁并完成 Session 重验的可信 A01 workflow，在同事务终止对应成员关系后调用；要求 `ended_at == ctx.now`、`active_marker is None`。本人退出和负责人移除要求目标为 MEMBER、实验室 ACTIVE，分别核验实际 BUSINESS 身份和 `LEFT`、当地有效 LEADER 和 `REMOVED`。解散要求 PLATFORM_ADMIN / LAB、实际启用的管理员、实验室 ARCHIVED 且 `archived_at == ctx.now`、成员终止原因 `LAB_DISSOLVED`；目标可为 MEMBER 或 LEADER。不接受客户端指定撤权原因，不追加 User 锁。
- 返回不可变 `expired_ids`、`invalidated_ids`、`request_ids`，分别为自然到期资格、成员终止失效资格、受影响待审资格申请的实际变化 ID；重复调用返回空集合。未先物化的到期资格兜底分流，触发方仍需写 SYSTEM 审计与必要通知。其他成员关系不变，账号禁用、负责人降职不触发。
- 待评审 AUDIT：`QUALIFICATION_EXPIRED` 目标 QUALIFICATION、SYSTEM/LAB、`ACTIVE → EXPIRED`；`QUALIFICATION_INVALIDATED` 目标 QUALIFICATION、`ACTIVE → INVALIDATED`；`QUALIFICATION_REQUEST_INVALIDATED` 目标 QUALIFICATION_REQUEST、`PENDING → INVALIDATED`。后两者 `after_data` 额外仅含 `invalidated_reason`，`MEMBER_EXIT` 对应 MEMBER、`MEMBER_REMOVED` 对应 LEADER、`LAB_DISSOLVED` 对应 PLATFORM_ADMIN。`reason_code` 不传，不含培训证明等私人信息。服务不写审计或通知，A01 按实际 ID 逐条绑定。
- A 已正式合入 NOTICE：`QUALIFICATION_EXPIRED`、`QUALIFICATION_INVALIDATED`、`QUALIFICATION_REVOKED` 分别使用 `qualification:{id}:2:expired|invalidated|revoked`，目标为 QUALIFICATION、接收人为原 membership.user_id；`QUALIFICATION_REQUEST_INVALIDATED` 使用 `qualification_request:{id}:2:invalidated`，目标为 QUALIFICATION_REQUEST、接收人是与原受益成员账号一致的 requested_by_id；`QUALIFICATION_GRANTED` 使用 `qualification:{id}:1:granted`，事件键与审计时间、真实授予人及当前培训版本绑定。均为 LAB、空 data、固定文案、无详情链接；允许向失权或禁用的实际当事人保存，历史重放返回原回执。
- A 已确认 EQUIP 范围：免职失效当地该负责人的待审申请；退出/移除按实际结束成员关系；解散按实验室。新入口需返回实际变化 ID，调用方写审计通知；现有 `invalidate_creation_requests` 仅返回数量，不在本批泛化 B01 禁用入口。
- B03 正式主动撤销与重授 workflow：`workflows.qualification_regrant.revoke_qualification(*, request_ctx, lab_id, qualification_id)` 与 `regrant_qualification(*, request_ctx, lab_id, beneficiary_membership_id, category_id, trainer, training_date, training_evidence, expected_current_id, expected_training_version, expires_at=None)` 仅允许实际启用的当地 `LEADER` 操作当前有效成员和未归档类别，锁后重验 Session、真实角色、成员关系与目标；`expected_current_id`（打开表单时的当前有效资格 ID，允许为 `None`）和 `expected_training_version` 为必填关键字参数，workflow 在必要锁内重验两者，与当前事实不一致时抛 `StateConflict`（重授页面返回 HTTP 409 并提示刷新）。保留 `SUPERSEDED` 历史且旧记录不额外发送撤销通知；重授创建新的 `ACTIVE` 资格，同时支持临时/永久、延长/缩短；延长不误取消仍合法预约，缩短仅取消完整预约区间失去覆盖的未执行预约并写 `QUALIFICATION_LOST`。撤销影响实际预约或实际使用时按 `QUALIFICATION_REVOKED` / `QUALIFICATION_LOST` 写审计、通知并保留 `ActiveUsage`；自然到期在用户业务保存点前由 SYSTEM/LAB 优先物化，用户操作拒绝不丢失独立到期事实；必要通知失败回滚用户业务保存点。
- B03 负责人页面：`/labs/<lab_id>/qualifications/`、`/labs/<lab_id>/qualifications/<id>/`、`/regrant/`、`/revoke/` 仅开放给实际有效当地 `LEADER`；成员、跨实验室、已降职负责人及缺 CSRF 写请求均拒绝，撤销失败保留原资格，成功与重授均走正式 workflow 及正式通知，不绕过审计和权限校验。

### QUAL 策略失效原因字段与审计前置契约（M3 前置，待评审）

本批仅提供解除 #64 NOTICE 与 B02 策略失效循环依赖的最小公共契约，不代表 B02 完整业务已交付。不包含策略申请、审批、生效 workflow、设备迁移、普通归档或任何尚缺正式 NOTICE 的业务入口。

- `QualificationRequest.invalidated_reason`：`CharField(max_length=64, blank=True, default="")`，由迁移 `qualification/migrations/0002_qualificationrequest_invalidated_reason.py` 添加。既有申请状态、历史记录及授予关系不变；升级已有数据时既有记录保留且新字段为空字符串，不推断或伪造历史失效原因。策略变化场景仅持久化真实原因码 `POLICY_CHANGED`。
- 已有 `qualification.lifecycle.invalidate_ended_membership_qualifications` 在成员退出、移除或实验室解散使待审申请失效时，同时持久化对应真实原因 `MEMBER_EXIT`、`MEMBER_REMOVED` 或 `LAB_DISSOLVED`；原有 ORG 业务语义、资格失效规则、审计及通知行为不变。
- AUDIT `QUALIFICATION_INVALIDATED` 与 `QUALIFICATION_REQUEST_INVALIDATED` 在原有 `MEMBER_EXIT`、`MEMBER_REMOVED`、`LAB_DISSOLVED` 契约外，新增唯一原因码 `POLICY_CHANGED`：`result=SUCCESS`、`scope=LAB`、`actor_role=LEADER`、实际非空 `actor_id` 与合法 `lab_id`、目标类型分别为 `QUALIFICATION` / `QUALIFICATION_REQUEST`、目标为实际合法正数 ID、`reason_code` 省略或为空。`before_data` 分别严格为 `{"status":"ACTIVE"}` / `{"status":"PENDING"}`，`after_data` 严格为 `{"status":"INVALIDATED","invalidated_reason":"POLICY_CHANGED"}`；拒绝其他角色、范围、目标类型或 ID、额外字段、错误状态转换及 `DENIED`/`FAILED`。既有 `MEMBER_EXIT`、`MEMBER_REMOVED`、`LAB_DISSOLVED`、`QUALIFICATION_EXPIRED`、`QUALIFICATION_REVOKED` 契约保持不变。

### QUAL 主动撤销内部服务与审计（M3.B03，待评审）

PR #51 范围锁整改：实际当地负责人校验后先无锁预检资格及原成员关系的 LAB 范围；再以相同范围条件执行 `SELECT FOR UPDATE OF` 仅锁资格自身，锁后重新核验原成员及类别范围。调用方仍负责按公共锁序预先锁定所需成员和类别。无锁预检避免 MySQL 优化器为异实验室主键等待目标锁，加锁查询再次限制范围以防检查后变化。

- `qualification.revocation.revoke_qualification(*, ctx: OperationContext, qualification_id: int) -> QualificationRevocationResult`：受限当地 LEADER 主动撤销入口，不开放页面或完整撤销 workflow，不触碰 RES/USAGE。调用方须已持有公共业务事务、规划并锁定必要 User、成员关系、类别及资格行并完成 Session 重验；服务在保存点内用 `require_lab_leader(ctx.actor_id, ctx.lab_id)` 再次核验启用的 BUSINESS 实际当地负责人，锁定目标资格，并核验原 `membership.lab_id` 与 `category.lab_id` 均等于 `ctx.lab_id`。首次主动撤销要求原 `LabMembership` 为 `ACTIVE` 且 `active_marker=1`：原成员关系已结束时，即使遗留资格仍为 `ACTIVE` 也抛 `StateConflict` 且不覆盖历史；同一账号重新加入形成的新成员关系不得替代旧 membership，旧关系下的资格不因新关系恢复撤销资格，新关系下的合法资格仍可撤销。目标账号被禁用不等于成员关系结束，不因此禁止撤销；正式规则未对撤销设置交叉审批或禁止负责人撤销本人资格，不套用首次授予或重新授予的审批限制。无效 ID 抛 `InvalidInput`，目标不存在或跨实验室抛 `ResourceNotFound`，同实验室成员关系却绑定异实验室类别抛 `StateConflict`。
- 合法且未到期的 ACTIVE 资格转为 REVOKED，清除 `active_marker`，保存 `invalidated_at=ctx.now`、`invalidated_reason="REVOKED"`；永久资格同样可撤销。只更新状态与失效字段，保留原资格行、培训、授权及名称快照，不删除、不恢复历史资格。已到期的 ACTIVE 资格当前仅在服务内作防御性兜底，按自然到期物化为 EXPIRED（`invalidated_at=expires_at`、`invalidated_reason="EXPIRED"`），结果 `status=EXPIRED`，不得记作 `QUALIFICATION_REVOKED`；尚未生效的 ACTIVE 资格抛 `StateConflict`。已是 REVOKED 的重复调用返回 `changed=False` 及首次事实，不产生重复成功变更或通知，原成员关系后续结束也保留该合法幂等回执；其他终态（EXPIRED/INVALIDATED/SUPERSEDED）抛 `StateConflict` 且不覆盖。服务不写审计或通知，调用方仅在 `changed=True` 且结果状态为 `REVOKED` 时写 `QUALIFICATION_REVOKED`。
- **P2-01 自然到期事务边界（SDD §4.2）**：未来主动撤销 workflow 必须按以下顺序编排：①获取公共事务及必要锁；②重验 Session、实际负责人权限及目标资格归属；③在可拒绝的用户业务保存点**之前**独立调用既有 `qualification.lifecycle.expire_membership_qualifications`；④按返回的实际到期 ID 写入 SYSTEM/LAB 的 `QUALIFICATION_EXPIRED` 审计及必要通知；⑤进入用户业务保存点，执行主动撤销及相关业务联动；⑥用户操作拒绝时仅回滚用户业务保存点，独立到期事实按外层事务实际提交结果处理。`revoke_qualification` 中的到期分支仅作为防御性兜底，不得替代调用方在保存点之前的独立到期处理，不得将自然到期记作 `QUALIFICATION_REVOKED`；完整 workflow、RES/USAGE 联动与事务编排联合测试留待后续。
- `QualificationRevocationResult` 不可变字段：`qualification_id`、`status`（REVOKED 或 EXPIRED）、`invalidated_at`、`invalidated_reason`、`changed`。
- 正式 AUDIT：`Action.QUALIFICATION_REVOKED`，仅接受 `SUCCESS`、`LAB`、`LEADER`（实际非空 `actor_id`），目标 `QUALIFICATION` 为实际撤销资格 ID，`reason_code` 省略或为空；`before_data={"status":"ACTIVE"}`，`after_data={"status":"REVOKED","invalidated_reason":"REVOKED"}`。白名单严格拒绝其他角色/范围、错误目标或额外字段，不记录培训证明、私人信息、自由文本或完整撤销说明。自然到期仍使用既有 `QUALIFICATION_EXPIRED` 与 SYSTEM 身份；已合入的 `QUALIFICATION_INVALIDATED`、`QUALIFICATION_REQUEST_INVALIDATED` 契约保持不变。
- 给 A 的 NOTICE 对接事实：事件 `QUALIFICATION_REVOKED`，目标 `QUALIFICATION` 为实际资格 ID，接收人为原 `membership.user_id`，键 `qualification:{id}:2:revoked`，LAB 范围，`data={}`，固定文案且无详情跳转。首次投递绑定应核对：资格 `status=REVOKED`、`active_marker is None`、`invalidated_at == ctx.now`、`invalidated_reason == "REVOKED"`，原成员关系与类别均属于通知实验室，操作者为实际当地 LEADER；同一请求、锁后时间、操作者、角色、实验室、动作及目标的 `SUCCESS` 审计存在，`reason_code` 为空，且前后快照与上述契约完全一致。A 的 NOTICE 已按 §6 接入该契约，临时组合验证通过，待正式主线复验。C 的预约取消原因码与资格撤销使用异常联动尚未闭合，本入口不取消预约、不标使用异常、不释放 ActiveUsage，完整撤销 workflow 仍未开放。
- B03 PR #69 整改（2026-12-17）：`workflows.qualification_regrant` 的撤销与重授均改为单一外层公共事务：先规划并一次性按公共锁序获取必要 `User`（当前有效负责人、操作者、目标账号）锁，再锁定 Session、实验室、成员关系及实际目标；全部必要锁完成后采样统一决策时间 `now`，重新校验 Session、启用的 BUSINESS 实际负责人、目标资格/成员关系/类别归属及锁计划是否仍覆盖当前负责人。锁后若发现未计划负责人或目标账号范围变化，直接拒绝回滚，不在业务锁之后逆序补取 `User` 锁。
- 在该最终锁定事务内、可拒绝用户业务保存点之前，按 `now` 完整分页物化目标成员所有已到期的 `ACTIVE` 资格（SYSTEM/LAB、既有 `QUALIFICATION_EXPIRED` 审计与通知及依赖预约/使用联动）和剩余到期预约（SYSTEM/LAB、既有 `RESERVATION_EXPIRED` 审计与通知）；预约自然到期优先及完整分页保留。用户操作被预期业务拒绝时仅回滚用户业务保存点，外层仍提交独立自然到期事实、审计及通知；已到期资格进入重授路径保持 `EXPIRED` 历史并创建新 `ACTIVE` 资格，不误记为 `SUPERSEDED`、`REVOKED` 或策略失效。
- 独立拒绝/失败审计：撤销与重授在委托后重要业务拒绝及确认回滚时，事务外分别写入动作 `QUALIFICATION_REVOKED` / `QUALIFICATION_GRANTED` 的 `DENIED` 或 `FAILED` 审计，使用 `DeniedAuditContext`、`PLATFORM` 范围、`lab_id=None` 且不带客户端目标（不泄露资源/敏感字段）。`DENIED` 仅接受 `AUTH_REQUIRED`、`PERMISSION_DENIED`、`RESOURCE_NOT_FOUND`、`INVALID_INPUT`、`STATE_CONFLICT`；`FAILED` 仅接受 `SERVICE_UNAVAILABLE`、`TRANSACTION_MANAGEMENT_ERROR`。未认证时使用匿名身份；`CommitOutcomeUnknown`、已提交结果及 `PostCommitError` 不补写失败或拒绝；独立审计写入失败不改变已经确定的真实业务结果或原始异常。成功审计仍由对应 workflow 在用户业务保存点内写入一次，不重复。

### QUAL 自然到期公共接口（M3.B03，B，待评审）

- #69 重授整改：所有受影响未执行预约在独立自然到期处理后按完整原预约区间重验，不按新截止时间预筛；不再覆盖者以 QUALIFICATION_LOST 取消并按实际 ID 写审计通知。重授表单携带签名的原成员关系、类别、打开时当前有效资格 ID（允许为空）和培训版本；workflow 在必要锁内重新比较，变化时返回 STATE_CONFLICT、提示刷新，不替换新资格。历史详情 ID 不是当前资格 ID，允许从历史详情重新发起合法重授。

本批基于 `main` `be04823` 的 `feature/qualification-expiry`，仅交付 C03 统一调度可消费的候选查询与批量物化公共能力；不实现 C03 定时任务、不写审计或通知、不联动 RES/USAGE。自然到期事实仍须由协调层放在可拒绝业务保存点之前处理。

- `qualification.selectors.list_due_qualification_ids(*, now, lab_id=None, after_id=0, limit=100) -> list[int]`：只读查询，不物化。`now` 须为带时区 datetime；`lab_id` 可选且须为正整数；`after_id` 为 `0 <= id < 2**63`；`limit` 须为正整数。仅返回 `status=ACTIVE`、`expires_at` 非空且 `expires_at <= now`、`pk > after_id` 的资格，按主键升序最多 `limit` 条。不按实验室归档状态、成员关系状态或账号启用状态过滤，确保归档实验室、历史成员关系及禁用账号下已发生的真实到期不被遗漏。永久资格（`expires_at IS NULL`）、未到期资格和其他终态记录不返回。非法参数抛 `InvalidInput`。
- `qualification.lifecycle.expire_qualifications(*, ctx, qualification_ids) -> list[int]`：调用方须已持公共业务事务、必要账号锁并完成当前授权和范围重验。要求 `OperationContext`，`ctx.scope=LAB`、`ctx.actor_role=SYSTEM`；`qualification_ids` 只能为列表、元组、集合或不可变集合，元素须为正值有符号 BIGINT（`0 < id < 2**63`），重复值去重；非法输入抛 `InvalidInput`，错误范围或角色抛 `AccessDenied`。在保存点内按主键升序锁定 `pk` 在显式 ID 集合且 `membership.lab_id=ctx.lab_id` 的行，仅处理 `status=ACTIVE`、`expires_at` 非空且 `expires_at <= ctx.now` 的资格；缺失、跨实验室、未到期、永久及终态记录跳过。真实资格类别与实验室不一致时在任何写入前抛 `StateConflict`。实际变化依次置 `status=EXPIRED`、`active_marker=NULL`、`invalidated_at=原 expires_at`、`invalidated_reason=EXPIRED`，并原样保留原授权、培训及快照历史。返回按主键升序的实际变化资格 ID 列表；重复调用返回空列表。与 `expire_membership_qualifications` 复用同一状态转换核心，后者签名和行为不变。
- 职责边界：QUAL 服务只改变资格记录，不写审计或通知，不释放 `ActiveUsage`，不恢复旧预约或已终止的继续使用授权，也不把账号禁用视为成员关系结束。C03 或触发 workflow 在公共事务中锁内重验、按实验室分批查询候选，并在可拒绝业务保存点之前调用本入口；随后仅按实际变化 ID 写 SYSTEM/LAB `QUALIFICATION_EXPIRED` 审计及 A 的既有 `QUALIFICATION_EXPIRED` 通知。用户操作被拒绝时只回滚用户业务保存点，独立到期事实按外层事务实际提交结果处理。若外层整体回滚，后续调度可重新处理仍为 ACTIVE 的到期事实。完整主动撤销/重授/策略 workflow 及 RES/USAGE 联动留待后续，不在本批冒称已完成。

### EQUIP 前台写流程（B07）

`workflows.equipment` 对外提供 `create_category`、`add_equipment`、`edit_category_details`、`edit_equipment_details`、`approve_creation_request`、`reject_creation_request`。关键字参数与 B06 对应入口一致，将 `ctx` 替换为 `request_ctx: RequestContext` 和 `lab_id`。返回实际落库的类别、设备或申请。页面须区分 PENDING、APPROVED、REJECTED、INVALIDATED，禁止把失效当作批准成功。

- 由公共业务事务获取全局锁，再锁必要账号、当前 Session、实验室、成员及相关申请、设备和类别。新增时包含正式负责人，审批时从同实验室真实申请确定申请人。锁后采样、重验会话与当地角色。Session 续期、业务、成功审计及必要通知共同提交或回滚。
- 新增进入待审时只通知其他有效当地负责人，锁后重查，不能追加账号锁。没有可审批人时返回 StateConflict，不创建无人可审的待办。审批结果只通知实际申请人。直接新增和普通编辑无待审、结果通知。
- 以下为已接入 A4 的 EQUIP 事件，均使用 LAB、`target_type=EQUIPMENT_POLICY_REQUEST`、实际申请主键、空 `data={}`。键中的 id 为申请主键，文案不包含理由、设备详情或其他用户信息。

| event_type | 接收人 | event_key |
|---|---|---|
| EQUIPMENT_POLICY_SUBMITTED | LAB_LEADER，排除申请人 | `equipment_policy_request:{id}:1:submitted` |
| EQUIPMENT_POLICY_APPROVED | SUBJECT，申请人 | `equipment_policy_request:{id}:2:approved` |
| EQUIPMENT_POLICY_REJECTED | SUBJECT，申请人 | `equipment_policy_request:{id}:2:rejected` |
| EQUIPMENT_POLICY_INVALIDATED | SUBJECT，申请人 | `equipment_policy_request:{id}:2:invalidated` |

四事件已由 PR #27 合入，通知须绑定同实验室申请、实际状态及接收人，历史重放沿用 §6 约定。通知失败时业务保存点回滚。撤权触发的批量失效由对应撤权 workflow 单独协调。

### QUAL 首次取得内部服务（B10）

以下接口位于 `qualification.services`，要求调用方已在公共业务事务内按序锁定必要 User、Session 和业务记录，锁后采样时间并重验会话，再构造当地 `OperationContext`。内部服务重验当前成员、真实角色和类别归属，并使用公共业务保存点。AUDIT 与 NOTICE 由 B11 的 workflow 在同一保存点协调，调用方须以外层事务结果判断提交。

| 接口 | 参数要点 | 返回 |
| --- | --- | --- |
| `submit_qualification_request` | `ctx, category_id, trainer, training_date, training_evidence, requested_expires_at=None` | 本人待审 QualificationRequest |
| `approve_qualification_request` | `ctx, request_id` | 绑定新授予结果的 QualificationRequest |
| `reject_qualification_request` | `ctx, request_id, review_reason` | 已驳回的 QualificationRequest |
| `grant_qualification` | `ctx, beneficiary_membership_id, category_id, trainer, training_date, training_evidence, expires_at=None` | 首次 Qualification |

参数均为关键字参数。申请仅由当前有效成员为本人提交。审批要求当地有效负责人，受益成员和类别从实际申请读取，始终调用交叉审批接口，旧待审申请不得改走唯一负责人自批。直接授予他人按人工授权处理，自授只在正式和有效负责人数均为 1 时适用例外。

培训确认须为非空文本，培训日期为已完成培训的日期，永久资格截止为空，临时截止晚于锁后当前时间。批准重验存储的培训确认、当前培训版本、受益成员关系和期限。首次取得入口遇到同一成员关系及类别的既有资格历史时抛出 `StateConflict`，重新授予及其预约/使用联动由 M3.B03 实施。新增资格的生效时间和授予时间均来自 `ctx.now`，名称快照从当前实际实验室和类别读取。状态或授权拒绝时保留原申请和资格。

### QUAL 首次取得 workflow（B11，2026-12-15）

`workflows.qualification` 只协调公共事务、审计、通知和 Session 续期，业务规则全部调用 B10 内部服务。四个入口均为关键字参数，要求已验证的 `RequestContext` 和实际实验室 ID。

| 入口 | 参数要点 | 授权 |
| --- | --- | --- |
| `submit_qualification_request` | `request_ctx, lab_id, category_id, trainer, training_date, training_evidence, requested_expires_at=None` | 当前有效 BUSINESS 成员，仅为本人申请 |
| `approve_qualification_request` | `request_ctx, lab_id, request_id` | 当地有效负责人，非受益成员本人 |
| `reject_qualification_request` | `request_ctx, lab_id, request_id, review_reason` | 当地有效负责人，非受益成员本人 |
| `grant_qualification` | `request_ctx, lab_id, beneficiary_membership_id, category_id, trainer, training_date, training_evidence, expires_at=None` | 当地有效负责人；自授仅限正式和有效负责人数均为 1 的例外 |

- 锁序固定：`SystemWriteLock` → 计划内的全部 `User`（主键升序，申请提交时含全部应通知的有效负责人）→ 当前 Session → 实验室 → 这些账号在本实验室的成员关系 → 实际申请单 → 实际类别。锁后采样 `now` 并重验 Session、账号类型、当前成员关系和负责人身份；业务对象一律从服务端键解析，客户端不能自带受益人、类别或审批结论。受理后不再追加 `User` 锁：通知接收人必须是锁计划内的账号，否则整体回滚。
- 申请提交把待审申请、`QUALIFICATION_SUBMITTED` 成功审计和发给全部有效当地负责人的通知放在同一保存点；批准确认新授予资格、`QUALIFICATION_APPROVED` 审计和发给实际申请人的通知；驳回写 `QUALIFICATION_REJECTED` 与申请人通知；直接授予写 `QUALIFICATION_GRANTED` 与受益人通知。批准不再重复写 `QUALIFICATION_GRANTED`，一次操作只产生一个成功事件。
- 待审申请一律走人工交叉审批，单负责人例外只适用于直接授予，不得用于已有待审申请。旧成员关系下的历史申请在其关系结束后不能批准，重新加入后新申请绑定新成员关系，历史记录保留。
- 合法 Session 续期与业务变更同保存点，业务、审计或通知任一写入失败都会连同续期一并回滚。预期拒绝、已确认回滚、提交结果未知和提交后异常沿用第 2 节：前两者独立写 `DENIED`/`FAILED`，后两者不补写、不重放。

### QUAL 页面路由与 NOTICE 目标交接（B12，2026-12-15）

B12 只做页面与只读查询，四个写入口全部调用 `workflows.qualification`，页面层不重算事务、审批、审计、通知或 Session 续期。路由由 `qualification.urls` 提供（`app_name="qualification"`），并在 `config/urls.py` 以空前缀挂载。

| URL name | 方法与路径 | 访问主体 |
| --- | --- | --- |
| `qualification:mine` | GET `/labs/<lab_id>/my-qualifications/` | 当前有效成员；仅本人当前有效资格摘要 |
| `qualification:my_detail` | GET `/labs/<lab_id>/my-qualifications/<qualification_id>/` | 同一当前成员关系且资格仍在当前有效集合；含本人培训人、日期、证明 |
| `qualification:my_history` | GET `/me/history/qualifications/` | 已登录 BUSINESS 账号；直接使用 `list_own_qualification_history`，仅跨实验室摘要，无证明/培训人字段、无详情链接 |
| `qualification:request_create` | GET/POST `/labs/<lab_id>/qualification-requests/new/` | 当前有效成员，仅为本人提交；POST 走 B11 `submit_qualification_request` |
| `qualification:request_list` | GET `/labs/<lab_id>/qualification-requests/` | 当前有效负责人；按实验室列出申请 |
| `qualification:request_detail` | GET `/labs/<lab_id>/qualification-requests/<request_id>/` | 当前有效负责人（含已处理申请的审批职责只读访问）**或**申请受益成员关系与当前有效成员关系一致的本人；其他成员、退出后重新加入的新成员关系均 404 |
| `qualification:request_approve` | POST `.../<request_id>/approve/` | 负责人；B11 强制非受益人交叉审批 |
| `qualification:request_reject` | POST `.../<request_id>/reject/` | 负责人；原因表单校验后由 B11 校验状态与职责分离 |
| `qualification:grant` | GET/POST `/labs/<lab_id>/qualifications/grant/` | 负责人；受益人/类别选项由服务端按当前实验室有效成员和需资格类别生成，单负责人自授例外由 B11 判定 |

- 表单（`qualification.forms`）使用 `StrictForm` 拒绝额外字段；类别、受益成员均为服务端选项的 `TypedChoiceField`，伪造外实验室 ID 在表单层即 400，B11 锁内仍再次绑定真实对象。GET/HEAD 只读，POST 经 CSRF 与公共 `protected_page` 事务/异常映射；页面不自行写拒绝审计。
- 培训证明（`training_evidence`）与培训人仅出现在：受益成员本人当前成员关系下的申请详情、负责人审批详情、受益人本人当前资格详情。负责人申请列表使用独立最小投影（编号、受益人、类别、状态、提交时间），不加载培训证明、驳回原因等详情字段；历史页、列表页和跨用户响应均不输出敏感字段；模板自动转义。
- 申请详情的本人授权以申请单 `beneficiary_membership_id` 与当前 `LabMembership.pk` 相等为准，而非账号 ID：退出/被移除后旧成员关系 ENDED，页面统一 404；重新加入生成新成员关系，不恢复旧申请详情，新申请挂接新关系后可正常访问。当前有效负责人可在任一时点查看本实验室 PENDING/APPROVED/REJECTED 申请以履行审批与查询职责；降权为普通成员后该实验室范围访问立即按受益人绑定收敛，负责人路由（列表、审批、授予）返回 403。退出、被移除、实验室归档后 `get_lab_overview`/成员校验不通过，实验室范围页面统一 404。
- `qualification:my_history` 是账号级已存资格快照摘要，包含既往成员关系记录，其“有效/失效”等存储状态不代表当前仍具备该资格；当前资格以 `mine`/`my_detail` 的实时有效集合为准。

**NOTICE 目标绑定（A，配套 #34 写入校验和 #37 页面，2026-12-15）**

`notice.targets.resolve_notification_target(*, account, notification_id)` 只读解析本人通知。先核对事件、目标类型和 ID，再按通知的实验室重新授权。返回下表路由的 URL 或 `None`。历史导航不调用新事件写入校验，不改正文、已读状态或业务数据。页面独立授权。

| 事件 | `target_type` / `target_id` | 建议 reverse 与参数 | 接收人落地页 |
| --- | --- | --- | --- |
| `QUALIFICATION_SUBMITTED` | `QUALIFICATION_REQUEST` / 申请单 ID，`lab_id` 在事件数据 | `qualification:request_detail`，kwargs `lab_id, request_id` | 用 `require_lab_leader` 和 `get_qualification_request_in_lab` 校验当前当地负责人和申请归属。允许负责人兼申请人查看，禁止人工自批。已处理申请仍可查看 |
| `QUALIFICATION_APPROVED` | 同上 | 同上 | 原申请人查看结果；批准后页内可转 `qualification:my_detail`（`granted_qualification_id`） |
| `QUALIFICATION_REJECTED` | 同上 | 同上 | 申请人查看驳回原因 |
| `QUALIFICATION_GRANTED` | `QUALIFICATION` / 新资格 ID，`lab_id` 在事件数据 | `qualification:my_detail`，kwargs `lab_id, qualification_id` | 受益人本人当前资格详情；B12 无负责人资格管理详情（留 M3） |

- 批准、驳回均用 `require_lab_member` 和 `get_qualification_request_in_lab` 重查。申请的 `requested_by_id` 和受益成员的 `user_id` 均须等于接收账号 ID，且 `beneficiary_membership_id` 必须等于当前有效成员关系主键。重新加入后即使成为负责人也不恢复旧结果链接。
- 直接授予调用 `get_own_current_qualification_detail(user_id=account.pk, lab_id=lab_id, qualification_id=target, now=timezone.now())`，沿用本人当前资格集合。M3 事件不生成链接。
- 目标解析必须复用现有隐藏链接契约：接收人已退出/被移除、实验室归档、资格失效或对象跨实验室时，reverse 前的选择器/权限校验抛 `ResourceNotFound`/`AccessDenied`，`notice.targets` 返回 `None`，不新增通知直达权限。
- `QUALIFICATION_REQUEST` 不提供申请人历史申请列表页（B12 范围外）；成员关系结束后的审批类通知没有合法页面入口，按隐藏链接处理，不为此恢复旧成员访问。
- 本人历史资格通知（若 M3 产生）只有 `qualification:my_history` 摘要页，不支持定位到已离开实验室的单条详情。

## 6 leave / notice（A）

| 接口（正式入口见各行约束） | 返回 | 约束 |
|---|---|---|
| `has_approved_leave_conflict(*, membership_id, start_at, end_at, now)` | bool | 同成员同 lab；APPROVED 且适用有效区间与目标重叠，包含未来批准；PENDING 不限制 |
| `create_notification(*, recipient_id, event_type, event_key, data, ctx, target_type=None, target_id=None)` | Notification | 事件模板及字段 allowlist；唯一 recipient+event_key；不泄露私人正文；同一事务 |
| `create_notifications(*, recipient_ids, event_type, event_key, data, ctx, target_type=None, target_id=None)` | list[Notification] | 去重接收人；接收人及内容范围由调用者与 NOTICE 双方验证 |
| `workflows.announcements.publish_system_announcement(*, lab_id, event_type, event_key, data, ctx)` | Announcement | C02 唯一正式入口。仅内部合法事件，按唯一键幂等写入公告、初始修订及成功审计，禁止手动编辑 |
| `get_unread_count(user_id)` | int | 内部查询，页面从当前认证用户推导 ID |

提前结束请假保留原始时间和实际有效截止，未执行旧预约不恢复；请假审批 workflow 使用 C 实际使用冲突检查及预约取消服务。

### C02 故障恢复记录与 A03 系统公告

C02 必须在调用方业务事务内通过 `workflows.announcements.publish_system_announcement` 发布系统公告。`notice.announcements.publish_system_announcement` 仅为底层内部能力，不负责正式审计。C02 及其他业务协调方不得直接调用该底层函数绕过审计。

`fault.selectors.get_booking_recovery_in_lab(*, lab_id: int, fault_id: int, recovery_id: int) -> FaultBookingRecovery` 是已授权调用方的只读接口。三个 ID 须为正的有符号 BIGINT。恢复记录主键、所属故障和设备及设备类别的实验室范围必须同时匹配。无效 ID 抛 `InvalidInput`，缺失或不匹配抛 `ResourceNotFound`。历史查询按持久化事实绑定，设备当前预约标记、实验室归档或操作者当前权限不影响此绑定。调用方仍负责授权。

`FaultBookingRecovery` 每个 `FaultReport` 最多一条。`recovery_id` 是恢复记录主键。记录包含 `fault_id`、实际当地负责人 `reopened_by_id`、锁后实际开放时间 `reopened_at` 和 `with_repair`。C workflow 仅在 `booking_open` 实际从关闭变为开放时创建记录。`with_repair=True` 要求同一业务操作内实际修复并同时开放。维修完成事件使用该次真实故障关闭的 `closed_by_id` 和 `closed_at`。同次合并事件中，该操作者和时间须与恢复记录一致。

| 实际业务事件 | `event_type` | `data` | `event_key` |
| --- | --- | --- | --- |
| 维修完成，暂未开放 | `REPAIR_COMPLETED` | `{"fault_id": fault_id}` | `fault:<fault_id>:1:repair_completed` |
| 单独实际恢复开放，`with_repair=False` | `BOOKING_REOPENED` | `{"fault_id": fault_id, "recovery_id": recovery_id}` | `fault:<fault_id>:1:booking_reopened` |
| 同次实际维修并开放，`with_repair=True` | `REPAIR_AND_REOPEN` | `{"fault_id": fault_id, "recovery_id": recovery_id}` | `fault:<fault_id>:1:repair_and_reopen` |

同时维修并开放只生成合并公告。分步维修再开放分别在各自操作中生成公告。首次发布由 A03 根据真实故障及恢复记录核验事件类型、范围、操作者和发生时间；公告使用 `source=SYSTEM`，设备名称或资产编号从真实设备取得，FAULT 业务审计记录实际操作者，公告创建审计使用 SYSTEM/LAB。同一历史事实重放返回原公告，沿用原修订和原审计，设备改名或状态变化不改变历史内容。C02 后续 workflow 将设备状态、恢复记录、公告及成功审计纳入同一业务保存点。

维修及恢复使用 `fault.lifecycle` 中两个内部入口。调用方持公共事务及必要锁，锁后重验 Session、当地负责人及作用范围，取得 `ctx.now`，并在同一业务保存点组合必要业务审计和公告。两个入口均使用真实设备和故障 ID。

- `complete_fault_repair(*, ctx, equipment_id, fault_id, closure_note, reopen_booking=False)` 处理仍开放的已确认故障，保存关闭人、关闭时间和维修说明，并调用 #53 将设备改为可用。单独维修返回 `None`，预约保持关闭。需要同时开放时，复用实际开放门禁并返回 `with_repair=True` 的恢复记录。开放失败回滚维修。
- `reopen_fault_booking(*, ctx, equipment_id, fault_id)` 处理已修复或误报关闭后的独立开放，返回新建的 `with_repair=False` 记录。同一历史已开放且无新变化时返回 `None`。调用方只对本次返回的真实恢复记录发布恢复公告。

#### M3.C02 负责人操作入口

- `POST /labs/<lab_id>/faults/<fault_id>/handle/` 从故障详情进入，传 `decision` 和 1～500 字的 `note`。单独恢复时不传说明。只接受当前当地负责人，设备编号由服务端从本实验室的报告确定。
- `workflows.fault_lifecycle.handle_fault(*, request_ctx, lab_id, fault_id, decision, note="") -> list[int]` 复用 C 的公共事务，锁定相关用户、Session、实验室、设备、预约、使用、故障及开放标记后重验权限。先处理到期与超时，再在业务保存点中组合受限服务、正式成功审计和通知公告。返回实际取消的预约 ID。结果未知时先查询详情，不自动重试。
- 负责人操作的独立审计复用 `AuditAttempt` 及 `record_denial`。确认、误报、维修（含组合恢复）、报废、单独恢复分别映射 `FAULT_CONFIRMED`、`FAULT_DISMISSED`、`FAULT_RESOLVED`、`FAULT_SCRAPPED`、`EQUIPMENT_BOOKING_REOPENED`。已验证业务账号的重要拒绝及确定回滚的失败使用 PLATFORM / BUSINESS_USER，实验室和目标均为空，无业务快照。拒绝原因限 RESOURCE_NOT_FOUND、INVALID_INPUT、STATE_CONFLICT；失败原因限 SERVICE_UNAVAILABLE、TRANSACTION_MANAGEMENT_ERROR。未认证及越权仍使用 PROTECTED_ACCESS，未知提交和提交后异常不补写失败事件。FAULT_CLOSED 保持原受限成功契约。
- `confirm` 仅取消尚未执行的有效待审和已批准预约，逐条写 `FAULT_CONFIRMED` 原因和 `RESERVATION_CANCELLED_BY_FAULT` 通知，保留实际占用。`dismiss` 不恢复已终止的使用权，不自动开放，按误报真实接收人集合通知。`scrap` 仅归档符合门禁的已确认故障设备。
- `repair`、`reopen`、`repair_and_reopen` 分别对应仅维修、仅恢复和同次维修恢复。恢复公告绑定真实恢复记录。确认、分步和合并公告沿用本节稳定键，调用 `workflows.announcements.publish_system_announcement`。负责人操作审计和系统公告审计分别归因。

- 在同一可信事务内可调用 `fault.selectors.get_fault_dismissal_recipient_ids(*, lab_id, fault_id, now) -> tuple[int, ...]`，解析本次误报关闭的接收人。按真实报告人、关联使用人、同一次首报实际新增设备故障异常的使用人、及锁后仍未执行且未过期的同设备预约者去重，按账号主键升序。首次投递从关闭事实和成功审计确认本次操作后调用；历史重放沿用原回执。
- C 的故障确认和误报只接受开放的 REPORTED；报废只接受经过确认的开放故障及实际安全停止。内部状态变化调用 #53 设备接口，正式 workflow 单独处理实际预约取消、业务成功审计和必要通知。

### A5 LEAVE 实施细化（待全组核对）

| `leave.selectors` 内部函数 | 用途 |
|---|---|
| `has_approved_leave_conflict(*, membership_id: int, start_at: datetime, end_at: datetime, now: datetime) -> bool` | 预约提交、批准、开始使用时检查同一成员关系的有效 `APPROVED` 请假。已批准的未来请假参与，限制区间为 `[start_at, effective_end_at)`。 |
| `has_leave_request_conflict(*, membership_id: int, start_at: datetime, end_at: datetime, now: datetime, exclude_request_id: int \| None = None) -> bool` | A 提出的请假提交和审批查重接口。有效批准使用同一口径，`PENDING` 仅在其 `start_at > now` 时以原区间参与。审批时可传入锁内核验的当前申请主键以排除自身。 |

- 两个查询只按具体 `membership_id` 匹配，终态均已解除限制。目标区间取从 `now` 起的剩余部分 `[max(start_at, now), end_at)`，`end_at <= now` 返回 `False`。开始使用时传入原预约区间，即使原开始早于 `now`，仍检查剩余区间。请假与目标相邻时无冲突，已批准请假在 `effective_end_at == now` 时已失效。比较以绝对时刻为准。
- 两个查询接受正的有符号 BIGINT ID 和带时区的时间，要求目标 `end_at > start_at`。非法输入抛出 `InvalidInput`，数据库异常原样传播。分钟对齐、提交时间限制及写入状态校验由后续请假服务执行。
- 关键业务调用者依第 1、2 节持公共锁及必要行锁，重验 Session、当前账号、实验室、成员和对象，传入锁后取得的 `now`。C 从已核验的提交成员关系或真实预约取得 `membership_id`。请假审批方从真实申请取得成员关系及排除 ID。两项 ID 都由可信服务端绑定。两个查询均为只读，权限、到期状态变更、审计和通知由相应的调用路径负责。
- `LeaveRequest` 保留原始区间和实际有效截止。新建时由写服务将 `effective_end_at` 显式设为 `end_at`。数据库要求 `end_at > start_at` 和 `effective_end_at <= end_at`，并要求待审、批准记录的有效截止晚于原开始。数据库接受有效截止等于或早于原开始的终态历史记录。生效前取消和终止时 `effective_end_at` 与 `terminated_at` 的具体赋值仍待写流程评审。原区间保留、状态转换、文本校验及同成员有效申请不重叠由写服务负责，查重和写入须在同一公共锁事务内完成。
- 后续 LEAVE workflow 先用 C 的实际使用检查，存在适用冲突时拒绝批准。批准、取消全部重叠的未执行预约、成功审计和必要通知须原子提交。实际占用保留至确认实际停止。B 的禁用 workflow 取消待审请假并保留已批准请假有效期。退出、移除、解散流程终止相关未完成请假。解除限制后，已取消的预约保持取消。

### M3.A02 内部请假接口（2026-12-14，A 线实施口径）

基于 UC-22/23、BR-LEAVE-01～39。L01～L08 覆盖上方 A5 中生效前截止的待评审口径。原 start_at/end_at 不变。新建 effective_end_at=end_at。批准前的日期不证明存在授权。生效前取消或终止取 start_at，生效后提前结束或终止取锁后 now，两者 terminated_at 均取实际处理时间。自然完成保留截止，terminated_at 为空。无终态恢复。

所有写入要求调用者开启 common.business_transaction 持 SystemWriteLock。组合流程先一次锁齐相关 User（含接收人，ID 升序），再锁当前 Session、实际触发对象、成员及请假等业务记录，锁后采时并重验权限。无登录主体的 SYSTEM 不锁 Session。OperationContext 只能由已授权 workflow 构造，不能从表单构造。仅内部保存点，不提交。触发方在同一事务内按实际变化写必要审计、通知和跨模块联动，失败向外传播。未持公共锁抛 TransactionManagementError，非法参数 InvalidInput，身份失效 AuthRequired，权限不足 AccessDenied，范围不符 ResourceNotFound，状态冲突 StateConflict。未知提交结果不得自动重放。

| 接口 | 调用及范围 | 结果与重放 |
| --- | --- | --- |
| `leave.services.submit_manual_leave(*, ctx, lab_id, membership_id, start_at, end_at, reason)` | LEAVE，RequestContext，本人有效关系，严格未来、有其他有效审批人、非单负责人例外 | LeaveRequest，重复重叠拒绝，不提供批准捷径 |
| `leave.services.reject_leave(*, ctx, lab_id, leave_id, review_reason)` | LEAVE，RequestContext，其他当地有效负责人，未到开始的人工待审 | LeaveRequest，已处理拒绝 |
| `leave.services.withdraw_leave(*, ctx, lab_id, leave_id)` | LEAVE，RequestContext，本人未过期待审 | LeaveRequest，重复拒绝 |
| `leave.lifecycle.cancel_future_leave(*, ctx, lab_id, leave_id)` | LEAVE，RequestContext，本人已批准未开始 | LeaveRequest，OWNER_CANCELLED，重复拒绝 |
| `leave.services.end_leave_early(*, ctx, lab_id, leave_id)` | LEAVE，RequestContext，本人已批准且 start_at ≤ now < effective_end_at | LeaveRequest，EARLY_END，重复拒绝 |
| `leave.selectors.list_my_leave_history(*, ctx)` | 本人有效 BUSINESS RequestContext，不要求当前成员身份，不接受外传账号 | list[dict]，仅本人 ID、实验室名快照、原区间、有效截止、状态、原因、审批时间及结果文本。只读，不触发到期，不取得当前内部权限 |
| `leave.services.synchronize_due_leaves(*, ctx, leave_ids)` | C03 或协调层，SYSTEM OperationContext，显式正整数 ID 集合；LAB 只取交集，PLATFORM 仅给定 ID | set[int]，待审到开始变 EXPIRED、批准到有效截止变 COMPLETED，未到期、范围外、缺失和终态跳过 |
| `leave.lifecycle.cancel_disabled_user_pending(*, ctx, user_id)` | B01，PLATFORM / PLATFORM_ADMIN，在本事务禁用真实 BUSINESS 账号后调用，跨实验室仅该账号 | LeaveChanges，待审取消 ACCOUNT_DISABLED，未到期批准保留 |
| `leave.lifecycle.terminate_membership_leaves(*, ctx, membership_id)` | A01，LAB，已结束的普通成员关系须与 ctx.now 同时。本人 MEMBER 对应 LEFT，其他当地 LEADER 对应 REMOVED | LeaveChanges，仅该关系未完成记录，MEMBER_EXIT 或 MEMBER_REMOVED |
| `leave.lifecycle.terminate_lab_leaves(*, ctx, lab_id)` | A01，LAB / PLATFORM_ADMIN，同一授权实验室，本次已归档且 archived_at=ctx.now | LeaveChanges，仅该实验室未完成记录，LAB_DISSOLVED |

后三个受限接口先按同一范围处理已发生到期，再处理剩余记录。LeaveChanges.due_ids 与 changed_ids 分别为 SYSTEM 到期和触发业务变更的 frozenset[int]。调用方按最终状态分别审计与通知。相同事实重复调用返回空集合。仅对上述三个受限内部撤权服务，调用者权限、目标范围或可信触发事实不满足要求时，可以统一抛出 `AccessDenied`。普通对象访问仍遵循通用异常规则，功能权限不足用 `AccessDenied`，具体对象缺失或越界用 `ResourceNotFound`。组合流程在可拒绝的用户操作保存点**之前**独立运行 synchronize_due_leaves 并写 SYSTEM 审计通知，之后才进入用户保存点，退出保存点后捕获预期拒绝。被动服务内的补处理无法跨越调用者的回滚。成员结束使用返回记录的 ended_at 作为该事实的时间。第二阶段已接入 #30、#35、#38、#39、#41 所在基线的真实服务。AUTH/ORG 触发的完整撤权仍由相应流程组合。

### M3.A02 第二阶段（IN_PROGRESS，2026-12-15）

- 评审整改前定向验收 TESTED，A 实测 MySQL 147/147 通过（74.429 秒）。本次集中整改定向验收 TESTED，A 实测 MySQL 25/25 通过（14.480 秒），测试库正常销毁，增量复核 APPROVE（REVIEWED，P0/P1/P2 为 0/0/0）。
- `workflows.leave` 公开前台函数均为关键字参数，要求可信 `request_ctx`、`lab_id`。新建 `submit_leave` 另传 `start_at, end_at, reason`。其余 `approve_leave`、`reject_leave`、`withdraw_leave`、`cancel_future_leave`、`end_leave_early` 另传 `leave_id`，驳回还需 `review_reason`。成功返回 LeaveRequest，拒绝抛公共异常。服务端从真实成员关系决定身份、角色及审批方式，不从客户端接收成员 ID、审批人或时间戳。
- 公共锁内按 ID 升序一次锁定操作者、申请人和必要接收人。再锁 Session、实验室、成员、请假和审批涉及的同成员预约、时段和实际占用。预约所有人由同一具体成员关系确定。预读只规划锁，最终采时重验身份、权限、对象绑定与接收人集合，变化时拒绝，不补取账号锁。仅新申请适用 A3 唯一正式且有效负责人例外，记 SOLE_LEADER、实际执行人及决定时间。旧待审始终交叉审批。
- 人工批准与免审共用 A5 查重、USAGE 实际占用冲突查询。每轮以该轮采样时间同步本成员待处理请假及审批范围内重叠未执行预约的到期事实，逐条以 SYSTEM 审计，待审过期通知本人，自然完成不通知。用户决定在其后的保存点内执行，预期拒绝允许独立到期事实提交。批准后由 RES 按重叠 ID 取消并释放时段，LEAVE 以变化前的锁内快照和实际返回 ID 逐条核对结果，按真实 LEADER 和 LEAVE_APPROVED 审计与通知。必要写入失败整体回滚。拒绝及确认失败在外层退出后独立尽力审计，UNKNOWN 和提交后异常不重试、不记失败。
- 每轮 SYSTEM 处理结束后重新采时。若跨过锁定集合内的请假开始、批准请假有效截止、待审预约开始或批准预约开始窗口截止，先在用户保存点外补处理新到期事实，保留各轮真实时间。预约窗口复用 RES 的 START_GRACE_PERIOD，实际过期由 RES 接口决定。最多处理一轮加锁定的不同截止点数量。时钟回退或无法安全确定决定时间时抛 ServiceUnavailable，整体回滚。无新增到期事实后以最终时刻重验 Session、账号及当前成员角色，同一时刻用于业务校验、实际使用冲突、写入、成功审计、通知及续期，不重新锁 User。新申请的开始时间须严格晚于决定时刻，提前结束与取消按该时刻区分。
- 提交结果未知时保留 CommitOutcomeUnknown。确认提交后出现异常，用户操作成功沿用 PostCommitError。若用户保存点已拒绝并回滚，LEAVE 使用 PostCommitError 子类保留 HTTP 503 和 POST_COMMIT_ERROR，明确提示请假操作已被拒绝，仅在实际有独立到期变化时说明其已提交。两类异常均不自动重试或补记 FAILED。
- `leave.selectors.list_due_leave_ids(*, now, lab_id=None, after_id=0, limit=100)` 只读，按主键升序查询大于游标且待审到开始、已批准到有效截止的记录，不过滤历史关系和归档实验室。调度方按实验室分组调用 `workflows.leave.process_due_leaves(*, lab_id, leave_ids)`，此入口拥有外层事务，重取锁后时间，仅处理指定范围并返回实际变化 ID 集合。外层已有事务的调用方继续使用上表的 synchronize_due_leaves。
- LEAVE 的批量到期入口也由 C03 一次性调度统一调用，见第 7 节 USAGE 超时与 C03 单次调度。
- `/labs/<lab_id>/leave/`、`review/` 提供当前成员及当地负责人视图，`/me/leave/` 仅展示 L04 本人历史。通知提交、提前结束链接重验当地负责人，其余请假通知验证实验室和本人后链接有限历史。目标页独立授权。页面仅 POST 写入，时间输入按北京时间精确到分钟，GET/HEAD 不物化到期。
- LEAVE 和成员移除通知使用 `{target_type小写}:{id}:1:{event_type小写}`，与 ctx.event_key 一致。新增接收人校验真实状态、实验室、当事人及适用时间和原因。人工提交和提前结束通知其他有效负责人，批准、驳回、待审过期通知申请人。免审、本人撤回和生效前取消只显示操作结果，发生预约取消时另按预约通知。必要回执逐项核对事件、键、目标、范围与完整接收人集合。
- M3 的 `RESERVATION_CANCELLED` 仅新增 `data={"reason_code":"LEAVE_APPROVED"}` 固定文案，核对真实取消原因与预约者。沿用 `reservation:{id}:1:cancelled`。M2 空 data 继续有效。仅真实请假取消的两种固定正文允许相互重放，保留原文、时间和已读状态。其他模板冲突规则不变。

请假批准回执读取 `LeaveRequest.cancelled_reservation_count`。人工和免审批准都在同一业务事务内将 RES 实际返回的预约 ID 写入 `LeaveReservationCancellation`。计数 0 表示已核实没有实际取消，NULL 表示历史缺少可核对的记录。本人详情中的重新预约链接会同时核对原成员关系和设备开放状态。

### M3.A03 公告与必要通知（2026-12-16，A 线实施口径）

UC-20、BR-NOTICE-01～31、BR-FAULT-24～27。手动公告 workflow 开启公共事务，系统公告 workflow 复用 C02 的 business_transaction，不自行提交。SystemWriteLock → 按 ID 升序锁必要 User（含接收人）→ 当前 Session → 相关业务记录和公告父行 → 锁后采时、重验。协调层必须在同一事务中完成实际业务、审计和必要通知；任一必要写入失败均回滚。重复回执不重复记成功。未持公共锁 TransactionManagementError，非法参数 InvalidInput，身份失效 AuthRequired，角色不足 AccessDenied，范围外 ResourceNotFound，状态冲突 StateConflict。

| `workflows.announcements` 正式入口 | 调用条件与结果 |
| --- | --- |
| `workflows.announcements.publish_manual_announcement(*, request_ctx, lab_id, title, content)` | A03，RequestContext。lab_id=None 仅 ADMIN，非空仅当地有效负责人。纯文本 100/4000，返回 Announcement 和同事务写入的首版对应的父记录；每次新建，禁止盲重试 |
| `workflows.announcements.edit_manual_announcement(*, request_ctx, lab_id, announcement_id, expected_revision_no, title, content)` | 同权限，锁手动父记录，仅已发布且当前版本相同可编辑。返回 Announcement，重放或并发旧版本抛 StateConflict，不追加版本 |
| `workflows.announcements.withdraw_manual_announcement(*, request_ctx, lab_id, announcement_id)` | 同权限，已发布手动公告撤回，返回 Announcement。重复拒绝，重新发布新建 |
| `workflows.announcements.publish_system_announcement(*, lab_id, event_type, event_key, data, ctx)` | C02。恢复类事件通过 #50 绑定。返回 Announcement，事件绑定错误或键冲突 AnnouncementEventConflict。无人工修改、撤回 |

C02 先锁定并重验操作者、故障、设备、标记及占用，在同事务更新事实后传 LAB/LEADER OperationContext。data 只接受下列事件对应字段，ID 必须为正整数且小于 2**63。event_key 与 ctx.event_key 均为 `fault:<故障ID>:1:<小写事件名>`。核验报告人关系和设备同实验室，设备 ID 和名称从服务端读取，不使用报告正文。C 已确认事件、字段与键。

- FAULT_CONFIRMED 仅传 fault_id，要求对应确认人、确认时间等于 ctx.now、已确认故障及开放标记、设备故障停用。
- REPAIR_COMPLETED 仅传 fault_id。维修关闭且未开放，须对应关闭人、RESOLVED、关闭时间等于 ctx.now、无开放故障。
- BOOKING_REOPENED 和 REPAIR_AND_REOPEN 均只传 fault_id、recovery_id。仅 BOOKING_REOPENED 支持 DISMISSED 误报关闭后实际恢复，无需正式确认记录，须有关闭人、合法关闭时间及 with_repair=False 的真实恢复记录。误报关闭本身不发布恢复或维修公告。分步操作分别发布 REPAIR_COMPLETED 和 BOOKING_REOPENED，同时完成则只发 REPAIR_AND_REOPEN。合并键与两种分步键互斥，恢复 ID 不替换稳定键中的故障 ID 或次数。
- 同键回执须验证当前当地负责人、原事件操作者、故障及设备范围、事件时间、原始修订、模板与设备 ID。以后改名或设备状态演进不改历史。没有对应历史证据时拒绝。两种恢复事件均须核实 recovery_id 对应的真实恢复事实。调用 get_booking_recovery_in_lab 绑定实验室、故障和恢复记录。核验 reopened_by、reopened_at 和 with_repair，合并时须与维修关闭人及时间一致。首次恢复还须设备实际开放、无开放故障、无实际占用。重放核对原公告、唯一首版和原 SYSTEM 成功审计，不补写缺失审计。
- C 负责故障业务、实际预约取消、必要消息及审计原子性，只有真实取消才通知受影响人。故障业务审计保留实际负责人，系统公告审计使用 SYSTEM/LAB。

手动操作接收可信 RequestContext，锁后重验 Session、角色和对象，成功后同事务刷新 Session。页面适配层 `notice.announcement_actions.apply_manual_form` 只接受服务端确定的操作和范围。C02 在其事务内调用 `workflows.announcements.publish_system_announcement`，首次创建以 SYSTEM/LAB 记账，重放只返回原公告。必要写入失败回滚。C02 完整故障流程仍待联调。

手动写入口仅接受带 CSRF 的 POST。平台前缀为 `/announcements/manage/`，实验室前缀为 `/labs/<lab_id>/announcements/manage/`，分别要求 ADMIN 和当地有效 LEADER。后缀为 `publish/`、`<announcement_id>/edit/`、`<announcement_id>/withdraw/`。编辑必须提交 expected_revision_no，版本过期返回 409。撤回须显式确认。成功后重定向至管理详情。系统公告无 HTTP 写入口。

四项动作均为 ANNOUNCEMENT、SUCCESS、reason_code=None。仅记录实际父记录的 source、status 和最新持久化修订的 revision_no，禁止标题及正文。PLATFORM_ADMIN/PLATFORM 或 LEADER/LAB 执行 ANNOUNCEMENT_PUBLISHED（空 → MANUAL/PUBLISHED/1）、ANNOUNCEMENT_EDITED（MANUAL/PUBLISHED/n → n+1）、ANNOUNCEMENT_WITHDRAWN（MANUAL/PUBLISHED/n → MANUAL/WITHDRAWN/n）。SYSTEM_ANNOUNCEMENT_CREATED 为空 → SYSTEM/PUBLISHED/1。

`notice.announcement_queries` 为只读 RequestContext 接口，无业务锁、状态写入、通知或审计副作用。普通入口按有效登录全局或当前本地成员校验，管理权限同手动写入。身份/功能/对象错误同上。

| 完整调用 | 返回 |
| --- | --- |
| `list_announcements(*, ctx, lab_id)` | list[dict]，对应范围已发布摘要 |
| `get_announcement(*, ctx, lab_id, announcement_id)` | dict，同范围正文 |
| `list_manageable_announcements(*, ctx, lab_id)` | list[dict]，手动公告含撤回、当前状态与 revision_no |
| `get_manageable_announcement(*, ctx, lab_id, announcement_id)` | dict，同管理范围正文。撤回只读，不暴露修订内容 |

成员移除与请假事件沿用 #42，账号和资格事件分别按 #45、#47 的主线契约处理。ORG 在同事务内先写 PLATFORM_ADMIN/LAB 成功审计，再调用 notice.services。首次投递核对操作者、请求、时间、范围、对象、前后值、终态与接收人。历史重放返回原回执，保留已读状态。

- create_notifications 仅通知任免关系本人。MEMBER → LEADER 使用 `lab_membership:{membership_id}:{audit_id}:appointed`，逆向使用 `lab_membership:{membership_id}:{audit_id}:removed`。每次变化使用本次成功审计 ID。
- notify_lab_dissolved(*, ctx, recipient_ids) 使用 `lab:{lab_id}:1:dissolved`。ACTIVE → ARCHIVED 时传入预锁的本次全部当事人，含禁用账号。关系必须因 LAB_DISSOLVED 在归档时结束，排除其他历史成员。受影响的业务按实际变化分别通知。

### A4 NOTICE 实施细化（待人工确认）

- 写入入口位于 `notice.services`，未读计数位于 `notice.selectors`。A4 原有 27 种、M2 EQUIP 新增 4 种及 M3 新增 10 种固定纯文本模板除上述请假取消预约特例外只接受 `data={}`，标题、正文、范围及目标类型由事件定义约束。目标 ID 须为正整数且小于 `2**63`。目标只提供内部导航，页面每次访问均需重验权限。未读计数按有效账号及 `read_at IS NULL` 过滤，页面须从已认证的当前账号推导 ID。
- 下表的“当事人”指 workflow 从真实业务对象确定的申请人、受益人、报告人或受影响用户。NOTICE 验证当事人为存在的 BUSINESS 账号，允许保存合法的历史或失权结果。当前负责人及成员校验复用 ORG 权限接口。创建与加入事件另查真实申请的状态、范围和适用的申请人绑定。创建成功使用新实验室范围，批准前的申请和拒绝结果使用平台范围。

| `event_type` | 新写入接收人 | 范围 | `target_type` |
| --- | --- | --- | --- |
| `ACCOUNT_DISABLED`、`ACCOUNT_RESTORED` | 目标账号本人（ADMIN 或 BUSINESS） | PLATFORM | `USER` |
| `LAB_CREATION_SUBMITTED` | 有效平台管理员 | PLATFORM | `LAB_CREATION_REQUEST` |
| `LAB_CREATION_APPROVED` | 创建申请人 | LAB（申请实际创建的实验室） | `LAB_CREATION_REQUEST` |
| `LAB_CREATION_REJECTED` | 创建申请人 | PLATFORM | `LAB_CREATION_REQUEST` |
| `LAB_JOIN_SUBMITTED` | 有效当地负责人 | LAB | `LAB_JOIN_REQUEST` |
| `LAB_JOIN_APPROVED`、`LAB_JOIN_REJECTED` | 加入申请人 | LAB | `LAB_JOIN_REQUEST` |
| `LAB_JOIN_INVALIDATED` | 本次解散导致申请失效的实际申请人 | LAB | `LAB_JOIN_REQUEST` |
| `EQUIPMENT_POLICY_SUBMITTED` | 除实际申请人外的有效当地负责人 | LAB | `EQUIPMENT_POLICY_REQUEST` |
| `EQUIPMENT_POLICY_APPROVED`、`EQUIPMENT_POLICY_REJECTED`、`EQUIPMENT_POLICY_INVALIDATED` | 实际申请人（含失权、禁用、成员关系结束） | LAB | `EQUIPMENT_POLICY_REQUEST` |
| `QUALIFICATION_SUBMITTED` | 有效当地负责人 | LAB | `QUALIFICATION_REQUEST` |
| `QUALIFICATION_APPROVED`、`QUALIFICATION_REJECTED` | 资格申请人 | LAB | `QUALIFICATION_REQUEST` |
| `QUALIFICATION_GRANTED` | 当前有效当地成员中的受益人 | LAB | `QUALIFICATION` |
| `QUALIFICATION_REVOKED` | 原资格成员本人，核验实际撤销与成功审计 | LAB | `QUALIFICATION` |
| `QUALIFICATION_EXPIRED`、`QUALIFICATION_INVALIDATED` | 资格当事人 | LAB | `QUALIFICATION` |
| `QUALIFICATION_REQUEST_INVALIDATED` | 申请人且为原受益成员本人 | LAB | `QUALIFICATION_REQUEST` |
| `MANUAL_RESERVATION_SUBMITTED` | 有效当地负责人，排除预约者 | LAB | `RESERVATION` |
| `MANUAL_RESERVATION_APPROVED`、`MANUAL_RESERVATION_REJECTED`、`RESERVATION_CANCELLED`（被动取消）、`RESERVATION_EXPIRED` | 预约当事人 | LAB | `RESERVATION` |
| `RESERVATION_CANCELLED_BY_FAULT`（确认故障导致实际取消） | 受影响预约的预约者 | LAB | `RESERVATION` |
| `LEAVE_SUBMITTED`、`LEAVE_ENDED_EARLY` | 其他有效当地负责人 | LAB | `LEAVE_REQUEST` |
| `LEAVE_TERMINATED`、`LEAVE_CANCELLED_BY_DISABLE` | 受影响申请人 | LAB | `LEAVE_REQUEST` |
| `LAB_LEADER_APPOINTED`、`LAB_LEADER_REMOVED` | 被任免者 | LAB | `LAB_MEMBERSHIP` |
| `LAB_DISSOLVED` | 本次结束成员关系的全部用户 | LAB | `LAB` |
| `MEMBER_REMOVED` | 被移除成员 | LAB | `LAB_MEMBERSHIP` |
| `LEAVE_APPROVED`、`LEAVE_REJECTED`、`LEAVE_EXPIRED` | 请假申请人 | LAB | `LEAVE_REQUEST` |
| `FAULT_SUSPECTED`（首次报告） | 有效当地负责人 | LAB | `FAULT_REPORT` |
| `FAULT_DISMISSED`（确认未发现故障） | 报告人及受影响用户 | LAB | `FAULT_REPORT` |
| `USAGE_ANOMALY_USER` | 实际使用者 | LAB | `USAGE_RECORD` |
| `USAGE_ANOMALY_LEADER` | 有效当地负责人，排除实际使用者 | LAB | `USAGE_RECORD` |

- 数据库保证外键、`(recipient, event_key)` 唯一，以及目标字段同时为空或同时有效填值（非空类型和大于零的 ID）。服务另校验事件与目标类型的组合、ID 范围、固定文本长度及验证能力范围内的业务绑定。B/C 的 QUAL、RES、USAGE、FAULT 和 A 的 LEAVE workflow 须在锁内核对真实对象、状态、归属实验室和接收人。
- B07 调用 `create_notifications(recipient_ids=..., ...)` 或 `create_notification(recipient_id=..., ...)`，传表中事件及目标类型、`ctx.scope=Scope.LAB`、`ctx.lab_id=request.lab_id`、`target_id=request.pk`、`data={}`。上述四个 EQUIP 事件的稳定键为 `equipment_policy_request:{request.pk}:` 加以下后缀。提交对应 PENDING / `1:submitted`，批准对应 APPROVED / `2:approved`，拒绝对应 REJECTED / `2:rejected`，失效对应 INVALIDATED / `2:invalidated`。新增接收人按真实 EquipmentPolicyRequest 状态及 requested_by_id 校验，历史重放沿用 A4。B07 负责账号及业务对象加锁、Session 重验、锁内确定完整接收人集合及业务、成功审计、必要通知原子提交。通知详情仅向当前有效当地负责人显示 `equipment:request_detail` 链接。按通知实验室及申请 ID 重查真实申请，提交事件排除申请人，结果事件限申请人。历史链接不要求申请仍处于原状态。失权或绑定不符时保留本人正文并隐藏链接，目标页独立授权。
- B11 四事件沿用 LAB 范围及 `data={}`。新增接收人时，NOTICE 按目标主键查库，成员关系和设备类别均须属于 `ctx.lab_id`。申请的 `requested_by_id` 必须等于受益成员的用户 ID。提交绑定 PENDING 和 `qualification_request:{id}:1:submitted`，仅发给有效当地负责人，包含具备该身份的申请人。批准绑定 APPROVED 和 `qualification_request:{id}:2:approved`，驳回绑定 REJECTED 和 `qualification_request:{id}:2:rejected`，均仅发给实际申请人。
- 直接授予绑定 ACTIVE 资格和 `qualification:{id}:1:granted`，仅发给资格所绑定的当前有效当地成员，重新加入产生的新成员关系不能替代原关系。四事件均先核对稳定键，已有同语义记录按 A4 原样返回，混合批次仅对新增接收人重验对象与权限。B11 workflow 继续负责锁内对象绑定、授权、完整接收人集合及原子提交。
- 依据 BR-FAULT-25，C 的确认故障 workflow 仅在确认故障实际导致预约取消时使用 `RESERVATION_CANCELLED_BY_FAULT`，绑定受影响预约和预约者。首次疑似故障报告按 `FAULT_SUSPECTED` 通知当地负责人。通用被动取消事件 `RESERVATION_CANCELLED` 保留，故障确认的实验室公告独立实现。
- 依据 BR-USAGE-18，两种使用异常模板均要求确认实际安全停止后，由有权人员完成结束登记。仍有权限的使用者可按规则自行登记，使用者失权后由有权负责人办理。实际占用按实际安全停止与结束登记流程释放。若实际使用者同时是当地负责人，同一异常对该用户使用本人模板，负责人批次排除该用户。
- `event_key` 由可信调用方按 `实体类型:实体ID:发生版本或次数:用途` 生成，最长 191 字符。类型和用途以小写 ASCII 字母开头，只使用小写 ASCII 字母、数字及下划线。两个数字段为无前导零的正十进制数。示例 `reservation:42:1:expired`。服务拒绝大小写、空白等形式变体的非规范输入，调用方为同一业务事件保留同一键并复用已批准的实体及用途命名。批量结果按接收人首次出现顺序返回。
- workflow 持有外层 `business_transaction` 的公共写锁，按顺序获取必要账号及其他行锁，完成身份与对象授权后构造 `OperationContext`。实验室范围和生成时间分别使用 `ctx.lab_id` 与 `ctx.now`。NOTICE 使用公开的 `business_savepoint()` 校验公共写事务并保护整个批次。数据库异常和 `NotificationContractError`（含冲突）须传出外层事务，使业务变更及必要写入共同回滚。调用方只捕获已约定的 `ExpectedBusinessError`。成功审计由对应 workflow 在同一事务协调。

#### M2.P07 对接 C07、C08、C09

八类事件使用 LAB 和空 `data={}`。NOTICE 先检查稳定键，再对新增接收人查询真实目标。预约的成员关系、设备及设备类别须同属 `ctx.lab_id`。当事人取预约成员关系对应的 BUSINESS 用户，允许保存失权或禁用后的结果通知。历史重放规则见下节。

- RES 的目标为 `RESERVATION`，键为 `reservation:{reservation_id}:1:{purpose}`。人工提交、批准、驳回都要求 MANUAL，依次对应 PENDING / submitted、APPROVED / approved、REJECTED / rejected。提交排除预约者，结果仅发预约者。被动取消和过期分别对应 CANCELLED / cancelled、EXPIRED / expired，不限制审批方式。调用方判断是否为应通知的被动取消，包括 LEADER_CANCELLED 和 LEAVE_APPROVED。
- FAULT 首报目标为 `FAULT_REPORT`，键为 `fault_report:{report_id}:1:reported`。报告须为 REPORTED，设备、类别和报告人成员关系均属当地。若关联使用记录，其预约须绑定同一设备及当地成员关系。报告人若是有效当地负责人，也接收首报通知。
- USAGE 两种模板的目标均为 `USAGE_RECORD`，`target_id` 取使用记录主键。两批共用 `usage_anomaly:{anomaly_id}:1:{purpose}`，其中 ID 取 UsageAnomaly 主键。异常必须属于该使用记录，类型与用途分别为 EQUIPMENT_FAULT / equipment_fault 或 OVERDUE / overdue。通过使用记录的预约核对范围及本人身份，负责人批次排除本人。
- C workflow 继续在锁内绑定对象、判断是否首次触发、核对完整收件集合并协调事务。此处仅覆盖 #36 `7bc359e` 的 M2 调用，其他异常和故障生命周期留待 M3 对接。本批不提供页面目标链接。

#### M3.A03 故障与失权通知（2026-12-17）

沿用 `create_notification` / `create_notifications`、LAB、`data={}`。工作流在同一锁内事务完成业务变化、成功审计，再传入与 `ctx.event_key` 一致的通知键。新增接收人时核验同实验室、同请求、同操作者、同目标和 `ctx.now` 下唯一的对应 SUCCESS 审计，精确比较角色、原因及完整快照。批次失败向外传播。历史同语义回执保留创建时间及已读状态，不重新计算误报接收人。

| 事件 | 键及目标 | 首次写入 |
| --- | --- | --- |
| RESERVATION_CANCELLED_BY_FAULT | `reservation:{rid}:1:cancelled_by_fault`，RESERVATION | 仅 FAULT_CONFIRMED，LEADER。禁止再以通用取消发给原预约者 |
| RESERVATION_CANCELLED | `reservation:{rid}:1:cancelled`，RESERVATION | 按真实取消原因选择固定正文。ACCOUNT_DISABLED 对应 PLATFORM_ADMIN，QUALIFICATION_EXPIRED 对应 SYSTEM，QUALIFICATION_REVOKED、QUALIFICATION_LOST（重授缩短）、POLICY_CHANGED、EQUIPMENT_ARCHIVED（普通设备归档）对应 LEADER |
| FAULT_DISMISSED | `fault_report:{fid}:1:dismissed`，FAULT_REPORT | LEADER 已关闭且无活动故障标记。审计 FAULT_DISMISSED 仅 status 从 REPORTED 到 DISMISSED。核验后以 lab_id、fault_id、now=ctx.now 调用 C 的 `fault.selectors.get_fault_dismissal_recipient_ids`（#59）。存在新投递时，去重后的完整请求集合（含已有回执）须与查询结果相等，缺少或多出接收人均整批拒绝。纯历史重放只核对原回执语义，不重查接收人 |
| USAGE_ANOMALY_USER / USAGE_ANOMALY_LEADER | `usage_anomaly:{aid}:1:{异常类型小写}`，USAGE_RECORD 的实际主键 | ACCOUNT_DISABLED 对应 PLATFORM_ADMIN，QUALIFICATION_LOST 对应 LEADER 或 SYSTEM，POLICY_CHANGED 对应 LEADER。本人及其他有效当地负责人分批接收 |

普通设备归档（UC-10 / BR-EQUIP-08）通知原预约人，固定正文「因设备已归档，你的一项预约已取消。」使用预约的 RESERVATION_CANCELLED 成功审计，原因单列 EQUIPMENT_ARCHIVED，设备自身的归档审计不能替代预约取消审计。B02 `workflows.equipment_policy.archive_equipment` 保持真实当地 `LEADER / LAB` 权限、自然到期优先、实际占用与未结束使用/开放故障门禁，先关闭设备预约并写 `EQUIPMENT_ARCHIVED` 设备审计，再按完整分页对实际取消预约写 `RESERVATION_CANCELLED` 审计和原预约人通知；设备归档、预约取消、审计与必要通知在同一业务保存点原子完成，任一失败整体回滚。

两种取消均核对原预约者、CANCELLED、取消人及取消时间，审计 RESERVATION_CANCELLED 的原因与预约一致，快照仅 status 从 PENDING 或 APPROVED 到 CANCELLED。禁用触发时本人须已禁用。异常校验实际占用、未结束使用、已终止授权、本次 detected_at，允许保留更早的终止事实。审计 USAGE_ANOMALY_MARKED 的前值为 None，后值仅含 anomaly_type。误报和异常审计原因均为空字符串。

工作流负责准确筛选受影响对象、核对接收人全集，无其他负责人时不调用负责人批次。本批要求发出的通知不得传空接收人。已有 M2、请假和治理事件沿用原契约。主线 e1daa50 已含 #57、#59、#61、#62、#65 的正式接口，覆盖 QUALIFICATION_LOST、EQUIPMENT_ARCHIVED 及误报接收集合。

B02 策略变更与普通归档整改（PR #68，2026-12-17）：

M4 页面接入后，设备或类别策略申请在锁内将目标名称、申请时原值写入 `EquipmentPolicyRequest.comparison_snapshot`，新值继续取 `proposed_changes`。换类别时同时保存原类别和目标类别名称。旧单快照为空时保留可核验的申请值，原设置显示未知。

- `workflows.equipment_policy` 在最终外层公共事务内完成全部 User、Session、Lab、成员/负责人及实际业务对象锁定后采样统一 `now`，重验 Session、当地负责人、实际目标与作用范围，再在用户业务保存点之前按该 `now` 完整分页物化相关自然到期资格和预约（使用既有 SYSTEM/LAB 自然到期接口、审计及通知）。用户业务拒绝时独立自然到期按外层事务实际提交结果保留；自然到期不误记为 `POLICY_CHANGED` 或 `EQUIPMENT_ARCHIVED` 取消。
- 策略变更理由非空且最多 500 字，按正式规则去除首尾空白；唯一负责人直接生效路径不再跳过理由校验，合法理由持久化至实际 `EquipmentCategory` / `Equipment` 的 `last_policy_change_reason`（迁移 `equipment/migrations/0004_policy_change_reason.py`），多负责人批准生效时同样将申请理由持久化至目标记录；审批申请继续在 `EquipmentPolicyRequest.reason` 保存原申请理由。理由不写入受限审计快照。
- `EQUIPMENT_POLICY_CHANGED` 审计按变更类型采用严格最小字段白名单：类别审核方式、资格要求、培训要求分别记录 `policy_version` 与该安全属性的前后值；培训变更另记录 `training_version` 前后值；设备类别或型号变更记录 `policy_version` 与 `category_id` / `model` 的前后值；后值记录 `approval_method`（唯一负责人 `SOLE_LEADER`，多负责人交叉审批 `MANUAL`）。拒绝任意额外字段、自由文本、错误类型、错误目标或未授权角色。
- 成功审计仍由实际 workflow 在业务保存点内写入。委托后重要业务拒绝按 PLATFORM 与已核实身份独立写入 `DENIED`；确认回滚按 `FAILED`（`SERVICE_UNAVAILABLE` / `TRANSACTION_MANAGEMENT_ERROR`）独立写入；`UNKNOWN`、已提交结果及提交后异常不补写失败。独立审计失败不覆盖或改变已经确定的真实业务结果与原始异常。

#### M3.A03 资格被动变化通知（2026-12-17，待正式主线复验）

- 沿用 `create_notification(s)`、LAB、`data={}` 与固定文案，不生成详情跳转。四类事件按账号去重后必须恰有一名接收人。首次写入时原成员关系与类别均须属于通知实验室，允许原当事人已失权或禁用。历史重放按下节处理。
- 资格目标为实际 EXPIRED、INVALIDATED 或 REVOKED 的 QUALIFICATION，接收人为原 `membership.user_id`，键为 `qualification:{id}:2:expired`、`qualification:{id}:2:invalidated` 或 `qualification:{id}:2:revoked`。申请失效目标为 INVALIDATED 的 QUALIFICATION_REQUEST，`requested_by_id` 必须与原受益成员账号一致，键为 `qualification_request:{id}:2:invalidated`。
- 对照 B03 `48721dad`，调用方在同一事务先写成功审计再通知。新增到期及两类失效通知核对同请求、同时间、同操作者及角色、同实验室、同动作及目标的 SUCCESS，`reason_code` 为空。前值仅含资格 ACTIVE 或申请 PENDING 的 status。到期后值仅含 EXPIRED 的 status，失效后值另含 `invalidated_reason`，status 为 INVALIDATED。
- 自然到期仅 SYSTEM、无账号，资格 `invalidated_reason=EXPIRED` 且 `invalidated_at == expires_at <= ctx.now`，在可拒绝业务保存点之前独立处理。退出或移除要求原 MEMBER 关系本次结束、实验室有效，本人 MEMBER 退出对应 LEFT / MEMBER_EXIT，资格和申请失效均要求操作者为原成员本人且为启用的 BUSINESS 账号，当地有效 LEADER 移除他人对应 REMOVED / MEMBER_REMOVED。资格须尚未到期，失效时间与关系结束时间均为 `ctx.now`。
- 解散由启用的 ADMIN 以 PLATFORM_ADMIN / LAB 操作。实验室须 ARCHIVED，原 MEMBER 或 LEADER 关系须 ENDED 且 active_marker 为空，归档及关系结束时间均为 ctx.now。关系 end_reason、资格失效原因及两类失效审计的 invalidated_reason 均为 LAB_DISSOLVED。已到期资格仍走 SYSTEM 到期路径。
- 主动撤销按 #51 核对原有效成员关系、已生效且未到期的资格、REVOKED 终态、清空的活动标记、当次失效时间与 REVOKED 原因，允许账号已禁用。实际当地 LEADER 的成功审计须为 ACTIVE → REVOKED，后值另含 invalidated_reason=REVOKED。
- B02 策略变化导致资格和待审申请失效，分别按上述两种失效事件通知本人。核验实际 POLICY_CHANGED 原因、类别已取消资格要求或培训版本已提高、当地 LEADER 及同原因失效审计。申请须尚无审核或授予记录，最小前置为 QualificationRequest.invalidated_reason、配套 0002 迁移及 audit/qualification_lifecycle_contract.py 对两类失效的 POLICY_CHANGED → LEADER/LAB 支持。e1daa50 尚缺以上三处。原成员关系结束、解散路径不变。
- B03 重授与直接授予共用 `QUALIFICATION_GRANTED`，键 `qualification:{新资格ID}:1:granted`。首次投递给唯一当前有效受益人。绑定新 ACTIVE 行、活动标记、当前培训版本、实际授予人、授予及生效时间与 LEADER 成功审计（None → 仅 status=ACTIVE）。旧 SUPERSEDED 行不另发撤销通知。以上新增首次绑定均核对 ctx.event_key、请求、时间、实验室和审计目标，同语义历史回执按下节处理。

#### M3.A03 账号通知（B01 调用，40376fc）

B01 在同一业务事务内变更账号状态、写入成功审计后调用 `create_notification`。以实际目标账号主键 `uid` 同时作为 `recipient_id` 和 `target_id`，允许 ADMIN 和 BUSINESS 本人。使用 `PLATFORM`、`lab_id=None`、`target_type="USER"`、`data={}`，固定文案，无跳转。批量入口去重后也仅允许该本人接收。调用方将同一事件键传给 `ctx.event_key` 和 `event_key`。

| 事件及审计动作 | 稳定键 | before_data → after_data | 当前 is_active |
|---|---|---|---|
| `ACCOUNT_DISABLED` | `user:{uid}:{audit_id}:disabled` | `{"status":"ACTIVE"}` → `{"status":"DISABLED"}` | False |
| `ACCOUNT_RESTORED` | `user:{uid}:{audit_id}:restored` | `{"status":"DISABLED"}` → `{"status":"ACTIVE"}` | True |

首次投递按 `audit_id` 查询 AuditLog 主键，校验动作及完整快照（不得附加字段）、SUCCESS、空字符串 reason_code、平台范围无实验室及 USER 目标。操作者须为与目标不同的有效 ADMIN，审计 actor_role 为 PLATFORM_ADMIN，actor_id、request_id、occurred_at 分别等于 ctx 的 actor_id、request_id、now。绑定失败抛出 `NotificationContractError`，调用方须让业务、审计与通知一起回滚。

每轮状态变更使用新的成功审计主键。同键同语义历史重放沿用下节回执规则，不重验当时状态。禁用期间不可读取，恢复后本人可查询历次通知。

#### 历史通知重放（A 提议，待 B/C 人工确认）

- 可信 workflow 须先完成当前操作授权。对已存在的同接收人、同事件键通知，NOTICE 比较事件类型、实验室范围、目标、标题及正文。语义一致时返回原记录作为内部去重回执，保留其创建时间、已读状态和内容。禁用、免职、退出或原申请状态变化后，仍可对历史同语义事件取得该回执。用户读取通知、访问目标及重新执行业务均须各自完成当前授权和校验。
- 新增接收人须通过当前事件的接收资格及对象范围校验。批次混合已有与新增通知时，任一新增校验失败即整批失败，已有通知保持原值。除 M3.A02 已核实的请假取消预约固定正文兼容外，任何语义冲突均抛出 `NotificationEventConflict`，包括固定模板更新导致旧键对应的标题或正文发生变化。

## 7 reservation / usage / fault（C）

### M4 §09 故障和账号停用结果

结果页只在业务事务退出后使用本次 workflow 返回的数据。页面不根据操作前后的总数估算影响。旧调用方仍可使用 `handle_fault(...)` 获取取消预约 ID，使用 `finish_usage(...)` 获取使用记录，使用 `disable_account(...)` 获取账号。

| 业务入口 | 本次结果的依据 | 可见范围 |
| --- | --- | --- |
| 快速首报、开始检查、本人结束或负责人代结束时报告 | `report_fault(...)` 返回的 `FaultReportResult.created` 区分首报与已有报告。新增时 `effects` 记录原预约开放状态、实际占用、新增异常及站内通知是否写入。结束页面用 `finish_usage_with_result(...)` 同时取得结束记录和报告结果。 | 首报人能看到是否仍有占用及下一步操作。页面隐藏他人的身份、异常通知条数和报告内容；重复首报不会提供他人报告的详情链接。 |
| 负责人确认故障 | `workflows.fault_lifecycle.apply_fault_decision(...)` 在确认时返回 `FaultConfirmation`，包含实际取消 ID、相应通知数、公告 ID 和锁内实际占用状态。已自然到期的预约不计入取消。 | 当地负责人看到取消数、通知数和公告编号。首报阶段的异常不计入确认结果。 |
| 平台管理员停用账号 | `workflows.accounts.disable_account_with_result(*, request_ctx, target_user_id)` 返回 `AccountStateResult`。会话失效按账号版本判断；预约、待审请假、策略申请和使用异常按本次变化计数，占用按锁内仍保留的记录计数。 | 仅平台管理员可见。业务账号展示汇总，管理员账号仅展示账号、会话及其审计通知。 |

页面表单在原 POST 地址携带 `?show_result=1`，沿用 CSRF、Session 和锁内权限校验。成功回执只提供读取链接，不把影响数字放进 URL 或 Session。必要通知及成功审计仍与业务一起提交。已确认回滚、业务拒绝、提交结果未知及提交后异常分别提示；站内通知写入不代表用户已读。

### M4 事前提醒（C 调度、NOTICE 站内收件箱）

`python manage.py send_business_reminders` 可独立定时调用。以下区间以锁后服务器时间到目标时刻的**剩余时间**为准：

| 站内事件 | 收件人及窗口 | 稳定键 |
| --- | --- | --- |
| `QUALIFICATION_EXPIRING_WEEK` | 当前有限期资格持有人，超过 1 天且不超过 7 天 | `qualification:{id}:1:expires_week` |
| `QUALIFICATION_EXPIRING_DAY` | 同一资格持有人，超过 0 且不超过 1 天 | `qualification:{id}:1:expires_day` |
| `RESERVATION_STARTING_SOON` | 仍有效的已批准预约本人，开始前 30 分钟内 | `reservation:{id}:1:starting_soon` |
| `USAGE_ENDING_SOON` | 仍有真实占用、正常授权的使用人，预约结束前 15 分钟内 | `usage_record:{id}:1:ending_soon` |

四个提前量集中在 `notice/reminder_sources.py`。资格进入最后一天只发当天节点。预约提醒核对设备开放、故障、完整时段资格和已批准请假。使用授权已终止或存在异常时沿用原安全处置通知；提醒任务只写站内收件箱，不改变预约、资格、授权或占用。到达开始或结束时刻后不补发相应事前提醒。

C 在公共写锁及收件人、实际对象锁内重新核验，按 `SYSTEM / LAB`、单一真实收件人、真实目标及空 `data` 调用 `notice.services.create_notification`。收件人和稳定键共同去重；历史同语义重放保留原通知及已读时间。详情中的业务链接按当时的账号、实验室、成员关系和对象权限重新核验。

### M4 开放预约设备数与实际占用（A/B/C）

| 查询 | 调用与返回 |
| --- | --- |
| `equipment.selectors.booking_open_equipment_in_lab(*, lab_id)` | 返回当前运行实验室下同属该实验室类别的开放设备 QuerySet。A 在验证统计范围后调用 `.count()`，C 的推荐在此基础上继续筛选。数据库读取失败会抛出异常，工作台应显示“暂无法确认”。 |
| `equipment.selectors.booking_open_for_display(*, lab_id, equipment_id)` | 已验证设备归属的详情页、时段页用它查询单台设备。返回 `True`、`False` 或读取失败时的 `None`；仅确认开放时提供时段提交入口。 |
| `usage.selectors.confirmed_actual_occupation_count_in_lab(*, lab_id)` | 调用方先验证当前实验室的统计权限。一条查询返回实际占用设备数，包括已停约或使用授权已终止但现场尚未停用的设备。任何设备占用记录矛盾、类别跨实验室错绑或读取失败均返回 `None`，显示“暂无法确认”。运行实验室确无实际占用时返回 `0`；实验室不存在或已归档时抛出 `ResourceNotFound`。 |
| `usage.selectors.equipment_occupation_states_for_viewer(*, user_id, lab_id, equipment_ids, include_details=False)` | 设备发现页传入本页设备 ID，用一条查询核实角色和实际占用。默认只返回各设备的 `state`；越出当前范围的 ID 或读取失败返回 `unknown`。需要详情时复用同一查询，按当前有效成员关系和当地角色投影身份字段。 |
| `usage.selectors.equipment_occupation_for_viewer(*, user_id, lab_id, equipment_id)` | 从已认证请求取 `user_id`。服务验证当前成员关系及设备归属，结果字典的 `state` 取 `free`、`occupied` 或 `unknown`。普通成员只在本人当前成员关系确实占用时得到 `own=True`；当地负责人可得到 `username`、`usage_id`，详情路由再次验证权限。其他成员只得状态。 |

- 开放设备要求 `AVAILABLE`、`booking_open=True`，同时没有开放故障报告（`REPORTED`、`CONFIRMED`）和开放标记。没有标记的开放报告仍会阻止计入。错绑标记涉及的两台设备均排除，已关闭报告在正确移除标记后不影响计数。
- 正常占用的开放设备可以计入；本人的资格和所选时段的预约冲突属于正式预约和推荐的后续校验。开始受阻时推荐替代设备，还须确认其当前没有实际占用或矛盾记录。
- 只有一致的未结束使用、实际占用标记和 `IN_USE` 预约才显示“有实际占用”。授权终止后，现场仍在用的记录继续显示占用。矛盾记录或占用查询失败时显示“暂无法确认”，不可将未知设备计作空闲或由此得出零占用。查询结果是页面读取时的快照；提交预约、开始使用仍走原服务端 workflow。
- 预约即将开始提醒和使用即将结束提醒也核对开放故障记录及标记。单独关闭预约开关不妨碍向仍在正常使用设备的成员发送结束提醒。

### M4 工作台和同类设备推荐（本地首批，供 A/B 联调）

- A 的业务用户工作台可链接 `reverse("usage:current")`，无需当前实验室 ID。页面从登录账号取本人当前有效成员关系，结束登记和报告故障入口重新验证具体实验室、对象和身份。当地负责人监控继续使用 `usage:manage_list`。
- B 的设备预约入口在出现时段冲突时，可调用 `reservation.recommendations.recommend_for_reservation_conflict(*, user_id, lab_id, equipment_id, start_at, end_at, now)`。调用方从已认证请求取用户、从路由取实验室和设备、从合法预约表单取时段，`now` 由服务器采样。
- C 的开始受阻入口使用同模块的 `recommend_for_blocked_start(*, user_id, lab_id, reservation_id, now, start_at=None, end_at=None)`。查询核实本人已批准预约处在开始窗口内，且阻断原因确为实际占用。未另选时段时尝试原区间，已不合法则返回空列表。另选的起止须成对、落在原预约内，且仍是可重新预约的未来时段。
- 两个查询都只返回同实验室、同类别、符合条件的其他设备，最多 5 台。每项包含 `equipment_id`、`name`、`location`、`approval_mode`、`start_at`、`end_at`。推荐只读，空列表表示当前无适用推荐，权限异常沿用原页面映射。成员自行选择后，由 B 的正常预约入口 `reservation:create` 预填时间并在提交时重新校验。原预约和实际占用保持原有生命周期。

### M4 预约周视图与推荐预填跳转（B 提供）

| 入口 | 路由与参数 |
| --- | --- |
| 单设备预约周视图 | `reservation:week`，路径 `/labs/<lab_id>/equipment/<equipment_id>/week/`。可选查询参数 `week=YYYY-MM-DD`，规范到该日期所在周的周一；非法、重复或额外参数返回 400。页面按本地时区（Asia/Shanghai）展示周一至周日、每日 48 个 30 分钟时段，支持上一周、下一周和返回本周。 |
| 正常预约表单预填 | `reservation:create`，路径 `/labs/<lab_id>/equipment/<equipment_id>/reservations/new/`。GET 仅接受成对查询参数 `start_at`、`end_at`，规范值为 URL 编码的带时区 ISO 8601 时间；兼容旧版 `datetime-local` 无时区值（按当前本地时区补全）；缺一、重复、非法、未知参数或结束不晚于开始返回 400。 |

- 目标设备通过路由中的 `equipment_id` 指定；预填只初始化页面表单，不创建预约，不改变当前设备开放、实际占用或预约记录。POST 仍由原 `workflows.reservation.submit_reservation` 在服务端锁内重新校验实验室权限、资格、已批准请假、设备开放、故障、实际占用和时段冲突。
- 两个推荐场景统一使用同一跳转格式：预约提交因时段冲突返回 409 时，B 调用 `recommend_for_reservation_conflict` 生成同类设备链接；可用性查询冲突和创建页冲突推荐共用 `reservation.prefill.create_prefill_url(*, lab_id, equipment_id, start_at, end_at)`；C 的开始受阻入口调用 `recommend_for_blocked_start` 取得推荐后也使用同一函数生成链接。生成格式由 `reservation.prefill.prefill_query` 统一，只包含 URL 编码的 `start_at` 与 `end_at`；不得携带 `slot_starts`、其他表单字段或用户隐私数据。
- 示例（Asia/Shanghai）：

```text
/labs/1/equipment/2/reservations/new/?start_at=2026-12-21T10%3A00%3A00%2B08%3A00&end_at=2026-12-21T11%3A00%3A00%2B08%3A00
```

- 规范生成值始终为 URL 编码后的带时区 ISO 8601（如 `2026-12-21T10:00:00+08:00`，编码后 `2026-12-21T10%3A00%3A00%2B08%3A00`）；页面输入框仍以本地 `datetime-local` 显示，并兼容旧版无时区查询值。周视图的连续选段通过可选隐藏字段 `slot_starts` 提交逗号分隔的 30 分钟时段起点；契约要求严格按用户提交顺序排列、严格升序、不重复、相邻起点恰好间隔 30 分钟且首尾与 `start_at`/`end_at` 一致，实现不得通过静默排序接受乱序输入。普通手填时间可不带该字段。周视图可选时段另提供同契约的预约页预填链接；可用性查询页的冲突推荐链接也使用规范预填格式。页面当前占用和开放状态仅供参考，正式预约与开始使用仍由服务端重新校验。
- 周视图选段提交失败后进入普通预约创建页时，必须移除失效的 `slot_starts` 隐藏选段数据，普通表单以用户当前手动输入的开始和结束时间为准；周视图提交仍严格验证选段连续性、顺序、去重及与起止一致。日期/时间解析、时区和运算遇非法格式、格式正确但实际不存在日期（如 `2026-02-30`、非闰年 2 月 29 日）、非法月/日/时/分或超范围转换，统一转为 `InvalidInput`/页面 400 安全提示，不产生 HTTP 500，也不得捕获所有 `Exception` 掩盖程序错误。
- 查询可用时段页按钮文案为“下一步：确认预约”，仅跳转/进入预约确认页；确认页按钮文案为“正式提交预约”，周视图页按钮为“正式提交预约”，实际提交行为不变。同类设备推荐展示 `approval_mode` 对应“人工审批（MANUAL）/自动审批（AUTO）/暂无法确认”，复用设备审批策略口径不新增规则；无推荐结果明确显示“当前没有符合条件的同类设备”，推荐查询不可用时明确显示“推荐查询暂时不可用”，不泄露其他成员预约、使用或身份信息。
- 需 C 联调确认：C 的开始受阻推荐页使用上述 `create_prefill_url`（不自行拼接无时区 `datetime-local` 查询串），点击推荐设备后进入 B 的 `reservation:create` 并预填原时段；提交时仍由 B 的服务层重新校验权限、资格、请假、设备开放、故障和冲突。C 侧页面不得依赖 B 的预填作为授权或成功凭据。截至本轮整改，C 当前 `usage` 页面尚无开始受阻推荐入口/推荐列表渲染，B 已完成 `recommend_for_blocked_start` 与预填链接服务侧测试，实际页面联调待 C 提供入口与测试数据，不修改 C 业务分支。

### 基础占用与故障接口

| 函数候选 | 返回 | 约束 |
|---|---|---|
| `has_reservation_conflict(*, equipment_id, start_at, end_at)` | bool | 有效 slot 冲突；须先处理相关到期，读路径仅按有效事实判断，不以实际占用替代预约区间 |
| `allocate_reservation_slots(reservation_id, *, ctx)` | list[ReservationSlot] | 已授权 APPROVED 状态，同 txn 全部占用创建，DB unique 防重叠 |
| `release_reservation_slots(reservation_id, *, from_at=None, ctx)` | int | 未执行取消/过期全部释放；提前结束仅 ceil30 及之后、原 end 之前 |
| `list_unstarted_reservation_ids(*, lab_id, membership_id=None, equipment_id=None, start_at=None, end_at=None)` | list[int] | 已授权实验室内的 PENDING/APPROVED 候选，按主键升序，只读 |
| `cancel_unstarted_reservations(*, reservation_ids, reason_code, ctx)` | list[int] | 先由调用方同步到期，取消仍未执行的记录并释放时段，返回实际取消 ID |
| `expire_reservations(*, now, reservation_ids, ctx)` | list[int] | SYSTEM / LAB，仅显式 ID，原子过期并释放时段，返回实际过期 ID |
| `get_active_usage(equipment_id)` | UsageRecord or None | 内部读取，不授权页面访问 |
| `has_active_usage_in_lab(lab_id)` | bool | 判断实验室解散前置条件 |
| `has_active_usage_for_member(membership_id)` | bool | 判断成员正常退出/移除前置条件 |
| `has_usage_leave_conflict(*, membership_id, start_at, end_at, now)` | bool | 同成员同 lab 的未结束实际使用，预约区间重叠或存在未结束超时使用 |
| `mark_usage_anomaly(*, usage_id, anomaly_type, occurred_at, ctx)` | UsageAnomaly | (usage,type) 唯一；首次终止授权时间/原因不可复活；通知/审计；不得释放 ActiveUsage |
| `finish_usage(*, usage_id, condition, remark, reason, ctx)` | UsageRecord | 本人有效身份或当地负责人、确认实际安全停止；处理此前到期/超时；释放实际与完整剩余 slot；发现故障由 workflow 协调 |
| `get_open_fault(equipment_id)` | FaultReport or None | 对已授权设备同时核对开放报告和 ActiveFault。两侧均无待处理记录时返回 None；缺失、重复、错绑或残留的标记抛出 ServiceUnavailable。 |
| `report_fault(*, equipment_id, description, occurrence_stage, usage_id=None, ctx)` | FaultReportResult | 有效当地成员（或合法代结束流程），锁内校验有效实验室、设备同 lab 且非 ARCHIVED；不要求资格、有效预约、开始窗口、无请假冲突或空闲；可选 usage_id 必须由服务端核实关联及授权，不允许借此读他人记录；同设备开放事件唯一；重复提示、原报告不覆盖；C 创建 FaultReport 与 ActiveFault，返回 FaultReportResult(report, created) 供同事务的故障 workflow 完成联动 |
| `close_fault_for_archiving(*, equipment_id, reason, ctx)` | None | 有权归档且无未结束实际使用；报废非修复 |
| `fault.services.close_fault_for_lab_dissolution(*, equipment_id: int, ctx: OperationContext)` | `int \| None` | A01 在本次已归档的同一事务内逐设备调用，返回实际关闭的故障 ID。无开放故障返回 None |

A01 先持公共写事务和必要锁重验 Session、实际启用的 ADMIN 及实验室范围，并在归档前检查全实验室无未结束实际使用。`close_fault_for_lab_dissolution` 重验 `PLATFORM_ADMIN / LAB`、`ARCHIVED`、`archived_at == ctx.now` 及设备和类别范围。开放故障与 `ActiveFault` 必须一致。服务只将 `REPORTED` 或 `CONFIRMED` 改为 `LAB_CLOSED`，记录真实关闭人和时间，移除对应开放标记并保留历史。设备停约由 `equipment.lifecycle.close_dissolved_lab_booking` 负责。

B 在 `cbe59f0` 注册 `FAULT_CLOSED`。成功审计使用 `PLATFORM_ADMIN / LAB`、真实 `FAULT_REPORT` 及 `LAB_DISSOLVED` 原因码。快照为锁内真实旧状态 `REPORTED` 或 `CONFIRMED` 到 `LAB_CLOSED`，只含 `status`。C 在服务内按实际变化写一次，与故障关闭和开放标记删除一起提交或回滚。A01 只消费实际关闭 ID 或 None，并协调必要通知。此关闭分支不生成维修、报废或恢复开放公告。

### RES 未执行预约取消与到期

- `reservation.selectors.list_unstarted_reservation_ids` 按预约成员关系、设备和设备类别共同核对实验室。可进一步绑定具体成员关系和设备。时间参数成对提供时使用带时区的原区间半开重叠，不要求查询时间对齐时段。查询包含仍存为 PENDING/APPROVED 的到期候选，供协调层先物化到期。按具体成员关系处理请假、退出和移除，按实验室处理解散，按设备处理故障确认。
- 两个写入口位于 `reservation.services`，要求调用者持公共写事务。协调层先在锁内重验真实主体、触发对象、实验室和受影响范围，使用一个锁后时间快照并传入已授权的显式 ID。输入去重，返回实际变更的预约 ID，按主键升序。IN_USE、终态和实际使用占用不变。全量释放复用 `release_reservation_slots`，任一释放失败使整个批次回滚。
- `expire_reservations` 仅接受 SYSTEM / LAB，`now` 与 `ctx.now` 须为同一时刻。PENDING 在 `start_at <= now` 时过期，APPROVED 在 `start_at + 15 分钟 <= now` 时过期。未到期、缺失、跨范围及不适用的状态跳过。过期不写取消人、取消时间或取消原因。
- `reservation.selectors.list_due_reservation_ids(*, now, lab_id=None, after_id=0, limit=100)` 按上述时间规则只读查询，按主键升序分页。`workflows.reservation_expiry.process_due_reservations(*, lab_id, reservation_ids)` 每批最多 100 个显式 ID，按已解析的实验室范围锁定，锁后取时，返回实际变化 ID。释放时段、SYSTEM 审计及必要通知原子写入。可信协调方可在取得所需账号和业务对象锁后、用户保存点之前调用 `expire_reservations_with_events(*, ctx, reservation_ids)`。
- `cancel_unstarted_reservations` 对缺失或越界 ID 整批抛 `ResourceNotFound`，对尚未物化的已到期预约抛 `StateConflict`。确认本批原因与上下文角色的对应关系为 `LEAVE_APPROVED`、`MEMBER_REMOVED`、`FAULT_CONFIRMED` 对应 LEADER，`MEMBER_EXIT` 对应 MEMBER，`LAB_DISSOLVED` 对应 LAB 范围内的 PLATFORM_ADMIN。触发业务负责进一步核验实际对象与权限。取消记录保存实际取消人、时间及受限原因码。
- 触发 workflow 是预约取消审计与通知的唯一生成层，按实际取消 ID 写入。同一入口中的独立到期协调逻辑仅按实际过期 ID 写 SYSTEM 审计和必要通知，并在用户操作保存点之前运行。正式故障确认用 `RESERVATION_CANCELLED_BY_FAULT`，其他被动取消用 `RESERVATION_CANCELLED`。`RESERVATION_CANCELLED` 已补齐 `MEMBER_EXIT`、`MEMBER_REMOVED`、`LAB_DISSOLVED` 白名单（见 A01 最终公共契约）；`RESERVATION_CANCELLED_BY_FAULT` 等其他动作及原因联调仍待后续。RES 内部服务只写预约及其时段。

- 主动撤销资格、资格重授后丧失完整预约区间覆盖、实际设备策略变化，分别由当前当地负责人以 `QUALIFICATION_REVOKED`、`QUALIFICATION_LOST`、`POLICY_CHANGED` 取消实际受影响的未执行预约。触发 workflow 先复核各预约的完整业务条件和独立到期，再以显式 ID 调用，并按实际变化组合审计及必要通知。RES 重验当地负责人，核对预约成员关系、设备和类别同属该实验室。自然资格到期仍以 SYSTEM 使用 `QUALIFICATION_EXPIRED`。`affected_user_id` 仅限 `ACCOUNT_DISABLED`。
- UC-10 普通设备归档使用 `EQUIPMENT_ARCHIVED`，由真实当地 LEADER 在公共事务中先物化预约自身到期，再在同一业务保存点保存设备归档状态、写设备成功审计并调用原预约取消入口。RES 在加预约锁之前核对整批 ID 都属于同一台当地设备，核验设备已关闭预约并归档、同请求及同锁后时间有真实普通归档审计，且没有实际占用、未结束使用或开放故障。调用方仅对实际取消预约写 `RESERVATION_CANCELLED` 成功审计和原预约人通知。
- 对 B01 禁用调用，`cancel_unstarted_reservations(*, reservation_ids, reason_code="ACCOUNT_DISABLED", ctx, affected_user_id)` 要求 LAB 范围的启用平台管理员、本实验室真实启用的成员关系及已禁用的 BUSINESS 账号，只取消所传 ID 中仍未执行的预约。所有预约须属于该账号的同一成员关系。调用方先处理独立自然到期，并在同一禁用事务内按实际取消 ID 写审计及通知。
- `reservation.selectors.list_unstarted_reservation_details(*, lab_id, membership_id=None, equipment_id=None, category_id=None, after_id=0, limit=100)` 为已授权协调方提供真实 ID、成员关系、设备、原预约完整区间和状态。读端按主键升序分批，写入前重新检查当前资格、设备和业务范围。该查询含尚未物化的到期候选。
- `usage.selectors.list_actual_usage_details(*, lab_id, membership_id=None, equipment_id=None, category_id=None, user_id=None, after_id=0, limit=100)` 提供真实使用、原成员关系、设备、使用者、开始及预约截止时间、授权终止字段。查询仍实际占用的使用，保留已禁用账号和已结束成员关系对应的实际使用事实。全程只读。

### USAGE 账号、设备策略和资格失权异常

- `workflows.usage_overdue.mark_usage_anomalies_with_events(*, ctx, usage_ids, anomaly_type, occurred_at=None, affected_user_id=None)` 接受单实验室最多 100 个已核定的显式使用 ID，按主键顺序返回本次新增异常对应的使用 ID。调用方先锁定必要账号（按主键顺序）、Session、实验室及相关业务行，并重验真实身份、触发对象与受影响范围。本入口使用公共事务的业务保存点。
- `ACCOUNT_DISABLED` 要求启用的真实平台管理员，以及与所有 ID 绑定的 `affected_user_id` 已是禁用的 BUSINESS 账号。`affected_user_id` 仅限 `ACCOUNT_DISABLED`，其他异常须保持为 `None`。`POLICY_CHANGED` 和人工 `QUALIFICATION_LOST` 要求当地有效负责人。自然资格到期继续走现有 SYSTEM 入口。成员退出和移除另待确认已结束的成员关系绑定与操作者。
- 锁内重新核对预约成员关系、设备和类别均在同一实验室，且 `IN_USE`、未结束的实际使用与 `ActiveUsage` 一一绑定。合法已停止项跳过，目标越界或占用不一致时整批拒绝。省略发生时间时取 `ctx.now`，否则要求有时区且介于实际开始与检测时间之间。调用方先处理独立的自然到期事实。保留实际占用、原预约和已有授权终止原因。
- 仅在新增异常时写 `USAGE_ANOMALY_MARKED`，记录真实操作者、`USAGE_RECORD` 及实际使用 ID、`SUCCESS`、空原因码、`before_data=None` 与只含 `anomaly_type` 的 `after_data`。本人用 `USAGE_ANOMALY_USER`，其他有效当地负责人用 `USAGE_ANOMALY_LEADER`，同一事件键 `usage_anomaly:{anomaly_id}:1:{anomaly_type 小写}`。异常、首次终止授权、成功审计与必要通知共用保存点，成功回执未获确认即回滚。B 的审计白名单及 A 的通知校验待正式接入，本批先验证 C 端。

### USAGE 超时与 C03 单次调度

- 本人或负责人结束登记先锁定原预约成员关系及设备类别相关的 ACTIVE 临时资格和可能受影响的预约、时段、使用记录，并在锁齐后以同一决策时间重验 Session、当前角色、目标。若相关资格已到期，以 SYSTEM/LAB 复用 `expire_qualifications_with_events`，先物化资格到期及使用失权，再补记超时，最后进入实际安全停止的业务保存点。已确认未提交的必要审计或通知失败回滚整笔事务；普通业务拒绝保留独立到期事实。已结束记录不补造实际占用或异常。

- `usage.selectors.list_due_usage_ids(*, now, lab_id=None, after_id=0, limit=100)` 只读查询 `reservation.end_at <= now`、仍实际占用且未记录 OVERDUE 的使用。`workflows.usage_overdue.process_due_usages(*, lab_id, usage_ids)` 接收至多 100 个显式 ID，锁后重验使用、预约、实际占用和当地负责人，按实际新产生的异常返回使用记录 ID。
- 调度与前台使用流程共用超时协调。首次 OVERDUE 的 `occurred_at` 是原预约截止，`detected_at` 是锁后时间。保留更早的终止授权事实。`USAGE_OVERDUE` 的 SYSTEM 审计、本人通知及其他有效当地负责人通知与异常同行提交。保留 `ActiveUsage`、预约时段与使用状态，直到授权的安全停止登记。
- `python manage.py process_due_events --batch-size 25 --max-batches 10` 使用同一个只读候选时间，独立限制每种业务的页数，分别按实验室调用 LEAVE、RES、QUAL、USAGE worker。每页至多 100 个对象，最终输出实际变更数。批次提交结果不明或后续处理失败时向调用方传播异常；已独立提交的前批不回退，本次也不自动重试。
- QUAL 自然到期的查询、物化和本人事件已经具备。C 的内部 `workflows.qualification_expiry.process_due_qualifications(*, lab_id, qualification_ids)` 按真实资格 ID 在 SYSTEM/LAB 事务内复验失效事实、预约完整区间与实际使用，按实际变化组合事务。依赖预约取消与真实使用失权异常的正式审计和通知与资格状态原子提交。每种业务有独立分页预算。资格到期与使用超时同时积压时先处理资格。若下批才发现更早的真实资格截止，仅限新写入的 SYSTEM 资格失效异常将授权终止时间前移至更早事实，保留两种异常记录。不得推迟或恢复授权，不自动释放实际占用。

C 主责的 `workflows/fault.py` 是首次报告事件的唯一协调者。其内部 `report_fault_in_transaction` 与 C 服务 `report_fault` 接受相同的关键字参数，返回相同的 FaultReportResult，要求调用方持有已授权外层事务。普通报告使用自己的外层事务，开始/结束使用入口在原有已授权事务和保存点内复用同一协调逻辑。C 的 `report_fault` 返回 `FaultReportResult(report: FaultReport, created: bool)`，此结果仅供内部使用。created=True 时，协调者调用 B 的 `mark_equipment_suspected_fault`、C 的 `mark_usage_anomaly`（有实际使用时），并调用 A 的 NOTICE 与 B 的 AUDIT 各记录首次报告应有的消息与成功审计。使用异常为独立事件，按自身规则去重、通知及审计。created=False 时保留原报告并提示已有事件，跳过首次报告全部联动。故障确认时才批量取消未执行预约。

EQUIP 的受限写入口位于 `equipment.services`。协调者锁内重验 Session 和实际报告对象，确认 `created=True` 后，在同一公共业务事务和保存点调用该入口。入口重验实验室、成员角色和设备归属，仅写入状态及预约开放标记。跨实验室或有效范围不存在时抛出 `ResourceNotFound`，归档设备抛出 `StateConflict`，角色不符合时抛出 `AccessDenied`。

开始入口先重验当前会话、成员、本人预约与设备范围，处理相关到期事实，再根据是否发现故障分支：发现故障按 report_fault 的独立授权条件处理；正常开始才校验 APPROVED、窗口、资格、请假、健康、开放、实际占用。普通报告入口无需预约。归档或无权目标拒绝报告；报告成功或已有开放事件均不创建使用记录，不得作为一般开始失败抛异常导致报告回滚。重复报告不新增成功上报通知。结束发现新故障时先按报告和实际停止事实协调，确认结束后仍不得自动恢复预约开放。

### M2 RES / USAGE / FAULT 写流程与交接

- `workflows.reservation` 提供 `submit_reservation(*, request_ctx, lab_id, equipment_id, start_at, end_at)`、`approve_reservation(*, request_ctx, lab_id, reservation_id)`、`reject_reservation(*, request_ctx, lab_id, reservation_id, reason)` 和 `cancel_reservation(*, request_ctx, lab_id, reservation_id, reason="")`。审批使用已保存的人工待审状态，重验当前全部安全条件。负责人取消他人预约时须登记理由，存入预约的 `cancellation_note`，审计只保存原因码。
- `workflows.usage.start_usage(*, request_ctx, lab_id, reservation_id, fault_description=None)` 正常开始返回实际 `UsageRecord`，发现故障返回 `FaultReportResult`。开始状态与 15 分钟窗口独立验证，资格覆盖原预约，批准请假检查剩余区间。发现故障分支按实际故障授权处理，不创建使用记录。
- `workflows.usage.finish_usage(*, request_ctx, lab_id, usage_id, condition, confirmed_stopped, remark="", reason="", fault_description=None)` 要求确认实际安全停止，代结束由当前当地负责人记录理由。按 30 分钟边界只释放完整剩余预约时段。发现新故障时先调用 `workflows.fault.report_fault_in_transaction`，由服务端绑定实际使用记录，再结束实际占用。
- 关键写入按公共锁、相关 User 主键升序、Session、实验室及业务行顺序执行。锁后核实身份和范围，独立 SYSTEM 到期在用户保存点前处理。必要审计动作未发布时，对应普通预约或使用写入返回 `ServiceUnavailable`，不产生未审计的成功结果。

#### 已随 #38 合入的 RES / USAGE 成功审计

目标使用同一 LAB 范围内的实际预约或使用记录，状态与固定枚举取锁内结果。自由文本、账号凭据、请假私人理由和故障描述禁止写入。已合入的 RES 请假取消、到期审计与 C08 审计继续复用。

| 动作 | 目标及角色 | before_data | after_data 和原因码 |
| --- | --- | --- | --- |
| `RESERVATION_SUBMITTED` | RESERVATION，实际 MEMBER 或 LEADER | None | `status` 为 PENDING 或 APPROVED，`approval_method` 为 MANUAL、AUTO 或 SOLE_LEADER，待审仅 MANUAL |
| `RESERVATION_APPROVED` / `RESERVATION_REJECTED` | RESERVATION，实际当地 LEADER | `status=PENDING` | 仅 `status=APPROVED` / `status=REJECTED` |
| `RESERVATION_CANCELLED` 增量 | RESERVATION，本人 MEMBER/LEADER 或当地 LEADER | 实际 PENDING / APPROVED | `status=CANCELLED`，原因码 `OWNER_CANCELLED` 或 `LEADER_CANCELLED`，保留既有 `LEAVE_APPROVED` |
| `USAGE_STARTED` | USAGE_RECORD，实际 MEMBER 或 LEADER | None | 仅 `start_condition=NORMAL` |
| `USAGE_ENDED` / `USAGE_ENDED_BY_LEADER` | USAGE_RECORD，本人 MEMBER/LEADER 或代办 LEADER | None | 仅 `end_condition=NORMAL/FAULT` 和 `end_method=OWNER/LEADER`，动作与办理方式匹配 |
| `USAGE_OVERDUE` | USAGE_RECORD，SYSTEM | None | 仅 `anomaly_type=OVERDUE` |

#### C 写流程拒绝、失败与到期回执

- 调用方在公共外层事务退出后使用 `audit.services.record_denial`。已核实的非授权类业务拒绝记录 `DENIED`；如果同一请求先处理了独立 SYSTEM 到期，用户业务拒绝也可在 `COMMITTED` 回执后记录。已确认失败仅凭 `ROLLED_BACK` 回执记录 `FAILED`，原因码为 `SERVICE_UNAVAILABLE` 或 `TRANSACTION_MANAGEMENT_ERROR`。`UNKNOWN` 和 `PostCommitError` 均按 §2 处理。
- 认证、权限拒绝仅写 `PROTECTED_ACCESS`。其他拒绝或失败使用该入口的业务动作、已核实的基础身份、PLATFORM 范围和空快照。可选目标限已授权的真实预约或使用记录。提交新预约、开始使用和首报没有相应的已持久化目标时省略目标。代结束动作取锁内核实的办理方式。
- `expire_in_scope` 按每个实际过期的预约核对 SYSTEM 成功审计和必要通知回执。任一回执缺失、对象或接收人不符，或必要写入异常，整批回滚预约状态、时段、审计和通知。

#### NOTICE 的目标与收件范围

- 人工预约待审目标为实际 RESERVATION，通知有权审批的有效当地负责人，排除申请人。`reservation:<id>:1:submitted`。审批结果、负责人取消他人的预约和自然过期通知预约人，目标仍为实际 RESERVATION，稳定用途分别为 `approved`、`rejected`、`cancelled`、`expired`。本人取消以操作结果反馈。
- `FAULT_SUSPECTED` 目标为首次实际 FAULT_REPORT，通知有效当地负责人，键为 `fault_report:<report_id>:1:reported`。确认故障的取消与系统公告属于 M3。
- `USAGE_ANOMALY_USER` 与 `USAGE_ANOMALY_LEADER` 目标为实际 USAGE_RECORD。前者发给实际使用人，后者发给有效当地负责人，若使用人也是负责人则从后一批排除。键分别为 `usage_anomaly:<anomaly_id>:1:equipment_fault` 或 `usage_anomaly:<anomaly_id>:1:overdue`，仅实际新增同类异常时写入。
- 收件箱按页核对本人通知，详情按单条核对，再按 RES、USAGE、FAULT 目标页的当前对象范围生成设备摘要与链接。待审预约、负责人的使用异常和疑似故障走当地负责人链接；预约和使用本人通知绑定原成员关系。误报结果的故障详情链接只对当前原报告成员关系显示。退组、重入、降权、归档、对象不匹配或目标已不可见时，保留通知原文，隐藏设备摘要和链接。目标页独立授权。故障确认公告的摘要来自已发布的系统正文，保留发布时的设备名称。
- A 在 NOTICE 服务层重验具体目标、事件、实验室和接收人。目标链接只在当前权限允许且页面存在时生成。通知本身按接收人保留，不授予新权限。
- 暂无有效负责人时，合法首报仍持久化故障和开放标记，关闭设备预约，写成功审计。若有受影响使用者，标记异常、保留实际占用并通知本人。负责人通知只按实际有效负责人生成。确认故障等负责人操作仍要求有效当地负责人。
- RES、USAGE、FAULT 的页面 POST 仅接受该操作表单声明的字段和 CSRF token。设备归属、审批对象、实际使用对象和办理方式从路由及服务端授权状态取得。

### EQUIP 故障相关受限状态与归档接口（M3.B02，待评审）

PR #53 整改：设备状态实际变化要求对应本次确认/关闭操作者与 `ctx.actor_id` 一致、时间等于 `ctx.now`，并按 `(reported_at, pk)` 核对设备最新故障；重复合法调用不产生变化。单独重新开放使用最新历史关闭事实，允许其他有效当地负责人操作，不要求历史关闭时间等于当前时间。开放及报废归档均拒绝 ActiveUsage、未结束 UsageRecord 或仍处于 IN_USE 的预约；维修完成仅恢复设备健康，不释放实际占用或自动开放预约。

`equipment.services` 新增五个受限写入口，均不提供任意状态写入，也不修改 `FaultReport`、`FaultBookingRecovery`、预约、`UsageRecord` 或 `ActiveUsage`。共同前置：调用方持公共写事务及必要锁并重验 Session/账号；`ctx` 为有效 `LAB` 范围且当前有效当地 `LEADER`；设备及类别同属 `ctx.lab_id`；`fault_id` 为该设备同实验室的真实故障记录，状态、确认/关闭操作者与时间字段及 `ActiveFault` 标记必须一致。C workflow 须在同一外层事务/保存点先持久化故障目标状态及关闭字段（确认后保留 `ActiveFault`，进入 `DISMISSED`/`RESOLVED`/`SCRAPPED` 时删除开放标记）再调用；服务内部只读锁定核验故障事实，不反调 workflow。跨实验室、缺失或越界对象抛 `ResourceNotFound`，错误角色/范围抛 `AccessDenied`，伪造事实、非法状态转换或门禁阻断抛 `StateConflict`，非法 ID/参数抛 `InvalidInput`。每个入口返回实际变化设备 ID；已处于目标状态的重复调用返回 `None`，不新增或恢复历史事实。

- `confirm_equipment_fault(*, ctx: OperationContext, equipment_id: int, fault_id: int) -> int | None`：要求故障已 `CONFIRMED` 且 `confirmed_by=ctx.actor_id`、`confirmed_at` 非空，存在绑定同一故障的 `ActiveFault`，无其他开放故障报告；仅 `SUSPECTED_FAULT → FAULTED`，保持 `booking_open=False`。
- `dismiss_equipment_fault(*, ctx: OperationContext, equipment_id: int, fault_id: int) -> int | None`：要求故障已 `DISMISSED` 且 `closed_by=ctx.actor_id`、`closed_at` 非空，无其他开放故障或开放标记；仅 `SUSPECTED_FAULT → AVAILABLE`，保持 `booking_open=False`，不自动恢复预约开放。
- `complete_equipment_repair(*, ctx: OperationContext, equipment_id: int, fault_id: int) -> int | None`：要求故障已 `RESOLVED` 且 `closed_by=ctx.actor_id`、`closed_at` 非空，无其他开放故障或开放标记；仅 `FAULTED → AVAILABLE`，保持 `booking_open=False`，不释放实际占用、不恢复终止的继续使用授权。
- `reopen_equipment_booking(*, ctx: OperationContext, equipment_id: int, fault_id: int) -> int | None`：要求故障已 `RESOLVED` 或 `DISMISSED`、存在真实关闭字段且为该设备最新故障，无任何未解决故障报告或开放标记；设备必须 `AVAILABLE` 且未归档，无 `ActiveUsage`；仅将 `booking_open` 从 `False` 改为 `True`。C workflow 仅在返回实际变化 ID 时创建恢复记录及合并/分步公告；本入口不恢复旧预约或已终止授权。
- `archive_scrapped_equipment(*, ctx: OperationContext, equipment_id: int, fault_id: int) -> int | None`：要求故障已 `SCRAPPED` 且 `closed_by=ctx.actor_id`、`closed_at` 非空，无其他开放故障或开放标记，无 `ActiveUsage`；仅 `FAULTED → ARCHIVED`，保持 `booking_open=False`。归档后不可恢复、开放或通过普通设备编辑绕过。

职责与锁序：C 负责 FAULT workflow、故障状态及恢复记录、逐事件通知/公告编排；A 负责通知与系统公告；B 负责上述 EQUIP 受限服务及最终确认的 AUDIT 白名单。共同事务内按公共全局锁 → 用户/成员重验 → 实验室/设备/故障及开放标记核验 → 实际占用只读门禁执行；这些入口不追加 User 锁、不提交事务，业务失败随调用方保存点回滚。**AUDIT 待 A/C 确认（本批未注册 Action）**：建议确认 `FAULT_CONFIRMED`、`FAULT_DISMISSED`、`FAULT_RESOLVED`、`FAULT_SCRAPPED`（`LAB/LEADER`、目标 `FAULT_REPORT`、实际故障 ID、`SUCCESS`、空原因码、before/after 仅状态字段且排除备注/自由文本）由 FAULT workflow 写入；设备状态或预约开放是否需要另写 `EQUIPMENT_STATUS_CHANGED`/`EQUIPMENT_BOOKING_REOPENED`（`target_type=EQUIPMENT`、实际设备 ID、仅变更字段快照）待确认，未确认前不冻结、不注册，不阻塞上述受限服务交付。故障解散关闭按 A01 已确认的 `FAULT_CLOSED` 契约执行。

## 8 audit（B）

`record_event(*, ctx, action, target_type, target_id, result, reason_code=None, before_data=None, after_data=None) -> AuditLog | None`。event_id 服务端生成，ctx 提供真实角色/时间/范围/IP/request_id；ctx 为已验证 OperationContext 或仅限未认证登录失败/拒绝的 AnonymousAuditContext。匿名上下文固定 actor=None、ANONYMOUS、PLATFORM、lab=None，不允许 SUCCESS 或业务写入；候选账号仅能作为受控 target，不作为 actor。每种 action 的 before/after/detail 允许列表，禁止密码、哈希、Session、Token、凭证、私人正文。读取范围按当前账号/成员授权。

- `SUCCESS` 必须在调用方事务中写入，成功返回 `AuditLog`，写入异常向调用方传播。
- `DENIED` 和 `FAILED` 在业务事务结束后独立尽力写入，成功返回 `AuditLog`，数据库异常时返回 `None`，不递归审计。

`DeniedAuditContext(actor_id, actor_role, scope, lab_id, now, request_id, source_ip)` 仅由受信认证及授权入口按拒绝时已核实的事实构造，用于受保护请求未取得完整 OperationContext 的情形。actor_id、lab_id 可空，时间、请求标识和经可信代理校验的适用来源 IP 由服务端提供。

| 拒绝时可证实的事实 | 审计归属 |
|---|---|
| 当前会话有效，成员权限已失效 | 真实账号与可证实的基础角色（如 BUSINESS_USER），默认 PLATFORM、lab_id=None。 |
| Session 已撤销、过期或身份无法证实 | actor_id=None、ANONYMOUS、PLATFORM、lab_id=None。丢弃缓存的 request.user、旧角色和客户端身份声明。 |
| 当前实验室范围已独立验证 | 仅事件允许当地日志访问时可使用 LAB 和已验证的 lab_id。请求中的 lab_id 不能建立审计范围。 |

B 的 `record_denial(*, ctx: DeniedAuditContext, action, result, reason_code, target_type=None, target_id=None) -> AuditLog | None` 只接受 DENIED/FAILED，目标必须经服务端解析且在该动作白名单内，否则留空。此类型不能传给业务写服务或成功审计。事务结束后独立尽力写入，写入失败时返回 None，保留原拒绝结果，不递归审计。禁止写入凭据、Session key、原始请求正文等敏感信息。未认证登录失败继续使用 AnonymousAuditContext。

### 审计查询与访问留痕（M3.B04）

查询 selector 位于 `audit.selectors`，页面入口位于 `audit.views`：

- `normalize_filters(*, occurred_from, occurred_to, action, actor, result, lab=None) -> dict`：校验时间、事件、结果、操作者和平台实验室筛选；非法输入抛 `InvalidInput`。`actor`/`lab` 的数字 ID 只接受 ASCII 十进制正整数且不超过 BIGINT 上界，Unicode 数字、符号、小数、零、负数、超长或溢出值统一抛 `InvalidInput`（页面 400）；`actor` 的非数字文本仍按账号名模糊查询。
- `list_platform_audit_logs(filters, *, cursor=None) -> (rows, next_cursor)`：仅用于已由 `protected_page(platform=True)` 验证的 PLATFORM_ADMIN，可查 PLATFORM 与全部 LAB 日志，支持可选 `lab_id`。
- `list_lab_audit_logs(*, lab_id, filters, cursor=None) -> (rows, next_cursor)`：调用前必须由 `require_lab_leader` 验证当前有效 LEADER 关系；查询固定 `scope=LAB, lab_id=<当前实验室>`，并排除 `AUDIT_QUERIED` 访问事件。负责人不能通过传入 `lab` 参数或复用其他范围游标切换范围，也不能查看平台登录、账号管理或审计访问记录。

页面路由与 `docs/page-navigation.md` 保持一致：`/platform/audit/`（`audit:platform_list`）和 `/labs/<lab_id>/audit/`（`audit:lab_list`）。分页固定 20 条，按 `-occurred_at, -pk` 倒序；输出字段仅含时间、操作者 ID/账号名/角色、范围、实验室、动作、目标、结果、原因码、来源 IP 和状态快照，不投影 `detail`、`event_id`、`request_id` 或 Session 信息。应用不提供编辑、删除、导出或清理入口；课程项目期间不主动删除审计数据。

每次成功的前台文档 GET 查询在 GET 的 `observed_outer_transaction` 读事务内追加一条 `AUDIT_QUERIED`；HEAD、`Sec-Fetch-Dest` 非 document 或带 `HX-Request`/`X-Requested-With` 等后台标记的请求不进入前台 Session 续期事务，访问审计由 `audit.services` 使用独立的 `observed_outer_transaction` 仅写入该审计行。审计查询页当前没有后台局部刷新入口，该兼容路径用于保证允许的 HEAD/非前台 GET 不因缺少调用方事务返回 500。

| 调用身份 | scope / lab_id | target | after_data |
| --- | --- | --- | --- |
| PLATFORM_ADMIN | PLATFORM / None | 无 | `{"returned_count": <本页条数>}` |
| 当前实验室 LEADER | LAB / 已验证 lab_id | 无 | `{"returned_count": <本页条数>}` |

该动作只接受 SUCCESS、无 `reason_code`、无目标、`before_data=None`，且 `after_data` 只能包含 0～100 的整数 `returned_count`。它是查询后的审计追加，不调用 selector，因此不会递归产生查询结果；前台 GET 审计写入失败时 GET 事务回滚并按服务不可用处理，不返回未留痕的查询页，HEAD/非前台 GET 的独立审计事务失败同样进入统一错误响应。非法筛选、普通成员和跨实验室访问不写 `AUDIT_QUERIED`。

审计查询分页使用基于 `(occurred_at, pk)` 的签名游标（`cursor` 参数），不依赖 `as_of` 或页码 OFFSET。游标绑定当前规范化筛选、平台/实验室范围及服务器密钥签名；伪造、篡改、跨筛选或跨范围复用游标统一返回 400 且不写 `AUDIT_QUERIED`。每页读取当前已提交记录中严格位于游标之后的下一批 20 条，并返回下一页游标；同一 `occurred_at` 由 `pk` 全序决定先后。一致性边界：已读取的既有记录不会因翻页期间新增日志而产生重复或偏移；首次查询后新提交且排序位于游标之前（较新时间或同时间更大主键）的日志不会出现在本次后续页，延迟提交且排序位于游标之后（更早时间）的日志会在后续页按其全序位置出现一次。当前请求写入的 `AUDIT_QUERIED` 时间/主键位于游标之前，不扰动后续页，平台查询本身不递归展示本次访问事件；负责人查询固定排除 `AUDIT_QUERIED`。页面不提供跨请求数据库快照事务，用户重新提交筛选表单时从最新第一页开始。

跨实验室、无有效成员关系等未授权实验室审计查询保持 404，并由审计查询入口（`not_found_denial=True`）使用已验证账号写入一次 `AUTH_PROTECTED_ACCESS` / `DENIED`，`reason_code=PERMISSION_DENIED`、`scope=PLATFORM`、`lab_id=None`、无目标对象，独立于已回滚页面事务写入；普通成员仍为 403 且只记录一次边界拒绝，合法的平台管理员和当前负责人查询不受影响，匿名认证拒绝保持原行为。该局部开关不改变其他业务页面的 `ResourceNotFound` 语义。

### ORG 创建与加入审计（B04/P04）

| `audit.services.Action` | 成功范围和角色 | `target_type` | `before_data` → `after_data` 中的状态 |
| --- | --- | --- | --- |
| `LAB_CREATION_SUBMITTED` | `PLATFORM`、`BUSINESS_USER` | `LAB_CREATION_REQUEST` | `None` → `PENDING` |
| `LAB_CREATION_APPROVED` | `PLATFORM`、`PLATFORM_ADMIN` | `LAB_CREATION_REQUEST` | `PENDING` → `APPROVED`，可附 `created_lab_id` |
| `LAB_CREATION_REJECTED` | `PLATFORM`、`PLATFORM_ADMIN` | `LAB_CREATION_REQUEST` | `PENDING` → `REJECTED` |
| `LAB_JOIN_SUBMITTED` | `LAB`、`BUSINESS_USER` | `LAB_JOIN_REQUEST` | `None` → `PENDING` |
| `LAB_JOIN_APPROVED` | `LAB`、`LEADER` | `LAB_JOIN_REQUEST` | `PENDING` → `APPROVED`，可附 `created_membership_id` |
| `LAB_JOIN_REJECTED` | `LAB`、`LEADER` | `LAB_JOIN_REQUEST` | `PENDING` → `REJECTED` |

- A6.2/A7.2 在公共 `business_transaction` 中完成会话重验和授权，用实际申请的主键作 `target_id`，在同一业务保存点内调用 `record_event(..., result=Result.SUCCESS)`。创建成功审计的 `lab_id=None`。加入提交可使用 `BUSINESS_USER`，调用方在校验目标实验室后用实际申请的 `lab_id` 构造审计用 `OperationContext`。审批角色和申请对象均由调用方在锁内核实。正式驳回成功也使用 `SUCCESS`，审计异常须传播，以便回滚对应业务变更。
- 快照使用 `{"status": "<状态>"}`。批准时可在 `after_data` 中加入对应的实际结果 ID，要求为正的有符号 BIGINT 范围整数。六类事件均禁止写入名称、描述、驳回自由文本、请求正文或凭据。
- 业务事务退出后，使用 `record_denial` 记录 `DENIED`（`AUTH_REQUIRED`、`PERMISSION_DENIED`、`RESOURCE_NOT_FOUND`、`INVALID_INPUT`、`STATE_CONFLICT`）或已确认未提交的 `FAILED`（`SERVICE_UNAVAILABLE`、`TRANSACTION_MANAGEMENT_ERROR`）。创建拒绝和失败使用 `PLATFORM`。加入拒绝和失败默认使用 `PLATFORM`，独立验证当地审计范围后才使用 `LAB`。匿名或未核实目标时省略目标；无法确认提交结果或已确认提交后的异常按第 2 节处理。

### EQUIP 审计（B04/P04、B07）

成功事件仅接受 LAB、实际 LEADER 和真实对象 ID，在公共业务保存点内使用 `record_event`。审批对象、操作者、申请人及接收人由 B07 锁内核定。除审批终态外 before_data 为 None。

| 动作 | 目标 | after_data 白名单 |
|---|---|---|
| EQUIPMENT_CATEGORY_CREATED | EQUIPMENT_CATEGORY | requires_qualification、approval_mode、approval_path、reason |
| EQUIPMENT_CREATED | EQUIPMENT | category_id、requires_qualification、status=AVAILABLE、booking_open=true、approval_path、reason |
| EQUIPMENT_CATEGORY_EDITED / EQUIPMENT_EDITED | EQUIPMENT_CATEGORY / EQUIPMENT | changed_fields 仅含实际变化的普通字段名，按 name、location（仅设备）、description 排序 |
| EQUIPMENT_POLICY_SUBMITTED | EQUIPMENT_POLICY_REQUEST | status=PENDING |
| EQUIPMENT_POLICY_APPROVED | EQUIPMENT_POLICY_REQUEST | status=APPROVED、target_id 为实际创建目标 |
| EQUIPMENT_POLICY_REJECTED / EQUIPMENT_POLICY_INVALIDATED | EQUIPMENT_POLICY_REQUEST | status=REJECTED / INVALIDATED |

直接新增使用 DIRECT（要求资格）或 SOLE_LEADER（免资格唯一负责人），reason 只接收专门的业务理由，最多 500 字，禁止输入凭据或私人正文。人工处理的 before_data 为 `{"status":"PENDING"}`，业务理由、原策略版本、申请人及提议字段通过申请主键关联，日志不复制整单。拒绝/失败使用 PLATFORM 和已核实的基础身份，未认证时匿名，不携带客户端目标。沿用 ORG 原因码及独立写入边界，事务管理错误须有已确认回滚的回执。UNKNOWN 和 PostCommitError 不补写失败或重试。

### ORG 与 LEAVE 生命周期审计（M3 增量，待联调）

调用 `audit.services.record_event` 写入实际发生的成功事件。目标由 workflow 在锁内从真实记录确定，ctx 是锁后构造的 LAB 范围 OperationContext，时间、操作者和角色来自已验证事实。审计服务只校验上下文、目标类型及快照格式，不能替代 workflow 的对象绑定、本人身份、职责分离、跨实验室授权及状态验证。成功写入要求公共业务事务，异常传播并回滚同保存点的业务写入；相同事实未发生变化不得记录成功事件。

| Action | target_type | 成功角色 | before_data → after_data |
|---|---|---|---|
| `LAB_LEADER_APPOINTED` | `LAB_MEMBERSHIP` | PLATFORM_ADMIN | `{"role":"MEMBER"}` → `{"role":"LEADER"}` |
| `LAB_LEADER_REMOVED` | `LAB_MEMBERSHIP` | PLATFORM_ADMIN | `{"role":"LEADER"}` → `{"role":"MEMBER"}` |
| `LAB_MEMBER_LEFT` | `LAB_MEMBERSHIP` | MEMBER | `{"status":"ACTIVE"}` → `{"status":"ENDED","end_reason":"LEFT"}` |
| `LAB_MEMBER_REMOVED` | `LAB_MEMBERSHIP` | LEADER | `{"status":"ACTIVE"}` → `{"status":"ENDED","end_reason":"REMOVED"}` |
| `LAB_DISSOLVED` | `LAB` | PLATFORM_ADMIN | `{"status":"ACTIVE"}` → `{"status":"ARCHIVED"}` |

下列目标均为 `LEAVE_REQUEST` 的真实主键。本人操作的实际角色可以是 MEMBER 或 LEADER。跨实验室的账号禁用及平台调度到期事件，由调用方从实际请假成员关系确定实验室，派生对应 LAB 审计上下文，不能将客户端 lab_id 作为事实。

| Action | 成功角色 | before_data → after_data |
|---|---|---|
| `LEAVE_SUBMITTED` | MEMBER / LEADER | None → `{"status":"PENDING","approval_method":"MANUAL"}` |
| `LEAVE_APPROVED` | LEADER | `{"status":"PENDING"}` → `{"status":"APPROVED","approval_method":"MANUAL"}` |
| `LEAVE_AUTO_APPROVED` | LEADER | None → `{"status":"APPROVED","approval_method":"SOLE_LEADER"}` |
| `LEAVE_REJECTED` | LEADER | `{"status":"PENDING"}` → `{"status":"REJECTED"}` |
| `LEAVE_WITHDRAWN` | MEMBER / LEADER | `{"status":"PENDING"}` → `{"status":"WITHDRAWN"}` |
| `LEAVE_CANCELLED` | MEMBER / LEADER | `{"status":"APPROVED"}` → `{"status":"CANCELLED","termination_reason":"OWNER_CANCELLED"}` |
| `LEAVE_CANCELLED` | PLATFORM_ADMIN | `{"status":"PENDING"}` → `{"status":"CANCELLED","termination_reason":"ACCOUNT_DISABLED"}` |
| `LEAVE_EARLY_ENDED` | MEMBER / LEADER | `{"status":"APPROVED"}` → `{"status":"COMPLETED","termination_reason":"EARLY_END"}` |
| `LEAVE_EXPIRED` | SYSTEM | `{"status":"PENDING"}` → `{"status":"EXPIRED"}` |
| `LEAVE_COMPLETED` | SYSTEM | `{"status":"APPROVED"}` → `{"status":"COMPLETED"}` |
| `LEAVE_TERMINATED` | MEMBER / LEADER / PLATFORM_ADMIN | `{"status":"PENDING"}` 或 `{"status":"APPROVED"}` → `{"status":"TERMINATED","termination_reason":原因码}` |

终止原因与角色严格对应：`MEMBER_EXIT` 对应 MEMBER，`MEMBER_REMOVED` 对应 LEADER，`LAB_DISSOLVED` 对应 PLATFORM_ADMIN。自然到期使用 SYSTEM，禁用撤销待审记录使用实际 PLATFORM_ADMIN。`LEAVE_CANCELLED_BY_DISABLE` 是 A 的通知事件名，审计动作仍为 `LEAVE_CANCELLED`。不记录请假原因、审批理由或其他自由文本。

拒绝及已确认回滚的失败在外层事务结束后调用 `record_denial` 独立尽力写入。允许 DENIED 的 `AUTH_REQUIRED`、`PERMISSION_DENIED`、`RESOURCE_NOT_FOUND`、`INVALID_INPUT`、`STATE_CONFLICT`，以及 FAILED 的 `SERVICE_UNAVAILABLE`、`TRANSACTION_MANAGEMENT_ERROR`。匿名和未独立验证范围的失败使用 PLATFORM 且不带目标。记录 MANAGEMENT_ERROR 前须取得回执并确认回滚；UNKNOWN、PostCommitError 不写失败或重试。LEAVE 的前台流程、SYSTEM 到期和通知已接入，待 MySQL 验收及 ORG 联调。

### RES 请假取消与自然到期审计（C 已确认，待联调）

| Action | 目标 | 操作者及 reason_code | before_data → after_data |
|---|---|---|---|
| `RESERVATION_CANCELLED` | `RESERVATION` | LAB / LEADER，`LEAVE_APPROVED` | `{"status":"PENDING"}` 或 `{"status":"APPROVED"}` → `{"status":"CANCELLED"}` |
| `RESERVATION_EXPIRED` | `RESERVATION` | LAB / SYSTEM，actor_id=None，reason_code=None | `{"status":"PENDING"}` 或 `{"status":"APPROVED"}` → `{"status":"EXPIRED"}` |

仅接受 SUCCESS 和上述状态快照。目标主键、实验室、实际前后状态和取消原因由触发 workflow 在锁内从真实预约绑定并验证，取消原因须与预约实际 cancel_reason 一致。批准请假人工审批及单负责人免审均记录锁后重验的真实负责人。审计服务不查询业务对象，也不替代身份或目标授权。

触发 workflow 是取消审计和通知的唯一生成层，只按 RES 返回的实际变化 ID 逐条写入，空结果及重复调用不补写。请假导致的取消使用 `RESERVATION_CANCELLED` 通知，绑定真实预约及预约人。独立到期先在用户业务保存点外完成 SYSTEM 审计与 `RESERVATION_EXPIRED` 通知；用户操作被拒绝时须按公共事务约定保留已发生的到期事实。成功审计失败须传播，业务及必要通知同事务提交或回滚。

### QUAL 首次取得审计（B04/P04、B11）

main 上原无四个 QUAL 动作，本批按第 8 节通用契约补齐，白名单实现在 `audit/qualification_contract.py`，仅接受下列四种动作与快照。

| 动作 | 成功范围与角色 | `target_type` | `before_data` → `after_data` |
| --- | --- | --- | --- |
| `QUALIFICATION_SUBMITTED` | `LAB`、`MEMBER`/`LEADER` | `QUALIFICATION_REQUEST` | `None` → `{"status": "PENDING"}` |
| `QUALIFICATION_APPROVED` | `LAB`、`LEADER` | `QUALIFICATION_REQUEST` | `{"status": "PENDING"}` → `{"status": "APPROVED", "qualification_id": <实际资格>}` |
| `QUALIFICATION_REJECTED` | `LAB`、`LEADER` | `QUALIFICATION_REQUEST` | `{"status": "PENDING"}` → `{"status": "REJECTED"}` |
| `QUALIFICATION_GRANTED` | `LAB`、`LEADER` | `QUALIFICATION` | `None` → `{"status": "ACTIVE"}` |

- B11 在锁后构造 `OperationContext`，用实际申请或资格主键作 `target_id`，在同一业务保存点内调用 `record_event(..., result=Result.SUCCESS)`；真实对象与受益人绑定由 workflow 在锁内复核。
- 快照只含状态和实际资格 ID，禁止写入培训确认、培训人、培训日期、驳回理由、资格期限、名称快照或凭据。批准已用 `qualification_id` 表达结果，不再追加 `QUALIFICATION_GRANTED`。
- 拒绝与已确认失败沿用 ORG 原因码与独立写入边界：`DENIED`（`AUTH_REQUIRED`、`PERMISSION_DENIED`、`RESOURCE_NOT_FOUND`、`INVALID_INPUT`、`STATE_CONFLICT`）和 `FAILED`（`SERVICE_UNAVAILABLE`、`TRANSACTION_MANAGEMENT_ERROR`）使用 `PLATFORM`、不携带客户端目标，未认证时匿名。`CommitOutcomeUnknown` 与 `PostCommitError` 不补写失败、不重试。

### QUAL 主动撤销审计（M3.B03，待评审）

`audit.services.Action.QUALIFICATION_REVOKED` 加入既有 QUAL 生命周期白名单，仅接受实际当地 LEADER 的 LAB 成功事件，目标为 `QUALIFICATION`，`reason_code` 为空。`before_data` 仅含 `{"status":"ACTIVE"}`，`after_data` 仅含 `{"status":"REVOKED","invalidated_reason":"REVOKED"}`；其他角色/范围、缺失或额外字段、培训证明或自由文本一律拒绝。实际对象绑定、锁后权限和调用方保存点由触发 workflow 负责；当前仅交付可独立验收的内部服务与审计契约，未开放完整撤销 workflow。自然到期继续使用 `QUALIFICATION_EXPIRED`/SYSTEM。

PR #69 整改后，`QUALIFICATION_REVOKED` 的成功路径契约保持不变；另外开放受限独立拒绝/失败审计入口：仅接受 `DeniedAuditContext`、`PLATFORM` 范围、`lab_id=None`、目标类型为空且 `target_id=None`，`DENIED` 原因限 `AUTH_REQUIRED`、`PERMISSION_DENIED`、`RESOURCE_NOT_FOUND`、`INVALID_INPUT`、`STATE_CONFLICT`，`FAILED` 原因限 `SERVICE_UNAVAILABLE`、`TRANSACTION_MANAGEMENT_ERROR`。`record_event` 仍拒绝上述非成功事件；重复成功调用幂等不新增审计。

### C08 首报及设备故障异常审计

C 已确认本批两个成功动作，使用 `audit.services.Action` 和现有 `record_event`。调用方在持有公共业务事务和业务保存点时传入已锁内核验的 `OperationContext`，操作者取实际首报账号及其当地 `MEMBER/LEADER` 角色，范围为实际实验室 `LAB`。普通报告、开始登记发现故障及负责人代结束发现故障共用此口径。

| 动作 | 目标 | 快照及写入条件 |
| --- | --- | --- |
| `FAULT_REPORTED` | `FAULT_REPORT`，实际 `report.pk` | `before_data=None`，`after_data` 仅含 `status=REPORTED` 和实际 `occurrence_stage`（BEFORE/DURING/AFTER/OTHER）；仅在首报 `created=True` 时调用 |
| `USAGE_ANOMALY_MARKED` | `USAGE_RECORD`，实际 `anomaly.usage_id` | `before_data=None`，`after_data={"anomaly_type": "EQUIPMENT_FAULT"}`；仅在使用异常服务本次 `created=True` 时调用 |

快照排除故障描述、自由文本及额外对象标识。首报操作者与受影响使用者不同时，异常审计仍以首报操作者归因，受影响使用由目标记录体现。审计服务验证动作、角色范围、目标类型/ID及字段白名单，真实对象绑定与 `created` 门控由 C08 在同一锁内完成。重复报告跳过整组首报联动，首次报告遇到已有异常时只写首报审计。

这两个动作的成功记录使用 `SUCCESS`。未认证及功能权限的页面前置拒绝沿用既有 `PROTECTED_ACCESS` 契约；`FAULT_REPORTED` 在已登录业务身份进入 workflow 后发生的重要业务拒绝或确认回滚失败，可在业务事务外调用 `record_denial`，使用 `DeniedAuditContext`、`PLATFORM` 范围、`lab_id=None` 且不带故障报告目标。允许 `DENIED` 的 `RESOURCE_NOT_FOUND`、`INVALID_INPUT`、`STATE_CONFLICT`，以及 `FAILED` 的 `SERVICE_UNAVAILABLE`、`TRANSACTION_MANAGEMENT_ERROR`；`USAGE_ANOMALY_MARKED` 是内部成功联动，不提供拒绝/失败动作。成功审计插入异常向外传播，调用方将首报及开放标记、设备停约、适用异常、成功审计和必要通知放在同一业务保存点内。代结束需要记录使用期间异常时，由 C 在写入 `ended_at` 和释放 ActiveUsage 前完成。当前 C06 可选 usage_id 的本人使用限制及 C09 代结束目标绑定分别由 C 维护。

### C07/C09 普通预约与使用审计（B04/P04，2026-12-15）

成功路径与 C 的 PR #36 `docs/interfaces.md` §7 及 `workflows/reservation.py`、`workflows/usage.py` 实际调用逐字对齐，实现在 `audit/reservation_contract.py` 与 `audit/usage_contract.py`。成功记录只接受 `SUCCESS`、`LAB` 范围和已验证 `OperationContext`（`USAGE_OVERDUE` 为 `actor_id=None` 的 `SYSTEM` 上下文）。目标主键、前后真实状态、取消原因、`end_method` 与异常去重门控由 C 触发 workflow 在锁内绑定，审计层不查询业务对象、不替代授权。

| 动作 | `target_type` 与角色 | `before_data` | `after_data` / `reason_code` |
| --- | --- | --- | --- |
| `RESERVATION_SUBMITTED` | `RESERVATION`；实际 `MEMBER`/`LEADER` | `None` | 仅 `status`、`approval_method`；`PENDING` 必须配 `MANUAL`，`APPROVED` 仅配 `AUTO` 或 `SOLE_LEADER` |
| `RESERVATION_APPROVED` | `RESERVATION`；当地 `LEADER` | `{"status":"PENDING"}` | 仅 `{"status":"APPROVED"}` |
| `RESERVATION_REJECTED` | `RESERVATION`；当地 `LEADER` | `{"status":"PENDING"}` | 仅 `{"status":"REJECTED"}`；不写审批自由文本 |
| `RESERVATION_CANCELLED`（扩展） | `RESERVATION`；原因码与角色见下 | `PENDING` 或 `APPROVED` | `{"status":"CANCELLED"}`；不写取消说明 |
| `USAGE_STARTED` | `USAGE_RECORD`；`MEMBER`/`LEADER` | `None` | 仅 `{"start_condition":"NORMAL"}` |
| `USAGE_ENDED` | `USAGE_RECORD`；`MEMBER`/`LEADER`（本人办理，负责人自结束同样用 `OWNER`） | `None` | 仅 `end_condition`（`NORMAL`/`FAULT`）与 `end_method=OWNER` |
| `USAGE_ENDED_BY_LEADER` | `USAGE_RECORD`；当地 `LEADER`（代办） | `None` | 仅 `end_condition`（`NORMAL`/`FAULT`）与 `end_method=LEADER` |
| `USAGE_OVERDUE` | `USAGE_RECORD`；`SYSTEM`、`actor_id=None`、无原因码 | `None` | 仅 `{"anomaly_type":"OVERDUE"}`；仅在实际新增超时异常时写 |

`RESERVATION_CANCELLED` 原因码白名单（与 C `reservation.services._CANCELLATION_ROLES` 一致）：

- `OWNER_CANCELLED`：`MEMBER`/`LEADER`，仅本人预约；
- `LEADER_CANCELLED`：当地 `LEADER` 取消他人预约；
- `LEAVE_APPROVED`：完整保留 M3 既有契约，仅当地 `LEADER`，状态转换仍为 `PENDING/APPROVED → CANCELLED`；
- `EQUIPMENT_ARCHIVED`：普通设备归档导致的预约取消，仅真实当地 `LEADER`，`scope=LAB`、目标为实际取消预约，快照为 `PENDING/APPROVED → CANCELLED`，不沿用 `POLICY_CHANGED`。通知事件为 `RESERVATION_CANCELLED`、稳定键 `reservation:{id}:1:cancelled`、接收人为原预约人，A 负责白名单及固定文案「因设备已归档，你的一项预约已取消。」。

`RESERVATION_EXPIRED` 与 `USAGE_OVERDUE` 是系统事实/预扫描路径，不接受用户拒绝或失败结果；`USAGE_ANOMALY_MARKED` 仅接受内部成功联动。快照禁止预约用途、取消/驳回/代结束自由文本、故障描述、凭证及额外对象标识。成功审计与业务变更、实际占用释放和必要通知处于 C 的同一业务保存点，审计写入异常向外传播并整体回滚；空结果、重复调用和未实际新增的超时异常不补写审计。

C07/C09 人工动作在业务保存点回滚后，可由 C workflow 外层调用 `record_denial` 独立写入：`RESERVATION_SUBMITTED/APPROVED/REJECTED/CANCELLED`、`USAGE_STARTED/ENDED/ENDED_BY_LEADER` 允许 `DENIED`（`RESOURCE_NOT_FOUND`、`INVALID_INPUT`、`STATE_CONFLICT`、`RESERVATION_CONFLICT`）和确认回滚的 `FAILED`（`SERVICE_UNAVAILABLE`、`TRANSACTION_MANAGEMENT_ERROR`）。上下文必须是已核实账号的 `DeniedAuditContext`、`PLATFORM` 范围且 `lab_id=None`；新建预约提交、尚未生成 `UsageRecord` 的开始失败均省略目标，禁止用预约 ID 或其他关联 ID 替代使用记录目标；审批、取消以及已取得真实使用记录主键的开始/结束等对象，仅可在锁内授权和对象绑定完成后传对应 `RESERVATION`/`USAGE_RECORD` 目标。认证、会话和功能权限边界仍统一写 `PROTECTED_ACCESS`，C 业务外层不得对同一次拒绝再写动作 DENIED；`CommitOutcomeUnknown`、`PostCommitError` 不补写失败、不自动重放。审计层只校验原因、动作、目标类型和 ID，不替代 C 的锁内授权、状态判断或事务回执判断。

C07/C09 真实 workflow 接入与 C13 成功链验收待 PR #35、#36 与本审计增量及 A 的 NOTICE 绑定进入共同基线后由 C 集中执行，本批审计测试不宣称 C13 通过。

### 公告审计契约（M3.A03/B 审计子批）

公告手动写入口已接入。A 的公告 workflow 在公告状态和版本写入的同一业务保存点调用 `audit.services.record_event()`。审计目标统一为 `target_type="ANNOUNCEMENT"`、`target_id=公告主键`，`result=SUCCESS`，`reason_code=None`，`detail=""`。

| action | 允许 ctx | `before_data` | `after_data` |
|---|---|---|---|
| `ANNOUNCEMENT_PUBLISHED` | 手动公告：`PLATFORM_ADMIN` / `PLATFORM` / `lab_id=None`，或当地 `LEADER` / `LAB` / 实际 `lab_id` | `None` | `{"source":"MANUAL","status":"PUBLISHED","revision_no":1}` |
| `ANNOUNCEMENT_EDITED` | 手动公告：`PLATFORM_ADMIN` / `PLATFORM` / `lab_id=None`，或当地 `LEADER` / `LAB` / 实际 `lab_id` | `{"source":"MANUAL","status":"PUBLISHED","revision_no":n}` | `{"source":"MANUAL","status":"PUBLISHED","revision_no":n+1}` |
| `ANNOUNCEMENT_WITHDRAWN` | 手动公告：`PLATFORM_ADMIN` / `PLATFORM` / `lab_id=None`，或当地 `LEADER` / `LAB` / 实际 `lab_id` | `{"source":"MANUAL","status":"PUBLISHED","revision_no":n}` | `{"source":"MANUAL","status":"WITHDRAWN","revision_no":n}` |
| `SYSTEM_ANNOUNCEMENT_CREATED` | `SYSTEM` / `LAB` / 实际 `lab_id` / `actor_id=None` | `None` | `{"source":"SYSTEM","status":"PUBLISHED","revision_no":1}` |

- `ANNOUNCEMENT_PUBLISHED`、`ANNOUNCEMENT_EDITED`、`ANNOUNCEMENT_WITHDRAWN` 均允许上述两种合法组合；`PLATFORM_ADMIN / LAB`、`LEADER / PLATFORM`、`MEMBER`、`BUSINESS_USER`、`SYSTEM` 执行手动公告动作均被拒绝。
- 前后快照均为白名单对象，只允许 `source`、`status`、`revision_no`；禁止 `title`、`content`、`body`、修改/撤回原因、`event_key` 或其他自由文本与扩展字段。
- `revision_no` 必须是非布尔正整数；首次发布/系统创建固定为 1，编辑必须严格递增 1，撤回保持当前版本号。
- `SYSTEM_ANNOUNCEMENT_CREATED` 在调用方已持有公告事件幂等门控的前提下，同一业务保存点重放会先核验已有记录：`action=SYSTEM_ANNOUNCEMENT_CREATED`、`result=SUCCESS`、`actor_role=SYSTEM`、`actor_id=None`、`scope=LAB`、`lab_id` 与当前可信上下文一致、`target_type=ANNOUNCEMENT`、`target_id` 一致、`reason_code` 为空、`before_data=None`、`after_data={"source":"SYSTEM","status":"PUBLISHED","revision_no":1}`。全部一致才返回原审计记录且不新增；同目标已有记录的实验室范围、动作语义或快照不一致时拒绝并回滚外层业务保存点。合法跨请求重试不要求相同 `request_id` 或 `occurred_at`。跨请求并发仍由公告 `event_key` 唯一约束、父行锁或 `created` 门控保证；审计表本批不新增迁移和唯一索引。
- 系统公告不产生 `ANNOUNCEMENT_EDITED` / `ANNOUNCEMENT_WITHDRAWN`（手动动作快照要求 `source=MANUAL`）；非 SUCCESS 结果被审计契约拒绝。ORG 既有审计动作和快照不变。
- C02 联调口径：系统公告成功审计使用 `SYSTEM` 身份并绑定实际公告主键；FAULT 业务审计继续记录真实操作负责人，不替换为 `SYSTEM`；恢复记录、公告、初始修订及必要成功审计须在同一业务保存点内原子完成，#49 交付时未修改 C02/A03 业务生产代码。

## 9 workflows 与实现顺序

按触发业务 org/accounts/equipment/qualification/reservation/usage/fault/leave/maintenance 拆文件。底层 service 不反向调用 workflow。典型 approve_leave：锁→重验→到期→savepoint→检查审批/实际使用冲突→选出重叠未执行预约→批准→C取消→通知/审计→提交；预期拒绝只回滚保存点，独立到期事实以外层提交结果为准。禁用、退出、解散、策略、资格、故障同理；明确操作权限、影响范围及通知接收人。

先 common/User/配置与首批迁移，后 A 成员和 B 认证审计及 C 占用公共能力，再走 M2 闭环、M3 完整联动。测试替身只在测试使用，集成必须真实 MySQL/真实模块。候选签名中的具体枚举、DTO、异常代码与事件模板由 owner 评审统一；不得假定已有实现。
