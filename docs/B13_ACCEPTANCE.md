# M2.B13 B 线验收矩阵与证据归档

- 负责人：B（GitHub：`coisini612`）
- 归档日期：2026-12-15
- 初始归档基线：`origin/main` `af97600`（PR #41 合并提交）；P3 文档整改时已同步 `origin/main` `f3e193b`（PR #42，M3 请假 workflow/页面），B13 矩阵仍只覆盖 B 线范围。
- 工作分支：`feature/b13-module-acceptance`
- 当前结论：**B13 保持 `IN_PROGRESS`，不标记 `TESTED`**。B01～B12 代码、B 侧自动化契约和历史证据已归档；A 于 2026-12-15 明确，已有自动化测试覆盖的功能和安全反例不再要求逐项手工复现，B08/B12 完整人工功能走查与截图延至最终演示统一完成。当前未回填的人工记录不得写成“人工测试全部通过”；C 在 #36 共同基线上的 #41 正式落库专项仍由 C13 收尾。
- 本文不替代 P09，不运行全组全量回归，不把 C13/P09 的后续结果提前记为通过。

## 1. 合并版本核对

以下合并提交均在 `origin/main` `af97600` 的 Git 历史中确认；测试数量保留各 PR 当时环境与范围，不跨版本累加。

| PR | 内容 | main 合并提交 | 分支最终提交 / 备注 |
| --- | --- | --- | --- |
| #8 | AUTH、AUDIT 基础、Session 与认证入口 | `11ff53c` | PR 历史验收 333/333（215 普通、118 真实 MySQL），55.684s |
| #10 | EQUIP 模型、策略/状态只读基础 | `9d4e864` | `9d4e864` |
| #16 | ORG 创建/加入审计与公共 workflow 接入 | `8e5772c` | ORG 审计批 |
| #17 | QUAL 模型、完整区间与当前资格查询 | `7d14889` | `7d14889` |
| #18 | EQUIP 故障首报受限写 | `d9fa639` | `d9fa639` |
| #22 | FAULT 首报、使用异常审计动作 | `c3518fc` | `c3518fc` |
| #23 | EQUIP/QUAL 内部服务第一批 | `fc05de5` | 含资格申请、审批、授予等服务 |
| #26 | EQUIP 新增、特殊审批与编辑服务 | `7864b77` | `7864b77` |
| #28 | B07 EQUIP 真实 workflow | `62bf933` | `62bf933` |
| #30 | ORG/LEAVE/RES 生命周期审计 | `3db153c` | `3db153c` |
| #31 | B08 EQUIP 页面 | `e47606c` | `e47606c` |
| #32 | EQUIP NOTICE 目标链接 | `47c0844` | `47c0844` |
| #33 | B11 QUAL workflow | `a664df8` | QUAL workflow MySQL 33/33 |
| #34 | QUAL NOTICE 服务端绑定 | `baca22b` | `baca22b` |
| #37 | B12 QUAL 页面及 P2-01 整改 | `fe3c7c7` | 整改 HEAD `c59afef`；页面+表单 14/14，合并后联合 22/22 |
| #38 | RES/USAGE 成功审计与取消原因扩展 | `3a41d37` | `4b416ae`；audit 55/55，3.381s |
| #39 | RES/USAGE/FAULT NOTICE 服务端绑定 | `15e6f3e` | A 报告 NOTICE 联合 63/63，18.347s |
| #40 | QUAL NOTICE 页面目标链接 | `ec8b4af` | A 报告真实 MySQL 38/38，118.769s |
| #41 | C 业务拒绝/确认失败审计契约 | `af97600` | `3437c83`；最终 audit 58/58，2.959s |

## 2. B01～B12 验收矩阵

