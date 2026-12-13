# 页面信息架构与公共导航

M2.A8.1 内部工程接入指南。以 `9d4e864` 的工程骨架为基准，页面分期参考 PR #12 的 `docs/development-plan`（`aaaab15:docs/PLAN.md`）。访问范围和状态规则见 [SRS](SRS.md)、[业务规则](business-rules.md)、[SDD](SDD.md) 和 [公共接口](interfaces.md)。独立账号沿用 BR-AUTH-03～05、BR-ORG-01～02 的组内开发决议，正式基线仍为 v1.2-MVP，v1.3-MVP 候选待全组评审。

## 入口与导航

| 场景 | 顶部与个人区域 | 侧栏与页面入口 |
| --- | --- | --- |
| 未认证 | 业务登录、业务注册、独立平台登录 | 登录与注册页可互相导航，侧栏留空 |
| BUSINESS 个人工作台 | 工作台、实验室、个人通知与未读数、改密、退出。M3 增加平台公告与本人有限历史入口 | 我的实验室、实验室发现、我的创建申请、我的加入申请。未加入目标实验室时只显示允许公开的简介与申请入口 |
| ADMIN 管理区 | 独立平台首页、个人通知、改密、退出。M3 增加平台公告 | M2 为创建实验室审批。M3 增加账号管理、实验室治理、平台公告管理与全局审计 |
| 实验室内的普通成员 | 保留 BUSINESS 个人区域，可返回我的实验室 | 显示当前实验室名称，链接到设备、本人资格、本人预约及使用、故障快速报告。M3 增加当地公告、本人请假与退出入口 |
| 实验室内的当地负责人 | 同上，切换实验室后按新目标重新判定身份 | 保留成员入口，增加当地加入审批、设备管理、资格授予与审批、预约审批与取消、代结束使用。M3 增加成员管理、策略与归档、资格撤销与重授、异常与故障处置、公告管理、请假审批和当地审计 |

M2 贯通注册登录 → 创建申请及平台审批 → 加入申请及当地审批 → 类别与设备添加 → 取得资格 → 预约提交/审批 → 开始 → 确认实际停止并结束。必要通知、审计写入、真实请假冲突查询、时间边界和故障报告分支随链验收。M3 补齐剩余 MVP 页面及联动，包括跨模块撤权、完整历史、统一到期调度和日志查询。页面依赖尚未交接时暂不接入导航，不注册占位或预览路由。

## 页面与路由清单

URL 均采用尾部斜杠（根路径为 `/`）。表列页面入口，列表／详情各列出对应路由；同页可承载多个业务动作，具体 POST 路由随主责模块的 workflow 确认。模块列同时标明主责；UC 列省略 `UC-` 前缀。表中阶段为计划分期，依赖列的 M2 任务号在同一阶段省略 `M2.` 前缀。

47 条页面规划和 80 个候选路由用于核对接入范围。独立 HTML 模板按呈现需要确定，相似列表、表单、审批及历史页面可共用模板或复用现有组件，保持 Django 模板继承和局部引用即可。

接入时，表中 `{lab_id}` 等 ID 参数用 Django `path()` 的整数转换器（如 `<int:lab_id>`）。模块 URLconf 声明独立 `app_name` 并通过 `include()` 挂载，保持清单中的命名空间（如 `org:lab_home`）。模板用 `{% url %}`，Python 用 `reverse()` 或按名称调用 `redirect()`。按已接入的命名路由生成链接。

实际挂载路由后，在项目根 URLconf 上用 `reverse()` 校验 URL 和参数，用 `resolve()` 校验视图、命名空间、路由名及整数参数。覆盖代表性的列表、详情和独立 POST 路由，检查非整数 ID 无法解析到详情，以及 `new/`、`report/` 等固定入口解析到预期视图。

“成员”“负责人”均指当前有效目标实验室的相应 BUSINESS 身份；“本人历史”要求当前账号有效，只返回 BR-ORG-10 或 BR-NOTICE-21 允许的字段。页面列表、详情和动作按同一范围过滤。

### AUTH / ORG

