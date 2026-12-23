# 系统设计说明书（SDD）

校园科研实验室安全与设备预约管理平台 | 系统设计 | 发布版本 2ee8d02

正式发布基线为 `2ee8d02b046a26c7cae873c3d11bb9f010035cce`。设计决策 D01–D92 与 SEC-REQ 对应，具体字段见[数据字典](data-dictionary.md)，关键接口见 §4.1.2，风险见[威胁建模报告](threat-model.md)。

## 1 引言

本系统实现多实验室成员关系、设备安全策略和资格、预约及使用登记、故障、请假、公告通知与安全审计。功能范围及明确排除的功能见 SRS 第1.2节。平台记录由人员确认的实际停止，实际占用与继续使用授权分别管理。

## 2 总体架构

### 2.1 架构与技术栈（D01–D12）

采用 Django 模块化单体，浏览器 HTML/CSS/原生 JavaScript，Django Templates 渲染。传统表示、业务、数据三层细分为表示、请求处理、业务协调/服务、ORM 数据访问。请求由 URL、Middleware、View、Form 处理；selectors 只读查询，services 维护本模块状态，workflows 组织跨模块写入；common 提供公共锁、异常、类型。禁止 View 直接完成复杂跨模块写入，禁止 service 循环调用 workflow；跨模块只读依赖必须单向可解释。

组件图 SD-01 如下。业务 App 共10个；common 是含锁模型的 Django App，workflows 是 Python 协调包，不设业务表。

![SD-01 组件图](img/component.svg)

| 技术 | 发布版本实现 |
|---|---|
| Python | 3.13.x，独立虚拟环境 |
| Django / mysqlclient / Bandit | requirements.txt 固定 5.2.20 / 2.3.2 / 1.9.4 |
| MySQL | 8.0/InnoDB、utf8mb4、READ COMMITTED |
| 开发与测试 | Windows/macOS/Ubuntu 独立环境及数据库 |
| 部署 | 实际 ECS Ubuntu 22.04.5 LTS x86_64，Gunicorn 27.0.1、Nginx、systemd，见 deploy/ |

开发目录为 config、common、workflows、十个业务 App、templates、static、tests。View 负责入口授权、Form 解析与白名单验证、Selector 提供范围受限查询、Service 管理本模块写入、Workflow 协调多模块事务、Model 声明关系与约束。工作台、设备发现、周视图、推荐及操作结果均复用这些层。

### 2.2 部署架构

![SD-08 部署架构](img/deployment.svg)

SD-08 描述2026-12-22实际首次发布及课堂访问架构。Windows 浏览器访问 https://lab-safety.classroom.local:18443，本机 hosts 解析至127.0.0.1，通过受控 SSH 本地转发至 ECS 回环443；临时课堂 CA 仅装入当前用户证书存储，公网不开放Web/数据库端口。Nginx 1.18.0 仅监听回环80/443，80返回301至HTTPS，负责 TLS、静态资源、登录限流及转发头清洗，经 127.0.0.1:8001 调用 Gunicorn（仓库通用配置2个 sync worker、1 thread；课堂受管 drop-in 覆盖为1个 worker、1 thread，保留 --no-control-socket），运行 Django WSGI。systemd 以 lab-safety 非 root 用户运行 Web 与任务。MySQL 仅监听回环3306/33060，独立生产数据库，应用 DML、迁移 DDL、备份、隔离恢复和只读恢复验证五类账号分开（EV-25/31）；环境文件位于 /etc/lab-safety/，发布目录的 app、venv 与 staticfiles 由 /opt/lab-safety/current 软链接定位。开发、测试与恢复验证库隔离，保留系统 Python；旧实验应用已停用、文件和数据隔离保留。

systemd 每分钟分别运行到期、提醒任务，每日 03:30 进行逻辑备份，保留14日。进程 stdout/stderr 进入服务日志，备份受限目录 /var/backups/lab-safety；恢复使用独立账号与验证配置。课堂终端至SSH管理入口、隧道至Nginx、Nginx至回环应用、应用至数据库及备份各有信任边界。SSH隧道的Web审计来源为回环，不应冒充课堂终端公网IP。release 配置快照、严格备份校验、事故现场独立捕获及跨版本rollback脚本保证旧代码、venv、静态资源和受管配置同步恢复；reload失败保持安全停服。正式环境使用 HSTS（3600 秒，includeSubDomains 与 preload 标记），生产安全检查和备份首次自动触发证据见第7章。

