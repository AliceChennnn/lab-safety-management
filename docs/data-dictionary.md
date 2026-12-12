# 数据字典 v0.1-review

AI 辅助内部开发评审稿。依据 D13–D59、D68–D71 及全局一致性修正；23个自定义模型。字段候选需 A/B/C 对齐接口和迁移后冻结，尚无 models.py 或迁移验证。以下 `Char(n)`=CharField(max_length=n)，`Text(n)`=TextField 配合服务端长度验证，`FK`/`OneToOne` 默认 PROTECT；`null` 表示数据库可空，空串表示 blank=True/null=False。除 SystemWriteLock 外默认 BigAutoField 主键 id；DateTime 均带时区，服务端时间。非空字段无默认时必须由服务端/允许表单明确给出。表中 `now` 指实际服务端取得的时间，不代表允许客户端设置；关键写操作应使用锁后时间。`原 end` 表示服务显式赋值，不能用数据库固定默认值。角色、状态、时间、审计和内部标记不得由通用表单写入。

公共长度上限以 D71 为依据；未明确字段长度、请求状态、枚举、`requires_qualification` 默认、事件 ID 格式和索引为实现候选，不扩大业务范围。安全策略、成员、会话及跨表一致性不能只依赖数据库 CHECK。

## User（accounts · B）

AbstractUser；username 全局唯一；ADMIN 无成员关系；is_staff/is_superuser=false；登录锁与禁用独立。

| 字段 | Django 类型 | 空值/默认 | 含义与保护 |
|---|---|---|---|
| username | Char(150) | 非空 | 唯一；登录名 |
| password | Char(128) | 非空 | Django 哈希格式；密码明文不落库 |
| account_type | Char(16) | BUSINESS | BUSINESS/ADMIN；不可自改 |
| is_active | Boolean | true | 禁用标记 |
| failed_login_count | PositiveInteger | 0 | 账号行锁维护 |
| locked_until | DateTime | null | 登录锁截止 |
| session_version | PositiveBigInteger | 1 | 密码变更/禁用递增 |
| last_login | DateTime | null | 框架登录时间 |
| date_joined | DateTime | now | 创建时间 |
| is_staff,is_superuser | Boolean | false | 不作业务角色，不开放 Admin |
| first_name,last_name,email,groups,user_permissions | AbstractUser inherited | 框架默认 | 非首版业务权限字段；不暴露未授权写入 |

## Lab（org · A）

ACTIVE/ARCHIVED；不物理删除，无 leader_id。

| 字段 | Django 类型 | 空值/默认 | 含义与保护 |
|---|---|---|---|
| name | Char(100) | 非空 | 显示名 |
| description | Text(2000) | 空串 | 简介；仅公开允许字段 |
| status | Char(16) | ACTIVE | ACTIVE/ARCHIVED |
| created_by | FK User | 非空 | 创建申请人 |
| created_at | DateTime | now | 创建 |
| archived_at | DateTime | null | 归档时间 |

## LabMembership（org · A）

UNIQUE(user,lab,active_marker)，CHECK ACTIVE 且 marker=1 非NULL；ENDED 且 NULL。跨账号类型检查在 service。

| 字段 | Django 类型 | 空值/默认 | 含义与保护 |
|---|---|---|---|
| user | FK User | 非空 | 仅 BUSINESS |
| lab | FK Lab | 非空 | 当地范围 |
| role | Char(16) | MEMBER | MEMBER/LEADER |
| status | Char(16) | ACTIVE | ACTIVE/ENDED |
| active_marker | PositiveSmallInteger | null/1 | ACTIVE=1；终态 NULL |
| joined_at | DateTime | now | 新加入 |
| ended_at | DateTime | null | 终止时间 |
| end_reason | Char(64) | 空串 | 终止原因编码 |

## LabCreationRequest（org · A）

申请/评审历史；审批原子创建 Lab 与首任成员；每申请至多一个结果 Lab。