基准分支的 `config/urls.py` 为空。只读参考 `origin/feature/accounts-authentication`（`dab6390`）的 `accounts/urls.py`、`config/urls.py`、视图及两份模板。表中 **B 分支已有** 共六个路由，接入时优先沿用。该分支的 `accounts/home.html` 和 `accounts/form.html` 已继承基模板，两个登录入口当前均重定向至 `accounts:home`。独立管理首页及各账号类型对应的落地跳转由 A/B 对接确认。

| 页面 | 模块 / 主责 | 访问主体 | 对象范围 | URL → 路由名 | UC | 阶段 | 前置依赖 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 业务注册 | AUTH / B | 未认证 | 新建 BUSINESS | `/register/` → `accounts:register`（B 分支已有） | 01 | M2 | B02/B03 注册 |
| 业务登录 | AUTH / B | 未认证 | BUSINESS 认证入口 | `/login/` → `accounts:login`（B 分支已有） | 01 | M2 | B02/B03 认证、Session、审计 |
| 平台登录 | AUTH / B | 未认证 | ADMIN 认证入口，账号由受控命令创建 | `/platform/login/` → `accounts:platform_login`（B 分支已有） | 01 | M2 | B02/B03 类型校验、Session、审计 |
| 账号主页／业务工作台 | AUTH / B（A 接导航） | 有效账号；业务导航限 BUSINESS | 本人摘要及当前有权入口，ADMIN 分流到管理首页 | `/` → `accounts:home`（B 分支已有） | 01、07、21 | M2 | B03、A8 实验室查询与通知 |
| 平台管理首页 | AUTH / B（A 接导航） | ADMIN | 平台治理入口与本人区域 | `/platform/` → `accounts:platform_home` | 01、03 | M2 | B03、平台权限与落地分流 |
| 主动改密 | AUTH / B | 有效账号 | 本人；成功后按账号类型返回对应登录入口 | `/password/change/` → `accounts:password_change`（B 分支已有） | 01 | M2 | B02/B03 密码校验、旧 Session 撤销 |
| 退出（个人区域按钮） | AUTH / B | 有效账号 | 当前 Session | `/logout/` → `accounts:logout`（B 分支已有，POST） | 01 | M2 | B02/B03 注销 |
| 账号列表／治理详情 | AUTH / B | ADMIN | 授权治理目标，受自禁用及最后有效 ADMIN 规则保护 | `/platform/accounts/` → `accounts:manage_list`；`/platform/accounts/{user_id}/` → `accounts:manage_detail` | 02 | M3 | M3.B01 禁用、恢复及联动 |
| 我的实验室 | ORG / A | BUSINESS | 本人当前有效成员关系 | `/me/labs/` → `org:my_labs` | 07 | M2 | A2、A8 授权列表 |
| 实验室发现／简介与加入申请 | ORG / A | BUSINESS | 有效实验室的允许公开字段，提交仅为本人 | `/labs/` → `org:lab_discovery`；`/labs/{lab_id}/overview/` → `org:lab_overview` | 04、07 | M2 | A8 公开字段查询、A7.2 |
| 创建申请列表／新建／详情 | ORG / A | BUSINESS | 本人申请与结果 | `/me/lab-creation-requests/` → `org:my_creation_requests`；`/me/lab-creation-requests/new/` → `org:creation_request_create`；`/me/lab-creation-requests/{request_id}/` → `org:my_creation_request_detail` | 03 | M2 | A6.2、本人查询 |
| 创建审批列表／详情 | ORG / A | ADMIN | 平台创建申请及允许审批的目标 | `/platform/lab-creation-requests/` → `org:creation_review_list`；`/platform/lab-creation-requests/{request_id}/` → `org:creation_review_detail` | 03 | M2 | A6.2、平台认证及审批查询 |
| 我的加入申请列表／详情 | ORG / A | BUSINESS | 本人加入申请及允许展示的结果 | `/me/lab-join-requests/` → `org:my_join_requests`；`/me/lab-join-requests/{request_id}/` → `org:my_join_request_detail` | 04 | M2 | A7.2、本人查询 |
| 当前实验室首页 | ORG / A | 成员 | 当前目标实验室及获授权的模块链接 | `/labs/{lab_id}/` → `org:lab_home` | 07 | M2 | A2、A8 当地查询 |
| 加入审批列表／详情 | ORG / A | 负责人 | 本实验室加入申请 | `/labs/{lab_id}/join-requests/` → `org:join_review_list`；`/labs/{lab_id}/join-requests/{request_id}/` → `org:join_review_detail` | 04 | M2 | A7.2、当地审批查询 |
| 成员管理列表／详情 | ORG / A | 负责人；退出入口为本人 | 当地成员移除与本人退出，负责人按交接规则处理 | `/labs/{lab_id}/members/` → `org:member_list`；`/labs/{lab_id}/members/{membership_id}/` → `org:member_detail`；本人从 `org:lab_home` 进入退出操作 | 04 | M3 | M3.A01 退出/移除、占用校验与撤权 |
| 平台实验室治理列表／详情 | ORG / A | ADMIN | 平台治理所需的实验室与合格任命目标；任免、交接和线下沟通后的直接解散 | `/platform/labs/` → `org:platform_lab_list`；`/platform/labs/{lab_id}/` → `org:platform_lab_detail` | 05、06 | M3 | M3.A01 治理及解散联动 |
| 本人有限历史入口 | ORG / A | BUSINESS | 聚合允许的模块历史入口与本人通知；数据由各模块提供 | `/me/history/` → `org:my_history` | 07 | M3 | M3.A01、各模块本人有限历史查询 |