## 3 数据设计（D13–D42）

### 3.1 模型与关系

| 图 | 自定义模型 | 数量 |
|---|---|---:|
| [SD-02](img/class-org-auth.svg) | User、Lab、LabMembership、LabCreationRequest、LabJoinRequest | 5 |
| [SD-03](img/class-equipment-qualification.svg) | EquipmentCategory、Equipment、EquipmentPolicyRequest、Qualification、QualificationRequest | 5 |
| [SD-04](img/class-reservation-usage-fault.svg) | Reservation、ReservationSlot、UsageRecord、ActiveUsage、UsageAnomaly、FaultReport、ActiveFault、FaultBookingRecovery | 8 |
| [SD-05](img/class-leave-notice-audit.svg) | LeaveRequest、Announcement、AnnouncementRevision、Notification、AuditLog、LeaveReservationCancellation | 6 |
| 公共事务 | SystemWriteLock | 1 |

![SD-02 组织与认证类图](img/class-org-auth.svg)

![SD-03 设备与资格类图](img/class-equipment-qualification.svg)

![SD-04 预约、使用与故障类图](img/class-reservation-usage-fault.svg)

![SD-05 请假、通知与审计类图](img/class-leave-notice-audit.svg)

共25个自定义模型，Django 框架表不计入此数。User 使用 AbstractUser；BUSINESS/ADMIN 互斥，平台管理员不设 is_staff/is_superuser 权限，不暴露 Django Admin。BUSINESS 才可建立成员关系，同一自然人两种账号不建立系统关联。临时登录锁定不等于禁用。正式负责人统计负责实验室 ACTIVE/LEADER 成员记录，包含被禁用者及异常 ADMIN 记录，不依赖实验室是否 ACTIVE；有效负责人要求 ACTIVE/LEADER 成员、ACTIVE 实验室、启用 BUSINESS 账号；临时登录锁不影响计数。正常退出/免职不得使有效负责人归零；紧急禁用业务账号例外。管理账号不得自禁用或禁用最后有效管理账号。

### 3.2 核心状态转换

- Lab：ACTIVE→ARCHIVED；先确认无实际占用，终止成员、失效资格、取消预约、终止请假、关闭故障及相关待办，设备 booking_open=False，不等同报废。
- LabMembership：ACTIVE→ENDED；重新加入新建记录，不恢复旧资格。负责人任免修改当前 role，不改变身份历史或合法业务；失去负责人申请权限时立即使相关待审策略申请 INVALIDATED。
- 申请类：PENDING→APPROVED/REJECTED/CANCELLED/INVALIDATED/EXPIRED（按业务适用）；正式驳回与批准失败分离。暂时冲突保留 PENDING，失效申请不可复活。策略申请保存相关设备、原/目标类别版本，采用严格比较，不自动合并过时策略。直接授予或单负责人免审批不强造待审记录，但必须审计。
- Qualification：ACTIVE→EXPIRED/REVOKED/INVALIDATED/SUPERSEDED；重授新记录，先处理到期事实，允许缩短，仍合法预约保留，不再合法的取消。资格依当前类别、培训版本、成员和有效区间判断，不用历史授予作永久通行证。
- Reservation：PENDING→APPROVED/REJECTED/CANCELLED/EXPIRED；APPROVED→IN_USE/CANCELLED/EXPIRED；IN_USE→COMPLETED。自动或单负责人免审批可直接 APPROVED。审批方式 AUTO/MANUAL/SOLE_LEADER；旧待审不随策略自动转换。提交完整 [start,end) 位于未来14天，30分钟对齐、30分钟至4小时，开始窗口 [start,start+15min)。PENDING 到 start、APPROVED 到 start+15min 未开始即过期。
- ReservationSlot：批准原子分配最多8个 slot；唯一 (equipment,slot_start)，待审无占用。取消/过期释放；提前结束按 ceil30(ended_at) 释放到原 end，当前不足30分钟不提前释放；有效结束时间取 min(原 end, ceil30(ended_at))，超时不延长原预约。历史由预约及使用记录保存，已过时间的无用占用可在后续清理，不能提前清除仍有效时段。
- UsageRecord：每预约至多一条，开始同步创建 ActiveUsage；同设备最多一个 ActiveUsage。原预约结束/失权/故障终止继续授权并记录异常，保留实际占用；authorization_ended_at 首次终止后不可恢复或延后，按最先发生的事实记录（时间到期可追溯到真实截止时间）。本人当前身份有效可结束，即使资格已失效；禁用或失去成员身份后由有权负责人确认安全停止、填写理由。结束释放实际占用、置 COMPLETED，检查结束前已发生的超时；发现新故障同步调用统一报告，不重复开放事件。
- Equipment：AVAILABLE/SUSPECTED_FAULT/FAULTED/ARCHIVED；独立 booking_open；非 AVAILABLE 必须 false，AVAILABLE 也可能 false。未归档设备第一次合法故障报告立即停用，开放事件唯一；归档设备禁止新报告及状态复活；确认故障取消全部未执行预约，误报保留其他合法预约。FaultReport：REPORTED→CONFIRMED/DISMISSED/LAB_CLOSED；CONFIRMED→RESOLVED/SCRAPPED/LAB_CLOSED。维修完成/误报可关闭事件，确认安全且无实际占用、无开放故障及实验室有效才可通过恢复流程开放；归档永不开放。确认故障时仍占用不自动释放。恢复不复活取消、过期或终止授权。
- LeaveRequest：PENDING→APPROVED/REJECTED/WITHDRAWN/CANCELLED/EXPIRED/TERMINATED（按原因）；APPROVED→CANCELLED（未开始本人取消）/COMPLETED（到期或提前结束）/TERMINATED（退出/解散）；生效中由时间派生。原区间保留，有效结束时间不超过原结束；已批准未来请假也限制重叠预约。批准和冲突取消同事务，申请人在该实验室有未结束的超时使用或实际预约区间冲突时拒绝批准并保留 PENDING；单负责人直接批准冲突则整个提交失败。禁用取消待审，保留已批准请假。
- Announcement：PUBLISHED→WITHDRAWN（仅手动）；编辑产生不可变 Revision，初始版本也记录；系统公告只能由事件产生。Notification.read_at 只由本人标记，不删除；内容和链接不得泄露当前无权信息。AuditLog 应用层追加，不支持修改/删除/导出。