| 字段 | Django 类型 | 空值/默认 | 含义与保护 |
|---|---|---|---|
| applicant | FK User | 非空 | 有效 BUSINESS |
| proposed_name | Char(100) | 非空 | 申请名称 |
| proposed_description | Text(2000) | 空串 | 申请简介 |
| status | Char(16) | PENDING | PENDING/APPROVED/REJECTED/INVALIDATED（按适用） |
| created_at | DateTime | now | 提交 |
| reviewed_by | FK User | null | ADMIN |
| reviewed_at | DateTime | null | 审批时间 |
| review_reason | Text(500) | 空串 | 意见 |
| created_lab | OneToOne Lab | null | 批准结果 |

## LabJoinRequest（org · A）

申请人、目标 Lab；重复待审按业务校验；批准创建新成员关系。

| 字段 | Django 类型 | 空值/默认 | 含义与保护 |
|---|---|---|---|
| applicant | FK User | 非空 | 有效 BUSINESS |
| lab | FK Lab | 非空 | 目标 |
| status | Char(16) | PENDING | PENDING/APPROVED/REJECTED/INVALIDATED（适用） |
| created_at | DateTime | now | 提交 |
| reviewed_by | FK User | null | 当地有效负责人 |
| reviewed_at | DateTime | null | 审批 |
| review_reason | Text(500) | 空串 | 意见 |
| created_membership | OneToOne LabMembership | null | 批准结果 |

## EquipmentCategory（equipment · B）

策略版本变化与培训版本变化分离；同一实验室范围。

| 字段 | Django 类型 | 空值/默认 | 含义与保护 |
|---|---|---|---|
| lab | FK Lab | 非空 | 归属 |
| name | Char(100) | 非空 | 名称 |
| description | Text(2000) | 空串 | 简介 |
| requires_qualification | Boolean | 候选 true | 新建时明确配置 |
| approval_mode | Char(16) | AUTO | AUTO/MANUAL |
| training_requirement | Text(2000) | 空串 | 线下要求 |
| policy_version | PositiveBigInteger | 1 | 策略版本 |
| training_version | PositiveBigInteger | 1 | 实质培训版本 |

## Equipment（equipment · B）

UNIQUE(lab,asset_code) 永久；category.lab=lab；非 AVAILABLE 不得 booking_open。

| 字段 | Django 类型 | 空值/默认 | 含义与保护 |
|---|---|---|---|
| lab | FK Lab | 非空 | 归属 |
| category | FK EquipmentCategory | 非空 | 同实验室 |
| asset_code | Char(64) | 非空 | 永久资产编号；列使用 `utf8mb4_0900_bin` 精确比较 |
| name | Char(100) | 非空 | 设备名称 |
| model | Char(100) | 空串 | 型号 |
| location | Char(100) | 空串 | 地点 |
| description | Text(2000) | 空串 | 描述 |
| status | Char(24) | AVAILABLE | AVAILABLE/SUSPECTED_FAULT/FAULTED/ARCHIVED |
| booking_open | Boolean | true | 仅合法流程设置；AVAILABLE 也可能 false |
| policy_version | PositiveBigInteger | 1 | 设备版本 |

同一实验室内完全相同的资产编号冲突，归档后仍保留编号，不同实验室可以使用相同编号。大小写、重音或尾随空格不同的值在数据库中分别比较。后续写服务在接收资产编号时拒绝首尾空白，不做静默裁剪。

## EquipmentPolicyRequest（equipment · B）

类型限定；严格版本检查；新建目标可空；失权即 INVALIDATED。版本/变更 JSON 只允许定义字段。

| 字段 | Django 类型 | 空值/默认 | 含义与保护 |
|---|---|---|---|
| lab | FK Lab | 非空 | 作用范围 |
| request_type | Char(40) | 非空 | 策略变更/需审批创建类型 allowlist |
| requested_by | FK User | 非空 | 当地负责人 |
| target_type | Char(24) | 非空 | CATEGORY/EQUIPMENT 等 allowlist |
| target_id | PositiveBigInteger | null | 待创建时空；非通用 FK |
| expected_policy_version | PositiveBigInteger | null | 当前设备或类别策略版本 |
| expected_category_version | PositiveBigInteger | null | 原类别版本 |
| expected_target_category_version | PositiveBigInteger | null | 改类别时目标版本 |
| proposed_changes | JSON | 非空 | 类型化字段白名单，不直接 mass assignment |
| reason | Text(500) | 非空 | 变更理由 |
| status | Char(16) | PENDING | PENDING/APPROVED/REJECTED/INVALIDATED/CANCELLED（适用） |
| created_at | DateTime | now | 提交 |
| reviewed_by | FK User | null | 其他有效负责人 |
| reviewed_at | DateTime | null | 处理时间 |
| review_reason | Text(500) | 空串 | 处理意见 |