| ID | 需求追踪 | 实际实现 / 公共入口（af97600） | PR 与提交 | 已有自动化证据（历史执行，非本轮重跑） | 缺陷整改与边界 | 当前判断 |
| --- | --- | --- | --- | --- | --- | --- |
| B01 | UC-24；SEC-REQ-17/18/21；数据字典 User/AuditLog | `accounts.User`、`audit.AuditLog`、初始迁移、只追加审计模型、事件唯一键与历史外键 | #4、#8；`37955e6`、`11ff53c` | #8 历史 333/333；模型、迁移、敏感字段与审计写入测试随 PR 保留 | 审计查询、筛选、保留与导出属 M3.B04 | MERGED；查询管理面不在 M2 |
| B02 | UC-01；BR-AUTH；SEC-REQ-01～04 | `accounts.services` 注册、登录、注销、改密、锁定和会话版本逻辑；`common` 事务结果适配 | #8、#13；`11ff53c`、`2a73bbb` | AUTH 事务适配、锁定、会话失效、提交结果未知等测试随 #8/#13 保留 | 账号禁用/恢复和跨模块撤权联动属 M3 | MERGED |
| B03 | UC-01；SEC-REQ-03/06/13/14 | `accounts/views.py`、`urls.py`、认证中间件、受控 ADMIN 创建、CSRF 与安全跳转 | #8 `11ff53c` | 认证页面/表单、匿名跳转、CSRF、ADMIN 入口反例随 #8 保留 | 跨模块业务页面由 B08/B12 等各自接入 | MERGED |
| B04 | UC-24；SEC-REQ-17/21 | `audit.services.record_event/record_denial`；AUTH、ORG、EQUIP、QUAL、RES、USAGE、FAULT、生命周期契约；`audit/*_contract.py` | #8、#16、#22、#28、#30、#33、#38、#41 | #38 基线 audit 55/55、3.381s；#41 最终分支 audit **58/58、2.959s**。各模块真实 MySQL 用例随对应 PR 保留 | #41 收紧 C 动作原因码：认证/权限仍走 `PROTECTED_ACCESS`；UNKNOWN/PostCommit 不补失败；C 实际 workflow 落库归 C13 | B 侧契约 MERGED；C 调用消费待 #36/C13 共同基线最终证据 |
| B05 | UC-08；EQUIP 数据模型；SEC-REQ-05/13 | `equipment.models`；`equipment.selectors.get_equipment_policy`、类别/设备/状态只读查询 | #10 `9d4e864` | 真实 MySQL 模型、唯一资产编号、同 lab 隔离、策略状态查询测试随 #10 保留 | 策略变更、归档和 M3 联动不在本批 | MERGED |
| B06 | UC-08；BR-EQUIP-01～15；SEC-REQ-07 | 类别/设备新增、普通编辑、特殊审批申请与字段白名单服务 | #23 `fc05de5`、#26 `7864b77` | 新增/特殊审批 20 项 MySQL 用例；普通编辑与服务层反例随 #23/#26 保留 | 不自行提交 workflow；审批原子组合由 B07 负责 | MERGED |
| B07 | UC-08；SEC-REQ-03/07/21/24 | `workflows.equipment`；锁内 Session 重验、策略复核、审批/编辑、审计、NOTICE 与事务回滚 | #28 `62bf933`；NOTICE 事件 #27 `44e98e2` | `workflows.test_equipment_mysql` 等真实 MySQL 并发、撤权、审计/通知失败回滚证据随 #28 保留 | M3 策略变更和复杂撤权联动另计 | MERGED |
| B08 | UC-08、UC-21；SEC-REQ-05/13/14/15 | `equipment/views.py`、`forms.py`、`urls.py`、模板、侧栏导航、列表/详情/新增/编辑/审批页面 | #31 `e47606c`；NOTICE 链接 #32 `47c0844` | 离线页面 14/14；真实 MySQL 页面/NOTICE 联合 20/20；B12 相邻回归另有 28/28。测试范围重叠，不累加 | 复杂权限、并发、事务和通知反例已由自动化覆盖；完整人工功能走查与截图按 A 2026-12-15 意见延至最终演示，当前不声称人工通过 | 自动化 MERGED；完整人工演示证据待最终报告 |
| B09 | UC-11；数据字典 Qualification/QualificationRequest；SEC-REQ-05 | `qualification.models`；`selectors.require_qualification_for_interval`、`is_qualification_requirement_satisfied`、当前资格与 `list_own_qualification_history` | #17 `7d14889`，随 #23 主线交付 | 模型/查询 15 项 MySQL 用例；完整区间、培训版本、同 lab/成员和过期未物化反例 | 撤销、续期、到期物化属 M3 | MERGED；C07/C09 实际调用随 #36/C13 |
| B10 | UC-11；BR-QUAL；SEC-REQ-07/08 | 首次资格申请、批准、驳回、直接授予内部服务；培训证明与唯一有效资格规则 | #23 `fc05de5` | 资格服务 16 项 MySQL 用例 | 重授、撤销、续期和 M3 生命周期不在本批 | MERGED |
| B11 | UC-11；SEC-REQ-07/08/21/24 | `workflows.qualification`；申请/审批/驳回/授予、交叉审批、锁内 Session、审计、NOTICE、保存点和失败分类 | #33 `a664df8`；NOTICE 绑定 #34 `baca22b` | QUAL workflow MySQL **33/33**（28 workflow + 5 审计契约），含并发、等锁撤权、通知/审计失败回滚、UNKNOWN/PostCommit 注入 | QUAL NOTICE 页面目标由 #40 补齐；M3 资格生命周期另计 | MERGED |
| B12 | UC-11、UC-21；SEC-REQ-05/13/14/15 | `qualification/views.py`、`forms.py`、`urls.py`、模板；本人当前资格/详情/有限历史/申请，负责人列表/详情/审批/直接授予 | #37 `fe3c7c7`；P2 整改 `c59afef`；NOTICE 链接 #40 `ec8b4af` | 整改后页面+表单 **14/14，35.423s**；合并 main 后 B12+QUAL NOTICE **22/22，35.896s**；含退出重入新成员关系绑定、负责人降权用例 | 自动化已覆盖权限绑定、表单、通知和降权反例；完整人工功能走查与截图按 A 2026-12-15 意见延至最终演示，当前不声称人工通过 | 自动化 MERGED；完整人工演示证据待最终报告 |