### 3.3 约束与隐私

主键通常为 BigAutoField；SystemWriteLock 为固定1的主键，LeaveReservationCancellation 以 reservation OneToOne 为主键，时间带时区，UTC 存储、Asia/Shanghai 显示。历史外键 PROTECT；辅助占用可按规则删除。MySQL 不使用部分唯一索引：LabMembership 与 Qualification 用 nullable active_marker，ACTIVE 必须非 NULL 且等于1，其余为 NULL；对应复合 UNIQUE。CHECK 显式处理 NULL，真实 MySQL 8.0.46 测试非法组合。其他业务跨表不变量必须通过服务及事务保证，数据库 CHECK 不可替代。资产编号 lab+asset_code 永久唯一；字符串大小写/重音等按明确的 collation 语义验证，不假定逐字节相等。

历史展示采用必要快照（实验室、设备、类别名称及培训版本），不访问当前无权对象详细信息。密码哈希、Session/CSRF、凭证不输出或记录；请假原因、个人消息正文仅授权主体可读；审计前后值、详情与自由文本严格白名单。通知链接根据 target_type allowlist 生成并再次授权。

## 4 模块设计及事务（D43–D59、D83–D92）

### 4.1 职责与协作

| App | 主责 | 公共能力 |
|---|---|---|
| accounts | B | 注册、认证、会话重验、禁用与恢复 |
| org | A | 实验室创建、成员、角色及正式/有效负责人计数 |
| equipment | B | 设备策略/开放状态、策略申请及归档 |
| qualification | B | 授予/撤销/重授、完整时段与当前资格校验 |
| reservation | C | 时段分配、取消、审批、到期 |
| usage | C | 唯一实际占用、异常、确认结束 |
| fault | C | 唯一开放故障、确认、误报、维修与归档 |
| leave | A | 请假冲突与审批、取消联动 |
| notice | A | 公告修订、事件通知去重、已读 |
| audit | B | 审计事件白名单、范围查询 |
| common/workflows | A 统筹 | 锁/上下文/异常；按触发业务分文件协调 |

关键功能与内部写入契约见 §4.1.2。

![SD-06 登录时序](img/seq-login.svg)

![SD-07 开始使用时序](img/seq-start-usage.svg)

### 4.1.1 查询、管理及操作反馈

