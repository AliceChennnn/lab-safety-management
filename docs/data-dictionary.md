# 数据字典（M4 发布版）

依据正式发布 SHA 2ee8d02b046a26c7cae873c3d11bb9f010035cce；#86/#88 未改变 #85 的业务模型或迁移；25个自定义模型，保留 D13–D59、D68–D71 追溯。
null/blank 分别为数据库可空及 Django 校验允许空；默认“无”表示未声明 default。PK、UNIQUE、CHECK、索引为数据库约束或索引声明；validators、clean 为 Django 校验，跨表授权与状态转换由服务事务控制。

## User（accounts）

AbstractUser；username 全局唯一；ADMIN 无成员关系；is_staff/is_superuser=false；登录锁与禁用独立。

| 字段 | Django 类型与关系 | null / blank | 默认 | 含义与保护 |
|---|---|---|---|---|
| id | BigAutoField / PK | False / True | 无 | 框架字段 |
| password | CharField(128) | False / False | 无 | Django 哈希格式；密码明文不落库；校验 MaxLengthValidator(128) |
| last_login | DateTimeField | True / True | 无 | 框架登录时间 |
| is_superuser | BooleanField | False / False | False | 不作业务角色，不开放 Admin |
| username | CharField(150) / UNIQUE | False / False | 无 | 唯一；登录名；校验 MaxLengthValidator(150) |
| first_name | CharField(150) | False / True | 无 | 非首版业务权限字段；不暴露未授权写入；校验 MaxLengthValidator(150) |
| last_name | CharField(150) | False / True | 无 | 非首版业务权限字段；不暴露未授权写入；校验 MaxLengthValidator(150) |
| email | EmailField(254) | False / True | 无 | 非首版业务权限字段；不暴露未授权写入；校验 MaxLengthValidator(254) |
| is_staff | BooleanField | False / False | False | 不作业务角色，不开放 Admin |
| is_active | BooleanField | False / False | True | 禁用标记 |
| date_joined | DateTimeField | False / False | now | 创建时间 |
| account_type | CharField(16) | False / False | User.AccountType.BUSINESS | BUSINESS/ADMIN；不可自改；枚举 BUSINESS, ADMIN；校验 MaxLengthValidator(16) |
| failed_login_count | PositiveIntegerField | False / False | 0 | 账号行锁维护 |
| locked_until | DateTimeField | True / True | 无 | 登录锁截止 |
| session_version | PositiveBigIntegerField | False / False | 1 | 密码变更/禁用递增 |
| groups | ManyToManyField → auth.Group | False / True | 无 | 非首版业务权限字段；不暴露未授权写入 |
| user_permissions | ManyToManyField → auth.Permission | False / True | 无 | 非首版业务权限字段；不暴露未授权写入 |

模型声明的数据库约束与索引

- 无额外 Meta 约束或索引；字段约束见上表。

## Lab（org）

ACTIVE/ARCHIVED；不物理删除，无 leader_id。

| 字段 | Django 类型与关系 | null / blank | 默认 | 含义与保护 |
|---|---|---|---|---|
| id | BigAutoField / PK | False / True | 无 | 服务端维护 |
| name | CharField(100) | False / False | 无 | 显示名；校验 MaxLengthValidator(100) |
| description | TextField(2000) | False / True | '' | 简介；仅公开允许字段；校验 MaxLengthValidator(2000) |
| status | CharField(16) | False / False | Lab.Status.ACTIVE | ACTIVE/ARCHIVED；枚举 ACTIVE, ARCHIVED；校验 MaxLengthValidator(16) |
| created_by | ForeignKey → accounts.User / PROTECT / db_index | False / False | 无 | 创建申请人 |
| created_at | DateTimeField | False / False | now | 创建 |
| archived_at | DateTimeField | True / True | 无 | 归档时间 |

模型声明的数据库约束与索引

- 无额外 Meta 约束或索引；字段约束见上表。

## LabMembership（org）

UNIQUE(user,lab,active_marker)，CHECK ACTIVE 且 marker=1 非NULL；ENDED 且 NULL。跨账号类型检查在 service。

| 字段 | Django 类型与关系 | null / blank | 默认 | 含义与保护 |
|---|---|---|---|---|
| id | BigAutoField / PK | False / True | 无 | 服务端维护 |
| user | ForeignKey → accounts.User / PROTECT / db_index | False / False | 无 | 仅 BUSINESS |
| lab | ForeignKey → org.Lab / PROTECT / db_index | False / False | 无 | 当地范围 |
| role | CharField(16) | False / False | LabMembership.Role.MEMBER | MEMBER/LEADER；枚举 MEMBER, LEADER；校验 MaxLengthValidator(16) |
| status | CharField(16) | False / False | LabMembership.Status.ACTIVE | ACTIVE/ENDED；枚举 ACTIVE, ENDED；校验 MaxLengthValidator(16) |
| active_marker | PositiveSmallIntegerField | True / True | 1 | ACTIVE=1；终态 NULL |
| joined_at | DateTimeField | False / False | now | 新加入 |
| ended_at | DateTimeField | True / True | 无 | 终止时间 |
| end_reason | CharField(64) | False / True | '' | 终止原因编码；校验 MaxLengthValidator(64) |

模型声明的数据库约束与索引

- `org_membership_user_lab_marker_uniq` UNIQUE ('user', 'lab', 'active_marker')
- `org_membership_status_marker_valid` CHECK `(OR: (AND: ('active_marker', 1), ('active_marker__isnull', False), ('status', 'ACTIVE')), (AND: ('active_marker__isnull', True), ('status', 'ENDED')))`

## LabCreationRequest（org）

申请/评审历史；审批原子创建 Lab 与首任成员；每申请至多一个结果 Lab。