### EQUIP / QUAL

| 页面 | 模块 / 主责 | 访问主体 | 对象范围 | URL → 路由名 | UC | 阶段 | 前置依赖 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 设备列表／详情 | EQUIP / B | 成员 | 本实验室设备、允许展示的类别及开放状态 | `/labs/{lab_id}/equipment/` → `equipment:list`；`/labs/{lab_id}/equipment/{equipment_id}/` → `equipment:detail` | 08、13、18 | M2 | B08、P05 查询 |
| 类别列表／详情／新增 | EQUIP / B | 负责人 | 本实验室类别；不要求资格的新增分支按职责分离规则处理 | `/labs/{lab_id}/categories/` → `equipment:category_list`；`/labs/{lab_id}/categories/{category_id}/` → `equipment:category_detail`；`/labs/{lab_id}/categories/new/` → `equipment:category_create` | 08 | M2 | B07/B08 |
| 新增设备／普通编辑 | EQUIP / B | 负责人 | 当地设备、当地类别；普通编辑仅白名单字段 | `/labs/{lab_id}/equipment/new/` → `equipment:create`；`/labs/{lab_id}/equipment/{equipment_id}/edit/` → `equipment:edit` | 08 | M2 | B07/B08 |
| 新增审批／安全策略工作区 | EQUIP / B | 负责人 | 当地类别/设备申请，适用交叉审批 | `/labs/{lab_id}/equipment-requests/` → `equipment:request_list`；`/labs/{lab_id}/equipment-requests/{request_id}/` → `equipment:request_detail`；策略申请从类别或设备详情发起 | 08、09 | M2 新增审批；M3 安全策略 | B07/B08 新增审批；M3.B02 策略版本校验及联动 |
| 设备归档（设备详情操作区） | EQUIP / B | 负责人 | 本实验室目标设备，校验故障及实际停止 | `/labs/{lab_id}/equipment/{equipment_id}/` → `equipment:detail` | 10 | M3 | M3.B02、C 占用与故障交接 |
| 我的资格／申请 | QUAL / B | 成员 | 本人当地资格、申请及可申请类别 | `/labs/{lab_id}/my-qualifications/` → `qualification:mine`；`/labs/{lab_id}/qualification-requests/new/` → `qualification:request_create` | 11 | M2 | B11/B12、培训确认 |
| 资格审批列表／申请详情／直接授予 | QUAL / B | 负责人审批和授予；申请人查自己的申请 | 当地类别、成员关系及培训确认，按授权投影字段 | `/labs/{lab_id}/qualification-requests/` → `qualification:review_list`；`/labs/{lab_id}/qualification-requests/{request_id}/` → `qualification:request_detail`；`/labs/{lab_id}/qualifications/grant/` → `qualification:grant` | 11 | M2 | B11/B12、A3 |
| 当地资格管理列表／详情 | QUAL / B | 负责人 | 当地资格撤销、重授、到期和失效记录 | `/labs/{lab_id}/qualifications/` → `qualification:manage_list`；`/labs/{lab_id}/qualifications/{qualification_id}/` → `qualification:manage_detail` | 11、12 | M3 | M3.B03、P08 取消及异常联动 |
| 本人资格历史 | QUAL / B | BUSINESS | 本人历次资格及状态，有限字段 | `/me/history/qualifications/` → `qualification:my_history` | 07、12 | M3 | M3.B03、本人历史查询 |