- 工作台（common/workbench.py）按本人有效成员关系展示待办、预约、使用、通知；负责人额外通过 require_lab_leader 获取选定实验室审批和监控；平台管理员通过 require_platform_admin 获取全局治理与审计摘要。org/selectors.py 的 _effective_memberships、_effective_lab_leaders 被有效负责人计数及 active_labs_with_leader_counts 复用；active_lab_counts 在同一注解查询上统计运行及无有效负责人实验室，org/governance_views.py 据此筛选列表。
- 实验室简介由 org/services.py 的 edit_lab_description 在业务保存点内校验 LAB/LEADER、实验室范围、长度及 NUL 字符，只更新 description；workflows/org.py 在锁内复核授权，实际变化才写成功审计。
- 设备发现使用 equipment/selectors.py 的范围查询；reservation/weekly.py 的 build_week_projection 按本地周一和48个半小时格生成7天投影，只读时段冲突，不查询其他预约者身份。格状态包括可预约、已占用、已过去、不可预约；查询异常或设备不可开放时禁止推荐可用格。reservation/recommendations.py 在选定实验室同类别中最多推荐5台，校验完整资格、请假、审批人可用性、类别/设备版本和时段冲突；开始受实际占用阻塞时额外要求候选实际空闲，所选新区间不得超出原预约。reservation/views.py 解析日期和预填参数；设备搜索使用参数绑定、字面匹配、组合筛选和实验室授权范围限制。最终 POST 重新校验当前账号、成员、资格、请假、设备策略、时间及唯一时段。
- 开始前明确选择正常或发现故障；结束需确认实际停止和设备状态。故障页面分别展示健康状态、booking_open、ActiveUsage；关闭后恢复预约时产生 FaultBookingRecovery，历史恢复记录不证明设备当前开放。
- 请假批准由 workflows/leave.py 协调取消预约与记录 LeaveReservationCancellation、cancelled_reservation_count。leave/selectors.py 展示已验证的影响及重新预约入口，新的预约仍执行完整授权。历史迁移 0003_backfill_verified_cancellations 仅回填可证实的关联，NULL 保持未知。
- equipment/policy.py 保存 comparison_snapshot，equipment/selectors.py 投影提交时变更比较。历史迁移无法可靠回填时为 NULL；审批使用当前版本与权限。notice/targets.py 依据对象类型与当前权限解析链接，历史展示使用获准快照。
- common/safety_results.py 的 render_safety_result 接收已确认的操作事实、服务端解析的授权返回链接，直接渲染当前 POST 结果；异常路径按第6节呈现。禁止从客户端推导事务成功。

SD-02 描述账号及组织关系；SD-03 描述设备、策略快照及资格版本；SD-04 描述预约、实际占用、开放故障及恢复历史；SD-05 描述请假取消关联、公告版本、通知与审计。SD-06 展示认证锁、会话持久化与结果分支；SD-07 展示两种开始路径及事务结果。

### 4.1.2 关键接口摘要

下表为冻结源码中的代表性 HTTP 及服务接口。路径变量为 Django URL 整数参数；所有受保护 POST 均由当前 Session、CSRF、Form/字段校验及锁内授权保证合法状态转换。具体方法签名以对应源码为准。