## Qualification（qualification · B）

UNIQUE(membership,category,active_marker)；CHECK ACTIVE 非NULL=1 其余NULL；当前时间、培训版本和同实验室再验；重授新记录。

| 字段 | Django 类型 | 空值/默认 | 含义与保护 |
|---|---|---|---|
| membership | FK LabMembership | 非空 | 资格受益成员关系 |
| category | FK EquipmentCategory | 非空 | 同 lab |
| status | Char(16) | ACTIVE | ACTIVE/EXPIRED/REVOKED/INVALIDATED/SUPERSEDED |
| active_marker | PositiveSmallInteger | null/1 | 同上 |
| valid_from | DateTime | now | 生效起始 |
| expires_at | DateTime | null | NULL 永久；临时大于 valid_from |
| granted_by | FK User | 非空 | 授权人 |
| granted_at | DateTime | now | 授权时间 |
| trainer | Char(100) | 非空 | 线下培训人员 |
| training_date | Date | 非空 | 培训日期 |
| training_evidence | Text(500) | 非空 | 证明引用/确认，不含附件 |
| training_version | PositiveBigInteger | 非空 | 授权时类别培训版本 |
| invalidated_at | DateTime | null | 终止事实时间 |
| invalidated_reason | Char(64) | 空串 | 原因编码 |
| category_name_snapshot | Char(100) | 非空 | 历史展示，不用于授权 |
| lab_name_snapshot | Char(100) | 非空 | 历史展示 |

## QualificationRequest（qualification · B）

申请人和实际受益人区分；直接授予可不造申请；批准重验当前培训/权限及期限。

| 字段 | Django 类型 | 空值/默认 | 含义与保护 |
|---|---|---|---|
| requested_by | FK User | 非空 | 发起账号 |
| beneficiary_membership | FK LabMembership | 非空 | 实际受益人 |
| category | FK EquipmentCategory | 非空 | 同 lab |
| requested_expires_at | DateTime | null | 永久为空 |
| trainer | Char(100) | 非空 | 培训确认 |
| training_date | Date | 非空 | 培训日期 |
| training_evidence | Text(500) | 非空 | 证明确认 |
| expected_training_version | PositiveBigInteger | 非空 | 申请时版本 |
| status | Char(16) | PENDING | PENDING/APPROVED/REJECTED/INVALIDATED（适用） |
| created_at | DateTime | now | 申请 |
| reviewed_by | FK User | null | 授权者 |
| reviewed_at | DateTime | null | 审核 |
| review_reason | Text(500) | 空串 | 意见 |
| granted_qualification | OneToOne Qualification | null | 批准结果 |

## Reservation（reservation · C）

时间不可编辑；30min对齐、30min–4h、提交完整14天；同 lab；状态合法；审批方式固定。

| 字段 | Django 类型 | 空值/默认 | 含义与保护 |
|---|---|---|---|
| membership | FK LabMembership | 非空 | 预约人 |
| equipment | FK Equipment | 非空 | 同实验室 |
| start_at | DateTime | 非空 | 原开始 |
| end_at | DateTime | 非空 | 原结束 |
| effective_end_at | DateTime | 原 end | 释放后的有效截止，不延长 |
| status | Char(16) | PENDING | PENDING/APPROVED/IN_USE/COMPLETED/REJECTED/CANCELLED/EXPIRED |
| approval_method | Char(16) | 非空 | AUTO/MANUAL/SOLE_LEADER |
| reviewed_by | FK User | null | 人工审批或适用免审批执行人 |
| reviewed_at | DateTime | null | 决定时间 |
| review_reason | Text(500) | 空串 | 意见 |
| cancelled_by | FK User | null | 系统被动可空 |
| cancelled_at | DateTime | null | 取消时间 |
| cancel_reason | Char(64) | 空串 | 原因编码 |
| created_at | DateTime | now | 提交 |
| updated_at | DateTime | now | 最后转换 |
| lab_name_snapshot | Char(100) | 非空 | 本人有限历史 |
| equipment_name_snapshot | Char(100) | 非空 | 本人有限历史 |