### RES / USAGE / FAULT

| 页面 | 模块 / 主责 | 访问主体 | 对象范围 | URL → 路由名 | UC | 阶段 | 前置依赖 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 时段查询／提交预约 | RES / C | 成员 | 当地设备和可选时段；仅为本人提交 | `/labs/{lab_id}/equipment/{equipment_id}/availability/` → `reservation:availability`；`/labs/{lab_id}/equipment/{equipment_id}/reservations/new/` → `reservation:create` | 13 | M2 | C07/C10、P05/P06/P07 |
| 我的预约列表／详情 | RES / C | 成员 | 本人当地预约，允许时取消或进入开始登记 | `/labs/{lab_id}/my-reservations/` → `reservation:mine`；`/labs/{lab_id}/my-reservations/{reservation_id}/` → `reservation:my_detail` | 13～15 | M2 | C07/C10、开始入口接 C09 |
| 当地预约管理列表／详情 | RES / C | 负责人 | 当地有权审批或取消的预约；按状态提供批准、驳回和取消 | `/labs/{lab_id}/reservations/` → `reservation:manage_list`；`/labs/{lab_id}/reservations/{reservation_id}/` → `reservation:manage_detail` | 14 | M2；M3 补齐到期联动 | C07/C10；M3.C01/C03 |
| 本人预约历史 | RES / C | BUSINESS | 本人历史预约，有限字段 | `/me/history/reservations/` → `reservation:my_history` | 07、14 | M3 | M3.A01、RES 本人历史查询 |
| 开始登记 | USAGE / C | 成员 | 本人当地预约和对应设备，提供正常开始及独立报障入口 | `/labs/{lab_id}/my-reservations/{reservation_id}/start/` → `usage:start` | 15、18 | M2 | C09/C11、C08 |
| 我的使用列表／详情与结束登记 | USAGE / C | 成员 | 本人当地使用；确认实际停止、填写设备状态，按需报障 | `/labs/{lab_id}/my-usages/` → `usage:mine`；`/labs/{lab_id}/my-usages/{usage_id}/` → `usage:my_detail` | 16、17、18 | M2 结束；M3 完整异常展示 | C09/C11、C08；M3.C01 |
| 当地实际占用列表／详情与代结束 | USAGE / C | 负责人 | 有权处理的当地使用；确认实际停止及代结束理由 | `/labs/{lab_id}/usages/` → `usage:manage_list`；`/labs/{lab_id}/usages/{usage_id}/` → `usage:manage_detail` | 16、17 | M2 代结束；M3 完整异常处置 | C09/C11、P08；M3.C01/C03 |
| 本人使用历史 | USAGE / C | BUSINESS | 本人历史使用，有限字段 | `/me/history/usages/` → `usage:my_history` | 07、16、17 | M3 | M3.A01、USAGE 本人历史查询 |
| 快速故障报告／开放事件提示 | FAULT / C | 成员 | 本实验室未归档设备；提示已有开放事件或本次结果，展示授权状态字段 | `/labs/{lab_id}/faults/report/` → `fault:report`；设备详情同步显示开放状态 | 18 | M2 | C08/C12、P05 首报受限写及审计通知 |
| 故障处理列表／详情 | FAULT / C | 负责人 | 当地故障确认、误报、维修结论、恢复开放或报废 | `/labs/{lab_id}/faults/` → `fault:manage_list`；`/labs/{lab_id}/faults/{fault_id}/` → `fault:manage_detail` | 18、19 | M3 | M3.C02、EQUIP 状态/归档及 P08 |

### NOTICE / LEAVE / AUDIT