| 字段 | Django 类型与关系 | null / blank | 默认 | 含义与保护 |
|---|---|---|---|---|
| id | BigAutoField / PK | False / True | 无 | 服务端维护 |
| applicant | ForeignKey → accounts.User / PROTECT / db_index | False / False | 无 | 有效 BUSINESS |
| proposed_name | CharField(100) | False / False | 无 | 申请名称；校验 MaxLengthValidator(100) |
| proposed_description | TextField(2000) | False / True | '' | 申请简介；校验 MaxLengthValidator(2000) |
| status | CharField(16) | False / False | LabRequestStatus.PENDING | PENDING/APPROVED/REJECTED/INVALIDATED；枚举 PENDING, APPROVED, REJECTED, INVALIDATED；校验 MaxLengthValidator(16) |
| created_at | DateTimeField | False / False | now | 提交 |
| reviewed_by | ForeignKey → accounts.User / PROTECT / db_index | True / True | 无 | ADMIN |
| reviewed_at | DateTimeField | True / True | 无 | 审批时间 |
| review_reason | TextField(500) | False / True | '' | 意见；校验 MaxLengthValidator(500) |
| created_lab | OneToOneField → org.Lab / PROTECT / UNIQUE / db_index | True / True | 无 | 批准结果 |

模型声明的数据库约束与索引

- 无额外 Meta 约束或索引；字段约束见上表。

## LabJoinRequest（org）

申请人、目标 Lab；重复待审按业务校验；批准创建新成员关系。

| 字段 | Django 类型与关系 | null / blank | 默认 | 含义与保护 |
|---|---|---|---|---|
| id | BigAutoField / PK | False / True | 无 | 服务端维护 |
| applicant | ForeignKey → accounts.User / PROTECT / db_index | False / False | 无 | 有效 BUSINESS |
| lab | ForeignKey → org.Lab / PROTECT / db_index | False / False | 无 | 目标 |
| status | CharField(16) | False / False | LabRequestStatus.PENDING | PENDING/APPROVED/REJECTED/INVALIDATED；枚举 PENDING, APPROVED, REJECTED, INVALIDATED；校验 MaxLengthValidator(16) |
| created_at | DateTimeField | False / False | now | 提交 |
| reviewed_by | ForeignKey → accounts.User / PROTECT / db_index | True / True | 无 | 当地有效负责人 |
| reviewed_at | DateTimeField | True / True | 无 | 审批 |
| review_reason | TextField(500) | False / True | '' | 意见；校验 MaxLengthValidator(500) |
| created_membership | OneToOneField → org.LabMembership / PROTECT / UNIQUE / db_index | True / True | 无 | 批准结果 |

模型声明的数据库约束与索引

- 无额外 Meta 约束或索引；字段约束见上表。

## EquipmentCategory（equipment）

策略版本变化与培训版本变化分离；同一实验室范围。

| 字段 | Django 类型与关系 | null / blank | 默认 | 含义与保护 |
|---|---|---|---|---|
| id | BigAutoField / PK | False / True | 无 | 服务端维护 |
| lab | ForeignKey → org.Lab / PROTECT / db_index | False / False | 无 | 归属 |
| name | CharField(100) | False / False | 无 | 名称；校验 MaxLengthValidator(100) |
| description | TextField(2000) | False / True | '' | 简介；校验 MaxLengthValidator(2000) |
| requires_qualification | BooleanField | False / False | True | 新建时明确配置 |
| approval_mode | CharField(16) / utf8mb4_0900_bin | False / False | EquipmentCategory.ApprovalMode.AUTO | AUTO/MANUAL；枚举 AUTO, MANUAL；校验 MaxLengthValidator(16) |
| training_requirement | TextField(2000) | False / True | '' | 线下要求；校验 MaxLengthValidator(2000) |
| policy_version | PositiveBigIntegerField | False / False | 1 | 策略版本 |
| training_version | PositiveBigIntegerField | False / False | 1 | 实质培训版本 |
| last_policy_change_reason | TextField(500) | False / True | '' | 最近策略变更理由，仅授权业务流程写入；校验 MaxLengthValidator(500) |

模型声明的数据库约束与索引

- `equip_category_approval_valid` CHECK `(AND: ('approval_mode__in', ('AUTO', 'MANUAL')))`

## Equipment（equipment）

UNIQUE(lab,asset_code) 永久；category.lab=lab；非 AVAILABLE 不得 booking_open。

| 字段 | Django 类型与关系 | null / blank | 默认 | 含义与保护 |
|---|---|---|---|---|
| id | BigAutoField / PK | False / True | 无 | 服务端维护 |
| lab | ForeignKey → org.Lab / PROTECT / db_index | False / False | 无 | 归属 |
| category | ForeignKey → equipment.EquipmentCategory / PROTECT / db_index | False / False | 无 | 同实验室 |
| asset_code | CharField(64) / utf8mb4_0900_bin | False / False | 无 | 永久资产编号；列使用 `utf8mb4_0900_bin` 精确比较；校验 MaxLengthValidator(64) |
| name | CharField(100) | False / False | 无 | 设备名称；校验 MaxLengthValidator(100) |
| model | CharField(100) | False / True | '' | 型号；校验 MaxLengthValidator(100) |
| location | CharField(100) | False / True | '' | 地点；校验 MaxLengthValidator(100) |
| description | TextField(2000) | False / True | '' | 描述；校验 MaxLengthValidator(2000) |
| status | CharField(24) / utf8mb4_0900_bin | False / False | Equipment.Status.AVAILABLE | AVAILABLE/SUSPECTED_FAULT/FAULTED/ARCHIVED；枚举 AVAILABLE, SUSPECTED_FAULT, FAULTED, ARCHIVED；校验 MaxLengthValidator(24) |
| booking_open | BooleanField | False / False | True | 仅合法流程设置；AVAILABLE 也可能 false |
| policy_version | PositiveBigIntegerField | False / False | 1 | 设备版本 |
| last_policy_change_reason | TextField(500) | False / True | '' | 最近策略变更理由，仅授权业务流程写入；校验 MaxLengthValidator(500) |

模型声明的数据库约束与索引