## ReservationSlot（reservation · C）

UNIQUE(equipment,slot_start)，equipment 与 reservation 一致；每预约最多8个；按合法释放删除。

| 字段 | Django 类型 | 空值/默认 | 含义与保护 |
|---|---|---|---|
| reservation | FK Reservation | 非空 | 批准预约 |
| equipment | FK Equipment | 非空 | 同预约 |
| slot_start | DateTime | 非空 | 30min对齐 |

## UsageRecord（usage · C）

预约唯一；ended_at 实际确认；authorization_ended_at 首次安全授权终止不可恢复，独立于实际占用。

| 字段 | Django 类型 | 空值/默认 | 含义与保护 |
|---|---|---|---|
| reservation | OneToOne Reservation | 非空 | 每预约最多一次 |
| started_at | DateTime | now | 服务端开始 |
| ended_at | DateTime | null | 确认安全停止时间 |
| start_condition | Char(32) | 非空 | 正常开始；故障不创建使用 |
| end_condition | Char(32) | 空串 | 结束状态 allowlist |
| ended_by | FK User | null | 本人/负责人 |
| end_method | Char(16) | 空串 | OWNER/LEADER |
| end_reason | Text(500) | 空串 | 代结束理由 |
| remark | Text(500) | 空串 | 备注 |
| authorization_ended_at | DateTime | null | 首次终止继续使用授权 |
| authorization_end_reason | Char(64) | 空串 | 首次终止原因 |

## ActiveUsage（usage · C）

两个 OneToOne 唯一；equipment 与 usage.reservation 一致；仅确认停止删除。

| 字段 | Django 类型 | 空值/默认 | 含义与保护 |
|---|---|---|---|
| equipment | OneToOne Equipment | 非空 | 设备唯一实际占用 |
| usage | OneToOne UsageRecord | 非空 | 未结束使用 |

## UsageAnomaly（usage · C）

UNIQUE(usage,anomaly_type)；同一类型一次，首次授权终止不覆盖。

| 字段 | Django 类型 | 空值/默认 | 含义与保护 |
|---|---|---|---|
| usage | FK UsageRecord | 非空 | 使用 |
| anomaly_type | Char(32) | 非空 | OVERDUE/QUALIFICATION_LOST/ACCOUNT_DISABLED/EQUIPMENT_FAULT/POLICY_CHANGED/MEMBERSHIP_LOST |
| detected_at | DateTime | now | 发现时间 |
| occurred_at | DateTime | 非空 | 事实发生时间（候选补充） |
| detail | Text(500) | 空串 | 允许字段，不含敏感正文 |

## FaultReport（fault · C）

REPORTED/CONFIRMED 开放；其余关闭；ActiveFault 与事件设备一致；历史不可覆盖。

| 字段 | Django 类型 | 空值/默认 | 含义与保护 |
|---|---|---|---|
| equipment | FK Equipment | 非空 | 设备 |
| reporter | FK LabMembership | 非空 | 当地报告身份 |
| usage | FK UsageRecord | null | 相关使用 |
| description | Text(2000) | 非空 | 故障描述 |
| occurrence_stage | Char(24) | 非空 | BEFORE/DURING/AFTER/OTHER（候选） |
| reported_at | DateTime | now | 时间 |
| status | Char(16) | REPORTED | REPORTED/CONFIRMED/DISMISSED/RESOLVED/SCRAPPED/LAB_CLOSED |
| confirmed_by | FK User | null | 确认人 |
| confirmed_at | DateTime | null | 确认时间 |
| confirmation_note | Text(500) | 空串 | 确认说明 |
| closed_by | FK User | null | 关闭人 |
| closed_at | DateTime | null | 关闭时间 |
| closure_note | Text(500) | 空串 | 检查/维修/报废/解散理由 |