## 3. P03～P06 公共接口与消费证据

| 接口 | B 侧已交付入口（af97600） | B 自身验收 | 调用方消费证据 | 未闭合项 |
| --- | --- | --- | --- | --- |
| P03 Session 行锁、锁内重验、合法续期 | `accounts.permissions.lock_session`、`revalidate_session`；`accounts.services.refresh_locked_session` | #8 公共接口与认证测试；A9 多连接动态撤权、B07/B11 锁与版本并发 MySQL 用例 | C 分支 `8fe19dd` 的 C13 记录称真实 Session 覆盖等待 User 锁时撤权；#36 尚未合入 main，正式 C13 共同基线结果待 C 发布 | C 线最终以 #36 合并后 C13/P09 证据为准；B 不重跑 C 全链 |
| P04 AUDIT 成功、拒绝和确认失败写入 | `record_event`、`record_denial`；RES/USAGE/C08/QUAL/EQUIP/ORG 等契约 | #38 audit 55/55；#41 最终 audit **58/58，2.959s**。成功审计同事务回滚；失败审计事务外独立写入；敏感自由文本和额外字段不入快照 | C 分支 `f808cfd`/`8fe19dd` 已有 `workflows/c_context.py` 调用 `record_denial` 的实现和 C13 测试记录：C 分支定向 30/30（3.615s），与 #41 `a4032f6` 临时合成 34/34（3.795s），#41 `3437c83` 新增契约预验 5/5（0.222s）。这些是 **#36 未合并分支/临时合成证据**，不是 af97600 主线 C workflow 证据 | C 同步含 #41 的最新 main 后，完成独立审计实际落库、事务回执和失败回滚专项；由 C13 正式归档。B 不代改 `workflows/c_context.py` |
| P05 EQUIP 策略/状态查询与故障首报受限写 | `equipment.selectors.get_equipment_policy`；`equipment.services.mark_equipment_suspected_fault`；B07 workflow | #10 查询、#18 受限写（故障 intake 18/18，2.054s；离线 20/20）、#28 workflow 原子组合 | C08 首报停约、使用异常、审计、NOTICE 同保存点在 #36/C13 分支测试中覆盖；正式合并和 C13 结论待 C | C08 最终业务链、NOTICE 目标链接和 P09 跨模块验收不额外阻塞 B 侧接口归档，但需在 C13/P09 追踪 |
| P06 QUAL 当前资格与完整区间校验 | `require_qualification_for_interval`、`is_qualification_requirement_satisfied` | #17/#23/#33 保留完整区间、培训版本、同 lab/成员、过期未物化反例；B11 workflow 33/33 | C 分支 C13 18/18（5.420s，#39 合并后共同基线记录）称覆盖完整原预约区间、过时培训版本和实际资格授予；#36 尚未合并 | C07/C09 主线实际调用以 #36 合并和 C13 最终证据为准 |

证据口径：C 的 18/18、201/201、30/30、34/34、5/5 均来自 C 分支 `feature/m2-c-res-usage-fault` 的阶段性 PROGRESS 记录；测试版本、合成基线和提交不同，**不得累加，也不得写成 af97600 主线已由 B 复跑**。B13 本轮为文档归档，未重复执行 B11、B12、audit 或 C 的业务测试。

## 4. 已处理缺陷与非阻塞遗留

### 已处理