- `equip_lab_asset_code_uniq` UNIQUE ('lab', 'asset_code')
- `equip_status_valid` CHECK `(AND: ('status__in', ('AVAILABLE', 'SUSPECTED_FAULT', 'FAULTED', 'ARCHIVED')))`
- `equip_open_only_when_available` CHECK `(OR: ('booking_open', False), ('status', 'AVAILABLE'))`

## EquipmentPolicyRequest（equipment）

类型限定；严格版本检查；新建目标可空；失权即 INVALIDATED。版本/变更 JSON 只允许定义字段。

| 字段 | Django 类型与关系 | null / blank | 默认 | 含义与保护 |
|---|---|---|---|---|
| id | BigAutoField / PK | False / True | 无 | 服务端维护 |
| lab | ForeignKey → org.Lab / PROTECT / db_index | False / False | 无 | 作用范围 |
| request_type | CharField(40) / utf8mb4_0900_bin | False / False | 无 | 策略变更/需审批创建类型 allowlist；枚举 CREATE_NO_QUALIFICATION_CATEGORY, ADD_EQUIPMENT_TO_EXEMPT_CATEGORY, CHANGE_CATEGORY_APPROVAL_MODE, CHANGE_CATEGORY_QUALIFICATION, CHANGE_CATEGORY_TRAINING, CHANGE_EQUIPMENT_CATEGORY, CHANGE_EQUIPMENT_MODEL；校验 MaxLengthValidator(40) |
| requested_by | ForeignKey → accounts.User / PROTECT / db_index | False / False | 无 | 当地负责人 |
| target_type | CharField(24) / utf8mb4_0900_bin | False / False | 无 | CATEGORY/EQUIPMENT 等 allowlist；枚举 CATEGORY, EQUIPMENT；校验 MaxLengthValidator(24) |
| target_id | PositiveBigIntegerField | True / True | 无 | 待创建时空；非通用 FK |
| expected_policy_version | PositiveBigIntegerField | True / True | 无 | 当前设备或类别策略版本 |
| expected_category_version | PositiveBigIntegerField | True / True | 无 | 原类别版本 |
| expected_target_category_version | PositiveBigIntegerField | True / True | 无 | 改类别时目标版本 |
| expected_training_version | PositiveBigIntegerField | True / True | 无 | 预期培训版本，审批时核对 |
| proposed_changes | JSONField | False / False | 无 | 类型化字段白名单，不直接 mass assignment |
| comparison_snapshot | JSONField | True / True | 无 | 提交时变更比较快照；历史 NULL 表示未知。 |
| reason | TextField(500) | False / False | 无 | 变更理由；校验 MaxLengthValidator(500) |
| status | CharField(16) / utf8mb4_0900_bin | False / False | EquipmentPolicyRequest.Status.PENDING | PENDING/APPROVED/REJECTED/INVALIDATED；枚举 PENDING, APPROVED, REJECTED, INVALIDATED；校验 MaxLengthValidator(16) |
| created_at | DateTimeField | False / False | now | 提交 |
| reviewed_by | ForeignKey → accounts.User / PROTECT / db_index | True / True | 无 | 其他有效负责人 |
| reviewed_at | DateTimeField | True / True | 无 | 处理时间 |
| review_reason | TextField(500) | False / True | '' | 处理意见；校验 MaxLengthValidator(500) |

模型声明的数据库约束与索引

- `equip_policy_type_version` CHECK `(OR: (AND: ('expected_policy_version__isnull', True), ('expected_target_category_version__isnull', True), ('expected_training_version__isnull', True), (OR: (AND: ('expected_category_version__isnull', True), ('request_type', 'CREATE_NO_QUALIFICATION_CATEGORY'), ('target_type', 'CATEGORY')), (AND: ('expected_category_version__isnull', False), ('request_type', 'ADD_EQUIPMENT_TO_EXEMPT_CATEGORY'), ('target_type', 'EQUIPMENT')))), (AND: ('expected_category_version__isnull', True), ('expected_policy_version__isnull', False), ('request_type__in', ('CHANGE_CATEGORY_APPROVAL_MODE', 'CHANGE_CATEGORY_QUALIFICATION', 'CHANGE_CATEGORY_TRAINING', 'CHANGE_EQUIPMENT_CATEGORY', 'CHANGE_EQUIPMENT_MODEL')), ('target_id__isnull', False)))`
- `equip_policy_review_state` CHECK `(OR: (AND: ('review_reason', ''), ('reviewed_at__isnull', True), ('reviewed_by__isnull', True), ('status__in', ['PENDING', 'INVALIDATED'])), (AND: ('reviewed_at__isnull', False), ('reviewed_by__isnull', False), (NOT (AND: ('reviewed_by', F(requested_by)))), (OR: (AND: ('review_reason', ''), ('status', 'APPROVED'), ('target_id__isnull', False)), (AND: ('review_reason__gt', ''), ('status', 'REJECTED')))))`

## Qualification（qualification）

UNIQUE(membership,category,active_marker)；CHECK ACTIVE 非NULL=1 其余NULL；当前时间、培训版本和同实验室再验；重授新记录。

| 字段 | Django 类型与关系 | null / blank | 默认 | 含义与保护 |
|---|---|---|---|---|
| id | BigAutoField / PK | False / True | 无 | 服务端维护 |
| membership | ForeignKey → org.LabMembership / PROTECT / db_index | False / False | 无 | 资格受益成员关系 |
| category | ForeignKey → equipment.EquipmentCategory / PROTECT / db_index | False / False | 无 | 同 lab |
| status | CharField(16) / utf8mb4_0900_bin | False / False | Qualification.Status.ACTIVE | ACTIVE/EXPIRED/REVOKED/INVALIDATED/SUPERSEDED；枚举 ACTIVE, EXPIRED, REVOKED, INVALIDATED, SUPERSEDED；校验 MaxLengthValidator(16) |
| active_marker | PositiveSmallIntegerField | True / True | 1 | 同上 |
| valid_from | DateTimeField | False / False | now | 生效起始 |
| expires_at | DateTimeField | True / True | 无 | NULL 永久；临时大于 valid_from |
| granted_by | ForeignKey → accounts.User / PROTECT / db_index | False / False | 无 | 授权人 |
| granted_at | DateTimeField | False / False | now | 授权时间 |
| trainer | CharField(100) | False / False | 无 | 线下培训人员；校验 MaxLengthValidator(100) |
| training_date | DateField | False / False | 无 | 培训日期 |
| training_evidence | TextField(500) | False / False | 无 | 证明引用/确认，不含附件；校验 MaxLengthValidator(500) |
| training_version | PositiveBigIntegerField | False / False | 无 | 授权时类别培训版本 |
| invalidated_at | DateTimeField | True / True | 无 | 终止事实时间 |
| invalidated_reason | CharField(64) | False / True | '' | 原因编码；校验 MaxLengthValidator(64) |
| category_name_snapshot | CharField(100) | False / False | 无 | 历史展示，不用于授权；校验 MaxLengthValidator(100) |
| lab_name_snapshot | CharField(100) | False / False | 无 | 历史展示；校验 MaxLengthValidator(100) |