## ActiveFault（fault · C）

两个 OneToOne 唯一；关闭事件删除辅助标记，不删除报告。

| 字段 | Django 类型 | 空值/默认 | 含义与保护 |
|---|---|---|---|
| equipment | OneToOne Equipment | 非空 | 设备唯一开放事件 |
| fault | OneToOne FaultReport | 非空 | 开放报告 |

## LeaveRequest（leave · A）

原时间不编辑，分钟对齐；同成员同 lab 有效待审/批准区间不重叠；生效中按时间派生；私人原因。

| 字段 | Django 类型 | 空值/默认 | 含义与保护 |
|---|---|---|---|
| membership | FK LabMembership | 非空 | 本人当地成员关系 |
| start_at | DateTime | 非空 | 原开始 |
| end_at | DateTime | 非空 | 原结束 |
| effective_end_at | DateTime | 原 end | 提前结束后有效截止 |
| reason | Text(500) | 非空 | 私人正文 |
| status | Char(16) | PENDING | PENDING/APPROVED/REJECTED/WITHDRAWN/CANCELLED/EXPIRED/COMPLETED/TERMINATED |
| approval_method | Char(16) | 非空 | MANUAL/SOLE_LEADER |
| created_at | DateTime | now | 提交 |
| reviewed_by | FK User | null | 审批 |
| reviewed_at | DateTime | null | 审批时间 |
| review_reason | Text(500) | 空串 | 审批意见 |
| terminated_at | DateTime | null | 提前结束/终止/取消等处理时刻 |
| termination_reason | Char(64) | 空串 | 原因编码 |
| lab_name_snapshot | Char(100) | 非空 | 历史必要字段 |

## Announcement（notice · A）

全局手动 lab=NULL；当地手动/系统 lab 非空；system event_key 唯一非空，manual NULL；系统不手改。

| 字段 | Django 类型 | 空值/默认 | 含义与保护 |
|---|---|---|---|
| lab | FK Lab | null | 全局为空 |
| source | Char(16) | MANUAL | MANUAL/SYSTEM |
| title | Char(100) | 非空 | 纯文本 |
| content | Text(4000) | 非空 | 纯文本 |
| status | Char(16) | PUBLISHED | PUBLISHED/WITHDRAWN |
| published_by | FK User | null | 系统可空 |
| published_at | DateTime | now | 发布 |
| updated_by | FK User | null | 最后编辑 |
| updated_at | DateTime | null | 编辑时间 |
| withdrawn_by | FK User | null | 撤回 |
| withdrawn_at | DateTime | null | 撤回时间 |
| event_key | Char(191) | null | 系统事件唯一；手动空 |

## AnnouncementRevision（notice · A）

UNIQUE(announcement,revision_no)；锁父记录；初始版本+每次编辑，不修改历史。

| 字段 | Django 类型 | 空值/默认 | 含义与保护 |
|---|---|---|---|
| announcement | FK Announcement | 非空 | 父公告 |
| revision_no | PositiveInteger | 非空 | 从1开始 |
| title | Char(100) | 非空 | 版本标题 |
| content | Text(4000) | 非空 | 版本正文 |
| created_by | FK User | null | 系统可空 |
| created_at | DateTime | now | 版本时间 |

## Notification（notice · A）

UNIQUE(recipient,event_key)，只接收人读/标已读；历史链接重新授权。

| 字段 | Django 类型 | 空值/默认 | 含义与保护 |
|---|---|---|---|
| recipient | FK User | 非空 | 接收人 |
| lab | FK Lab | null | 事件来源范围 |
| event_type | Char(64) | 非空 | 允许事件类型 |
| event_key | Char(191) | 非空 | 稳定去重键 |
| title | Char(100) | 非空 | 纯文本 |
| content | Text(2000) | 非空 | 最小化授权内容 |
| target_type | Char(32) | 空串 | 内部链接 allowlist |
| target_id | PositiveBigInteger | null | 可空；不接受 raw URL |
| created_at | DateTime | now | 生成 |
| read_at | DateTime | null | NULL 未读 |