1. **B12 P2-01：退出重入后的旧申请授权。** #37 整改将申请详情授权绑定到 `beneficiary_membership_id` 与当前有效 `LabMembership.pk`；退出后重新加入生成新成员关系，不恢复旧申请访问。负责人保留当前审批职责范围内的历史只读访问；降权后按受益人和当前职责收敛。
2. **#41 评审口径：C 业务动作认证/权限原因码重复记录风险。** 最终白名单移除 `AUTH_REQUIRED`、`PERMISSION_DENIED`；认证、会话和功能权限统一走 `PROTECTED_ACCESS`。`USAGE_STARTED` 尚未生成 `UsageRecord` 时禁止用预约 ID 替代目标。
3. **NOTICE 目标授权分离。** #32 与 #40 都只在通知详情内解析目标，目标页面继续独立授权；但两者绑定对象不同，不能把 QUAL 的原成员关系规则泛化到 EQUIP。

#### NOTICE 目标契约核对（`notice/targets.py`）

| 模块 | PR | 事件与账号 | 目标及授权规则 |
| --- | --- | --- | --- |
| EQUIP | #32 | `EQUIPMENT_POLICY_SUBMITTED`、`APPROVED`、`REJECTED`、`INVALIDATED` | 四类事件均先要求当前账号仍是该 lab 的有效负责人，并通过 `get_policy_request_in_lab` 确认申请属于 URL 中的 lab。`SUBMITTED` 只给“非申请人的当前负责人”显示审批详情链接，申请人本人的提交通知不生成目标；`APPROVED/REJECTED/INVALIDATED` 只给申请人账号（`requested_by_id`）且当前仍为负责人时显示申请详情。这里按**申请人账号和当前负责人职责**判断，不使用 QUAL 的 `beneficiary_membership_id`，也不存在退出重入后按原受益成员关系恢复 EQUIP 链接的契约。 |
| QUAL | #40 | `QUALIFICATION_SUBMITTED` | 当前有效负责人可进入资格申请详情；负责人兼申请人可查看自己的申请通知，但页面和 workflow 仍禁止非法自批，“可查看”不等于“可审批自己的申请”。 |
| QUAL | #40 | `QUALIFICATION_APPROVED`、`QUALIFICATION_REJECTED` | 除 lab 与申请存在性外，还要求当前成员关系、申请单 `beneficiary_membership_id`、`requested_by_id` 和受益用户一致；退出后重新加入会生成新的成员关系，旧申请通知不恢复目标链接。 |
| QUAL | #40 | `QUALIFICATION_GRANTED` | 不跳申请详情，而是通过 `get_own_current_qualification_detail` 解析为本人当前资格详情；资格失效、过期未物化或当前关系不匹配时隐藏链接。 |

无权限、对象跨 lab、降权、成员关系不匹配、资格失效或对象缺失时隐藏目标链接，但通知正文和已读状态仍保留。

### 非阻塞或外部遗留

| 事项 | 责任人 | 后续证据 |
| --- | --- | --- |
| B08/B12 完整人工浏览器功能走查与截图 | B | 按 A 2026-12-15 意见，不重复自动化已覆盖的功能和安全反例；最终演示/写报告时按第 5 节选择核心页面与业务链补充人工证据。当前仅可记录实际完成的轻量冒烟，未执行不得填写通过 |
| #36 与 #41 最新 main 同步、冲突处理、C 拒绝/失败审计正式落库 | C | C13 最终定向测试、PR #36 评审和合并提交 |
| RES/USAGE/FAULT 页面 NOTICE 目标链接 | A | #36 路由/授权稳定后接入；最终跨模块验收归 P09 |
| P09 全组集成与全量安全回归 | C 统筹，A/B 配合 | 同一集成提交、统一测试清单和人工验收；B13 不提前执行 |
| M3 资格撤销/续期/到期物化、完整撤权、设备策略变更、M3 取消原因码 | A/B/C 按 M3 分工 | 不并入本次 B13 收尾 |

## 5. B08/B12 浏览器检查清单（完整人工走查延至最终演示）

A 于 2026-12-15 明确：不必按完整 23 项清单逐个手工重复测试；已有自动化测试覆盖的功能、权限、事务、撤权和通知反例直接引用对应 MySQL/页面测试证据。当前只需在时间允许时打开 EQUIP、QUAL 核心页面做轻量冒烟，确认页面可显示且无明显布局问题；完整人工功能走查、截图和报告记录留到最终演示/写报告阶段统一完成。