模型声明的数据库约束与索引

- `qual_active_unique` UNIQUE ('membership', 'category', 'active_marker')
- `qual_status_marker_valid` CHECK `(OR: (AND: ('active_marker', 1), ('active_marker__isnull', False), ('status', 'ACTIVE')), (AND: ('active_marker__isnull', True), ('status__in', ('EXPIRED', 'REVOKED', 'INVALIDATED', 'SUPERSEDED'))))`
- `qual_valid_interval` CHECK `(OR: ('expires_at__isnull', True), ('expires_at__gt', F(valid_from)))`
- `qual_training_version_positive` CHECK `(AND: ('training_version__gte', 1))`
- INDEX `qual_member_category_idx` ['membership', 'category', 'status', 'expires_at']

## QualificationRequest（qualification）

申请人和实际受益人区分；直接授予可不造申请；批准重验当前培训/权限及期限。

| 字段 | Django 类型与关系 | null / blank | 默认 | 含义与保护 |
|---|---|---|---|---|
| id | BigAutoField / PK | False / True | 无 | 服务端维护 |
| requested_by | ForeignKey → accounts.User / PROTECT / db_index | False / False | 无 | 发起账号 |
| beneficiary_membership | ForeignKey → org.LabMembership / PROTECT / db_index | False / False | 无 | 实际受益人 |
| category | ForeignKey → equipment.EquipmentCategory / PROTECT / db_index | False / False | 无 | 同 lab |
| requested_expires_at | DateTimeField | True / True | 无 | 永久为空 |
| trainer | CharField(100) | False / False | 无 | 培训确认；校验 MaxLengthValidator(100) |
| training_date | DateField | False / False | 无 | 培训日期 |
| training_evidence | TextField(500) | False / False | 无 | 证明确认；校验 MaxLengthValidator(500) |
| expected_training_version | PositiveBigIntegerField | False / False | 无 | 申请时版本 |
| status | CharField(16) / utf8mb4_0900_bin | False / False | QualificationRequest.Status.PENDING | PENDING/APPROVED/REJECTED/INVALIDATED；枚举 PENDING, APPROVED, REJECTED, INVALIDATED；校验 MaxLengthValidator(16) |
| invalidated_reason | CharField(64) | False / True | '' | 服务端维护；校验 MaxLengthValidator(64) |
| created_at | DateTimeField | False / False | now | 申请 |
| reviewed_by | ForeignKey → accounts.User / PROTECT / db_index | True / True | 无 | 授权者 |
| reviewed_at | DateTimeField | True / True | 无 | 审核 |
| review_reason | TextField(500) | False / True | '' | 意见；校验 MaxLengthValidator(500) |
| granted_qualification | OneToOneField → qualification.Qualification / PROTECT / UNIQUE / db_index | True / True | 无 | 批准结果 |

模型声明的数据库约束与索引

- `qual_request_status_valid` CHECK `(AND: ('status__in', ('PENDING', 'APPROVED', 'REJECTED', 'INVALIDATED')))`
- `qual_request_training_positive` CHECK `(AND: ('expected_training_version__gte', 1))`

## Reservation（reservation）

时间不可编辑；30min对齐、30min–4h、提交完整14天；同 lab；状态合法；审批方式固定。

| 字段 | Django 类型与关系 | null / blank | 默认 | 含义与保护 |
|---|---|---|---|---|
| id | BigAutoField / PK | False / True | 无 | 服务端维护 |
| membership | ForeignKey → org.LabMembership / PROTECT / db_index | False / False | 无 | 预约人 |
| equipment | ForeignKey → equipment.Equipment / PROTECT / db_index | False / False | 无 | 同实验室 |
| start_at | DateTimeField | False / False | 无 | 原开始 |
| end_at | DateTimeField | False / False | 无 | 原结束 |
| effective_end_at | DateTimeField | False / False | 无 | 释放后的有效截止，不延长 |
| status | CharField(16) / utf8mb4_0900_bin | False / False | ReservationStatus.PENDING | PENDING/APPROVED/IN_USE/COMPLETED/REJECTED/CANCELLED/EXPIRED；枚举 PENDING, APPROVED, IN_USE, COMPLETED, REJECTED, CANCELLED, EXPIRED；校验 MaxLengthValidator(16) |
| approval_method | CharField(16) / utf8mb4_0900_bin | False / False | 无 | AUTO/MANUAL/SOLE_LEADER；枚举 AUTO, MANUAL, SOLE_LEADER；校验 MaxLengthValidator(16) |
| reviewed_by | ForeignKey → accounts.User / PROTECT / db_index | True / True | 无 | 人工审批或适用免审批执行人 |
| reviewed_at | DateTimeField | True / True | 无 | 决定时间 |
| review_reason | TextField(500) | False / True | '' | 意见；校验 MaxLengthValidator(500) |
| cancelled_by | ForeignKey → accounts.User / PROTECT / db_index | True / True | 无 | 系统被动可空 |
| cancelled_at | DateTimeField | True / True | 无 | 取消时间 |
| cancel_reason | CharField(64) | False / True | '' | 原因编码；校验 MaxLengthValidator(64) |
| cancellation_note | TextField(500) | False / True | '' | 取消预约时的说明；校验 MaxLengthValidator(500) |
| created_at | DateTimeField | False / False | now | 提交 |
| updated_at | DateTimeField | False / False | now | 最后转换 |
| lab_name_snapshot | CharField(100) | False / False | 无 | 本人有限历史；校验 MaxLengthValidator(100) |
| equipment_name_snapshot | CharField(100) | False / False | 无 | 本人有限历史；校验 MaxLengthValidator(100) |