| 功能 | HTTP 路径 / 实现 | 关键输入、约束及结果 |
|---|---|---|
| 组织治理 | `GET /platform/labs/` → `org/governance_views.py:labs`；`org/selectors.py:active_lab_counts` | 平台管理授权；同一注解统计有效负责人和列表范围 |
| 简介 | `org/views.py:edit_lab_description` → `workflows/org.py:edit_lab_description(request_ctx, lab_id, description)` | GET渲染、POST仅description；锁内重验当前实验室负责人权限，返回 Lab；变更时审计 |
| 设备搜索（UC-13） | `GET /labs/<lab_id>/equipment/devices/` → `equipment/views.py:equipment_list`；`equipment/selectors.py:list_equipment_in_lab` | `_member` 当前成员检查；`EquipmentFilterForm` 校验 q（最长100）、category/status/booking；Q 的四字段 icontains 参数化查询，Exists 判定预约开放，按条件交集分页。MU-07/SEC-REQ-12/T-09 → ST-07/S03 → SQLI-01～04（EV-22/23），实际查询行为EV-27/28。 |
| 周视图与预约 | `GET /labs/<lab_id>/equipment/<equipment_id>/week/`；同设备前缀 `/reservations/new/` GET/POST → `reservation/views.py:week/create`；`workflows/reservation.py:submit_reservation(request_ctx, lab_id, equipment_id, start_at, end_at)` | 读取周投影、预填参数校验；提交重验完整区间、资格、请假、设备及冲突，返回 Reservation 或业务拒绝 |
| 使用开始及结束 | `/labs/<lab_id>/my-reservations/<reservation_id>/start/`、`/labs/<lab_id>/my-usages/<usage_id>/finish/` → `usage/views.py:start/finish`；`workflows/usage.py:start_usage/finish_usage_with_result` | GET确认页、POST显式状态选择或停止确认；对象和本人绑定，实际占用在确认停止之后释放 |
| 故障报告/处置 | `/labs/<lab_id>/faults/report/`、`/labs/<lab_id>/faults/<fault_id>/handle/` → `fault/views.py:report/handle`；`workflows/fault.py:report_fault`、`workflows/fault_lifecycle.py:apply_fault_decision` | 当前成员报告、负责人处置、锁内首报/重复判断及开放门禁；必要事件失败回滚，按已知提交结果反馈 |
| 通知 | `GET /me/notifications/<notification_id>/`、`POST /me/notifications/<notification_id>/read/` → `notice/views.py:notification_detail/mark_read`；`notice/targets.py:resolve_notification_target` | 本人消息；目标访问重验当前权限，已读写入受CSRF保护 |
| 公共事务 | `common/transactions.py:business_transaction/business_savepoint/lock_users`、`workflows/c_context.py:lab_operation` | RequestContext来自可信服务端，获取全局锁并按计划获取用户及对象锁，返回经验证操作上下文；事务回执区分COMMITTED/ROLLED_BACK/UNKNOWN |

[公共接口工程协作记录](interfaces.md) 保留历史候选方案与当时评审状态，供工程追溯。

### 4.2 关键事务与锁顺序

SystemWriteLock 单行 id=1 由数据迁移初始化，缺失 fail closed。所有关键写操作使用最外层 transaction.atomic 和 SELECT FOR UPDATE 获取全局锁；不在等待用户审核期间持锁，不在事务中外部 I/O。锁顺序 global→User（涉及多账号时升序，含操作者）→Session/其他业务行；登录/注销仅走认证锁路径，按需先锁 User 再锁 Session，不得反向获取全局锁。以 READ COMMITTED 工作；不要开启 ATOMIC_REQUESTS。取得必要 User、Session 等记录锁后才取服务端当前时间，先重验 Session 和账号，再重验成员、角色、目标和策略。若后续发生锁等待或可能跨过空闲、审批或开始窗口的截止时间，须在相应决定前重新取时并重验。并发注销和关键写入以同一 User 锁形成先后关系；已完成业务不因随后注销撤销。本基线继续使用全局锁。