在 B 实际回填冒烟或演示记录前，本节状态为 **DEFERRED_TO_FINAL_DEMO / NO_NEW_HUMAN_RESULT**。Django Test Client、自动化截图、源码检查或 A/C 的测试结果均不能记为“B 本人已完成人工浏览器验收”；也不因此阻塞 P09。

### 5.1 启动独立环境

在仓库根目录使用独立 MySQL 开发库，不连接课程开发库（本机 3306）或他人数据库。2026-12-15 准备时，此前的临时实例脚本 `%TEMP%\pr30-mysql\env.ps1` 仍存在，3400 端口可连接；已对该脚本指向的独立空库执行 `migrate`，并创建下表中的 B13 测试账号。若该实例已清理，先按 README 启动自己的 MySQL 8.0 实例并替换库名、账号和端口。

在新的 PowerShell 终端执行：

```powershell
cd C:\Users\admin\Documents\Codex\2026-12-11\https-github-com-alicechennnn-lab-safety\work\lab-safety-management

# 仅当 %TEMP%\pr30-mysql\env.ps1 仍存在时使用；它只设置独立 MySQL 连接变量
. "$env:TEMP\pr30-mysql\env.ps1"

# 本机人工走查还需要 DEBUG/ALLOWED_HOSTS/SECRET_KEY；不要用于生产
$env:DJANGO_DEBUG = "1"
$env:DJANGO_ALLOWED_HOSTS = "127.0.0.1,localhost"
$env:DJANGO_SECRET_KEY = "本机稳定随机串"

.\.venv\Scripts\python.exe manage.py migrate
.\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8000
```

若使用其他独立库，将 `%TEMP%\pr30-mysql\env.ps1` 替换为自己的 `MYSQL_DATABASE`、`MYSQL_USER`、`MYSQL_PASSWORD`、`MYSQL_HOST`、`MYSQL_PORT`。B 本机另准备了 `%TEMP%\b13-browser-env.ps1`，可在同一终端执行 `. "$env:TEMP\b13-browser-env.ps1"` 后直接启动；该辅助脚本不包含数据库密码。

浏览器访问 `http://127.0.0.1:8000/login/`，平台管理员入口为 `http://127.0.0.1:8000/platform/login/`。建议使用独立浏览器配置文件，避免旧 Session 干扰；每轮换角色后使用 `/logout/` 或清除站点 Cookie。

> 测试账号 `b13_admin`、`b13_l1`、`b13_l2`、`b13_m1`、`b13_x1` 已在独立库创建；初始密码通过本地终端单独交接，不写入 Git 文档或 PR。若需重置，可在加载环境变量后用 Django shell 调用 `User.objects.get(username=...).set_password(...)`。

### 5.2 账号与数据准备

| 账号 | 角色 | 用途 |
| --- | --- | --- |
| `b13_admin` | 平台管理员 ADMIN | 审批实验室创建申请；不参与实验室内部设备/资格审批 |
| `b13_l1` | 实验室 L1 负责人/创建申请人 | 创建实验室、设备类别、设备、资格类别，审批申请，直接授予 |
| `b13_l2` | 同实验室 L2 负责人（建议准备） | 交叉审批、驳回、接收待审批 EQUIP/QUAL 通知并核对目标链接 |
| `b13_m1` | 普通成员 | 设备浏览、资格申请、本人历史、越权入口检查 |
| `b13_x1` | 另一实验室负责人 | 跨实验室对象隔离检查 |
| `b13_r1` | 可退出/重新加入成员（可选） | 旧申请访问边界；复杂成员关系状态可引用 #37 MySQL 证据，不强制手工构造 |

平台管理员不能通过业务注册页伪造。先在已迁移的独立数据库终端交互创建（密码不写入命令历史）：

```powershell
.\.venv\Scripts\python.exe manage.py create_platform_admin b13_admin
```

然后按以下顺序准备实验室和成员：