模型声明的数据库约束与索引

- `res_interval_nonempty` CHECK `(AND: ('end_at__gt', F(start_at)))`
- `res_effective_end_in_bounds` CHECK `(AND: ('effective_end_at__gte', F(start_at)), ('effective_end_at__lte', F(end_at)))`
- `res_status_valid` CHECK `(AND: ('status__in', ['PENDING', 'APPROVED', 'IN_USE', 'COMPLETED', 'REJECTED', 'CANCELLED', 'EXPIRED']))`
- `res_approval_method_valid` CHECK `(AND: ('approval_method__in', ['AUTO', 'MANUAL', 'SOLE_LEADER']))`
- INDEX `res_equipment_state_start_idx` ['equipment', 'status', 'start_at']
- INDEX `res_member_state_start_idx` ['membership', 'status', 'start_at']

## ReservationSlot（reservation）

UNIQUE(equipment,slot_start)，equipment 与 reservation 一致；每预约最多8个；按合法释放删除。

| 字段 | Django 类型与关系 | null / blank | 默认 | 含义与保护 |
|---|---|---|---|---|
| id | BigAutoField / PK | False / True | 无 | 服务端维护 |
| reservation | ForeignKey → reservation.Reservation / PROTECT / db_index | False / False | 无 | 批准预约 |
| equipment | ForeignKey → equipment.Equipment / PROTECT / db_index | False / False | 无 | 同预约 |
| slot_start | DateTimeField | False / False | 无 | 30min对齐 |

模型声明的数据库约束与索引

- `res_equipment_slot_uniq` UNIQUE ('equipment', 'slot_start')

## UsageRecord（usage）

预约唯一；ended_at 实际确认；authorization_ended_at 首次安全授权终止不可恢复，独立于实际占用。

| 字段 | Django 类型与关系 | null / blank | 默认 | 含义与保护 |
|---|---|---|---|---|
| id | BigAutoField / PK | False / True | 无 | 服务端维护 |
| reservation | OneToOneField → reservation.Reservation / PROTECT / UNIQUE / db_index | False / False | 无 | 每预约最多一次 |
| started_at | DateTimeField | False / False | now | 服务端开始 |
| ended_at | DateTimeField | True / True | 无 | 确认安全停止时间 |
| start_condition | CharField(32) | False / False | 无 | 正常开始；故障不创建使用；校验 MaxLengthValidator(32) |
| end_condition | CharField(32) | False / True | '' | 结束状态 allowlist；校验 MaxLengthValidator(32) |
| ended_by | ForeignKey → accounts.User / PROTECT / db_index | True / True | 无 | 本人/负责人 |
| end_method | CharField(16) / utf8mb4_0900_bin | False / True | '' | OWNER/LEADER；枚举 OWNER, LEADER；校验 MaxLengthValidator(16) |
| end_reason | TextField(500) | False / True | '' | 代结束理由；校验 MaxLengthValidator(500) |
| remark | TextField(500) | False / True | '' | 备注；校验 MaxLengthValidator(500) |
| authorization_ended_at | DateTimeField | True / True | 无 | 首次终止继续使用授权 |
| authorization_end_reason | CharField(64) | False / True | '' | 首次终止原因；校验 MaxLengthValidator(64) |

模型声明的数据库约束与索引

- `usage_record_end_not_before_start` CHECK `(OR: ('ended_at__isnull', True), ('ended_at__gte', F(started_at)))`
- `usage_auth_end_not_before_start` CHECK `(OR: ('authorization_ended_at__isnull', True), ('authorization_ended_at__gte', F(started_at)))`
- `usage_record_end_method_valid` CHECK `(AND: ('end_method__in', ('', 'OWNER', 'LEADER')))`
- INDEX `usage_record_ended_at_idx` ['ended_at']

## ActiveUsage（usage）

两个 OneToOne 唯一；equipment 与 usage.reservation 一致；仅确认停止删除。

| 字段 | Django 类型与关系 | null / blank | 默认 | 含义与保护 |
|---|---|---|---|---|
| id | BigAutoField / PK | False / True | 无 | 服务端维护 |
| equipment | OneToOneField → equipment.Equipment / PROTECT / UNIQUE / db_index | False / False | 无 | 设备唯一实际占用 |
| usage | OneToOneField → usage.UsageRecord / PROTECT / UNIQUE / db_index | False / False | 无 | 未结束使用 |

模型声明的数据库约束与索引

- 无额外 Meta 约束或索引；字段约束见上表。

## UsageAnomaly（usage）

UNIQUE(usage,anomaly_type)；同一类型一次，首次授权终止不覆盖。

| 字段 | Django 类型与关系 | null / blank | 默认 | 含义与保护 |
|---|---|---|---|---|
| id | BigAutoField / PK | False / True | 无 | 服务端维护 |
| usage | ForeignKey → usage.UsageRecord / PROTECT / db_index | False / False | 无 | 使用 |
| anomaly_type | CharField(32) / utf8mb4_0900_bin | False / False | 无 | OVERDUE/QUALIFICATION_LOST/ACCOUNT_DISABLED/EQUIPMENT_FAULT/POLICY_CHANGED/MEMBERSHIP_LOST；枚举 OVERDUE, QUALIFICATION_LOST, ACCOUNT_DISABLED, EQUIPMENT_FAULT, POLICY_CHANGED, MEMBERSHIP_LOST；校验 MaxLengthValidator(32) |
| detected_at | DateTimeField | False / False | now | 发现时间 |
| occurred_at | DateTimeField | False / False | 无 | 事实发生时间 |
| detail | TextField(500) | False / True | '' | 允许字段，不含敏感正文；校验 MaxLengthValidator(500) |