| 页面 | 模块 / 主责 | 访问主体 | 对象范围 | URL → 路由名 | UC | 阶段 | 前置依赖 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 个人通知列表／详情 | NOTICE / A | 有效账号 | 本人通知（含有权查看的本人历史）及未读数，按接收人查询，不按当前实验室成员关系过滤；单条及全部标已读均为 POST | `/me/notifications/` → `notice:inbox`；`/me/notifications/{notification_id}/` → `notice:notification_detail` | 07、21 | M2 收件箱与已读，含本人历史通知；M3 增加历史筛选等查询能力 | A8/P07、本人查询及已读写服务；M3.A03 |
| 平台公告列表／详情 | NOTICE / A | 有效账号 | 有权查看的全平台公告 | `/announcements/` → `notice:platform_list`；`/announcements/{announcement_id}/` → `notice:platform_detail` | 20 | M3 | M3.A03 |
| 平台手动公告管理列表／详情／新建 | NOTICE / A | ADMIN | 平台手动公告的发布、编辑及撤回 | `/platform/announcements/` → `notice:platform_manage_list`；`/platform/announcements/{announcement_id}/` → `notice:platform_manage_detail`；`/platform/announcements/new/` → `notice:platform_create` | 20 | M3 | M3.A03、平台授权 |
| 当地公告列表／详情 | NOTICE / A | 成员 | 本实验室有权查看的手动及系统公告 | `/labs/{lab_id}/announcements/` → `notice:lab_list`；`/labs/{lab_id}/announcements/{announcement_id}/` → `notice:lab_detail` | 20 | M3 | M3.A03、系统公告事件 |
| 当地手动公告管理列表／详情／新建 | NOTICE / A | 负责人 | 当地手动公告的发布、编辑及撤回 | `/labs/{lab_id}/manage/announcements/` → `notice:lab_manage_list`；`/labs/{lab_id}/manage/announcements/{announcement_id}/` → `notice:lab_manage_detail`；`/labs/{lab_id}/manage/announcements/new/` → `notice:lab_create` | 20 | M3 | M3.A03、当地授权 |
| 我的请假列表／详情／申请 | LEAVE / A | 成员 | 本人当地请假，按状态撤回、取消或提前结束 | `/labs/{lab_id}/my-leaves/` → `leave:mine`；`/labs/{lab_id}/my-leaves/{leave_id}/` → `leave:my_detail`；`/labs/{lab_id}/my-leaves/new/` → `leave:create` | 22、23 | M3 | M3.A02；A5/P07 冲突查询在 M2 已属预约/使用前置 |
| 当地请假审批列表／详情 | LEAVE / A | 负责人 | 本实验室请假、原因及授权审批目标 | `/labs/{lab_id}/leaves/` → `leave:review_list`；`/labs/{lab_id}/leaves/{leave_id}/` → `leave:review_detail` | 22 | M3 | M3.A02、A3/P08 |
| 本人请假历史 | LEAVE / A | BUSINESS | 本人历史请假，有限字段 | `/me/history/leaves/` → `leave:my_history` | 07、23 | M3 | M3.A01/A02、本人历史查询 |
| 全局审计查询 | AUDIT / B | ADMIN | 全局授权日志与允许字段，筛选及分页 | `/platform/audit/` → `audit:platform_list` | 24 | M3 | M3.B04；M2 仅交付 B04/P04 对应写入批次 |
| 当地审计查询 | AUDIT / B | 负责人 | 当前负责实验室的授权业务日志，排除平台及审计访问日志 | `/labs/{lab_id}/audit/` → `audit:lab_list` | 24 | M3 | M3.B04、当地权限查询 |

## 公共模板接入

- 继承 `base.html`，使用其加载的 `base.css`、`components.css`、`common.js`。页面填写 `title` 和 `content`，保留现有配色、布局与原生 Django 模板。页面专用样式和脚本按需使用 `extra_head`、`extra_js`。
- `top_nav` 放账号类型对应的全局入口和个人操作，`sidebar` 放当前工作区或实验室链接。使用 `.nav-list`、`.nav-link` 及 `aria-current="page"`，通过服务端验证后的账号和实验室上下文生成链接。保留侧栏的按钮、ID 和 ARIA 关联，复用 `common.js` 的窄屏展开、收起和焦点行为。
- 表单复用 `.form-field`、`.form-help`、`.errorlist`、`.form-actions` 和 `.button`。显示字段标签、字段及非字段错误，无效控件标 `aria-invalid="true"`。审批在详情页展示授权内的摘要、状态和理由，批准、驳回、取消等分别提交明确动作；服务端选择允许的状态转换。
- 列表用 `.table-wrap` 包裹 `.data-table`，详情可用 `.card` 与语义化字段列表。用 `.status` 加现有语义色类及可读状态文字；可预约时段、预约状态、实际占用及继续使用授权分别展示。空状态只描述当前查询范围，可提供清除筛选或有权的下一步入口。
- 先按权限过滤，再应用白名单筛选、稳定排序和分页。用 Django 的 `page_obj` 加带 `request` 的模板上下文接入 `components/pagination.html`，由组件保留 GET 筛选参数。
- `base.html` 已渲染 `components/messages.html`。可纠正的输入错误在表单原位展示，跨请求结果用 Django messages。错误文案用安全消息，保留模板自动转义。已确认写入结果按实际分支提示；提交结果未知时按公共接口返回 503，提示先查询状态，避免重复提交。