1. 用 `b13_l1` 在业务登录页 `/login/` 注册并登录，打开 `/me/lab-creation-requests/new/`，填写“实验室名称”和可选简介后提交，截图 `ORG-01-creation-submitted.png`。
2. 退出或换独立浏览器配置，用 `b13_admin` 从平台入口 `/platform/login/` 登录，打开 `/platform/lab-creation-requests/`；列表应出现刚才的 PENDING 申请和待办数量，截图 `ORG-02-admin-review-list.png`。
3. 进入 `/platform/lab-creation-requests/<request_id>/`，核对申请名称、简介、申请人和状态；点击批准。批准后页面停留在详情并显示已批准，截图 `ORG-03-admin-approved.png`。若要验证驳回表单，可另建一个实验室申请，在管理员详情页填写驳回原因后提交，并由申请人在 `/me/lab-creation-requests/` 查看结果。
4. 批准后，`b13_l1` 重新登录或刷新 `/me/labs/`，进入新实验室；从浏览器地址记录真实 `<lab_id>`。
5. `b13_l2`、`b13_m1` 分别在 `/register/` 注册，打开实验室发现/加入入口提交加入申请；`b13_l1` 在 `/labs/<lab_id>/join-requests/` 和详情页批准。若需要双负责人交叉审批，按当前 ORG 页面提供的负责人任免能力将 `b13_l2` 设为负责人；若页面未提供任免操作，不手工改数据库，E08 的双负责人路径改为引用已有 MySQL workflow 证据，并在记录表注明“当前页面无该准备入口”。
6. `b13_x1` 可重复上述“业务申请—平台批准”流程创建第二个实验室。

基础业务数据通过 B08/B12 页面创建：至少准备一个免资格设备类别、一个要求资格的设备类别、每类一台设备、设备策略申请的不同状态，以及 M1 的资格申请/当前资格/历史记录和对应通知。

`<lab_id>` 使用页面 URL 中实际实验室 ID，不猜测数据库 ID。

### 5.3 B08 EQUIP 走查项

| # | 角色 | 实际地址 / 入口 | 操作 | 预期 | 截图点 |
| --- | --- | --- | --- | --- | --- |
| E01 | 全部 | `/`、侧栏、`/labs/<lab_id>/equipment/devices/` | 登录后进入设备列表 | 导航、当前实验室、用户和退出入口可见；中文无乱码，表格不横向截断关键操作 | 列表整页 |
| E02 | M1 | 类别列表、设备列表、详情 | 打开类别和设备详情；尝试分页/空筛选（如有） | 只显示本实验室数据；空状态或分页样式正常，无堆栈/SQL/敏感字段 | 详情页 |
| E03 | M1 | 负责人新增/编辑/审批 URL | 直接访问 `categories/new/`、`categories/<category_id>/equipment/new/`、`requests/`、审批按钮 URL | 不显示负责人操作；服务端返回 403/404，不能通过手工 POST 提权 | 拒绝页或无按钮页面 |
| E04 | X1 | L1 实验室设备 URL | 替换为 L1 的 `<lab_id>` 和对象 ID | 跨实验室不可见，具体对象按 404/无权限处理，不泄露名称、位置或申请原因 | 拒绝结果 |
| E05 | L1 | `categories/new/` | 空提交、非法名称/重复名称 | 停留在表单并显示可读字段错误；不创建脏数据；错误样式不错位 | 错误表单 |
| E06 | L1 | `categories/<category_id>/equipment/new/`、`devices/<equipment_id>/edit/` | 从类别详情进入设备新增；填写合法数据，再测试重复资产编号/非法字段 | 合法提交后跳转设备详情并显示成功反馈；非法输入保留已填内容并提示；不存在独立的 `devices/new/` 路由 | 成功详情、错误反馈 |
| E07 | L1 | 免资格/需资格类别特殊审批申请 | 提交特殊审批申请并打开申请详情 | 申请进入正确状态，字段和原因展示符合白名单；不展示无关内部 ID/凭证 | 申请详情 |
| E08 | L2/L1 | `requests/`、`requests/<id>/` | 交叉批准、驳回；驳回原因按表单要求填写/留空 | 状态更新、列表刷新、操作反馈和通知跳转正确；非法自批被服务端拒绝 | 审批前后 |
| E09 | L1 | 单负责人例外路径 | 在仅一名有效负责人且规则允许的类别上走例外审批/创建 | 仅在 B07 规则允许时成功；不允许的自批仍被拒绝。复杂并发可引用 B07 MySQL 证据 | 结果提示 |
| E10a | L2（非申请人的当前负责人） | `/me/notifications/`，事件为 `EQUIPMENT_POLICY_SUBMITTED` | L1 提交特殊审批申请后，L2 打开通知中心并点击该通知目标 | 跳转至 `/labs/<lab_id>/equipment/requests/<request_id>/` 策略申请详情，而不是设备详情；页面可执行其权限内审批操作。申请人 L1 自己的提交通知按 #32 契约不生成该审批目标 | 通知中心、申请详情落地页 |
| E10b | L1（申请结果通知） | `/me/notifications/`，事件为 `EQUIPMENT_POLICY_APPROVED/REJECTED/INVALIDATED` | L2 审批后，L1 点击结果通知 | L1 当前仍为负责人且为 `requested_by_id` 时跳转同一策略申请详情；若 L1 已降权则目标隐藏，通知正文和已读状态保留 | 结果通知、隐藏链接对比 |
| E11 | 降权账号 | 负责人页面和通知链接 | L1 被降为成员后刷新、直接输入旧 URL、点击旧通知 | 负责人入口消失，直接访问被拒绝；不残留可提交表单 | 降权后页面 |