模型声明的数据库约束与索引

- `usage_anomaly_usage_type_uniq` UNIQUE ('usage', 'anomaly_type')
- `usage_anomaly_type_valid` CHECK `(AND: ('anomaly_type__in', ('OVERDUE', 'QUALIFICATION_LOST', 'ACCOUNT_DISABLED', 'EQUIPMENT_FAULT', 'POLICY_CHANGED', 'MEMBERSHIP_LOST')))`
- `usage_anomaly_detected_not_before_event` CHECK `(AND: ('occurred_at__lte', F(detected_at)))`

## FaultReport（fault）

REPORTED/CONFIRMED 开放；其余关闭；ActiveFault 与事件设备一致；历史不可覆盖。

| 字段 | Django 类型与关系 | null / blank | 默认 | 含义与保护 |
|---|---|---|---|---|
| id | BigAutoField / PK | False / True | 无 | 服务端维护 |
| equipment | ForeignKey → equipment.Equipment / PROTECT / db_index | False / False | 无 | 设备 |
| reporter | ForeignKey → org.LabMembership / PROTECT / db_index | False / False | 无 | 当地报告身份 |
| usage | ForeignKey → usage.UsageRecord / PROTECT / db_index | True / True | 无 | 相关使用 |
| description | TextField(2000) | False / False | 无 | 故障描述；校验 MaxLengthValidator(2000) |
| occurrence_stage | CharField(24) / utf8mb4_0900_bin | False / False | 无 | BEFORE/DURING/AFTER/OTHER；枚举 BEFORE, DURING, AFTER, OTHER；校验 MaxLengthValidator(24) |
| reported_at | DateTimeField | False / False | now | 时间 |
| status | CharField(16) / utf8mb4_0900_bin | False / False | FaultReport.Status.REPORTED | REPORTED/CONFIRMED/DISMISSED/RESOLVED/SCRAPPED/LAB_CLOSED；枚举 REPORTED, CONFIRMED, DISMISSED, RESOLVED, SCRAPPED, LAB_CLOSED；校验 MaxLengthValidator(16) |
| confirmed_by | ForeignKey → accounts.User / PROTECT / db_index | True / True | 无 | 确认人 |
| confirmed_at | DateTimeField | True / True | 无 | 确认时间 |
| confirmation_note | TextField(500) | False / True | '' | 确认说明；校验 MaxLengthValidator(500) |
| closed_by | ForeignKey → accounts.User / PROTECT / db_index | True / True | 无 | 关闭人 |
| closed_at | DateTimeField | True / True | 无 | 关闭时间 |
| closure_note | TextField(500) | False / True | '' | 检查/维修/报废/解散理由；校验 MaxLengthValidator(500) |

模型声明的数据库约束与索引

- `fault_occurrence_stage_valid` CHECK `(AND: ('occurrence_stage__in', ('BEFORE', 'DURING', 'AFTER', 'OTHER')))`
- `fault_report_status_valid` CHECK `(AND: ('status__in', ('REPORTED', 'CONFIRMED', 'DISMISSED', 'RESOLVED', 'SCRAPPED', 'LAB_CLOSED')))`
- INDEX `fault_equipment_status_idx` ['equipment', 'status']

## ActiveFault（fault）

两个 OneToOne 唯一；关闭事件删除辅助标记，不删除报告。

| 字段 | Django 类型与关系 | null / blank | 默认 | 含义与保护 |
|---|---|---|---|---|
| id | BigAutoField / PK | False / True | 无 | 服务端维护 |
| equipment | OneToOneField → equipment.Equipment / PROTECT / UNIQUE / db_index | False / False | 无 | 设备唯一开放事件 |
| fault | OneToOneField → fault.FaultReport / PROTECT / UNIQUE / db_index | False / False | 无 | 开放报告 |

模型声明的数据库约束与索引

- 无额外 Meta 约束或索引；字段约束见上表。

## FaultBookingRecovery（fault）

故障关闭后实际重新开放预约的历史事实；同一故障至多一条。

| 字段 | Django 类型与关系 | null / blank | 默认 | 含义与保护 |
|---|---|---|---|---|
| id | BigAutoField / PK | False / True | 无 | 服务端维护 |
| fault | OneToOneField → fault.FaultReport / PROTECT / UNIQUE / db_index | False / False | 无 | 关联故障 |
| reopened_by | ForeignKey → accounts.User / PROTECT / db_index | False / False | 无 | 恢复操作者 |
| reopened_at | DateTimeField | False / False | 无 | 实际恢复时间 |
| with_repair | BooleanField | False / False | 无 | 是否维修后恢复 |

模型声明的数据库约束与索引

- 无额外 Meta 约束或索引；字段约束见上表。

## LeaveRequest（leave）

原时间不编辑，分钟对齐；同成员同 lab 有效待审/批准区间不重叠；生效中按时间派生；私人原因。