## 授权与验收边界

- 每个请求按当前 Session、账号类型、功能、实验室与对象范围授权，关键写入在必要锁内重验。负责人权限来自目标实验室的有效成员关系；URL、切换后的实验室上下文、隐藏导航与按钮均不可作为授权凭据。具体越权对象按规则返回 404，功能权限不足返回 403；未认证请求进入对应登录入口，回跳目标限制在允许的站内地址。
- 当前成员查询与本人有限历史使用各自的授权查询及字段集。失权后历史页只能显示本人在规则内保留的信息，历史入口和 ID 不授予原实验室详情或他人数据。可用时段仅展示允许的时段信息。平台治理和全局日志不授予私人字段（如请假原因或他人通知正文）的访问权。
- 页面业务写动作均为 POST 并校验 CSRF（包括登录、注销和标已读）。GET 只查询业务，可按 AUTH/AUDIT 约定处理合法交互续期及访问审计；读取到期状态不触发业务写入。操作者、归属、审批转换和审计身份由服务端确定。通知目标通过允许的命名路由解析并重新授权，历史通知失去目标权限时仍按本人通知规则展示，目标数据继续受保护。
- M2 故障通知由 C 确认是否提供最小只读故障详情作为落地页。目标页面尚未实现时，收件箱展示本人有权查看的通知内容，省略目标链接。接入详情后，访问时仍须重新验证当前实验室及故障对象权限。完整故障确认、恢复及报废留在 M3。
- 快速报告从实验室侧栏和设备详情可达，也可从本人预约的开始检查、本人使用的结束登记进入。报告需当前有效本地成员和本实验室未归档设备，且不以资格、有效预约、开始窗口、请假、开放或空闲为前提。预约入口还校验本人预约及其设备关系。发现故障时按 BR-FAULT-01～11 和 BR-USAGE-10/11 执行统一报告；开始分支不创建使用，已有事件提示去重，失败或结果未知须如实告知并保留线下安全处置提示。任何超时、故障或失权都须保留实际占用至有权确认实际停止。
- M2 集成按 P09 在同一提交上核对正常链与故障分支，并验证跨实验室、失权、交叉自批、冲突、重复开始、到期边界、必要审计/通知失败回滚、CSRF、GET 业务只读及转义。审计和通知分别追踪 SEC-REQ-17/21/24，认证、对象与表单边界对应 SEC-REQ-03～15/19/20，故障分支对应 SEC-REQ-23。事务和唯一性仍需真实 MySQL/InnoDB 多连接证据。

## 待 B/C 确认

| 主责 | 接入前确认 |
| --- | --- |
| B（A 协调） | 保留现有 `accounts:home` 及六个路由的接入方式，确认 `/platform/` 的归属、ADMIN 登录及失效后的落地跳转、公共导航所用的可信账号上下文。按 P02/P03/P04 交接真实 Session、错误处理和所需审计动作；确认 EQUIP/QUAL 的命名空间、M2 新增审批与资格授权页面以及供 C 使用的设备查询和首报受限写。 |
| C（A/B 协作） | 确认 RES/USAGE/FAULT 路由、对象参数及页面串接，包括时段、审批/取消、开始、结束/代结束和无需预约的快速报告，以及 M2 是否提供最小只读故障详情供通知跳转。核对首报/已有事件/失败/未知的反馈、本人预约和使用关联，以及 P08 对应查询与临界时间行为。 |
| B/C（A 统筹） | 确认通知目标的命名路由与各模块授权入口、已离开实验室后的本人历史字段投影，核对 P09 同一集成提交的真实依赖及验收边界。 |