入口先校验请求格式、CSRF、初步身份及范围。锁内身份或对象范围不合法时直接拒绝，不处理该范围的到期。授权通过后，外层先以 SYSTEM 处理已到期事实、成功审计和必要通知，再进入内层 atomic 保存点。业务校验、关键状态变更、对应成功审计和必要站内通知在保存点内一起执行。预期业务拒绝须传出内层 atomic，待其回滚后才在外层捕获。外层健康时提交独立到期事实，结束后独立尽力审计拒绝。审批请求在等锁期间到期时，应保留 EXPIRED 及其合法通知和审计。数据库或必要写入异常要传播到外层，损坏的事务禁止继续执行或提交。[Django 事务与保存点](https://docs.djangoproject.com/en/5.2/topics/db/transactions/)

公共事务入口区分 COMMITTED（已确认提交，按实际业务结果响应）、ROLLED_BACK（已确认未提交或整体回滚，后续可重新处理到期事实）和 UNKNOWN（提交结果未知）。COMMIT 阶段断线时，服务端可能已经提交。丢弃原连接，在安全 Application Log 中记录 COMMIT_OUTCOME_UNKNOWN 与 request_id，禁止自动重放或补记推测的成功、失败及回滚事件。若有可唯一定位的已有业务记录、稳定事件标识或成功审计，先用新连接按当前权限核实。未命中或不能唯一确认时仍为 UNKNOWN，响应见第 6 节。事务结果不进入业务状态机。[MySQL 提交阶段通信故障说明](https://dev.mysql.com/doc/connector-j/en/connector-j-usagenotes-troubleshooting.html)

开始入口先验证本人预约和设备范围并处理到期，再分流。发现故障时，仅校验报告所需的运行中的目标实验室、有效成员身份及未归档设备。普通报告入口无需预约。只有正常开始分支校验预约状态、窗口、资格、请假、设备开放及实际占用。首次合法报告或已有开放事件均结束本次开始请求，不创建使用记录。紧急停用写入已确认失败或结果未知时分别如实提示，并提示线下安全处置。

### 4.3 跨模块联动

| 触发 | 原子处理范围 |
|---|---|
| 成员退出/移除 | 该实验室无未结束实际使用；成员关系终止、资格失效、该实验室未执行预约取消、请假终止、失权待办处理 |
| 账号禁用 | 保护最后管理账号；session_version++；全部实验室未执行预约/待审请假取消、相关策略申请失效、实际使用异常保留占用；已批准请假保留 |
| 资格撤销/到期/重授 | 按依赖与新覆盖范围取消未执行预约；不符合当前条件的实际使用异常并终止授权 |
| 安全策略变化 | 严格版本及申请人/审批人校验；按 EQUIP-17/22 分类变更及联动；旧人工待审仍人工 |
| 故障 | C 的故障 workflow 按 report_fault 返回的 created 分流。首次报告由 C 创建 FaultReport/ActiveFault，调用 B 的受限设备接口停用预约，适用时由 C 标异常并保留实际占用。该 workflow 统一调用 A 的通知和 B 的审计记录首次报告，异常事件按自身规则去重。重复报告保留原事件。确认才批量取消，误报/修复关闭事件，满足条件方可重新开放。 |
| 请假批准 | 先检查实际使用冲突；取消申请人在该实验室全部重叠 PENDING/APPROVED 预约，释放时段 |
| 实验室解散 | 无实际占用才能归档，终止权限及待办、关闭故障、关闭预约 |

### 4.4 到期与事件

`process_due_events` 管理命令由系统调度每分钟运行一次，单次退出，分批持锁；重复运行幂等。预约待审/批准、资格、请假及超时使用在读路径按真实时间派生有效性，GET 不触发业务修改；关键写路径按范围处理相关到期。时间到达即失效，不依赖调度是否及时。使用异常按 (usage,type) 去重，不恢复第一次授权终止；不同异常类型可分别记录。同一通知事件的键必须稳定，至少区分事件实体、发生版本/次数和通知用途；系统公告和接收人+事件键唯一。审计独立事件编号，不因重试重复报告成功。

提醒命令 send_business_reminders 与到期命令独立。notice/reminder_sources.py 定义三类业务提醒、四个提醒节点：资格剩余 (1天,7天] 的周提醒、(0,1天] 的日提醒；批准预约开始前 (0,30分钟]；合法继续使用的结束前 (0,15分钟]。接收人为当前有效成员的启用 BUSINESS 账号。预约要求完整资格覆盖、无重叠批准请假、健康且开放、有开始时段且未使用；使用要求实际占用、健康、当前资格满足、未终止授权及无异常。停机错过周提醒时只发送仍在窗口内的日提醒。

workflows/reminders.py 在锁外按主键有限分页，锁内重新查候选、锁接收人及目标、重新取时和校验资格；使用 target_type:target_id:1:purpose 稳定键与 Notification(recipient,event_key) 唯一性去重，验证通知写入回执。提醒不改变业务状态；两个 systemd timer 每分钟实际自动运行成功，处理计数均为0（EV-30）；非零事件及负载下行为无直接云端执行证据。

## 5 安全设计（D60–D82）

### 5.1 认证与会话

密码8–128字符、至少一个 ASCII 英文字母和数字，PBKDF2 加盐；统一验证器，创建与修改均调用。登录入口 `/login/` 和 `/platform/login/` 校验类型，未知账号模拟哈希，错误/禁用/锁定/错误入口提示统一。账号行锁维护失败计数：连续5次锁10min，锁定请求不延长，过期重新计数，成功清零；临时锁不撤销现有会话。密码变更验证原密码，session_version++ 并退出当前会话；禁用版本递增、恢复不还原。管理账号仅受控命令创建，紧急恢复经受控部署，不扩展线上密码重置。

DB Session，登录轮换 ID，记录认证版本及服务器 last_activity_at。每次受保护请求验证账号、版本、Session 及30分钟空闲；静态、后台轮询不刷新；关键写锁内再读当前会话。登录完成必要账号及会话锁定后取时判断锁定期和账号状态。只有新 Session 和成功审计确认提交后才返回成功和新认证 Cookie。提交结果未知时依公共契约响应，不发送新认证 Cookie，不断言服务端未建立 Session，响应阶段禁止补写、覆盖或复活状态未知的 Session。失败计数独立于失败审计，计数提交结果未知时不自动重复增加。accounts/middleware.py 的 AuthenticationSessionMiddleware 管理会话持久化与响应 Cookie 决议，避免默认响应阶段 stale session 写回；并发注销锁内重验，普通响应不得重建已删除会话。服务器端当前状态为准，不从 Session 缓存角色/资格。

### 5.2 授权与 Web 安全

身份→功能→对象→业务→锁内最终授权。对象查询先 scope，越权具体对象404、功能权限403；当前成员与本人有限历史 selector 分离。禁止跨实验室越权、平台管理员参与实验室内部审批，以及适用交叉审批规则时的自批。ModelForm 显式字段 allowlist；服务端决定主体、角色、时间、状态及审批人。ORM/参数化查询，排序字段 allowlist；纯文本、模板自动转义、DOM textContent，不对不可信值使用 mark_safe/innerHTML；CSRF 中间件所有状态变更 POST（含登录/注册/退出），GET 只查询业务；跳转目标限本地允许地址；敏感页不共享缓存。

### 5.3 安全需求实现与验证

编号为 SEC-REQ，完整要求见需求基线，威胁及测试见 threat-model.md，实际执行证据见 [安全需求追溯矩阵](security-traceability.md)。

| 编号 | 主要落地 | 验证方向 |
|---|---|---|
| 01 | accounts/validators.py、services.py | 弱密码拒绝、哈希存储 |
| 02 | accounts/services.py | 锁定边界、并发失败计数、统一提示 |
| 03、19 | accounts/middleware.py、session 实现、services.py | ID 轮换、空闲超时、退出及密码更改 |
| 04、05、06、07 | accounts/permissions.py、org/permissions.py、org/selectors.py、common/workbench.py、各 selectors、workflows | 失权重验、跨实验室、账号类型、交叉审批 |
| 08 | qualification/selectors.py、reservation/validation.py、reservation/recommendations.py、workflows/reservation.py、workflows/usage.py | 完整区间、当前授权、开始截止 |
| 09、10、11 | common/transactions.py、reservation/usage/leave、workflows | 并发占用及请假联动 |
| 12 | equipment/views.py `equipment_list`、equipment/selectors.py `list_equipment_in_lab`、ORM Q/参数绑定 | UC-13、MU-07、T-09、ST-07/S03、SQLI-01～04；EV-22/23及云端搜索EV-27/28 |
| 13、14、20 | forms、services、templates、static、settings | XSS、CSRF、越权字段/跳转/迁移 |
| 15 | common/workbench.py、reservation/weekly.py、notice/targets.py、leave/selectors.py、audit/selectors.py | 私人对象与历史范围 |
| 16、22 | config/settings.py、config/production_settings.py、deploy/、.gitignore | 凭证隔离、HTTPS、非root、备份恢复 |
| 17、18、21 | audit/services.py、audit/selectors.py、common/transactions.py、common/safety_results.py、workflows | 白名单、日志范围、事务回滚 |
| 23 | fault/equipment/usage/reservation | 并发首次故障、恢复边界 |
| 24 | notice/services.py、notice/reminder_sources.py、workflows/reminders.py、各业务 workflows | 去重、失败不产生成功消息 |

### 5.4 配置及可用性

开发/测试/部署隔离，秘密从环境变量读取；生产 DEBUG=False、ALLOWED_HOSTS 明确、HttpOnly、SameSite=Lax、HTTPS Secure Cookie，CSRF Cookie Secure；不对公网暴露数据库，不信任未经可信代理清洗的转发 IP。部署模板 Nginx 对登录端点限流、限制请求体及超时，评估校园共享 IP 的误伤；限制输入、事务长度和到期任务批次。账号锁定可被滥用、故障报告可被恶意触发、全局锁串行影响可用性，保留剩余风险，见威胁模型。正式环境采用 check --deploy 核验生产配置，实际验证结果见第7章。

## 6 错误处理与日志设计（D72–D75）

| 类型 | 页面/HTTP | 处理 |
|---|---|---|
| AUTH_REQUIRED | 页面302到对应登录；JSON 401（如有） | 清理失效会话 |
| PERMISSION_DENIED | 403 | 明确功能权限不足；CSRF 403 |
| RESOURCE_NOT_FOUND | 404 | 对象不存在或未授权具体对象统一 |
| INVALID_INPUT | 400 | 表单错误，不暴露敏感内部状态 |
| STATE_CONFLICT / RESERVATION_CONFLICT | 409 | 明确合法范围内业务冲突 |
| SERVICE_UNAVAILABLE | 503 | 锁超时/DB暂不可用，真实失败，不虚报成功 |
| COMMIT_OUTCOME_UNKNOWN | 503 | 操作结果暂时无法确认，请先查询当前状态，不要重复提交。 |
| INTERNAL_ERROR | 500 | 通用错误与 request_id，内部日志定位 |

审计日志结构化记录操作者/角色快照、实验室范围、事件、目标、结果、原因、安全的前后值、时间和适用 IP。应用层只追加；保留期要求≥90天，实际90天留存与运维验收尚无执行证据。不承诺 DBA 或主机超级权限下防篡改。管理员全局范围无私人正文，负责人仅查询当前授权实验室的业务日志，不含平台认证及日志访问；日志查询自身审计但不递归。已证实的失败/拒绝在业务事务结束后独立尽力记录。登录未认证使用 AnonymousAuditContext，候选账号仅作白名单目标。在受保护请求取得完整 OperationContext 前发生拒绝时，audit.services 中的 record_denial 仅接受 DeniedAuditContext 及 DENIED/FAILED。会话仍有效但成员失权时，记录账号及已证实的基础角色，默认 PLATFORM；会话无法证实时记录匿名、无 actor。仅在独立验证实验室范围且事件允许该实验室日志访问时使用 LAB。目标无法验证或未列入白名单时留空。两类审计上下文均无业务授权能力，审计写入异常不改变拒绝结果，也不递归记录。Application Log 记录运行异常，禁止 raw request、密码、哈希、Session/CSRF、凭证及私人正文；安全事件与业务事实不可虚构。

## 7 设计验证与剩余风险

### 7.1 设计验证

系统包含25个自定义数据模型及21条威胁，安全需求通过设计、源码和测试建立追溯。真实 MySQL 多连接、会话并发、事务及通知原子性测试分别见 common/test_transactions_mysql.py、accounts/test_authentication_mysql.py、workflows/test_proactive_reminders_mysql.py、workflows/test_fault_mysql.py 和 fault/test_repair_lifecycle_mysql.py 等。冻结版 Ubuntu 全量应用回归1637/1637通过，SQLI-01～04及故障首报、恢复门禁、必要通知失败回滚等用例均通过（EV-23）。

### 7.2 正式环境验证

2026-12-22 首次发布的真实 MySQL 专用账号权限、38项迁移、HTTPS、服务运行、每分钟到期与提醒调度、生产手动备份及隔离恢复已取得证据（EV-24～31）。补充验收确认 HSTS 生效，check --deploy 无错误和警告，Windows 经 SSH 隧道登录、静态资源、CSRF 退出及权限跳转通过（EV-33）。每日03:30备份首次自动触发成功，文件权限、SHA256绑定与gzip完整性验证通过（EV-34）。原始记录和相应验证范围见[证据索引](verification/evidence-index.md)。

### 7.3 剩余风险

- 故障首报、暂停预约、使用异常、成功审计与必要通知在同一事务中提交。必要通知失败可能使整体回滚，设备原有可预约状态可能继续保留。现场人员应停止操作、联系负责人并核查系统状态；未知提交结果不能自动重放。系统依赖人员确认实际停止后释放实际占用，未实现可靠待投递机制。
- 应用审计无法保证数据库整体不可用时的记录，也无法防止主机或数据库超级权限用户篡改。审计90天留存、长期资源负载及部分运行风险尚缺独立验证。
- 每分钟任务已实测零事件自动触发，非零业务事件联动和长期负载仍需实际运行验证。首次正式发布没有上一正式版本，生产跨版本回滚尚未执行；隔离恢复和脚本模拟证据见部署手册。其余验收边界见测试报告及威胁建模报告。