| 字段 | Django 类型与关系 | null / blank | 默认 | 含义与保护 |
|---|---|---|---|---|
| id | BigAutoField / PK | False / True | 无 | 服务端维护 |
| membership | ForeignKey → org.LabMembership / PROTECT / db_index | False / False | 无 | 本人当地成员关系 |
| start_at | DateTimeField | False / False | 无 | 原开始 |
| end_at | DateTimeField | False / False | 无 | 原结束 |
| effective_end_at | DateTimeField | False / False | 无 | 提前结束后有效截止 |
| reason | TextField(500) | False / False | 无 | 私人正文；校验 MaxLengthValidator(500) |
| status | CharField(16) | False / False | LeaveRequest.Status.PENDING | PENDING/APPROVED/REJECTED/WITHDRAWN/CANCELLED/EXPIRED/COMPLETED/TERMINATED；枚举 PENDING, APPROVED, REJECTED, WITHDRAWN, CANCELLED, EXPIRED, COMPLETED, TERMINATED；校验 MaxLengthValidator(16) |
| approval_method | CharField(16) | False / False | 无 | MANUAL/SOLE_LEADER；枚举 MANUAL, SOLE_LEADER；校验 MaxLengthValidator(16) |
| created_at | DateTimeField | False / False | now | 提交 |
| reviewed_by | ForeignKey → accounts.User / PROTECT / db_index | True / True | 无 | 审批 |
| reviewed_at | DateTimeField | True / True | 无 | 审批时间 |
| review_reason | TextField(500) | False / True | '' | 审批意见；校验 MaxLengthValidator(500) |
| terminated_at | DateTimeField | True / True | 无 | 提前结束/终止/取消等处理时刻 |
| termination_reason | CharField(64) | False / True | '' | 原因编码；校验 MaxLengthValidator(64) |
| lab_name_snapshot | CharField(100) | False / False | 无 | 历史必要字段；校验 MaxLengthValidator(100) |
| cancelled_reservation_count | PositiveIntegerField | True / False | 无 | 批准时实际取消数量；NULL 未知或未批准，0 为已确认无取消；editable=False |

模型声明的数据库约束与索引

- `leave_original_interval_valid` CHECK `(AND: ('end_at__gt', F(start_at)))`
- `leave_effective_end_in_bounds` CHECK `(AND: ('effective_end_at__lte', F(end_at)))`
- `leave_open_interval_nonempty` CHECK `(OR: (NOT (AND: ('status__in', ('PENDING', 'APPROVED')))), ('effective_end_at__gt', F(start_at)))`
- INDEX `leave_member_status_start_idx` ['membership', 'status', 'start_at']

## LeaveReservationCancellation（leave）

批准请假时实际联动取消的预约历史；预约为唯一主键。

| 字段 | Django 类型与关系 | null / blank | 默认 | 含义与保护 |
|---|---|---|---|---|
| leave | ForeignKey → leave.LeaveRequest / PROTECT / db_index | False / False | 无 | 关联请假 |
| reservation | OneToOneField → reservation.Reservation / PROTECT / PK / db_index | False / False | 无 | 关联取消预约 |

模型声明的数据库约束与索引

- 无额外 Meta 约束或索引；字段约束见上表。

## Notification（notice）

UNIQUE(recipient,event_key)，只接收人读/标已读；历史链接重新授权。

| 字段 | Django 类型与关系 | null / blank | 默认 | 含义与保护 |
|---|---|---|---|---|
| id | BigAutoField / PK | False / True | 无 | 服务端维护 |
| recipient | ForeignKey → accounts.User / PROTECT / db_index | False / False | 无 | 接收人 |
| lab | ForeignKey → org.Lab / PROTECT / db_index | True / True | 无 | 事件来源范围 |
| event_type | CharField(64) | False / False | 无 | 允许事件类型；校验 MaxLengthValidator(64) |
| event_key | CharField(191) | False / False | 无 | 稳定去重键；校验 MaxLengthValidator(191) |
| title | CharField(100) | False / False | 无 | 纯文本；校验 MaxLengthValidator(100) |
| content | TextField(2000) | False / False | 无 | 最小化授权内容 |
| target_type | CharField(32) | False / True | '' | 内部链接 allowlist；校验 MaxLengthValidator(32) |
| target_id | PositiveBigIntegerField | True / True | 无 | 可空；不接受 raw URL |
| created_at | DateTimeField | False / False | now | 生成 |
| read_at | DateTimeField | True / True | 无 | NULL 未读 |

模型声明的数据库约束与索引

- `notice_recipient_event_key_uniq` UNIQUE ('recipient', 'event_key')
- `notice_target_pair_valid` CHECK `(OR: (AND: ('target_id__isnull', True), ('target_type', '')), (AND: (NOT (AND: ('target_type', ''))), ('target_id__gt', 0), ('target_id__isnull', False)))`

## Announcement（notice）

全局手动 lab=NULL；当地手动/系统 lab 非空；system event_key 唯一非空，manual NULL；系统不手改。

| 字段 | Django 类型与关系 | null / blank | 默认 | 含义与保护 |
|---|---|---|---|---|
| id | BigAutoField / PK | False / True | 无 | 服务端维护 |
| lab | ForeignKey → org.Lab / PROTECT / db_index | True / True | 无 | 全局为空 |
| source | CharField(16) / utf8mb4_0900_bin | False / False | Announcement.Source.MANUAL | MANUAL/SYSTEM；枚举 MANUAL, SYSTEM；校验 MaxLengthValidator(16) |
| title | CharField(100) | False / False | 无 | 纯文本；校验 MaxLengthValidator(100) |
| content | TextField(4000) | False / False | 无 | 纯文本；校验 MaxLengthValidator(4000) |
| status | CharField(16) / utf8mb4_0900_bin | False / False | Announcement.Status.PUBLISHED | PUBLISHED/WITHDRAWN；枚举 PUBLISHED, WITHDRAWN；校验 MaxLengthValidator(16) |
| published_by | ForeignKey → accounts.User / PROTECT / db_index | True / True | 无 | 系统可空 |
| published_at | DateTimeField | False / False | now | 发布 |
| updated_by | ForeignKey → accounts.User / PROTECT / db_index | True / True | 无 | 最后编辑 |
| updated_at | DateTimeField | True / True | 无 | 编辑时间 |
| withdrawn_by | ForeignKey → accounts.User / PROTECT / db_index | True / True | 无 | 撤回 |
| withdrawn_at | DateTimeField | True / True | 无 | 撤回时间 |
| event_key | CharField(191) / UNIQUE / utf8mb4_0900_bin | True / True | 无 | 系统事件唯一；手动空；校验 MaxLengthValidator(191) |

模型声明的数据库约束与索引