### 5.4 B12 QUAL 走查项

| # | 角色 | 实际地址 / 入口 | 操作 | 预期 | 截图点 |
| --- | --- | --- | --- | --- | --- |
| Q01 | M1 | `/labs/<lab_id>/my-qualifications/` | 查看当前资格列表 | 只显示当前有效成员关系下资格；状态、类别和有效期可读，无布局错乱 | 列表 |
| Q02 | M1 | 我的资格详情 | 打开有效资格；尝试失效/过期记录入口（如有） | 合法详情可打开；失效且不应提供当前详情链接时链接隐藏，不暴露未授权培训证明 | 详情/隐藏链接 |
| Q03 | M1 | `/me/history/qualifications/` | 打开有限历史 | 仅显示允许的摘要字段，不出现培训证明、审批自由文本、内部成员 ID 等敏感数据 | 历史页 |
| Q04 | M1 | `qualification-requests/new/` | 空提交、非法日期/培训字段、合法提交 | 字段错误可读；成功后跳转申请详情并显示 PENDING；额外字段不能被提交 | 表单错误、提交详情 |
| Q05 | M1 | 自己的申请详情和通知 | 查看批准/驳回结果；点击 QUAL 通知 | 本人可看授权范围内结果；通知目标与当前成员关系匹配；无权限目标隐藏链接 | 结果详情/通知 |
| Q06 | L1/L2 | `qualification-requests/` | 查看待办、列表字段和详情 | 列表不泄露培训证明/驳回长文本；进入详情后按权限展示完整审批信息 | 列表与详情对比 |
| Q07 | L2/L1 | 申请批准/驳回 | 合法审批；驳回原因为空时提交 | 状态、反馈、通知和审计后端行为正确；表单错误不产生状态变更 | 审批结果 |
| Q08 | L1 | `qualifications/grant/` | 首次直接授予；测试非法受益人/类别/日期 | 合法授予成功；非法输入停留在表单并提示；不能伪造他人或跨 lab 受益人 | 授予表单/结果 |
| Q09 | 负责人兼申请人 | 本人申请审批入口/直接授予 | 尝试人工批准自己的申请或不满足例外的自授 | 页面不提供非法操作，直接 POST 也被服务端拒绝；唯一负责人例外仅按 B11 规则放行 | 拒绝提示 |
| Q10 | M1 | 负责人 URL、授予 URL、审批 POST | 手工输入负责人地址或构造 POST | 普通成员无审批/授予入口，服务端返回 403/404，不发生写入 | 拒绝结果 |
| Q11 | 授权负责人/申请人 | 培训证明展示边界 | 分别用申请人、审批负责人、其他成员查看详情 | 仅合法授权详情展示证明；有限历史和列表不输出；其他成员不可见 | 不同角色对比 |
| Q12 | R1/降权负责人 | 旧申请、旧通知、旧 URL | 退出重入或负责人降权后访问 | 旧成员关系申请不恢复访问；降权后负责人操作收敛；负责人职责范围内历史访问按 #37 规则保留。复杂状态可引用 #37 两项 MySQL 用例，不强制浏览器构造 | 拒绝/只读页面 |

### 5.5 人工结果记录表（最终演示或实际冒烟后回填）

当前没有 B 本人回填的新一轮浏览器操作记录。此前本地环境曾完成账号登录、实验室创建审批和成员加入等准备性操作，但数据库已应用户要求清空重建；这些操作不作为 B08/B12 功能验收证据。

| 日期 | 浏览器/版本 | 账号 | 页面 | 操作 | 预期是否符合 | 实际结果 | 截图路径 | 缺陷编号/处理 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 待填写 |  |  |  |  |  |  |  |  |

建议截图保存在仓库外或 `docs/b13-browser-evidence/`（若提交需确认不含真实姓名、学号、密码、邮箱等隐私）。每一张截图命名为 `E01-list.png`、`Q04-form-error.png` 等可追溯编号。

## 6. B13 最终验收判断