## AuditLog（audit · B）

event_id 唯一；应用层 append-only，≥90天；范围、前后值、详情白名单，禁止敏感凭证/正文。

| 字段 | Django 类型 | 空值/默认 | 含义与保护 |
|---|---|---|---|
| event_id | UUID | 服务端 | 唯一事件 ID |
| occurred_at | DateTime | now | 事件时间 |
| actor | FK User | null | ANONYMOUS/SYSTEM 为 NULL；未认证登录失败即使解析出候选账号也不归因给该账号 |
| actor_role | Char(24) | 非空 | ANONYMOUS/BUSINESS_USER/MEMBER/LEADER/PLATFORM_ADMIN/SYSTEM |
| scope | Char(16) | 非空 | PLATFORM/LAB |
| lab | FK Lab | null | LAB 必填 |
| action | Char(64) | 非空 | 动作 allowlist |
| target_type | Char(32) | 空串 | 类型 allowlist |
| target_id | PositiveBigInteger | null | 对象标识；未认证登录失败仅在服务端确已解析且白名单允许时记录目标账号 ID，否则 NULL |
| result | Char(16) | 非空 | SUCCESS/DENIED/FAILED |
| reason_code | Char(64) | 空串 | 原因编码 |
| detail | Text(500) | 空串 | 安全详情 |
| before_data | JSON | null | 允许的前值 |
| after_data | JSON | null | 允许的后值 |
| source_ip | GenericIPAddress | null | 适用来源；可信代理 |
| request_id | Char(64) | 非空 | 服务端关联号 |

## SystemWriteLock（common · A）

仅一条 id=1；数据迁移创建，缺失 fail closed；不可暴露 CRUD。

| 字段 | Django 类型 | 空值/默认 | 含义与保护 |
|---|---|---|---|
| id | PositiveSmallInteger PK | 1 | 固定主键 CHECK id=1 |

## 公共索引、约束与访问控制

- 计划索引：LabMembership(lab,status,role)/(user,status)，Qualification(membership,category,status,expires_at)，Reservation(equipment,status,start_at)/(membership,status,start_at)，LeaveRequest(membership,status,start_at)，UsageRecord(ended_at)，FaultReport(equipment,status)，Notification(recipient,read_at,created_at)，AuditLog(scope,lab,occurred_at)/(actor,occurred_at)/(action,result,occurred_at)。按实际 EXPLAIN 调整，不盲目重复唯一索引。
- `active_marker` CHECK：`(status='ACTIVE' AND active_marker IS NOT NULL AND active_marker=1) OR (status IN (合法终态列表) AND active_marker IS NULL)`；status 本身非空。设备 CHECK `booking_open=false OR status='AVAILABLE'`；原预约/请假 `end_at>start_at`；effective_end_at 不得超过原 end，预约提前结束不早于原 start。MySQL 实测，跨表约束由服务保障。
- 资格当前 marker 不代替时间校验，已到期仍未物化时也不可授权。SystemWriteLock 由迁移初始化；ActiveUsage/ActiveFault/Slot 是辅助事实，不物理删除历史主体。设备类别跨 lab、预约/资格/故障/使用关联一致性均在统一事务校验。
- 历史页面仅白名单快照与原业务事实；不直接展开当前设备/类别详情。管理员全局审计不等于私人请假/通知读取权。私密字段包括 User.password、Session 数据、请假 reason、培训证明、个人消息、内部故障和审计元数据；按授权最小化输出，不写入普通日志。
- Django `django_session`、auth/contenttypes/migrations 等框架表另计；Session 只保存必要认证版本、最后活动时间等，禁止缓存业务角色，防止并发更新覆盖和注销复活。B 验证是否需要独立会话元数据实现；当前23模型不包含新会话表。
- 需评审的候选：请求类细粒度终态、策略变更 payload schema、账号名称排序规则语义、文本长度与枚举、故障阶段/状态、历史快照和具体索引、审计/通知事件键稳定编码；确认后才生成迁移。