- `notice_announcement_source` CHECK `(OR: (AND: ('event_key__isnull', True), ('published_by__isnull', False), ('source', 'MANUAL')), (AND: ('event_key__isnull', False), ('lab__isnull', False), ('source', 'SYSTEM'), ('status', 'PUBLISHED'), ('updated_at__isnull', True), ('updated_by__isnull', True), (NOT (AND: ('event_key', '')))))`
- `notice_announcement_status` CHECK `(OR: (AND: ('status', 'PUBLISHED'), ('withdrawn_at__isnull', True), ('withdrawn_by__isnull', True)), (AND: ('status', 'WITHDRAWN'), ('withdrawn_at__isnull', False), ('withdrawn_by__isnull', False)))`
- INDEX `notice_lab_status_time_idx` ['lab', 'status', 'published_at']

## AnnouncementRevision（notice）

UNIQUE(announcement,revision_no)；锁父记录；初始版本+每次编辑，不修改历史。

| 字段 | Django 类型与关系 | null / blank | 默认 | 含义与保护 |
|---|---|---|---|---|
| id | BigAutoField / PK | False / True | 无 | 服务端维护 |
| announcement | ForeignKey → notice.Announcement / PROTECT / db_index | False / False | 无 | 父公告 |
| revision_no | PositiveIntegerField | False / False | 无 | 从1开始 |
| title | CharField(100) | False / False | 无 | 版本标题；校验 MaxLengthValidator(100) |
| content | TextField(4000) | False / False | 无 | 版本正文；校验 MaxLengthValidator(4000) |
| created_by | ForeignKey → accounts.User / PROTECT / db_index | True / True | 无 | 系统可空 |
| created_at | DateTimeField | False / False | now | 版本时间 |

模型声明的数据库约束与索引

- `notice_revision_uniq` UNIQUE ('announcement', 'revision_no')
- `notice_revision_positive` CHECK `(AND: ('revision_no__gte', 1))`

## AuditLog（audit）

event_id 唯一；应用层 append-only，要求≥90天，实际留存待验收；范围、前后值、详情白名单，禁止敏感凭证/正文。

| 字段 | Django 类型与关系 | null / blank | 默认 | 含义与保护 |
|---|---|---|---|---|
| id | BigAutoField / PK | False / True | 无 | 服务端维护 |
| event_id | UUIDField(32) / UNIQUE | False / False | uuid4 | 唯一事件 ID；editable=False |
| occurred_at | DateTimeField | False / False | now | 事件时间 |
| actor | ForeignKey → accounts.User / PROTECT / db_index | True / True | 无 | ANONYMOUS/SYSTEM 为 NULL；未认证登录失败即使解析出候选账号也不归因给该账号 |
| actor_role | CharField(24) | False / False | 无 | ANONYMOUS/BUSINESS_USER/MEMBER/LEADER/PLATFORM_ADMIN/SYSTEM；枚举 ANONYMOUS, BUSINESS_USER, MEMBER, LEADER, PLATFORM_ADMIN, SYSTEM；校验 MaxLengthValidator(24) |
| scope | CharField(16) | False / False | 无 | PLATFORM/LAB；枚举 PLATFORM, LAB；校验 MaxLengthValidator(16) |
| lab | ForeignKey → org.Lab / PROTECT / db_index | True / True | 无 | LAB 必填 |
| action | CharField(64) | False / False | 无 | 动作 allowlist；校验 MaxLengthValidator(64) |
| target_type | CharField(32) | False / True | '' | 类型 allowlist；校验 MaxLengthValidator(32) |
| target_id | PositiveBigIntegerField | True / True | 无 | 对象标识；未认证登录失败仅在服务端确已解析且白名单允许时记录目标账号 ID，否则 NULL |
| result | CharField(16) | False / False | 无 | SUCCESS/DENIED/FAILED；枚举 SUCCESS, DENIED, FAILED；校验 MaxLengthValidator(16) |
| reason_code | CharField(64) | False / True | '' | 原因编码；校验 MaxLengthValidator(64) |
| detail | TextField(500) | False / True | '' | 安全详情 |
| before_data | JSONField | True / True | 无 | 允许的前值 |
| after_data | JSONField | True / True | 无 | 允许的后值 |
| source_ip | GenericIPAddressField(39) | True / True | 无 | 适用来源；可信代理 |
| request_id | CharField(64) | False / False | 无 | 服务端关联号；校验 MaxLengthValidator(64) |

模型声明的数据库约束与索引

- `audit_scope_lab_valid` CHECK `(OR: (AND: ('lab__isnull', True), ('scope', 'PLATFORM')), (AND: ('lab__isnull', False), ('scope', 'LAB')))`
- `audit_target_pair_valid` CHECK `(OR: (AND: ('target_id__isnull', True), ('target_type', '')), (AND: (NOT (AND: ('target_type', ''))), ('target_id__gt', 0), ('target_id__isnull', False)))`
- INDEX `audit_scope_time_idx` ['scope', 'lab', 'occurred_at']
- INDEX `audit_actor_time_idx` ['actor', 'occurred_at']
- INDEX `audit_action_time_idx` ['action', 'result', 'occurred_at']

## SystemWriteLock（common）

仅一条 id=1；数据迁移创建，缺失 fail closed；不可暴露 CRUD。

| 字段 | Django 类型与关系 | null / blank | 默认 | 含义与保护 |
|---|---|---|---|---|
| id | PositiveSmallIntegerField / PK | False / False | 1 | 固定主键 CHECK id=1 |

模型声明的数据库约束与索引

- `common_system_write_lock_id_eq_1` CHECK `(AND: ('id', 1))`

## 公共约束及访问控制

- 资格、预约、使用、故障、请假及组织跨表一致性依赖锁内服务校验。
- 预约时段、实际占用、开放故障各自独立；实际停止才释放 ActiveUsage。历史主体保留，辅助记录按服务规则删除。
- Django Session、auth、contenttypes、migrations 等框架表另计；工作台、推荐、周视图和提醒均无新增模型。
- 历史请假取消数量仅在迁移可验证关联时回填；未知保留 NULL。策略比较历史无可靠快照时保留 NULL。通知对象访问重新授权，快照不授予权限。
- 密码、Session、私人正文和审计元数据按权限最小化展示，禁止通用表单写入内部状态。