按组内最新分工，B13 不以 P09 通过为前置，也不等待 A 最后一批 C 线 NOTICE 页面链接。A 于 2026-12-15 进一步确认，B08/B12 已有自动化覆盖的功能和安全反例不要求逐项手工复现，完整人工页面走查与截图可延至最终演示；但 **#41 在 C13 共同基线的正式消费证据归属**仍需如实区分：

- **B 侧已完成**：B01～B12 代码交付核对；P03～P06 B 侧公共接口；#37 权限缺陷整改；#38/#41 审计契约；历史 MySQL 证据归档；PLAN/PROGRESS/接口文档索引。
- **人工演示证据**：B08/B12 完整浏览器功能走查、截图和最终报告记录延后；若本轮仅做核心页面冒烟，只能记录实际执行的页面与结果，不能扩大为全部人工验收通过。
- **待 C 提供/确认**：#36 同步 `af97600` 后，#41 独立拒绝/失败审计实际落库、事务回执、回滚和 C13 最终测试版本。C 分支阶段性 30/30、34/34、5/5 可作为预验线索，不能替代合并后 C13 正式记录。
- **待 P09**：全组统一集成提交、完整业务链、跨模块安全回归和 A 最后一批 C 线通知目标链接。

因此，人工完整走查延后不构成 P09 的新增阻塞，也不把 B08/B12 写成“人工 TESTED”；B13 仍因 C13 共同基线正式证据未归档而保持 `IN_PROGRESS`。若组内明确同意过程文档先合、最终演示证据后补，可在 PR #43 中保留该口径并由 A/C 确认；否则 B13 正式 `TESTED` 仍需等待最终人工演示记录和 C13 证据。

## 7. PR #43 评审整改与后续核对

### 2026-12-15 A 的四项 P3 文档建议

已按 `2be0435` 对应代码完成以下文档修正，未修改业务实现：

1. 在第 4 节拆分 EQUIP（#32）与 QUAL（#40）NOTICE 授权契约；EQUIP 按当前负责人职责和申请人账号判断，不套用 QUAL 的 `beneficiary_membership_id` 原成员关系绑定。
2. E03、E06 的设备新增地址修正为 `/labs/<lab_id>/equipment/categories/<category_id>/equipment/new/`，与 `equipment/urls.py` 一致；不存在独立的 `devices/new/` 路由。
3. E10 拆分为负责人审批通知和申请人结果通知：`EQUIPMENT_POLICY_SUBMITTED` 使用非申请人的当前负责人 `b13_l2` 检查，目标为 `equipment:request_detail` 策略申请详情。
4. 第 5.2 节补充 `create_platform_admin`、`/platform/login/`、`/platform/lab-creation-requests/` 审批实验室创建申请的完整准备步骤。

### C13 最新进展核对

2026-12-15 文档整改时通过 GitHub PR #36 与远端 `origin/main` 核对：PR #36 仍为 Draft、未合并，远端 HEAD 仍为 `8fe19dd`；`origin/main` 新增的 `f3e193b` 为 PR #42（M3 请假 workflow/页面），不是 C13/#36 合并。因此 C 在同步含 #41 的共同基线后，对独立拒绝/失败审计实际落库、事务回执和回滚的正式 C13 证据仍待发布；本文不把 C 分支阶段性 30/30、34/34、5/5 或此前 18/18、201/201 写成最终共同基线结果。

### 本地人工验收环境准备记录

- 已确认 `.venv` Python、`%TEMP%\pr30-mysql\env.ps1` 和独立 MySQL 3400 端口可用；本机 3306 开发库未用于本次迁移。
- 已在该独立库执行 `migrate`，Django `check` 与迁移一致性检查通过。
- 已通过项目服务创建 `b13_admin`、`b13_l1`、`b13_l2`、`b13_m1`、`b13_x1` 五个本地测试账号；密码不写入仓库。
- 本地调试服务器启动后，`/login/` 与 `/platform/login/` 均返回 200。该记录只证明环境可启动，不代表 B08/B12 人工业务走查已完成。
- 2026-12-15 应用户要求清空该独立库中的实验室、成员、设备、资格、通知、审计和会话等业务数据，并通过项目账号服务重建上述五个测试账号；重建后仅保留账号数据，业务表计数为 0。
- A 于 2026-12-15 明确：不要求按完整人工清单逐项重复已有自动化覆盖的功能和安全反例；当前仅需在时间允许时打开 EQUIP、QUAL 核心页面确认可显示、无明显布局问题，完整人工功能走查和截图留到最终写报告/演示阶段。本文据此将完整人工证据标记为延后，不回填未实际执行的冒烟或演示结果。
