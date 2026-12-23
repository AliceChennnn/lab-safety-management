# 项目进度与任务跟踪

## 2026-12-22 M4最终证据补录与文档定稿（④-C）

- 正式发布 SHA 为 `2ee8d02b046a26c7cae873c3d11bb9f010035cce`。#87 head d5105df、merge 3ebced1，C的冻结版 Ubuntu 全量1637/1637、206.170秒、零失败/错误/跳过，证据已入库。#89 head ad95215、merge d2a8ec3，唯一修改部署配置测试；最终三环境复测29/29，B记录四轮边界整改及C提出的评审问题。
- B正式环境补充验收：EV-33生产HSTS配置生效、check --deploy 无警告且rc=0，Windows隧道复验通过，课堂证书覆盖2026-12-28上午汇报。EV-34首次自动备份在03:30:00触发、03:30:01成功完成，权限、SHA256和gzip均校验通过。EV-24～31仍记录首次正式部署、手动备份和隔离恢复；此次自动备份未重新恢复。补充zip校验39/39，首次部署解包清单186/186。详见[证据索引](verification/evidence-index.md)。
- ④-C保留A人工编辑后的正式稿，在本地 docs/m4-final-revision 分支同步main至待提交合并状态并修订文档。正式版本未发生业务变更。A/C具名人工业务验收记录未提供，预留测试及验收补录位置；待排练时按真实结果填写。现有阶段记录均保留。
- **独立部署配置测试EV-36（TESTED）**：Windows Python3.13.1，项目venv执行 `python -m unittest -v deploy.tests.test_deployment_config`，29/29，24.076秒，rc=0，无失败/错误/跳过。实际终端输出见[EV-36](verification/m4-final-revision/deployment-config.txt)。


## 2026-12-21 A-3 平台治理指标与筛选列表（TESTED，待 PR 评审）

- 人工验收发现无有效负责人指标无法定位具体实验室。基于当前 `feature/m4-acceptance-seed` 的 `447802e` 工作区补充只读治理表格，展示实验室名称、有效负责人数、治理状态和负责人管理入口。使用 A-1 公共表格、筛选、状态和分页组件。
- `active_labs_with_leader_counts` 复用 `_effective_lab_leaders`，工作台 `active_lab_counts` 与治理列表共享相关子查询。筛选参数 `leaders=all/staffed/unstaffed`，分页保留参数。启用 BUSINESS、ACTIVE 成员及 LEADER 语义不变，归档实验室排除。平台管理员入口及任免事务不变。关联 UC-05/07、BR-AUTH-12、SEC-REQ-04/05。
- Django check、git diff --check 通过。离线定向 44/44 通过（0.434 秒）。临时 SQLite 内存库只读 ORM 验证通过，汇总、列表及筛选各一次查询；该验证未涉及 MySQL 或事务安全。新增真实 MySQL 用例覆盖数量一致、角色与账号状态、分页、越权及查询数不随记录增加。

- A 本地真实 MySQL 定向复验反馈 **36/36 通过（29.344 秒，OK）**，人工网页验收通过。核实远端 main 为 `447802e` 后，创建 `fix/m4-governance-list` 并保留现有 9 个文件的未提交整改，待评审合并。

```text
python manage.py test org.test_governance_pages common.test_workbench org.test_navigation org.test_permissions common.test_ui_components --noinput -v 1
python manage.py test common.test_workbench_mysql org.test_governance_mysql --noinput -v 2
```

## 2026-12-21 M4.A01 验收数据初始化（TESTED，待人工走查与评审）

- A 在 `feature/m4-acceptance-seed` 基于 #84 合并提交 `5d0cd83` 实现 `seed_acceptance_data`。初始化只在显式授权、本地回环且确定的 MySQL 数据库模式下执行；生产 settings 默认拒绝，`--cloud-demo` 另需授权变量且只接受 `lab_safety_prod` 应用账号。检测实际库名、当前账号、InnoDB、迁移和基础全局锁，拒绝其他非空库与部分初始化，完成后重复执行无新增数据。仅调用正常业务 workflow/service，不改业务状态机、不新增迁移、不清理既有数据。参见 [验收指南](acceptance-guide.md)。
- 本地 MySQL 8.0.46 由 A 管理员创建 `lab_safety_acceptance` 并授权已有本机专用开发账号，核实空库后 `manage.py migrate --noinput` 全部成功，33 张表均为 InnoDB，无待执行迁移，SystemWriteLock 基础记录存在。原开发库保留；使用原环境脚本，仅覆盖当前进程数据库名，随机演示密码通过本机 DPAPI 独立保存，临时数据库密码凭据文件已清理。
- 持久验收库第一次运行后统计：12 账号、4 实验室（有效负责人 2/1/0 及 1 个归档）、15 成员关系记录、6 设备类别、16 设备（12 正常开放、疑似故障/故障/维修后关闭预约/归档各 1）、7 预约（4 批准、1 待审、2 取消）、2 有效资格、3 资格申请、2 请假、3 故障、82 通知、6 公告、130 审计。后续重复初始化前后各模型计数一致；通过 Django 真实认证中间件/CSRF 的测试客户端登录管理员、负责人、普通成员、未入组账号均成功进入首页。登录核验本身会产生正常登录/退出审计。实时预约 ID 6（demo_xu，精密电子天平）、7（demo_chen，数字万用表）时间为 2026-12-21 11:30–12:30；选择人工启动方案，初始实际占用及使用记录为 0，错过窗口按正常业务重新预约。
- 一次性隔离本地 MySQL 8.0.46 实例验证完整初始化、重复运行及迁移一致性；另一个隔离实例以 `config.production_settings`、`lab_safety_prod` 和仅有 DML 权限的 `lab_safety_app` 实测默认拒绝（非零退出）、显式 `--cloud-demo` 首次成功及重复安全返回。真实华为云由 B 执行，未连接云端。
- 专项复验 `python manage.py test common.test_acceptance_seed common.test_acceptance_seed_mysql --noinput -v 2` **4/4 通过（15.703 秒，0 失败、0 错误、0 跳过）**，覆盖错误云端模式/数据库/账号/连接地址、默认生产拒绝、非空库拒绝、生成数据一致性、重复运行及三类角色登录；真实命令的 guard 及重复行为另有上述实库执行证据。Django check、实库 `makemigrations --check --dry-run`、定向 Bandit、Git diff 检查通过。临时测试实例已清理，持久验收库保留，尚未人工执行实时使用场景或云端验收。

## 2026-12-21 M4 主线集成 #81、#82、#83

- #81 已合入 main `36b461b`；#82 在原分支同步 #81，保留双方工程记录，部署配置 28/28、脚本本地模拟测试通过，经 A 授权合并至 `fb42a5b`。M4.B01 保持 IN_PROGRESS，云端预检、实际部署、HTTPS、备份恢复及回滚验证仍待执行。
- #83 原分支 `feature/m4-a-lab-description` 同步 `fb42a5b`，仅 PLAN 和 PROGRESS 有文本冲突，保留 A/B/C 历史验收记录及当前接口契约。简介编辑业务、幂等审计、权限校验与专项测试相比原分支没有变化。A 授权集成合并，B 侧反馈已整改；正式合并状态见 [PR #83](https://github.com/AliceChennnn/lab-safety-management/pull/83)。
- 合流后运行下方 12 月 20 日记录的离线回归（210/210，3.332 秒），真实 MySQL 回归在原命令上追加 `accounts.test_proxy_ip_mysql`（130/130，157.735 秒），均 0 失败、0 错误、0 跳过。Django `check`、实库 `makemigrations --check --dry-run` 和 `git diff --check` 通过。独立 MySQL 8.0.46/InnoDB 临时测试库及实例已清理。未执行云端验收、全量冻结版本回归及 #84 工作。

## 2026-12-21 M4.A-3.5 PR #83 B 侧评审整改（TESTED，待复审）

- 在原 `feature/m4-a-lab-description@33d3b5f` 上调整简介编辑幂等语义。原事务锁序、身份与 Session 重验、负责人和实验室状态校验、输入校验及 Session 续期机制继续适用。验证通过后精确比较简介字符串，相同内容正常返回且不执行简介 UPDATE、不新增 `LAB_DESCRIPTION_EDITED` 成功审计；实际修改与成功审计原子提交。成功快照严格为 `{"changed_fields":["description"]}`，拒绝空数组；设备编辑审计口径保持原样。
- 新增 2 项 MySQL 专项测试，核对直接保存原值、变更后重复保存及恢复原值的实际 UPDATE 和成功审计次数，验证空格及换行均计为变更。补充普通成员、跨实验室账号、管理员及免职后相同简介提交拒绝，双连接锁等待后免职的测试使用相同原值；离线契约覆盖空 `changed_fields` 拒绝，保留实际修改时成功审计失败回滚测试。
- 使用下方 12 月 20 日记录中的两组定向回归命令复跑整改版。Windows Python 3.13.1 / Django 5.2.20 离线 **210/210 通过（2.733 秒）**；独立 MySQL 8.0.46/InnoDB **125/125 通过（146.718 秒）**，均 0 失败、0 错误、0 跳过。Django `check`、实库 `makemigrations --check --dry-run`（No changes detected）和 `git diff --check` 通过。临时测试实例及测试库已清理。12 月 20 日人工网页验收与本地 123 项复验仍对应原版本，本次整改待 B 复审。

## 2026-12-20 M4.A-3.5 实验室简介维护（TESTED，A 人工验收通过）

- A 在 `feature/m4-a-lab-description` 基于 `origin/main@f221ffd`（#80 合并提交）实施，#79 已合并。#81 周视图、#82 部署准备均开放，交叉文件为 PLAN、PROGRESS（#81 另含 interfaces）；本项使用原公共 CSS 和导航。新增审计契约见 [interfaces §4](interfaces.md#m4a-35-实验室简介维护83-幂等契约)，待 B 核对。
- 实验室首页为有效当地 LEADER 提供简介编辑，复用 `Lab.description`，最多 2000 字符、可为空并保留空白。GET/HEAD 读取，POST 严格字段白名单及 CSRF。公共事务按锁序重验 Session、身份、实验室状态和成员关系，业务和 `LAB_DESCRIPTION_EDITED` 审计原子提交；审计仅记录变化字段名。无模型、迁移及依赖变更。追踪 UC-07，BR-AUTH-02、BR-ORG-01/02/08/14/17/18，SEC-REQ-04/05/06/12/13/14/15/17/18/20/21。
- Windows 项目 `.venv`（Python 3.13.1、Django 5.2.20），以下离线专项与 ORG、账号及 AUDIT 回归 **210/210 通过（2.734 秒，0 失败、0 错误、0 跳过）**。包含 3 项新增离线测试。Django `check` 通过。

```powershell
python manage.py test org.test_lab_description org.test_permissions org.test_governance org.test_navigation org.test_page_urls org.test_page_forms org.test_join_pages org.test_governance_pages org.test_lab_creation_services org.test_lab_join_services org.test_approvals workflows.test_org workflows.test_org_context workflows.test_governance accounts.tests accounts.test_authentication accounts.test_inputs audit.tests audit.test_org audit.test_announcement_contract audit.test_fault_closed_contract audit.test_qualification_contract --noinput -v 1
```

- 使用本机 MySQL 8.0.46 程序、独立临时数据目录及随机本机端口，专用测试账号连接 InnoDB 测试库，以下专项及回归 **123/123 通过（153.341 秒，0 失败、0 错误、0 跳过）**，包含 10 项新增 MySQL 测试。覆盖保存、可见范围、CSRF、超长及非法输入、字段白名单、旧表单失权、两连接全局锁等待中免职后的拒绝、成功审计失败回滚。`makemigrations --check --dry-run` 实库执行无变更。测试库及临时实例已清理。

```powershell
python manage.py test org.test_lab_description_mysql org.test_lab_pages_mysql org.test_creation_pages_mysql org.test_join_pages_mysql org.test_governance_mysql org.test_permissions_mysql workflows.test_org_mysql workflows.test_org_atomicity_mysql audit.test_org_mysql audit.test_org_leave_m3_mysql accounts.test_account_pages_mysql --noinput -v 1
```

- 独立临时 Django/MySQL 服务与 Chrome 无头浏览器，通过真实 HTTP、真实登录和 DOM 操作验证负责人进入编辑、预填、取消、超长输入的就地错误及原值保留、纠正保存、多行及脚本文字的安全显示、普通成员读取最新简介且无编辑入口。编辑页、错误页和长正文首页均在 320/390/1280px 实际视口检测无横向溢出，按钮无下划线。临时服务、数据库及浏览器配置已清理。此为自动业务走查。A 随后确认网页人工查看效果通过，并报告本地 MySQL 回归 123/123 通过（153.959 秒，OK）；未单独记录键盘操作结果。
- `python -m bandit -q org/forms.py org/services.py org/views.py org/urls.py workflows/org.py audit/services.py audit/lifecycle_contract.py` 报告 1 项既有 B105 LOW/MEDIUM（`audit/services.py` 的动作名 `AUTH_CHANGE_PASSWORD`，与基点相同）；其余 6 个文件定向检查退出码 0，新增代码无报告项。`git diff --check` 通过。A 本地验收已通过，授权提交并推送功能分支，待 B/C 人工评审及合并。

## 2026-12-21 PR #84 周视图入口与数据库迁移复验

同步 main `3975d7e`（含 #81～#83）。请假详情和已取消预约详情中的重新预约入口进入对应实验室、对应设备的周视图，沿用既有可见性检查。

- 独立 MySQL 8.0.46/InnoDB 定向测试 109/109 通过，23.976 秒，0 跳过。执行 `python manage.py test reservation.test_week_pages_mysql reservation.test_m2_pages_mysql reservation.test_recommendations_mysql leave.test_workflows_mysql equipment.test_discovery_mysql reservation.test_merge_prefill_mysql org.test_lab_description_mysql`。
- 空库完成迁移并启动测试站。另从旧结构执行 equipment.0005、leave.0002、leave.0003，核对两笔有审计依据的取消关联、缺少依据的历史影响保留未知、旧策略申请保留拟变更值。升级后无待执行迁移，Django check 和 makemigrations --check --dry-run 通过。
- Chrome 通过真实 HTTP 登录成员和负责人账号，完成两台设备预约、请假批准及取消、从回执进入原设备周视图、选时段、核对预填并正式提交。8 项断言通过。测试使用临时实例。

## 负责人流程走查整改

2026-12-20，基于 #80 的 `37d6597`，本地分支 `fix/manager-workflow-feedback`。

独立 MySQL 8.0.46/InnoDB 上执行 `python manage.py test --noinput --verbosity 1`，最终 **1588/1588 通过，150.892 秒，0 失败、0 错误、0 跳过**。首轮发现策略列表字段、通知链接文案的旧断言以及撤权测试夹具问题，修正后完整复跑通过。

- **故障处理**。负责人从故障单直接进入这台设备当前的使用记录，现场确认安全停止并登记结束后，回到故障单可恢复开放。实际占用或标记不一致时，提交仍会在设备锁内受阻。状态无法核实时只给核对入口。
- **请假批准**。人工批准和免审批准都在同一事务记录实际取消的预约及数量。负责人看计数；本人在请假详情核对原设备和时段，仍有原成员权限且设备开放时可重新预约。取消请假后，原取消记录保留。新迁移仅回填能同时由成功审计、取消记录、成员关系和原区间证实的旧决定，其他旧批准单显示“暂无法核对”。
- **设备策略**。从设备或类别详情选择要变更的设置，审批方式和资格要求以中文选项展示。申请在锁内保存对照快照，其他负责人可看到申请时原值和新值。旧申请缺少原值会标明“旧申请未保存原设置”。
- **通知与公告**。本人收件箱内的设备摘要和业务链接按当前权限生成。预约摘要包含设备及原时段，使用与故障链接直达真实对象。故障确认属于实验室系统公告，工作台和公告列表显示发布时的设备信息。
- **浏览器验收**。独立 MySQL、真实 HTTP、桌面 Chrome 1440×900，1 名成员和 2 名负责人走完上述 4 条流程，25 次页面观察、24 项断言通过。实际核对了两笔请假取消、另一位负责人批准“人工审批 → 自动审批”，以及同一分钟内不同设备的首报通知和确认公告。
- **迁移验收**。在独立 MySQL 8.0.46/InnoDB 先建立旧结构并写入旧记录，再运行 `equipment.0005`、`leave.0002`、`leave.0003`。可信旧审批恢复两笔预约关联，缺失证据的旧审批保留未知，旧策略单保留申请值。迁移完成后系统检查及迁移一致性检查通过，测试实例已清理。


## 2026-12-21 PR #82 主线集成复验

- 合入 `origin/main@36b461b`（#81 已合并），手工合并 PLAN、PROGRESS 的双方记录，保留周视图及部署准备、两轮部署整改证据。接口文档随主线同步。部署配置测试 28/28 通过（10.823 秒），Git Bash 脚本语法检查及部署脚本本地模拟测试通过；Windows 跳过 Linux 文件权限位断言。`git diff --check` 通过。M4.B01 仍为 IN_PROGRESS，云端只读预检、实际 Linux 部署、HTTPS、备份恢复及回滚演练待执行。

## 2026-12-20 PR #82 最终定向整改（恢复验证独立密钥 / 既有应用口径 / 合并与云端验收分离）

- **范围与状态**：继续现有分支 `feature/m4-b01-deployment-prep` / PR #82，基于 `f415f4d0f04a59177463068b37de51304b0e1497`，仅调整部署工程配置、模板说明、文档、测试和验收口径；不重新设计已通过评审的部署方案，不放宽生产/恢复数据库及账号严格白名单，不新增业务功能，不合并 PR。M4.B01 保持 IN_PROGRESS。
- **恢复验证独立密钥整改**：`config/restore_validation_settings.py` 不再 `from .settings import *`，完全不导入 `config.settings` / `config.production_settings`，只读取独立 `RESTORE_VALIDATION_SECRET_KEY`、`RESTORE_VALIDATION_MYSQL_DATABASE`、`RESTORE_VALIDATION_MYSQL_USER`、`RESTORE_VALIDATION_MYSQL_PASSWORD`、`RESTORE_VALIDATION_MYSQL_HOST`、`RESTORE_VALIDATION_MYSQL_PORT`；密钥要求独立临时生成、32 字符以上、无空白及占位标记，并拒绝与环境中 `DJANGO_SECRET_KEY` 相同（仅用于拒绝复用，不依赖该变量）；缺少任一独立变量以 `ImproperlyConfigured` 明确失败；仍只允许 `lab_safety_restore_YYYYMMDD(_HHMM)` 临时库、只读 `lab_safety_restore_verify` 账号和回环地址，拒绝生产库/账号及 legacy lab4 名称（防御性拒绝，不表示目标服务器实际存在）。`deploy/env/restore-verify.env.example` 改为仅含独立 `RESTORE_VALIDATION_*` 变量与 `CHANGE_ME` 占位符，并说明现场生成独立临时密钥示例，不提交真实密钥。
- **部署环境口径调整**：A 已明确此前 Lab4 是 A 本地课程实验环境，并非本次 B 的华为云服务器上已确认存在的应用；目标服务器可能存在以前课程的小 Demo，实际运行状态尚未确认。部署手册、PLAN、PROGRESS、脚本与模板中的 Lab4 事实性表述统一调整为“既有应用/旧课程 Demo（若存在，实际信息待云端只读预检确认）”，删除“目标服务器已部署 Lab4”的既定事实及沿用其服务名、目录、端口、数据库名、资源占用和 Nginx 数据；保留既有应用完全隔离要求。手册新增 §2.4 既有应用处置决策流程（只读核查→确认是否仍使用→仍使用则隔离共存→确认不再使用且经 B/团队确认并完成必要备份后才可停用→未经明确确认不得覆盖/删除/卸载既有应用或数据库→停用不等于删除、保留可恢复条件）。既有 legacy lab4 库名拒绝测试保留为防御性防误操作，不再描述为目标服务器现状。
- **合并与云端验收分离**：更新手册第 11 节、PLAN、PROGRESS 与 PR 描述口径：A 已确认 #82 完成最终定向修复后即可进入批准合并流程，不等待真实云端部署验收；真实云端预检、HTTPS、备份恢复演练、回滚验证仍为正式上线前必需验收项，不得混淆代码评审合并与云端正式上线。
- **本轮定向验证（仅本地静态/模拟/一次性隔离 MySQL，非云端验收）**：
  - `deploy/tests/test_deployment_config.py` **28/28 通过**（12.347s），含恢复验证干净环境加载（仅保留最小 OS 变量+`RESTORE_VALIDATION_*`，清除继承 `DJANGO_*`/`MYSQL_*`）、六个独立变量逐一缺失明确失败、弱/占位及复用生产密钥拒绝、生产库/legacy lab4/非只读账号/非回环/非法端口拒绝、未导入生产 settings 源码核查、独立模板语法/占位符/变量白名单、既有应用决策流程与合并/云端验收分离文档核查、LF 与敏感信息扫描（覆盖 `RESTORE_VALIDATION_SECRET_KEY`/`RESTORE_VALIDATION_MYSQL_PASSWORD` 模板仅允许 `CHANGE_ME`）。
  - Git Bash 5.3.9 下 `bash -n deploy/scripts/*.sh deploy/tests/test_deployment_scripts.sh` 通过，`deploy/tests/test_deployment_scripts.sh` 全部模拟用例通过（含独立恢复验证模板 POSIX shell 解析且不含生产变量、不输出密钥值；Windows 非 Linux 跳过文件权限位断言）。
  - `python -m py_compile config/restore_validation_settings.py deploy/tests/test_deployment_config.py` 通过；`git diff --check` 通过。
  - 独立配置 `manage.py check --settings=config.restore_validation_settings` 退出 0（no issues）；临时生产环境变量下 `manage.py check --deploy --settings=config.production_settings` 退出 0，仅 1 条预期 `security.W004`（HSTS 初始 0）。
  - 一次性隔离本地 MySQL 8.0/InnoDB 验证恢复验证入口（本地临时库 `lab_safety_restore_20261220_1230`，使用一次性 `lab_safety_restore_verify` 只读账号与仅含最小 OS 变量+`RESTORE_VALIDATION_*` 的干净环境）：`manage.py showmigrations --settings=config.restore_validation_settings` 退出 0，`[X]` 35 项、pending 0；该只读账号执行 DDL 被拒（MySQL 1142）；一次性实例与目录已清理。该结果是本地隔离库入口核验，不等同真实云端账号或云端恢复演练。
- **仍然待执行（不得标记通过）**：真实华为云服务器只读预检（含既有应用/旧 Demo 实际单元、用户、目录、端口、Nginx、数据库、探针及资源占用）、维护窗口、真实 Linux/systemd/Nginx/Gunicorn/Python 3.13 部署与 HTTPS/HSTS 实测、真实云端备份及隔离恢复演练（含验收账号 showmigrations 与清理）、版本/数据库回滚演练、既有应用隔离复测。本轮未连接或修改华为云服务器，未停用/覆盖/删除任何既有应用及数据库，未执行正式部署，未自行合并 PR；等待 A/C 最终复核。

## 2026-12-20 PR #82 部署可执行性增量整改

- **范围与状态**：仅整改现有分支 `feature/m4-b01-deployment-prep` / PR #82，不新建分支、不重复首轮部署准备全量任务，不修改 #80/#81 业务实现，不合并 PR。M4.B01 仍保持 IN_PROGRESS；所有云端安装、迁移、服务启动、HTTPS、备份恢复及既有应用（若存在）/旧 Demo 隔离复测均未执行，等待云主机连接条件、维护窗口及 A/C 确认。
- **A 侧设计口径确认（2026-12-20，非正式评审/云端验收）**：A 侧原则上确认生产数据库及账号严格限制、Gunicorn 生产部署、每个固定 SHA release 独立 venv、Nginx 登录限流 `20r/m burst=10` 初始配置、HSTS 分阶段启用、既有应用（若存在）/旧 Demo 完全隔离强制要求，以及备份及隔离恢复演练为上线前必需验收项。该确认已记录到部署手册、`docs/PLAN.md` 和 PR 描述；不表示 PR #82 已通过正式代码评审或云端验收。目标 Linux/Python 3.13/Gunicorn 实测、真实云端预检、HTTPS 验证、备份恢复演练及既有应用隔离复测仍全部待执行。
- **主线同步**：已合并最新 `origin/main` `f221ffd`（PR #80 合并提交）到 `feature/m4-b01-deployment-prep`，手工解决 `docs/PROGRESS.md` 冲突并保留 #80 与本 PR 两段记录；不涉及 #81 业务实现或目标服务器既有应用。
- **发布路径契约**：统一 `/opt/lab-safety/releases/<SHA>/app/` 为代码目录、`/opt/lab-safety/current -> /opt/lab-safety/releases/<SHA>`（不指向 `/app`）、所有入口使用 `/opt/lab-safety/current/app/`；每个 release 保留独立 `/opt/lab-safety/releases/<SHA>/venv/`，systemd/Gunicorn/定时任务/备份/手册全部改用 `/opt/lab-safety/current/venv/` 或 `current/app`，避免 `current/app/app`。旧版本 release 与 venv 保留，更新依赖后可随 `current` 原子回滚，无需重新安装旧依赖。
- **首次部署与升级顺序**：手册先导出固定 SHA 代码，再创建独立 venv 并从显式 release 路径安装依赖；区分首次部署（显式 release 配置检查 -> 切换 current -> 基线备份 -> 迁移 -> 应用账号检查 -> 静态资源 -> 启动 Web）与后续升级（准备新 release/venv 并显式检查 -> 停旧定时器/Web -> 旧版本备份并校验 -> 新 release 迁移/检查/静态资源 -> 最后切换 current -> 启动）。Nginx/HTTPS 初步验证通过后才启用定时任务，保留人工确认点和停损条件。
- **生产配置与环境变量**：`config/production_settings.py` 补充数据库环境缺失/错误拒绝：`MYSQL_DATABASE` 必须为 `lab_safety_prod`，`MYSQL_USER` 仅允许 `lab_safety_app`（迁移显式覆盖 `lab_safety_migrator`），`MYSQL_HOST` 限本机回环，端口合法，密码达到最小长度且拒绝占位/空白；缺失 `MYSQL_DATABASE/USER/PASSWORD/HOST/PORT` 明确以 `ImproperlyConfigured` 失败。手册所有 `migrate`、`check --database default`、`collectstatic`、`check --deploy`、`process_due_events`、`send_business_reminders` 均显式加载 `/etc/lab-safety/lab-safety.env` 和 `--settings=config.production_settings`；systemd 单元使用 `EnvironmentFile` + `Environment=DJANGO_SETTINGS_MODULE=config.production_settings` 并在 ExecStart 重复指定 settings，迁移使用迁移账号、应用检查/每日服务使用应用账号。环境模板限定为 systemd/shell 均可解析的 `KEY=value` 格式。
- **验收清单**：手册第 11 节云端验收项目均为“待执行/待填写”，覆盖注册登录退出及 Session、普通成员/负责人/平台管理员权限隔离、EQUIP/QUAL/RES/USAGE/FAULT 核心业务、AUDIT/NOTICE 关键行为、无网页访问的自然到期和主动提醒、定时任务幂等性、CPU/内存/磁盘/数据库连接资源、既有应用/旧 Demo（若存在）网站/服务/数据库隔离复测、备份隔离恢复、应用版本回滚及数据库恢复条件。
- **本轮增量复核实际检查（仅本地静态/模拟，非云端验收）**：`deploy/tests/test_deployment_config.py` **19/19 通过**（Python 3.13.2，9.189s），新增 `test_release_venv_current_systemd_and_rollback_paths_match_contract` 核对独立 release venv、`current -> releases/<SHA>` 软链接、systemd 应用入口、Gunicorn 依赖及回滚路径与部署手册一致；同时验证生产配置缺失/错误数据库拒绝、首次部署/升级顺序、六类管理命令生产环境/settings 加载、环境模板兼容格式、待执行验收清单、SQL 权限、Nginx/systemd、LF 与敏感信息扫描。Git Bash 5.3.9 下 `bash -n` 5 个脚本（4 个部署脚本及测试脚本）通过，`deploy/tests/test_deployment_scripts.sh` 全部模拟用例通过（环境模板可被 POSIX shell 解析且关键变量正确；非 Linux 跳过文件权限位断言）；`python -m py_compile deploy/tests/test_deployment_config.py config/production_settings.py` 通过；临时生产环境变量下 `python manage.py check --deploy --settings=config.production_settings` 退出 0，仅 1 条预期 `security.W004`（HSTS 初始 0）。补齐此前被 `.gitignore` 忽略的 `deploy/env/lab-safety.env.example` 纳入版本控制，确保该模板随分支可检出。未执行真实 systemd/Nginx/Gunicorn/MySQL 运行、HTTPS 验证、恢复演练或既有应用隔离复测，未连接云服务器。此前记录的 18/18 属历史整改结果，不作为本轮新增结果。最终定向整改结果见本文件顶部最新记录。

## 2026-12-20 PR #80 B 侧评审与 M4.B01 部署准备（首轮，历史证据）

- **分支状态**：PR #80（`fix/user-flow-feedback`，HEAD `37d6597`，基线 `9e6ff78`）仍为 OPEN、未合并；已在独立 worktree `work/lab-safety-pr80-review` 评审，未改动 C 的远程分支或提交 Review。PR #81（`feature/reservation-week-view`，Draft，HEAD `c960c77`）保持不变，未提前同步或合并 #80。部署准备分支 `feature/m4-b01-deployment-prep` 本轮提交并推送，另建独立 Draft PR，不合并。
- **#80 B 侧结论**：建议 APPROVE（无阻断项），B 侧定向回归在 PR #80 最新 HEAD `37d6597`、独立临时 MySQL 8.0.46/InnoDB 上执行 108/108 通过（136.045s，0 失败/错误/跳过），覆盖 `qualification.test_pages_mysql`、`qualification.test_services_mysql`、`qualification.test_mysql`、`qualification.test_page_forms`、`equipment.test_discovery_mysql`、`equipment.test_pages_mysql`、`reservation.test_m2_pages_mysql`、`reservation.test_recommendations_mysql`、`usage.test_start_pages_mysql`。
  - 已确认：资格申请绑定当前有效成员关系，退出重入后旧待审/旧资格不可复用且旧申请详情拒绝访问；旧表单重复提交定位当前成员待审申请；设备详情、预约创建 409、预约详情开始引导和开始使用缺失资格时共用 `qualification_application_action`；预约冲突 409 保留原时段，推荐设备链接提交仍走完整服务端校验。
  - 非阻断建议：①`reservation/views.py::availability` 与 `create` GET 未展示资格提示/入口，仅设备详情、提交 409 与开始使用阻断时展示，建议按 C 的统一入口预期确认是否补充前置提示；②`_conflict_alternatives` 未捕获推荐查询可能抛出的 `ResourceNotFound`/`AccessDenied`，成员或设备在冲突后恰好变化时可能把已知 409 变成错误页，建议捕获并降级为 `alternatives_unavailable`；③新增测试未显式覆盖 `REVOKED`/`EXPIRED` 状态的页面提示与入口，代码使用当前成员任意历史 `Qualification` 记录覆盖，建议补两条页面断言。
- **#80/#81 交叉整合**：重叠文件为 `reservation/page_forms.py`、`reservation/views.py`、`reservation/templates/reservation/create.html`、`availability.html`、`equipment/templates/equipment/equipment_detail.html`、`docs/PLAN.md`、`docs/PROGRESS.md`，须手工整合。保留 #80 的 `IntervalForm.interval_query`、409 改时段/资格入口、冲突降级及重复报障/资格进度、未入组首页、请假纠错等独立功能；保留 #81 的周视图/连续选段、统一 `reservation.prefill.create_prefill_url` 预填契约、列表详情占用展示与推荐链接。推荐链接优先复用 `create_prefill_url`，合并时调整 #80 当前本地无时区 `interval_query` 链接及其精确断言，避免两套互斥提交表单。
- **M4.B01 部署准备整改**：生产设置加强 DEBUG/密钥/ALLOWED_HOSTS/CSRF/HTTPS 重定向/HSTS/静态目录校验；Nginx `/static/` 补齐独立安全响应头并关闭 autoindex；备份 systemd 改为非 root `lab-safety`，备份脚本改为临时文件原子发布、SHA-256 校验后才保留目标、失败清理部分文件、限制 `lab_safety_` 库名与配置权限；恢复脚本强制校验 `.sha256`/gzip/目标不存在，拒绝生产库/Lab4，并检查非 InnoDB/空库/空迁移；MySQL 模板新增仅作用于 `lab_safety_restore_*` 的隔离恢复账号替代本地 DBA；手册补充固定 SHA、停损/人工确认点、非 root 备份权限和云端未执行边界；新增 `deploy/tests/test_deployment_config.py` 与 `deploy/tests/test_deployment_scripts.sh`。
- **首轮实际检查（历史证据，仅本地，非云端验收）**：`deploy/tests/test_deployment_config.py` 11/11 通过（Python 3.13.2）；Git Bash 5.3.9 下 `bash -n` 4 个部署脚本及测试脚本通过，`deploy/tests/test_deployment_scripts.sh` 的备份/恢复模拟命令用例全部通过（非 Linux 跳过文件权限位断言）；`python -m py_compile config/production_settings.py` 通过；`python manage.py check --deploy --settings=config.production_settings` 退出 0，仅 1 条预期 `security.W004`（HSTS 初始 0）；`git diff --check` 通过。未执行真实 systemd/Nginx/Gunicorn/MySQL 运行、HTTPS 验证、备份恢复演练或 Lab4 隔离复测；未安装依赖、未迁移、未发布、未影响 Lab4，维护窗口仍需云服务器连接条件与 A/C 确认。

## 2026-12-20 PR #81 同步 #80 合流整改与定向验收（IMPLEMENTED，待 A/C 正式评审）

- 最新主线基线：`origin/main` 为 `f221ffd`（Merge PR #80，`fix/user-flow-feedback`），#81 在现有 `feature/reservation-week-view` 分支合流原提交 `c960c77` 与 #80；处理 6 个冲突文件：`reservation/page_forms.py`、`reservation/views.py`、`reservation/templates/reservation/create.html`、`availability.html`、`docs/PLAN.md`、`docs/PROGRESS.md`。未新建分支/PR，未修改 #82 或 Lab4。
- 功能合流：保留 #81 周视图 48×7 时段投影、实际占用与预约开放状态分离及隐私隔离、连续 30 分钟选择与 `slot_starts` 校验、手动输入、周/日/时段状态及降级展示；保留 #80 手动查询时段、冲突后同类设备推荐与降级、开始受阻/资格申请/待审进度/历史引导、重复报障、未入组首页和请假纠错。创建页在 `ResourceConflict` 时同时保留原时段、推荐结果、`alternatives.html` 统一链接及改时段查询入口；`QualificationIntervalNotCovered`、`InvalidInput` 与 `Create` 400/409 语义均保留。
- 预填契约：`reservation/prefill.py` 抽出 `prefill_query` 并统一 `create_prefill_url`，生成的链接仅包含 URL 编码的显式时区 ISO `start_at`/`end_at`（如 `+08:00`），不携带 `slot_starts`、其他表单字段或隐私数据；`parse_prefill_query` 继续严格拒绝额外、重复、缺失、非法及倒置区间，兼容旧版无时区 `datetime-local` 输入并按本地时区补全。`IntervalForm.interval_query`、`alternatives.html`、可用性查询冲突、创建页冲突推荐与周视图预填入口共用该契约；新增 `LocalDateTimeInput` 使带时区查询值在 `datetime-local` 输入框中以本地时间显示。周视图每个可预约时段提供 `week-prefill-link`，通过 `data-slot-start-iso`/`data-slot-end-iso` 生成同契约创建页预填链接。服务层权限、资格、请假、开放、故障、时间与冲突校验未绕过。
- 真实 MySQL 定向测试（独立临时 MySQL 8.0.46/InnoDB，自动迁移并销毁测试库，未连接云主机或开发库）：`python work\run_pr80_isolated_mysql.py reservation.test_merge_prefill_mysql reservation.test_week_pages_mysql reservation.test_m2_pages_mysql reservation.test_recommendations_mysql` **39/39 通过，6.457 秒，0 失败、0 错误、0 跳过**。其中本轮新增 `reservation/test_merge_prefill_mysql.py` 5 项（规范/旧版参数与非法拒绝、周视图到创建页预填、旧版/规范参数兼容与非法拒绝、冲突推荐不泄漏 `slot_starts`/隐私、可用性冲突规范链接），其余 34 项为 #81/#80 既有页面与推荐回归（`test_week_pages_mysql` 8、`test_m2_pages_mysql` 15、`test_recommendations_mysql` 11）。历史 #81 原提交 `c960c77` 的测试结果仍保留在下方历史记录，不作为本轮合流验收结果。
- 浏览器定向走查（独立临时 MySQL + seeded Django 服务，内置 Chromium 493×644 视口）：周视图显示实际占用但不阻断未来时段，2026-12-22 10:00/10:30 连续点选自动填入起止和 `slot_starts` 并显示规范预填链接；点击预填链接进入创建页后提交成功到预约详情；非连续点选提示“只能选择连续的 30 分钟时段，请清空后重新选择”；可用性查询冲突显示“看同类设备”规范链接，点击后预填备选设备并提交成功。证据：[周视图选段](verification/m4-b/week-merge-mobile.png)、[周视图预填](verification/m4-b/week-prefill-merge-mobile.png)、[可用性冲突](verification/m4-b/availability-conflict-merge-mobile.png)、[备选设备预填](verification/m4-b/candidate-prefill-merge-mobile.png)，结构化记录见 `verification/m4-b/merge-walkthrough.json`。
- `git diff --check` 通过；本轮未重复全量回归，PR #81 合流后待 A/C 正式评审；C 需按 `docs/interfaces.md` 的 M4 预填契约确认开始受阻推荐链接。

## 2026-12-20 M4 B 线第二批预约周视图、连续选段及推荐预填（历史实现，原提交 `c960c77`）

- 分支 `feature/reservation-week-view`，基于 `origin/main` 的 `9e6ff78`（#78、#79 已合入）。新增单设备周视图 `reservation:week`（`/labs/<lab_id>/equipment/<equipment_id>/week/`），按本地时区展示周一至周日 48 个 30 分钟时段，支持上一周、下一周和返回本周，分别展示预约开放、当前实际占用与每时段可预约/已占用/已过去/不可预约，不读取其他预约人身份；占用读取失败、开放状态未知或无可用时段时不提供提交入口。
- `reservation:create` 支持 `start_at`、`end_at` 成对预填参数（URL 编码的带时区 ISO 8601），并新增可选手填隐藏字段 `slot_starts` 校验连续 30 分钟选段；周视图前端自动填开始/结束时间，不连续选段拒绝并提示，清空或手动编辑时重置旧选择，切换页面不保留旧选择。预约提交、审批及冲突判断仍走原 `workflows.reservation` 服务端锁内校验；冲突 409 页面复用 `recommend_for_reservation_conflict`，按统一跳转参数生成同类设备预填链接；开始受阻推荐由 C 使用 `recommend_for_blocked_start` 后复用同一链接约定，详见 [interfaces §7](interfaces.md#m4-预约周视图与推荐预填跳转b-提供)。
- 修改文件：`reservation/weekly.py`、`reservation/prefill.py`、`reservation/selectors.py`、`reservation/page_forms.py`、`reservation/views.py`、`reservation/urls.py`、`reservation/templates/reservation/week.html`、`create.html`、`availability.html`、`equipment/templates/equipment/equipment_detail.html`、`org/templatetags/navigation.py`、`static/css/components.css`；新增 `reservation/test_week_pages_mysql.py`；同步更新 `docs/interfaces.md`、`docs/PLAN.md`、`docs/PROGRESS.md`。
- 真实 MySQL 定向测试（独立临时 MySQL 8.0.46/InnoDB 实例，自动迁移并销毁测试库，未连接或迁移开发库）：
  - `python work\run_c02_fault_closed_mysql.py reservation.test_week_pages_mysql reservation.test_m2_pages_mysql`：**21/21 通过，3.727 秒**（新增 8 项周视图/连续选段/预填/越权/并发冲突/资格请假故障开放变化测试 + 13 项既有预约页面回归）。覆盖跨日跨周与当前时间边界、列表与详情实际占用/开放状态分离及降级“暂无法确认”、连续与非连续选段拒绝、两类推荐链接预填、非法参数/重复参数/跨实验室/越权对象、页面显示可预约后真实并发冲突 409、资格/请假/故障/停开状态变化后的正式提交校验。
  - `python work\run_c02_fault_closed_mysql.py equipment.test_pages_mysql`：**9/9 通过，26.408 秒**（核对设备详情新增预约周视图入口未破坏原有页面行为及归档入口）。
  - `manage.py check`：`System check identified no issues (0 silenced).`；`manage.py makemigrations --check --dry-run`：`No changes detected`；`git diff --check` 通过。
- 人工浏览器走查（独立临时 MySQL + seeded Django 服务，Chrome headless CDP，桌面 1440×900、移动触摸模拟 390×844）：周视图显示实际占用但未来时段仍可预约；连续点击两个 30 分钟时段自动填入开始/结束及隐藏 `slot_starts`，非连续点击提示“只能选择连续的 30 分钟时段，请清空后重新选择”，清空及手动编辑会清除旧选择；源设备冲突提交返回 409 并显示同类设备推荐；预填链接在桌面和移动端均显示正确起止时间，最终提交预填设备成功跳转预约详情；普通成员页面不出现其他预约人用户名；窄屏表格容器 322/960 px 可横向滚动到 638 px，整页无横向溢出。证据：[桌面周视图](verification/m4-b/week-desktop.png) · [桌面冲突推荐](verification/m4-b/conflict-recommendation-desktop.png) · [桌面预填](verification/m4-b/prefill-desktop.png) · [移动端周视图](verification/m4-b/week-mobile.png) · [移动端预填](verification/m4-b/prefill-mobile.png)。
- 华为云部署环境：本机未配置目标华为云主机的 SSH 配置或只读凭据，本轮未连入云主机、未改动任何云端资源或 Lab4 服务；只读现状沿用 PROGRESS 前文 2026-12-11 记录（Ubuntu 22.04.5、1 核 1.7 GiB、40 GB、33 GB 可用、无 Swap；Python 3.10.12；MySQL 客户端 8.0.46、Nginx 1.18.0；监听 22/80，MySQL 3306/33060 仅回环，无 443；uWSGI 未安装，Lab4 既有应用/虚拟环境待核实）。M4.B01 发布前需在不改系统 Python 3.10、Lab4 目录/数据库/服务及现有 22/80 的前提下，补核并规划独立项目目录、非 root 系统用户、独立 Python 3.13 虚拟环境、独立 systemd 服务（Web + 提醒/到期调度）、独立回环 socket/端口与独立 Nginx server 块（443 证书待配置）、独立 MySQL 库及专用账号（连接 `READ COMMITTED`，不改全局配置）、仅本库的隔离备份恢复演练和关键只读检查记录；确认维护窗口后再发布，当前保持不发布、不影响 Lab4。
---
## 2026-12-20 用户流程走查整改（已随 #80 合入 main `f221ffd`）

基于 #79 合并后的 `9e6ff78`，本地分支 `fix/user-flow-feedback` 已完成以下定向验收。

| 场景 | 实际验证 |
| --- | --- |
| 查询时段后预约 | 在 Chrome 查询次日 08:00–09:00，点击“提交预约”后设备和两端时间均保留。另一个账号先占用该时段后，原提交返回 409，可改时段或选同类设备，备用设备也带入原时段。 |
| 对同一设备重复报障 | 两位成员先后描述不同现象，第二人看到新描述未追加、未发送以及现场联系途径。实库断言原单描述、首报审计和通知数量保持一致。结束使用时报告故障也分别说明停止登记和报障结果。 |
| 查询资格进度 | 从需资格设备进入对应类别，提交后可从“我的资格”或设备详情打开同一张待审单。另测旧表单重复提交、退出后重入、已有历史资格需重新授予、申请表改错时继续显示本人进度。 |
| 新用户首页与请假纠错 | 未入组业务账号从工作台正文进入找实验室和申请创建页面。请假起止填反后，错误落在结束字段，时间和原因保留，纠正后成功进入详情。 |

独立 MySQL 8.0.46/InnoDB、Python 3.13.12 联合定向 **155/155 通过，28.794 秒，0 失败、0 错误、0 跳过**。Django 系统检查、迁移一致性、变更生产代码 Bandit 及 Git 差异检查通过。使用独立账号经 Chrome 桌面和真实 HTTP 走查上述五个流程，19 项断言通过；临时测试服务和数据库已清理。

```shell
python manage.py test --noinput --verbosity 1 \
  reservation.test_m2_pages_mysql reservation.test_recommendations_mysql \
  fault.test_pages_mysql fault.test_first_report_results_mysql usage.test_start_pages_mysql \
  qualification.test_pages_mysql qualification.test_services_mysql qualification.test_mysql qualification.test_page_forms \
  equipment.test_discovery_mysql.EquipmentDiscoveryMySQLTests common.test_workbench common.test_workbench_mysql leave.test_workflows_mysql
```

## 2026-12-20 C 线设备发现与预约入口联验（Draft #79）

- 在 #78 原提交 `f0f2f8e` 的独立检出上执行 `python manage.py test --noinput --verbosity 1 equipment.test_discovery_mysql`。MySQL 8.0.46/InnoDB 上 25/25 通过，14.980 秒，0 跳过。以下联验对应 #79 的集成提交 `2ef4316`。
- 开放设备筛选、每行的开放标签、工作台计数和同类推荐共用 `booking_open_equipment_in_lab`。设备当前有人使用，可以开放未来时段；在开始受阻时推荐替代设备，候选必须能确认当前空闲。周视图与预填沿用这些查询，最终预约和开始操作仍由原服务校验。
- 设备列表按页读取资格和实际占用。列表与详情用同一条 SQL 判定占用状态和当前查看者权限，工作台复用相同的占用判定。新增回归覆盖历史标记错挂到另一设备时两端的结果、成员退出重入后查看旧使用、负责人权限变化，以及从 1 台增加到 20 台不同类别设备时的查询次数边界。
- 在独立测试实例用 Chrome 核对工作台、列表筛选及使用详情，1440×900 桌面与 390×844 触摸模拟视口共 20 次页面观察、80 项断言。工作台和已开放列表均为 3 台，其中 1 台正在使用；异常占用在三个入口均显示“暂无法确认”。窄屏表格容器宽 356 px，键盘可横向滚动 540 px 到最后一列，整页无横向溢出。[桌面已开放设备](verification/m4-a3/equipment-booking-desktop.png) · [窄屏占用与资格列](verification/m4-a3/equipment-occupation-mobile.png)
- `2ef4316` 在 macOS arm64、Python 3.13.12、独立 MySQL 8.0.46/InnoDB 执行 `python manage.py test --noinput --verbosity 1`，**1566/1566 通过，146.764 秒，0 失败、0 错误、0 跳过**。同实例的 `check --database default`、`makemigrations --check --dry-run` 通过，涉及的设备与使用查询 Python 文件通过 Bandit，测试库已销毁。

## 2026-12-20 A-3 工作台和全站 UI 集成（Draft #79）

- 在 A 的 `2d3fff8` 上同步 main `3a62317`，集成 #77 `86f1c16`、#78 `0f03478` 和开放设备/实际占用接口 `0fabf6a`。保留账号停用和故障结果、设备发现以及三条分支的工程记录。UI 提交 `5fcb04e`，使用详情角色面包屑增量 `97e02ae`。A 交付的离线 379/379 仍对应其原始版本。
- 核查 76 个 HTML 模板，统一业务操作、筛选和分页、详情字段、状态、结果及宽表。对象名称、正文引用、面包屑和页签保留原有导航语义。后续模块接入约定见 [工程指南](development-guide.md#共享模板与样式)。
- 负责人工作台与设备筛选复用同一开放范围。指标读错或实际占用事实矛盾时显示“暂无法确认”。对照场景中 3 台可预约、1 台正使用；首报一台设备后可预约降为 2，实际占用仍为 1。点工作台数字后，列表内容与计数相符。
- 在独立测试实例用真实 Chrome 登录普通成员、当地负责人和平台管理员，检查 1440×960 桌面、390×844 触摸视口及 320 px 窄屏边界。核心走查 52 次页面观察、250 项断言。补验另有 23 次观察、57 项断言，覆盖审计宽表键盘滚动、账号禁用和负责人确认实际停止。禁用使旧会话回到登录，实际占用仍为 1；负责人登记停止后占用降至 0。窄屏审计表局部移动 1037 px，整页横向位移为 0。移动证据来自桌面 Chrome 触摸模拟。 [桌面工作台](verification/m4-a3/management-desktop.png) · [窄屏账号禁用结果](verification/m4-a3/account-result-mobile.png) · [窄屏审计表](verification/m4-a3/audit-scroll-mobile.png)
- `5fcb04e` 第一次全量 1559/1560 通过（143.762 秒）。使用详情改为面包屑后，原测试仍检查通用“返回使用记录”。在 `97e02ae` 明确区分本人的“本实验室使用记录”和负责人的“本实验室实际占用”，测试同时核对链接目标与角色名称。针对该增量另做真实 Chrome 4 次页面观察、6 项断言。
- 最终 `97e02ae` 在 macOS arm64、Python 3.13.12、Django 5.2.20、独立 MySQL 8.0.46/InnoDB 执行 `python manage.py test --noinput --verbosity 1`，**1560/1560 通过，143.348 秒，0 失败、0 错误、0 跳过**。临时实例和测试库已清理。Django `check --database default`、`makemigrations --check --dry-run`、工作台和相关查询生产代码的 Bandit 检查、`git diff --check` 均通过。

## 2026-12-20 M4 A-3 阶段交付给 C（IMPLEMENTED，验收未完成）

- A 已实现三类工作台、公告区并完成首轮 UI 整改。交付分支 `feature/m4-a-workbench` 基于 #76 `1aa4cf4`。交接时远端 main 为 `3a62317`，#76 已合并，#77、#78 仍开放。保持分支独立，Draft PR 面向 main。
- 证据分版本保留。整改前 A 提供真实 MySQL **185/185 通过，468.245 秒**。整改后离线 **379/379 通过，3.949 秒**，静态浏览器抽查见下节。整改后 MySQL、真实登录人工走查及最终集成回归仍待完成。交接阶段仅更新工程记录并复核 Django 和 Git，不追加 UI 修改。
- C 接手剩余 UI 一致性整改、B/C 新功能集成适配及最终回归。复查详情和操作按钮、侧栏名称、窄屏键盘焦点、表格横向滚动及审计快照。与 B 对齐开放设备统计和筛选，当前实现见 `common/workbench.py` 的 `bookable`，调整和边界复验待办见 PLAN。
- #77（`86f1c16`）整合时核对账号首页与禁用确认、公共结果页返回工作台文案、故障及停用联动后的异常占用和审计留痕。#78（`0f03478`）整合时核对设备搜索筛选、列表、详情及资格申请进度，原两个设备模板未改。合并工程记录时保留各线证据，在同一提交上完成实库和人工验收后再更新状态。

## 2026-12-20 M4 A-3 首轮人工验收 UI 整改（IMPLEMENTED，待复验）

- A 提供的**整改前**真实 MySQL 工作台专项及相关回归 **185/185 通过，468.245 秒**。人工确认预约提交、批准可用。人工验收进行中，以下 UI 修改尚未重跑实库。
- 保留原工作树。核对远端 main `3a62317`（#76 已合并），当前分支基点 `1aa4cf4` 未变。#77、#78 开放，均未合入。#77 与账号管理模板同文件，保留其待集成的禁用确认区，公共结果页“返回账号主页”与其修改同一行，留待集成统一。#78 设备列表和详情模板未改。
- 复用 A-1 按钮、表格、筛选、状态与分页组件。整理实验室及个人快捷入口、五类审批名称、审计快照和账号类型展示，统一预约、请假、资格及策略申请详情操作区。统计、授权、状态机、数据库和事务未改。简介编辑待确认，周视图和预填由 B 负责。
- 系统检查和 `git diff --check` 通过。首轮离线 374/375，导航测试仍断言旧“实际占用”文案。仅更新该展示预期，保留选中状态检查。新增 4 项页面测试，下方原 375 项同一命令复跑 **379/379 通过，3.949 秒**。定向 `python manage.py test common.test_ui_components.WorkbenchPresentationTests common.test_workbench org.test_navigation --noinput -v 1` 19/19 通过。
- Playwright + 无头 Edge 静态渲染。320、375、768、1280 px 覆盖工作台四种场景、双范围审计、账号、实验室首页、治理、预约详情、资格、请假详情、故障及使用。无整页横向溢出，检查按钮换行、单卡片、折叠和紧急摘要。直接聚焦后模拟右键曾未滚动，改按 Tab 顺序聚焦并按右方向键，五种表格均实测局部滚动 40 px。待人工复核实际登录及长快照滚动。
- 建议在独立测试库执行以下定向复验。

```text
python manage.py test common.test_workbench_mysql accounts.test_account_pages_mysql audit.test_query_pages_mysql org.test_lab_pages_mysql org.test_governance_mysql qualification.test_pages_mysql equipment.test_pages_mysql equipment.test_policy_pages_mysql reservation.test_m2_pages_mysql usage.test_current_pages_mysql fault.test_pages_mysql leave.test_workflows_mysql --noinput -v 2
```

## 2026-12-20 M4 A-3 工作台（IMPLEMENTED，待 MySQL 与人工验收）

- 开工核对远端 main `b91c4ed`（含 #74、#75）。从 #76 `1aa4cf4` 创建 `feature/m4-a-workbench`，未接入 #77 `86f1c16`。关联 §02、UC-03～07/09/11～14/17～24、BR-ORG-10、BR-AUTH-06/12、BR-RES-24/25、BR-USAGE-23、BR-AUDIT-08/11/13、SEC-REQ-04～06/10/13～15/17/18/20/23。
- A-3.1～3.3 统计与跳转见 [interfaces §2](interfaces.md#2-commona)。复用同一首页、原导航与业务详情。个人区和管理区默认展开，可分别折叠，保留异常、超时及待办摘要。平台独立呈现，审计查询按原接口追加访问记录。无模型、迁移、业务状态机或事务入口变动。
- A-3.4 Windows 项目虚拟环境离线检查通过。原 294 项回归通过，工作台专项 5/5（0.102 秒），下方扩展集含上述测试共 375/375（4.039 秒，0 跳过）。导航原测试隔离新增查询，并增加两类首页分派断言。

```text
python manage.py check
python manage.py test common.test_workbench --noinput -v 2
python manage.py test org.test_permissions org.test_governance notice.test_announcements notice.test_announcement_workflows accounts.test_inputs equipment.test_page_forms qualification.test_page_forms org.test_navigation org.test_page_urls org.test_page_forms notice.test_page_urls common.test_ui_components common.tests common.test_context accounts.tests accounts.test_authentication notice.test_announcement_pages org.test_join_pages org.test_governance_pages usage.tests notice.tests common.test_workbench reservation.tests equipment.tests leave.tests leave.test_services leave.test_workflows audit.tests audit.test_announcement_contract audit.test_fault_closed_contract audit.test_org audit.test_qualification_contract org.test_approvals --noinput -v 1
```

- 临时内存 SQLite 仅检查只读 ORM 聚合和模板。测试数据从 1 个实验室、12 条近期预约扩到 21 个实验室、32 条近期预约，负责人查询与渲染均 22 次，未含真实会话和认证开销。核对五队列、自批排除、截止时间、异常去重及有效负责人。此项不验证 MySQL 事务、锁和约束。
- 本地临时渲染页面由 Playwright 驱动无头 Edge 检查。负责人、成员、无实验室、管理员在 320/375/768/1280 px 均无页面横向溢出。320 px 用 Tab、Enter、空格验证跳到正文、独立折叠及异常、超时、故障摘要保留。待真实登录浏览器走查。
- 未提供项目 MySQL 连接环境。仅完成测试发现，新专项 7 项含时间边界、授权列表、角色与关系变化、归档、提醒隔离、占用保留、治理和查询数量。下列命令含专项及相关回归，尚未执行。按 README 确认独立测试库可由 Django 创建及销毁后运行。

```text
python manage.py test common.test_workbench_mysql org.test_lab_pages_mysql org.test_creation_pages_mysql org.test_join_pages_mysql notice.test_notification_pages_mysql notice.test_announcements_mysql usage.test_current_pages_mysql reservation.test_m2_pages_mysql qualification.test_pages_mysql equipment.test_pages_mysql equipment.test_policy_pages_mysql fault.test_pages_mysql audit.test_query_pages_mysql leave.test_leave_mysql leave.test_workflows_mysql workflows.test_proactive_reminders_mysql --noinput -v 2
```

- `git diff --check` 通过。Bandit 默认插件缓存目录不可写，两次启动停在临时文件创建，已停止。将进程级 `LOCALAPPDATA` 和 `XDG_CACHE_HOME` 指向可写临时目录后，`python -m bandit -q common/workbench.py accounts/views.py org/selectors.py org/templatetags/navigation.py leave/selectors.py notice/announcement_queries.py` 退出码 0，无报告项。
- 待 B/C 联调事项见 PLAN。#76、#77 合入后检查账号首页与侧栏切换、原业务详情操作区、账号停用、故障联动、实际占用及审计摘要。未提交、未创建 PR，未做部署或正式文档验收。

## 2026-12-20 M4 设备开放与实际占用（C，本地联验）

- 基于设备发现分支 `0f03478`（含主线 `3a62317`）。C 交付开放设备集合、实际占用总数和按角色读取单台设备占用的查询。设备详情、列表开放筛选、预约时段及同类推荐接入统一条件。工作台接入由 A 负责；签名见 interfaces §7。
- 独立 MySQL 验证开放故障缺标记、标记残留及错绑设备、额外使用中预约、授权终止后继续占用、成员重入或降权、读取异常与零值的区分。正常开始的服务端重验同时覆盖占用事实矛盾。开放设备数和实际占用数各用一条数据查询，成员与负责人的详情按当前实验室授权展示。
- 在临时实例用 Chrome 实际走查普通成员、实际使用人和当地负责人，另用独立平台账号执行停用。共记录 37 次页面观察。正在使用的开放设备接受次日空闲时段的预约；停用后旧会话返回登录，旁观成员只见占用，负责人仍可查看实际使用和授权终止。场景结束后清理临时服务与测试数据。
- 走查发现停约后时段页仍提供“提交预约”，本次已改为显示未开放及故障状态入口；读取失败显示“暂无法确认”，两种情况下均隐藏提交入口。修正后另做 7 次 Chrome 页面观察：普通成员和负责人均能从停约提示进入正确设备的故障状态，健康开放设备仍可进入预约提交页。两项体验待联调：查好时段后进入提交页需要重填起止时间，设备列表行缺少开放与实际占用的并列提示。
- 最终定向联验使用独立 MySQL 8.0.46/InnoDB、Python 3.13.12 和 Django 5.2.20，182/182 通过（24.207 秒，0 失败、0 错误、0 跳过）。Django `check --database default`、`makemigrations --check --dry-run`、8 个改动生产 Python 文件的 Bandit 检查以及 `git diff --check` 通过。临时测试库已销毁。执行命令如下。

```sh
python manage.py test --noinput --verbosity 1 \
  equipment.test_booking_open_scope_mysql equipment.test_discovery_mysql.EquipmentDiscoveryMySQLTests \
  equipment.test_equipment_mysql usage.test_occupation_display_mysql reservation.test_recommendations_mysql \
  reservation.test_m2_pages_mysql usage.test_start_pages_mysql usage.test_current_pages_mysql \
  usage.test_usage_mysql usage.test_usage_lifecycle_mysql fault.test_fault_mysql fault.test_report_fault_mysql \
  fault.test_pages_mysql workflows.test_fault_mysql workflows.test_fault_lifecycle_mysql \
  workflows.test_reservation_c13_mysql workflows.test_usage_c13_mysql workflows.test_c13_session_qualification_mysql \
  notice.test_reminder_contract_mysql workflows.test_proactive_reminders_mysql tests.test_m2_integration_mysql
```

## 2026-12-20 M4 设备发现（PR #78 整改完成，待 A 复核）

- A 评审（`CHANGES_REQUESTED`）整改：新增 `equipment/occupation.py` 按页批量投影实际占用，设备列表与详情共用同一判断；覆盖 `effective_end_at != end_at`、额外 `IN_USE` 预约、缺少占用标记、占用标记指向已结束使用或非当前设备、额外未结束 `UsageRecord` 与跨实验室对象拒绝，读取异常统一显示“暂无法确认”，一致占用即使授权终止仍保留。列表仅展示本人占用入口，不暴露其他使用者身份、记录编号或时间；负责人沿用既有使用管理入口。开放预约展示及筛选统一为设备 `AVAILABLE`、`booking_open=True` 且无开放故障或故障标记；实验室范围由页面授权范围限定。列表改为公共表格、状态标签和表单组件，移动端表格在容器内横向滚动，详情补充“本人资格：无需资格”状态。保留原有服务端权限、预约校验及事务边界，不改已验证业务逻辑。
- 独立 MySQL 8.0.46/InnoDB 临时实例最终定向回归：`equipment.test_discovery_mysql` **25/25 通过（73.470 秒，0 失败、0 错误、0 跳过）**；测试库已销毁，未连接或迁移开发库。此前 24/24、34/34、2/2 等记录对应中间版本，不累加。
- 人工浏览器走查使用同一隔离 MySQL 临时实例与种子数据，Chrome 实测桌面 **1440×900**、移动 **390×844** 的设备列表与占用详情：公共筛选表单、表格边框、状态标签、按钮及详情布局正常；移动端页面 `scrollWidth=390` 无横向溢出，表格容器 `clientWidth=356 / scrollWidth=896` 可横向滚动查看全部列。未发现阻断问题。
- 原 PR #78 待补交本次整改说明并申请 A 最终确认；本轮未提交、未推送、未合并。

## 2026-12-20 M4 设备发现（开发中，待评审）

- 同步 `main@3a62317`（#76），保留导航、提醒和设备发现记录。设备与资格生产代码保持原样；主线新增侧栏“我的当前使用”使原本检查整页文字的隐私测试误报，调整为检查设备详情上下文不含他人使用入口，并保留姓名及使用记录 ID 隐私断言。独立 MySQL 8.0.46/InnoDB 联合回归 `equipment.test_discovery_mysql.EquipmentDiscoveryMySQLTests qualification.test_pages_mysql.QualificationPagesMySQLTests org.test_navigation` 首轮 32/33 通过（73.141 秒，1 失败，0 错误、0 跳过）；修正断言后单项复验 1/1 通过（3.511 秒）。各轮不累加。测试库已销毁，未使用开发库。

- 基于 main `b91c4ed`，设备列表增加实验室内名称、编号、型号、位置搜索及类别、健康状态、预约开放筛选；默认隐藏归档，归档筛选和历史详情保留。详情区分安全策略、本人资格和实际占用；普通成员不显示他人身份，负责人链接既有使用管理。查询异常显示暂无法确认；预约与实际使用依旧分别由原服务校验。
- 独立临时 MySQL 8.0.46/InnoDB、Python 3.13、Django 5.2.20。初版设备页面及新增测试 `equipment.test_discovery_mysql` 20/20 通过（59.690 秒）。之后新增资格和隐私测试，首轮 3 项中 1 项因测试用户名与 HTML 路径重合导致断言失败；修正测试数据及占用查询异常降级后，最终以下 3 项 3/3 通过（9.207 秒，0 失败、0 错误、0 跳过）。各轮有重叠，不累加；未执行全量。Django check、迁移一致性通过。测试库正常创建和销毁，未连接开发库。

```powershell
python manage.py test equipment.test_discovery_mysql.EquipmentDiscoveryMySQLTests.test_search_filter_and_archived_detail equipment.test_discovery_mysql.EquipmentDiscoveryMySQLTests.test_occupation_privacy_pending_and_unknown equipment.test_discovery_mysql.EquipmentDiscoveryMySQLTests.test_current_qualification_is_scoped_by_membership_time_and_version --noinput -v 1
```

- 待 A/C 评审；实际占用和设备开放数供工作台复用时须确认读取范围、异常降级和统计时点。预约周视图、推荐预填与页面联调另批交付；尚未做浏览器人工走查。

- 之后补充筛选分页测试，MySQL 定向 4/4 通过（11.927 秒）。再调整资格申请进度及按当前类别预选申请表单；首次最终联合回归因环境自动审批未完成而未执行。后续在同一独立 MySQL 8.0.46/InnoDB 测试实例复验：`python manage.py test equipment.test_discovery_mysql.EquipmentDiscoveryMySQLTests qualification.test_pages_mysql.QualificationPagesMySQLTests --noinput -v 1`，23/23 通过（82.086 秒，0 失败、0 错误、0 跳过），包含既有设备页面和资格页面测试。测试数据库正常销毁；未连接开发库。上述结果各轮有重叠，不累加。

## 2026-12-20 PR #76 A-2 接入 #75（待评审）

- A 提供的 MySQL 增量验收首轮 115/116 通过（178.980 秒）。归档设备预约详情测试误匹配侧栏的实验室级快速报障链接。将操作断言限定在 `main#main-content`，补查直接预约入口，保留后端拒绝测试和侧栏入口。人工复测 116/116 通过（177.164 秒，OK）。

- #75 已合入 main（`b91c4ed`）。在 `cb344fe` 上执行 `git merge --no-commit origin/main`，仅 PLAN、PROGRESS 同段冲突。保留 A 的导航证据和 C 的使用、推荐、首报风险及主动提醒记录，更新过期状态。
- §1.2、§07、§08。设备与预约组始终为业务账号提供 `usage:current`。URL 中的实验室选择只影响导航，跨实验室查询继续由 C 的视图负责。个人详情返回当地记录，管理详情返回当地监控。提醒复用通知中心和原目标授权。
- Windows 离线 `python manage.py check` 通过。下方 262 项回归命令追加 `usage.tests notice.tests`，含新增导航用例共 294/294 通过（2.767 秒）。验证两实验室记录跳转、无当前实验室、成员和管理员隔离、通知详情、开始及结束确认表单。新增带 lab_id 的跨实验室实库断言及失权后全局入口断言已纳入增量回归。原 69 项及 C 的实测仅对应各自原版本。

## 2026-12-20 M4 A-2 导航及公告历史（TESTED，待 PR 评审）

- PR #74 合并后已快进至主线 `c3526ca`，与原基点 `05b1ff3` 文件内容一致。A 提供的人工 MySQL 专项验收结果为 69/69 通过（149.215 秒，OK），覆盖新增的角色降级、退出、移除及归档测试。执行命令如下。

```text
python manage.py test org.test_lab_pages_mysql org.test_creation_pages_mysql org.test_join_pages_mysql notice.test_notification_pages_mysql notice.test_announcements_mysql --noinput -v 2
```

- PR #74 开始核查时仍开放。分支 `feature/m4-a-navigation` 基于其最新提交 `05b1ff3`，当时远端 main 为 `94812df`。关联 §1.2、§08、UC-03～05/20/21、BR-ORG-10、BR-NOTICE-01～04、SEC-REQ-04～06/13～15/24。
- 复用请求身份与 `org.selectors.list_my_labs`。实验室路径优先，全局侧栏链接可携带单一有效 `lab_id`，不写 Session。失效或非法选择不显示当地菜单。保留原业务页授权、审批及未读角标，归类五类已有历史，手动公告详情按管理权限链接至原管理页。
- 首轮 93 项中加入审批角标断言失败 1 项。补齐模拟身份和成员查询，保留原断言。扩展后 Windows 项目虚拟环境 `python manage.py check` 及 `git diff --check` 通过，以下离线回归 262/262 通过（2.969 秒），含 A-1 的 161 项。

```text
python manage.py test org.test_permissions org.test_governance notice.test_announcements notice.test_announcement_workflows accounts.test_inputs equipment.test_page_forms qualification.test_page_forms org.test_navigation org.test_page_urls org.test_page_forms notice.test_page_urls common.test_ui_components common.tests common.test_context accounts.tests accounts.test_authentication notice.test_announcement_pages org.test_join_pages org.test_governance_pages --noinput -v 2
```

- Chrome 示例页 9 项交互检查通过，含多组展开、独立收起、当前项、窄屏宽度、折叠偏好写入和 Escape 恢复焦点。多标签隔离以同一用户交替请求不同 URL 模拟。实际登录多标签与跨浏览器走查待执行。

## 2026-12-20 M4 §09 故障首报、故障确认与账号停用（C，定向验收通过，待人工评审）

[PR #75](https://github.com/AliceChennnn/lab-safety-management/pull/75) 已合入 main。首批 `e5c44ef` 定向 126/126 通过，提醒批 `f7d98cb` 定向 132/132 通过。同步 A 的公共页面后，PR HEAD `8a5407e` 在独立 MySQL 上复核 24/24 通过，耗时 0.996 秒。§09 在 `feature/m4-c-safety-results` 独立交付；main 合并提交 `b91c4ed` 的文件内容与定向验收使用的基线 `8a5407e` 一致。

- **报告人**能看到设备是否因首报暂停新预约、是否新增使用异常、授权和占用的状态，以及站内通知是否写入。重复报告不重复生成异常或通知。首报保留实际占用；在本人结束或负责人代结束时报告，只有同次成功登记安全停止才显示已释放。单负责人实验室的测试覆盖负责人和普通成员各自使用设备时，第三方报告人看到的通知反馈相同。
- **实验室负责人**确认故障后看到实际取消的有效未执行预约数、对应的站内通知数、真实公告编号和是否仍有实际占用。已过期预约与首报已记的使用异常不算入此次处理。公告失败时，确认、取消、成功审计及通知一起回滚。
- **平台管理员**停用业务账号后看到旧会话失效、实际取消的预约与待审请假、失效的设备策略申请、新增异常及仍保留的实际占用。自然到期不算作停用取消，已批准请假按原有效期处理。恢复再停用时，原异常不重复计数，旧会话仍失效。
- 页面保留业务拒绝、已确认回滚、提交结果未知和提交后处理失败的区别。回滚提示只使用当前请求的业务事务回执；未确认的异常仅提示核对状态。通知表述为站内写入，不推断已读。字段与页面权限见 [公共接口 §7](interfaces.md#7-reservation--usage--faultc)。

macOS arm64、Python 3.13.12、Django 5.2.20、独立 MySQL 8.0.46/InnoDB、REPEATABLE-READ。下列定向套件 **157/157 通过，29.002 秒，0 失败、0 错误、0 跳过**。其中含本批新页面和回执测试 18 项。`manage.py check --database default`、`makemigrations --check --dry-run`、修改的生产代码 Bandit 和 Git 差异检查通过。测试数据库、临时实例均已清理。

```sh
python manage.py test common.test_safety_results common.test_ui_components common.test_transactions_mysql \
  accounts.test_account_pages_mysql workflows.test_account_disable_mysql \
  fault.test_confirmation_result_mysql fault.test_first_report_results_mysql fault.test_pages_mysql \
  workflows.test_fault_mysql workflows.test_fault_lifecycle_mysql workflows.test_usage_c13_mysql \
  workflows.test_qualification_expiry_mysql workflows.test_c_independent_audit_contract_mysql \
  workflows.test_c_operation_audit_mysql workflows.test_c13_session_qualification_mysql \
  usage.test_start_pages_mysql usage.test_current_pages_mysql reservation.test_m2_pages_mysql \
  fault.test_repair_lifecycle_mysql tests.test_m2_integration_mysql
```

## 2026-12-20 M4 §06 主动提醒（C，定向 TESTED，已随 #75 合入）

首批使用流程及推荐查询已单独提交为 `e5c44ef`。本批在其上实现三个业务提醒、四个时间节点，沿用站内收件箱及原业务详情权限。B 可按 [README 调度说明](../README.md#主动提醒调度m4) 每分钟运行 `python manage.py send_business_reminders`，四类稳定键与窗口见 [公共接口](interfaces.md#7-reservation--usage--faultc)。

- 两条独立 MySQL 连接同时派发同一预约提醒，仅一条返回新增、仅产生一条通知。命令按单条分页连续运行两次，原通知 ID、创建时间及已读状态保持一致。
- 实际页面完成资格撤销、预约取消和提前结束后，正式业务结果与原通知保留，再次运行命令没有生成事前提醒。另测扫描后等锁期间取消预约、等待收件人锁时越过开始时刻，两种情况均未误发。写入收件箱后注入失败，事务回滚，再次运行只生成一条。
- 资格 7 天、1 天窗口互斥。设备停约、缺少起始时段、资格不足、请假冲突、实际占用标记不匹配、使用授权已终止等情形由发送前校验过滤。使用仍须实际停止才可释放占用。通知链接在退出重入后隐藏，旧具体对象地址仍受权限控制。
- macOS arm64、Python 3.13.12、Django 5.2.20、独立 MySQL 8.0.46/InnoDB。下列定向套件包含 16 项新的实库调度与通知专项，以及相关模块和离线契约回归。**132/132 通过，10.957 秒，0 失败、0 错误、0 跳过**。`manage.py check --database default` 和 `makemigrations --check --dry-run` 通过。Bandit 检查本批变更的七个生产 Python 文件，0 发现。测试库与临时实例已清理，云端调度留 B 部署后验收。

```sh
python manage.py test --noinput workflows.test_proactive_reminders_mysql notice.test_reminder_contract_mysql \
    notice.tests notice.test_notifications_mysql notice.test_c_notifications_mysql notice.test_c_notification_links_mysql \
    notice.test_qualification_notifications_mysql notice.test_qualification_notification_links_mysql \
    qualification.test_policy_contract_mysql qualification.test_mysql common.test_due_events_mysql
```

## 2026-12-20 M4 C 线首批（已随 #75 合入，基于 #73 `94812df`）

- **§10 故障首报。** C 建议 M4 沿用现有事务。`workflows/fault.py:report_fault_in_transaction` 在同一保存点登记首报及开放标记、将设备设为疑似故障并停约、有实际使用时登记异常和终止继续使用授权、写成功审计与适用的必要站内通知。实际占用保留。同一故障的重复报告沿用原记录。`notice.services.create_notifications` 直接写本库收件箱，消息写入、本人阅读是两个不同事实。独立 MySQL 实测最后一条必要通知失败会一并撤销这次首报的所有写入。已知剩余风险是其他成员仍可能看到原开放状态；现场应停止操作并联系负责人，提交结果未知时先查状态。若以后单独为首报引入可靠待投递事件，需覆盖待投递落库失败、幂等消费、重试及结果展示，粗估 3–5 人日含联验，待组内决策。
- **§07 使用。** 预约详情和写入口共用正常开始条件，开始和结束均须显式确认设备状态。结束仍须确认实际停止。普通成员从「我的使用记录」或「本人使用历史」进入「我的当前使用」；工作台可直接接 `usage:current`。负责人在原「当地实际占用」入口先看到异常或超时记录。已复用 RSI 一期的开始检查与安全提示，正式 M4 工作在独立目录进行。
- **§05 推荐。** 与 B 的交接签名及选择时段口径见 [interfaces §7](interfaces.md#7-reservation--usage--faultc)。B 的正常预约表单支持预填后，C 再接冲突页面；当前使用首页入口随 A 的工作台联调。§06 提醒、§09 联动结果展示以及冻结版 M4.C01 验收均待后续。

本轮使用 macOS arm64、Python 3.13.12、Django 5.2.20、独立 MySQL 8.0.46/InnoDB 临时实例。测试命令中的前缀均为 `python manage.py test --noinput`。

| 范围 | 测试标签 | 实测 |
| --- | --- | --- |
| 首报必要写入、原子回滚及重复报告 | `workflows.test_fault_mysql.FirstFaultWorkflowMySQLTests` | 7/7 通过，0.280 秒，0 跳过 |
| 主动确认、开始受阻、本人和负责人视图，正式使用及到期工作流、注册至结束的业务链 | `usage reservation.test_m2_pages_mysql workflows.test_usage_c13_mysql workflows.test_usage_overdue_mysql workflows.test_qualification_expiry_mysql tests.test_m2_integration_mysql` | 76/76 通过，7.929 秒，0 跳过 |
| 首批整合复验（含上述用例及 9 项推荐测试） | `reservation usage workflows.test_usage_c13_mysql workflows.test_usage_overdue_mysql workflows.test_qualification_expiry_mysql workflows.test_fault_mysql.FirstFaultWorkflowMySQLTests tests.test_m2_integration_mysql` | **126/126 通过，11.845 秒，0 失败、0 错误、0 跳过** |

复核中发现，在推荐读取期间，来源设备可能从要求资格的类别改到免资格类别。现已在最终候选查询中核对来源设备所属类别及设备、类别两个策略版本。测试在冲突检查与资格检查之间改变类别，核实旧类别的设备不会进入结果。

`manage.py check --database default` 和 `manage.py makemigrations --check --dry-run` 通过。Bandit 1.9.4 扫描本批变更的 8 个生产 Python 文件，0 发现、0 文件跳过。完整发布回归、人工浏览器走查和云端验收留在冻结批次。

## 2026-12-20 M4 A-1 认证模板增量（TESTED，已收到人工复测结果）

- A 提供的人工评审复测结果为 `Ran 161 tests in 2.709s OK`。下方单独记录开发阶段测试结果。

- B 确认后更新 `accounts/templates/accounts/form.html`，新增 `static/css/account-form.css`。关联 §1.1、UC-01、SEC-REQ-02/03/13/14/19。保留 Django 原生表单、错误页参数、POST 和 CSRF，未改认证后端。
- 下方同一组测试增加 5 项认证模板测试后复跑，161/161 通过，2.399 秒。覆盖四类表单、缺失 CSRF、隐藏字段、错误转义、统一登录失败提示及无表单页面。使用 Django 测试客户端和测试替身，无数据库连接。
- Chrome 使用 Django 模板及示例上下文生成桌面 1280×850 与移动 390×844 预览，覆盖两种登录、注册、改密、登录失败和无表单错误。未验证真实账号、MySQL、跨浏览器及云端会话。

## 2026-12-20 M4 A-1 公共界面初版（IN_PROGRESS）

- 基于 `94812df` 的 `feature/m4-a-ui-foundation`，对应 §1.1、§09 展示部分，关联 UC-01、20、21 和 SEC-REQ-13～15。更新公共布局、样式、消息与访问提示，增加标题、面包屑及确认说明。认证专用模板等待 B 确认，未修改业务接口或写入逻辑。
- Windows 项目虚拟环境，使用进程临时配置，无需数据库。`python manage.py check` 通过。`python manage.py test common.test_ui_components common.tests common.test_context accounts.tests accounts.test_authentication notice.test_announcement_pages org.test_join_pages org.test_governance_pages --noinput` 共 156/156 通过，含 7 项新增测试。未运行 MySQL 集成及全量回归。
- Chrome 无头模式使用示例数据渲染公告列表（1280×960、390×844）及访问提示（390×844）。修正公告类型换行，窄屏检查侧栏折叠、展开与 Escape 恢复焦点。尚未验证真实登录会话、生产部署及跨浏览器表现。

## 2026-12-20 M3 完成，M4 待实施

- 主线合入 [PR #72](https://github.com/AliceChennnn/lab-safety-management/pull/72)（`d4e07dd`，MERGED），完成 M3 集成。A 的组织、请假与通知，B 的账号、设备、资格与审计，C 的预约到期、使用异常、故障及统一调度进入同一主线。
- #72 整改涉及故障失败审计和结束使用时的资格到期联动（BR-USAGE-23）。下方 142/142 为合并前定向结果。本次仅核对 Git 历史与工程记录，未重跑主线全量测试。
- 已按 M4 产品与云部署清单 V1.2 更新[计划](PLAN.md)。M4.A01、B01、C01 均为 TODO。故障首报事务边界待 C 评估，发布 SHA、云端实测、恢复演练和安全复验待补。

## 2026-12-19 PR #72 评审整改（TESTED，待增量复核）

- 同步 `main@d4b9512`（#71）。唯一冲突为 PROGRESS，完整保留 A01 最终 12/12 证据、C 线原 201/201 和 1405/1405 历史记录。
- A 的 P2：故障操作传入对应 AuditAttempt，成功仍使用真实目标和 LEADER/LAB。已认证的重要拒绝与确定回滚的写入失败走独立 PLATFORM/BUSINESS_USER 审计，无对象、实验室和快照。FAULT_CLOSED 的成功专用契约不变；越权由 PROTECTED_ACCESS 记录。验证未知提交、提交后异常无多余失败审计。
- B 的 P2：结束使用在锁前规划原成员关系、设备类别、临时资格及相关业务行，锁后采样同一决策时间。正式结束前以 SYSTEM 调用既有 QUAL 到期和异常联动，再处理超时。使用仍占用时落库真实资格失权事实，正常结束释放实际占用。已提交的停止后再运行调度无重复；普通拒绝保留独立自然到期，必要通知失败则共同回滚。验证真实使用中重授缩短资格、后续本人或代结束、先结束后调度、实际占用、首次授权截止及通知和审计。
- P3：澄清 BR-USAGE-23 以最早真实终止事实为准，迟发现的更早自然资格截止可以前移，但不得恢复或推迟授权。
- macOS arm64、Python 3.13.12、Django 5.2.20、独立 MySQL 8.0.46/InnoDB。首轮 49 项中 48 通过、1 项断言失败（将 JSON 字段 SQL NULL 查询改为 `isnull`），修正后最终定向 **142/142 通过，16.284 秒，0 失败、0 错误、0 跳过**。Django check、迁移一致性、空库 35/35、差异检查通过，开发库未使用。本轮定向结果不替代原全量记录。

```sh
python manage.py test --noinput --verbosity 1 \
  audit.test_fault_closed_contract audit.test_fault_closed_mysql workflows.test_fault_lifecycle_mysql \
  fault.test_pages_mysql workflows.test_usage_c13_mysql workflows.test_qualification_expiry_mysql \
  workflows.test_c_independent_audit_contract_mysql workflows.test_c_operation_audit_mysql \
  workflows.test_usage_overdue_mysql usage.test_usage_mysql usage.test_usage_lifecycle_mysql \
  workflows.test_c13_session_qualification_mysql workflows.test_qualification_regrant_mysql \
  common.test_due_events_mysql org.test_governance_mysql tests.test_m2_integration_mysql
```

## 2026-12-19 C 线 M3 共同基线联验（TESTED，待评审）

基于 `main@e32df7c12141d8c7027177f8738ed6eddb35c020`，分支 `feature/c-m3-integration`。下列结果对应包含 C01～C03 改动的分支候选，提交前已核对代码和测试文件摘要。M3 整体验收仍待非作者复核、合入及共同版本确认，未启动 M4。

- **C01 / UC-14、17**。覆盖预约自然过期、异常去重、负责人代结束、撤权及实际占用保护。发现延迟调度会让较晚的使用超时先占用终止原因。调整处理顺序，并补测跨页迟到的真实资格到期。只有先发生的事实可将终止时间前移，保留两类事件及实际占用。
- **C02 / UC-18、19**。从实验室故障历史进入详情，负责人可确认、关闭误报、维修、恢复预约或报废。确认时只取消实际未执行的预约，发出专用通知。误报通知按真实接收人去重。组合维修与开放只发一条公告，分步操作各发一条。覆盖两名负责人用不同 MySQL 连接并发确认与关闭误报、跨实验室、降权、Session 失效、CSRF、占用门禁和重复开放。验证取消通知、公告及审计写入失败时相关业务和已写事件共同回滚。
- **C03**。统一命令分批处理 LEAVE、RES、QUAL 和 USAGE。复用资格到期服务和 SYSTEM 事件链，验证取消、释放预约时段、标记使用异常、实际占用保留、分实验室分页和重复执行。
- **跨模块**。A01 复用现有成员退出、移除、负责人变更、解散、资格及设备申请失效和审计通知回滚测试。B01～B03 复用主线禁用、策略调整和重授流程。未改 A/B 业务接口。

环境为 macOS arm64、Python 3.13.12、Django 5.2.20、MySQL 8.0.46/InnoDB。各轮使用独立临时实例，未连接开发库。候选代码及测试摘要为 `5fb32fce43a4927f7fa4a1c452736a5c375ee4a26aee91b2a8c8351e3ca59731`，按相对路径排序，对相对基线新增或修改的非 docs 文件逐一拼接 UTF-8 路径、零字节、文件 SHA-256 原始摘要后计算 SHA-256。

1. 延迟调度与两人并发决定的初次复现中，延迟场景 1 项失败，并发场景通过。修复后下列跨模块定向测试 **201/201 通过**，31.296 秒。该轮在最终页面细化及补充确认公告失败用例前执行。
2. 最终候选 Django check 通过，无迁移漂移，空库迁移 35 项通过。全量 **1405/1405 通过**，138.871 秒，0 失败、0 错误、0 跳过。测试库已销毁。各轮覆盖有重叠，不累加。

```sh
python manage.py check --database default
python manage.py makemigrations --check --dry-run
python manage.py migrate --noinput
python manage.py test --noinput --verbosity 1 \
    common.test_due_events_mysql workflows.test_qualification_expiry_mysql workflows.test_usage_overdue_mysql \
    workflows.test_reservation_expiry_mysql workflows.test_fault_lifecycle_mysql workflows.test_fault_mysql \
    fault.test_pages_mysql usage.test_usage_mysql usage.test_usage_lifecycle_mysql \
    workflows.test_usage_c13_mysql workflows.test_c13_session_qualification_mysql workflows.test_reservation_c13_parallel_mysql \
    org.test_governance_mysql leave.test_workflows_mysql workflows.test_equipment_policy_mysql \
    workflows.test_qualification_regrant_mysql workflows.test_account_disable_mysql tests.test_m2_integration_mysql
python manage.py test --noinput --verbosity 1
```

### P09 同提交双平台证据补录

M2 集成候选 [f7768cf](https://github.com/AliceChennnn/lab-safety-management/commit/f7768cf2222842f7616896faa9b10793ec48b387) 的 macOS 实测为 **1166/1166**，104.210 秒，0 跳过，空库迁移 32/32。A 于 2026-12-19 同步 Windows 同一提交 **1166/1166**、0 跳过，按 A 提供的结果归档，未在本机复跑 Windows，未收到耗时及原始日志。

A 在 [PR #60](https://github.com/AliceChennnn/lab-safety-management/pull/60) 正式批准 `1df5761`，与 `f7768cf` 间仅 PLAN 和 PROGRESS 变化，合入提交为 `13c7ada`。此处记录代码评审，EQUIP、QUAL 的完整人工走查与截图留最终演示。这两组 1166 项结果仅适用于 M2。

## 2026-12-19 M3.A01 最终增量联验（#63 已合入）

- 基线 e32df7c。保留 A01 344/344 和 B01/B02 51/51 历史证据。本次只执行 11 项既有用例和 1 项新增治理联验。真实 MySQL/InnoDB 12/12 通过，10.329 秒，0 失败、0 错误、0 跳过。Django 系统检查正常，测试库正常创建、销毁。
- 覆盖退出、移除、免职和解散的资格及策略失效、申请失效原因、范围隔离、终态保护、重新加入、必要审计或通知失败回滚。新增用例由两名负责人分别通过正式 B02 workflow 提交五类申请，核对免职仅失效当事人的申请、重新任命不恢复、解散处理其余申请，以及实际失效 ID 对应的成功审计和通知接收人。未发现 A01 兼容缺陷，未修改生产代码。

```powershell
python -B manage.py test equipment.test_policy_foundation_mysql.PolicyFoundationTests.test_new_policy_kinds_invalidated_when_requester_ends_membership equipment.test_authority_invalidation_mysql.EquipmentAuthorityInvalidationTests.test_exit_limits_requests_and_is_idempotent_after_rejoin equipment.test_authority_invalidation_mysql.EquipmentAuthorityInvalidationTests.test_removal_checks_facts_role_scope_and_rollback equipment.test_authority_invalidation_mysql.EquipmentAuthorityInvalidationTests.test_demotion_requires_matching_real_audit_and_never_restores equipment.test_authority_invalidation_mysql.EquipmentAuthorityInvalidationTests.test_dissolution_invalidates_every_lab_pending_request_and_never_revives qualification.test_policy_contract_mysql.QualificationPolicyContractTests.test_membership_invalidation_persists_request_reason_without_changing_semantics qualification.test_membership_lifecycle_mysql.MembershipLifecycleTests.test_removal_checks_actual_leader_and_termination_fact qualification.test_membership_lifecycle_mysql.MembershipLifecycleTests.test_lab_dissolution_covers_both_roles_due_and_other_lab org.test_governance_mysql.GovernanceMySQLTests.test_workflow_exit_invalidates_only_this_membership_and_uses_one_time org.test_governance_mysql.GovernanceMySQLTests.test_workflow_governance_notice_rollback_and_success org.test_governance_mysql.GovernanceMySQLTests.test_workflow_dissolution_notification_failure_rolls_back_revocations org.test_governance_mysql.GovernanceMySQLTests.test_five_policy_kinds_follow_demotion_reappointment_and_dissolution --noinput -v 1
```

## 2026-12-18 M3.B03 PR #69 最终收尾（P3 整改与最新 main 同步）

- 按完整预约原区间重验永久、延长及缩短资格重授，失去覆盖的未执行预约按 QUALIFICATION_LOST 取消，继续先处理自然到期。表单签名绑定打开时的当前有效资格与培训版本，workflow 锁内复核，旧表单冲突拒绝；保留历史记录重新发起重授。
- 独立 MySQL 8.0.46/InnoDB：`workflows.test_qualification_regrant_mysql qualification.test_regrant_pages_mysql qualification.test_regrant_mysql`，32/32 通过，29.176 秒，0 失败、错误、跳过；一次性测试库和实例已清理。未运行全量、P09。
- 已合并 `origin/main` `aa11463`（含 #67 B01），解决 `docs/PROGRESS.md` 冲突并保留 B01/B03 两侧审计与文档契约；合并后真实 MySQL 定向 `workflows.test_qualification_regrant_mysql qualification.test_regrant_pages_mysql qualification.test_regrant_mysql qualification.test_revocation_mysql workflows.test_qualification_expiry_mysql workflows.test_reservation_expiry_mysql workflows.test_account_disable_mysql accounts.test_account_pages_mysql` **80/80 通过（77.646 秒，0 失败，0 跳过）**。
- 已同步最新 `origin/main` `fb97149`（含 #67/#68），解决 `docs/PLAN.md`、`docs/PROGRESS.md` 冲突并保留 B01/B02/B03 及 A/C 任务记录。P3 整改：`docs/interfaces.md` 补齐 `regrant_qualification` 必填参数 `expected_current_id`、`expected_training_version` 及 `StateConflict` / 页面 409 语义；公共 `templates/components/form_fields.html` 分离隐藏字段与可见字段，不再渲染 `Expected state` 标签，仍正常提交隐藏 input、签名快照并保留状态校验及 409 防护。另一隐藏字段使用方公告编辑表单采用独立模板且已分离隐藏字段，不受影响。真实 MySQL 定向 `workflows.test_qualification_regrant_mysql qualification.test_regrant_pages_mysql qualification.test_regrant_mysql qualification.test_revocation_mysql workflows.test_qualification_expiry_mysql audit.test_loss_audit_contract_mysql` **53/53 通过（36.802 秒，0 失败，0 跳过）**。

2026-12-17 历史状态（M2）：M1 工程骨架及 A0～A5 基础已合入 main，真实业务闭环尚未完成。v1.2-MVP 仍为已冻结基线；v1.3-MVP、当前 SRS v1.1-review 及设计材料虽已入库，正式全组评审和重新冻结仍待完成。

本文为内部工程证据记录，保留历史验收的原始时点与结论。完整路线图、任务依赖及预计交付时间统一维护在 [共享开发计划（待全组确认）](PLAN.md)，不代表新的正式需求基线。课程正式材料及汇报由成员按教师要求独立完成。

## 2026-12-17 M3.A03 #66 最小前置已合入 main（8c92277）。同步正式依赖后执行 `python -B manage.py test notice.test_qualification_notifications_mysql.PolicyInvalidationNoticeTests --noinput -v 1`，2/2 通过，0.789 秒，0 跳过，测试数据库正常销毁。原两项 BLOCKED 全部解除。结合此前 197/197 正式验收，NOTICE 子项累计分阶段验收 199/199，状态 TESTED，待 #64 正式评审。B/C 完整业务联验另行执行，未重复历史全量或临时组合测试。

## 2026-12-17 M3.A03 #64 主线同步与验收

**正式主线依赖分批验收**（2026-12-17）已完成当前可执行范围，整体验收仍有 2 项 BLOCKED。#64 保持 Draft。

- 已推送 `ef2aaff`、`2016afc`。后者含普通归档取消及误报完整接收人校验。主线 `e1daa50` 已含 #57、#59、#61、#62、#65。#57 已支持 QUALIFICATION_LOST 和 EQUIPMENT_ARCHIVED，#59 已提供误报查询，#65 已补普通归档预约取消审计。
- 本次验收使用 `feature/m3-notice-events@2016afc` 与 `origin/main@e1daa50` 无冲突合并后的本地工作树，包含本地验收测试调整。合并及测试调整尚未提交推送。未加载外部分支或临时组合代码。
- MySQL 8.0.46/InnoDB 独立测试库，**197/197 通过，0 跳过，196.270 秒**，测试库正常销毁，系统检查通过。含普通归档固定文案、实际预约与负责人绑定、正式 RES 归档前置、误报完整集合、混合回执和纯历史重放。两个策略失效用例单列待验，未计入 197 项。
- B02 `cab8816`、B03 `ebd1b9e` 为单独开发分支，完整业务联验另行进行。当前 main 不含 `workflows.test_equipment_policy_mysql` 和 `workflows.test_qualification_regrant_mysql`，两者不作为 #64 的前置测试模块。

在本次同步后的工作树执行以下命令。

```powershell
python -B manage.py test notice.tests notice.test_page_urls workflows.test_notice notice.test_m3_effects_mysql notice.test_c_notifications_mysql notice.test_notifications_mysql notice.test_c_notification_links_mysql notice.test_qualification_notifications_mysql.QualificationNoticeTests notice.test_qualification_notification_links_mysql notice.test_equipment_notifications_mysql fault.test_dismissal_recipients_mysql reservation.test_reservation_lifecycle_mysql workflows.test_qualification_expiry_mysql workflows.test_usage_overdue_mysql workflows.test_qualification_mysql audit.test_loss_audit_contract_mysql audit.test_fault_closed_mysql --noinput -v 1
```

**剩余最小前置**为 B 从 `feature/b02-equipment-policy@cab8816` 独立交付以下三处变更及相应测试，无需等待完整 B02 业务 PR。

1. `qualification/models.py` 的 `QualificationRequest.invalidated_reason`（CharField，max_length=64，blank=True，default=""）和配套 `qualification/migrations/0002_qualificationrequest_invalidated_reason.py`，依赖 0001。
2. `audit/qualification_lifecycle_contract.py` 对两类失效增加 `POLICY_CHANGED → LEADER/LAB`。QUALIFICATION_INVALIDATED 前值为 ACTIVE，QUALIFICATION_REQUEST_INVALIDATED 前值为 PENDING，后值均为 `{"status":"INVALIDATED","invalidated_reason":"POLICY_CHANGED"}`，SUCCESS、空 reason_code。现有 #62 的预约取消及使用异常白名单不覆盖这两类动作。

`e1daa50` 的资格迁移止于 0001，两类真实策略失效审计校验均拒绝。两项待验测试使用正式模型和 `audit.services.record_event`，不允许以缺字段、跳过或绕过审计代替验收。最小前置合入并同步后补验，必须两项通过、零跳过。

```powershell
python -B manage.py test notice.test_qualification_notifications_mysql.PolicyInvalidationNoticeTests --noinput -v 1
```

## 2026-12-17 M3.A03 误报通知完整集合校验（#64，IMPLEMENTED）

- UC-18、BR-FAULT-18、BR-NOTICE-26/27、SEC-REQ-21/24。存在新增接收人时，按 #59 查询核对完整请求集合，含已有回执。纯历史重放不重算。缺人、多余接收人、完整去重集合、混合回执保留已读状态及纯历史重放均已补充测试。
- 该阶段仅执行 8 项离线模拟检查（替代数据库、审计及接收人查询，仅验证集合比较和重放分支）及 `python -B manage.py check`，均通过。与 EQUIPMENT_ARCHIVED 一并列入本页上方正式依赖集中验收。未重跑 MySQL，既有 70/70、2/2、7/7 不覆盖这两项增量。

## 2026-12-17 M3.A03 普通设备归档取消通知（IMPLEMENTED，待集中验收）

- UC-10、BR-EQUIP-08、BR-NOTICE-24/26/27。按 #57 确认的 EQUIPMENT_ARCHIVED 原因复用 RESERVATION_CANCELLED。新增专项覆盖原预约人、两种前态、操作者、错误原因、固定正文和重放。未运行测试，原临时组合证据保持原范围。
- #57 的 8d25671 已补齐重授缩短取消原因。普通设备归档通知已列入上方正式依赖集中验收，新增用例已包含在 notice.test_m3_effects_mysql 中。

## 2026-12-17 M3.A03 直接通知增量与最终自查（A，临时组合 TESTED）

- 对照 #51、B02 `df051f1` 和 B03 `04fe171`，补齐策略导致的资格及申请失效、主动撤销、新资格授予和重授绑定，见接口 §6。既有策略申请结果通知继续使用 EQUIPMENT_POLICY 系列。未改 A01 或 B/C 工作树。
- 独立 MySQL 8.0.46 临时组合只新增执行 7 项，7/7 通过，8.896 秒，零跳过，测试库正常销毁。组合本分支、B02 相对主线的 Python 增量及 B03 资格模块和重授工作流增量。4 项新增 NOTICE 专项，另 3 项临时成功场景直接调用 B 工作流，验证培训策略变化同时通知失效资格与待审申请、撤销并取消预约、重授通知新资格。未重复下方 70/70 及 2/2。
## 2026-12-17 M3.A03 故障与失权通知绑定（A，首批临时组合 TESTED）

- `feature/m3-notice-events` 基于 `origin/main@c0c0b2b`。关联 UC-02/11/13/15/18/19/21、BR-AUTH-09、BR-QUAL-11/12/15、BR-EQUIP-17、BR-FAULT-18/25、BR-USAGE-18/23、BR-NOTICE-24/26/27、SEC-REQ-04/05/06/07/15/21/24。范围与调用约束见接口 §6。
- 首轮 NOTICE MySQL 回归 33/33、新增专项 7/7。自查后将失权取消原因识别移到空批次返回前，补充重复审计、未知原因、错误关闭人及 #59 查询缺失反例，保留旧取消空批次。最终 `python -B manage.py test notice.tests notice.test_page_urls workflows.test_notice` 47/47，`python -B manage.py check` 通过。
- 隔离 MySQL 8.0.46/InnoDB，临时源码目录组合本分支与 #57 `eefd916`、#59 `d2e08cc`、#61 `f85ebbf`、#62 `b7a7b9d`。两份 audit/services.py 增量按共同基线的变更段组合，未改其他工作树。直接通知补齐前的原组合测试 70/70，42.994 秒，0 跳过，测试库正常销毁。NOTICE 专项以真实 AuditLog 表构造正反例。另用临时用例调用 #57 资格到期引起预约取消及使用异常、账号禁用引起使用异常的成功路径，2/2，1.033 秒，未入库。

## 2026-12-17 M3.A01 解散故障关闭与集中验收（TESTED）

- 21 个未提交文件在工作树外逐一通过 SHA-256 校验，9ade2cc 快进至 5fb1765。合并工程记录并保留主线通知跳转及实验室首页入口。UC-04～07、BR-ORG-16，沿用治理权限、锁序、独立到期与真实占用门禁。
- #56 已接入。解散归档后对所有设备调用 C 的正式关闭服务，按设备核对实际关闭结果。FAULT 负责故障和标记一致性检查及唯一的 FAULT_CLOSED 成功审计。A01 不直接写故障记录。页面已说明关闭和保留历史的效果。已补充多设备、已停约设备、标记异常、后续通知失败及页面触发故障审计失败时预约和时段回滚等测试。
- 离线 `python manage.py test org.test_governance_pages notice.tests notice.test_page_urls org.test_page_urls org.test_join_pages workflows.test_governance org.test_governance org.test_permissions workflows.test_org_context accounts.test_authentication.SessionPolicyTests org.test_page_forms -v 1 --noinput` 通过 115/115（0.862 秒）。`python manage.py check` 和 `git diff --check` 通过。未改模型及迁移。
- 此前收集 344 项不同用例。A 随后执行下方真实 MySQL 集中验收命令，344/344 通过，227.083 秒，0 跳过。M3.A01 更新为 TESTED，待 PR 人工评审。

```powershell
python manage.py test org workflows.test_governance workflows.test_org_context notice.tests notice.test_governance_notifications_mysql notice.test_notifications_mysql notice.test_notification_pages_mysql notice.test_m3_notifications_mysql notice.test_qualification_notifications_mysql notice.test_equipment_notifications_mysql notice.test_c_notification_links_mysql fault.test_dissolution_mysql audit.test_a01_final_contracts_mysql -v 2 --noinput
```

## 2026-12-16 M3.A01 治理页面与正式联动（IN_PROGRESS）

- 原 11 个未提交文件已在工作树外逐文件校验 SHA-256，5235ad8 快进至 9ade2cc。保留第一阶段及下方历史记录。UC-04～07、BR-ORG-05～12/14/18、BR-AUTH-06/07/09～12，沿用原治理锁序、Session 重验、独立到期与历史隔离。
- 已接入 #52 的三类预约取消审计原因、加入申请失效审计及设备停止开放服务，复用 #55 任免和解散通知。加入申请失效仅通知真实申请人。平台管理、当地成员、本人历史页面通过既有受保护页面及治理协调层办理任免、退出、移除与明确确认的解散。存在实际占用、开放故障或故障标记时拒绝解散。待 C 的故障关闭及配套审计合入后联验，未引入未合并接口。
- 离线执行 `python manage.py test org.test_governance_pages notice.tests notice.test_page_urls org.test_page_urls org.test_join_pages workflows.test_governance org.test_governance org.test_permissions workflows.test_org_context accounts.test_authentication.SessionPolicyTests -v 1 --noinput`，100/100 通过（0.604 秒），Django check 通过。补充真实会话页面访问、审计和通知失败回滚、故障门禁等 MySQL 用例，未执行 MySQL，待依赖齐备后集中验收。

## 2026-12-16 M3.A01 治理协调及解散内部服务（IN_PROGRESS）

- 基于 5235ad8，关联 UC-04～07、BR-ORG-07～12/14/16/18、BR-AUTH-06/07/09～12、SEC-REQ-04～07/10/15/17/20/21/24。复用原治理服务，统一 User 锁规划、Session 重验、决定时间及用户保存点。接入 #46～#48、LEAVE、RES、USAGE、AUDIT 和已有 NOTICE。按真实变化 ID 处理独立到期及被动失权。免职成功审计先于 EQUIP 失权，解散先归档并结束本次成员关系，再撤权，最后写解散审计。
- 仅内部实现，未开放 HTTP。治理通知未合入，任免及解散不可提交。涉及未执行预约取消时缺少三项 AUDIT 原因，真实取消及其他业务写入随外层回滚。解散待接入 FAULT 关闭、设备停止开放及待审加入申请失效契约。不得把局部归档当成完整解散。
- 离线执行 `python manage.py test workflows.test_governance org.test_governance org.test_permissions workflows.test_org_context accounts.test_authentication.SessionPolicyTests -v 1 --noinput`，35/35 通过（0.072 秒），含 5 项新增协调规则测试。python manage.py check、git diff --check 通过。org.test_governance_mysql 共收集 22 项（新增 9 项），含锁序、撤权、独立到期、Session 截止时间、事务回滚及解散范围。未执行 MySQL，待集中验收。第一阶段历史证据独立保留。

## 2026-12-16 M3.A01 同步主线（IN_PROGRESS）

- 7 个文件已外部备份并逐件核对 SHA-256，另保留含未跟踪文件的 stash。治理分支由 fc05de5 快进到 5235ad8，恢复 4 个原始治理代码及测试文件，合并双方工程记录。沿用第一阶段 TESTED 历史证据，未新增业务功能。
- 离线执行 python manage.py test org.test_governance org.test_permissions workflows.test_org_context accounts.test_authentication.SessionPolicyTests -v 1 --noinput，30/30 通过（0.053 秒）。python manage.py check、git diff --check 通过。离线比对迁移状态未发现 ORG 模型差异。org.test_governance_mysql 仅收集 13 项，未运行 MySQL。后续待接入 #46～#48、预约取消审计、治理通知及解散联动。

## 2026-12-16 M3.B03 资格自然到期公共能力（B，首批 TESTED，待评审）

- 基于 `origin/main=be04823517afde3c729d9d718723520de560ef1e` 创建独立分支 `feature/qualification-expiry`。本批仅新增 C03 统一调度所需的候选查询和批量物化接口，复用既有 `expire_membership_qualifications` 的核心状态转换；不实现 C03 定时任务、不写审计或通知、不联动 RES/USAGE，不改变 PR #51 主动撤销分支及历史证据。
- 新增 `qualification.selectors.list_due_qualification_ids(*, now, lab_id=None, after_id=0, limit=100)`：只读，仅筛选 ACTIVE 且非空 `expires_at <= now` 的记录，按主键升序并支持 `lab_id`、`after_id` 游标与 `limit`；不过滤归档实验室、已结束成员关系或禁用账号，排除永久资格及终态历史。
- 新增 `qualification.lifecycle.expire_qualifications(*, ctx, qualification_ids) -> list[int]`：要求公共事务内 SYSTEM/LAB 上下文与显式真实资格 ID，按主键升序锁定本实验室行，仅物化尚未处理的到期临时 ACTIVE 资格；缺失、跨实验室、未到期、永久和终态跳过，类别实验室不一致在任何写入前抛 `StateConflict`。实际变化置 `EXPIRED`、清 `active_marker`、`invalidated_at=原 expires_at`、`invalidated_reason=EXPIRED`，保留原授权与快照历史，返回实际变化 ID 升序列表，重复调用返回空列表。抽取 `_materialize_expired_rows` 供成员范围入口和批量入口共用。
- 职责边界：QUAL 服务只写资格状态，不写审计通知、不释放 `ActiveUsage`、不恢复旧预约或已终止授权；C03/触发 workflow 负责外层事务、锁与授权重验、在可拒绝用户保存点之前调用，并按实际变化 ID 写 SYSTEM/LAB `QUALIFICATION_EXPIRED` 审计和既有通知。用户操作拒绝只回滚用户保存点，独立到期按外层提交结果生效；外层整体回滚可重试。完整 workflow 和 RES/USAGE 联动待后续。
- 一次性独立 MySQL 8.0.46/InnoDB 运行 `qualification.test_expiry_mysql`：**10/10 通过，0.747 秒，0 失败/错误/跳过**，测试库 `authm2test33c40dd1f6dcd92a` 与临时目录已清理。覆盖到期边界、永久资格、终态与范围隔离、游标与批次限制、重复调用、归档实验室/历史成员关系/禁用账号、错误上下文与非法 ID、类别不一致无部分写入、外层回滚、拒绝保存点后到期事实保留，以及双连接真实并发仅一次状态变化。
- 同批重构后直接受影响的既有成员生命周期回归 `qualification.test_membership_lifecycle_mysql`：**9/9 通过，0.686 秒，0 失败/错误/跳过**，测试库 `authm2test6b571d0e2349ccab` 与临时目录已清理。未重复已完成的历史 PR 定向测试，未运行 QUAL 全量、AUDIT 全量、M2 全量或 P09；Django check 与 `git diff --check` 通过。M3.B03 整体继续保持 IN_PROGRESS。

## 2026-12-16 M3.B02 故障相关设备受限接口（待评审）

- PR #53 P2 整改：设备状态变化绑定本次确认/关闭时间、实际操作者与按 `(reported_at, pk)` 全序的最新故障；独立开放可使用最新历史关闭事实和其他有效负责人。开放及报废归档同时检查 ActiveUsage、未结束 UsageRecord、IN_USE 预约；测试安全停止夹具构造完整终态，不代表 C workflow 联合验收。
- 独立 MySQL 8.0.46/InnoDB `equipment.test_fault_lifecycle_mysql`：14/14 通过，2.471 秒，0 失败、错误或跳过；`.venv/Scripts/python.exe -B ../run_b02_fault_lifecycle_mysql.py`，一次性库及实例已清理。系统检查通过，未运行全量或 P09。原 9/9、1.104 秒为整改前历史证据，不与整改后结果累加。

- 基于最新 `origin/main=be04823517afde3c729d9d718723520de560ef1e` 创建独立分支 `feature/equipment-fault-lifecycle`，不等待 #44/#51/#52 合并，不重复实现 #52 解散设备预约关闭。
- 在 `equipment/services.py` 新增五个受限入口，均只接受有效 LAB 当地 LEADER、真实同实验室设备/故障和同一外层公共业务事务；不提供任意状态写入口，不修改故障报告、恢复记录、预约、使用记录或 `ActiveUsage`，不写审计/通知、不提交事务。
  - `confirm_equipment_fault`：真实 `CONFIRMED` 故障且绑定 `ActiveFault`，`SUSPECTED_FAULT → FAULTED`，预约保持关闭。
  - `dismiss_equipment_fault`：真实 `DISMISSED` 故障且无开放标记，`SUSPECTED_FAULT → AVAILABLE`，预约保持关闭。
  - `complete_equipment_repair`：真实 `RESOLVED` 故障且无开放标记，`FAULTED → AVAILABLE`，预约保持关闭；允许实际占用保留且不恢复终止授权。
  - `reopen_equipment_booking`：最新真实 `RESOLVED`/`DISMISSED` 故障、无任何未解决故障/开放标记、设备 `AVAILABLE` 未归档且无 `ActiveUsage`，仅实际打开预约；返回实际变化设备 ID 供 C workflow 创建恢复记录。
  - `archive_scrapped_equipment`：真实 `SCRAPPED` 故障、无未解决故障/开放标记及实际占用，`FAULTED → ARCHIVED` 且预约关闭；归档后不可恢复开放或以普通编辑绕过。
- 所有入口返回实际变化设备 ID，重复合法调用返回 `None`；非法入参、跨实验室、错误角色、伪造故障状态/操作者/时间/标记、非法设备状态转换及门禁阻断分别拒绝。
- 新增 `equipment/test_fault_lifecycle_mysql.py`（9 项），覆盖五种合法状态转换、健康恢复与预约开放分离、实际占用阻止开放/归档且不被释放、未解决故障阻止开放、归档终态与普通编辑拒绝、跨实验室/错误角色/伪造事实拒绝、重复幂等、外层事务回滚及预约/授权历史不变。
- 实际执行：仓库 `.venv` 下一次性独立 MySQL 8.0.46/InnoDB runner `..\run_b02_fault_lifecycle_mysql.py`（测试标签 `equipment.test_fault_lifecycle_mysql`），**9/9 通过，1.104 秒，0 失败/错误/跳过**；测试库 `authm2test177ff76935d58f22` 已确认删除，临时数据目录已清理。Django `manage.py check` 与 `git diff --check` 通过；未重复历史无关测试，未运行 M2 全量或 P09。
- 已更新 `docs/interfaces.md`、`docs/PLAN.md`。审计动作与原因码仍待 A/C 确认，未注册新白名单；`FAULT_CLOSED` 尚待 A/C 确认，C 的故障解散关闭生产服务仍由 C 负责。A01 三项公共依赖在 #52，B03 主动撤销在 #51，均保持独立待评审。

## 2026-12-16 M3.A01 最终公共契约（B，待评审）

- 基于 `origin/main=be04823517afde3c729d9d718723520de560ef1e`（PR #50 已合入）创建独立分支 `feature/a01-final-public-contracts`，交付 A 已确认的三项 A01 P0 公共依赖，不等待 #44/#51 合并或完整 B02/B03 完成。
- 扩展 `audit/reservation_contract.py`：`RESERVATION_CANCELLED` 新增 `MEMBER_EXIT → MEMBER`、`MEMBER_REMOVED → LEADER`、`LAB_DISSOLVED → PLATFORM_ADMIN`；统一要求 LAB、RESERVATION、实际预约 ID、SUCCESS、独立 `reason_code` 及 `PENDING/APPROVED → CANCELLED` 状态快照。保留 `LEAVE_APPROVED`、`OWNER_CANCELLED`、`LEADER_CANCELLED`、自然到期 `RESERVATION_EXPIRED` 及其他预约动作和 `DENIED/FAILED` 契约，不修改 C 的预约生产服务。
- 新增 `equipment.lifecycle.close_dissolved_lab_booking(*, ctx: OperationContext, lab_id: int) -> list[int]`：仅接受启用 PLATFORM_ADMIN 的 LAB 上下文并核验 `ctx.lab_id == lab_id`、真实 `ARCHIVED` 且 `archived_at == ctx.now`；在调用方公共事务/锁/Session 重验/实际占用门禁之后，按主键升序锁定设备并仅将 `booking_open=True` 置为 `False`，返回实际变化 ID 升序列表；不改设备状态/类别/策略版本、故障、预约、使用或 `ActiveUsage`，不追加 User 锁。该服务在业务保存点内为每台实际变化设备逐台写 `EQUIPMENT_BOOKING_CLOSED` 成功审计，不提交事务，失败时整批回滚；A01 不重复写审计，本接口不生成逐台通知。
- `audit/services.py` 注册并严格校验 `EQUIPMENT_BOOKING_CLOSED`（PLATFORM_ADMIN/LAB、EQUIPMENT、实际变化设备 ID、SUCCESS、`reason_code=LAB_DISSOLVED`、布尔快照 `{"booking_open":true} → {"booking_open":false}`）与 `LAB_JOIN_INVALIDATED`（PLATFORM_ADMIN/LAB、LAB_JOIN_REQUEST、实际失效申请 ID、SUCCESS、空原因码、`{"status":"PENDING"} → {"status":"INVALIDATED","invalidated_reason":"LAB_DISSOLVED"}`）；拒绝错误角色、范围、目标、原因、字段、状态转换及非布尔快照。原 `LAB_JOIN_APPROVED`/`LAB_JOIN_REJECTED` 保持兼容；不修改 A 的 ORG/NOTICE 生产代码。
- 新增定向 MySQL 测试 `audit.test_a01_final_contracts_mysql`（5 项）与 `equipment.test_dissolution_booking_mysql`（5 项），覆盖三种新增取消原因合法契约与错误表兼容性、加入申请失效合法/拒绝表与原审批兼容、真实解散关闭设备与逐台审计、审计单台失败整批回滚、外层解散事务回滚、重复调用幂等及伪造归档事实/时间/角色/跨实验室拒绝。
- 实际执行：在仓库 `.venv` 下运行一次性独立 MySQL 8.0.46/InnoDB runner `..\run_a01_contracts_mysql.py`（测试标签 `audit.test_a01_final_contracts_mysql equipment.test_dissolution_booking_mysql`），**10/10 通过，0.837 秒，0 失败/错误/跳过**；测试库 `authm2test3f537aa66ce043d5` 已确认删除，临时数据目录已清理。未重复已通过的 #44/#46/#48/#49/#50 测试，未运行 M2 全量或 P09；真实 A01 完整 workflow 联合验收由 A 负责。
- 已更新 `docs/interfaces.md` 与 `docs/PLAN.md`。故障解散关闭审计待 A/C 确认提案已记录在接口文档：现有 `FAULT_REPORTED`/`USAGE_ANOMALY_MARKED` 不覆盖 `LAB_CLOSED`，本批未新增未确认白名单，不阻塞上述三项公共能力；B03 #51 保持独立原范围。



## 2026-12-16 M3 公告审计契约独立增量（B，PR #49，A/C P2 整改）

- 基于 `origin/main=5235ad8`（PR #48 已合入）创建 `feature/announcement-audit-contract`，PR [#49](https://github.com/AliceChennnn/lab-safety-management/pull/49) 初始提交 `2218a4e`；本批只交付审计动作注册、白名单校验、版本转换、系统事件同保存点重放校验与定向测试，不开放公告业务写入口，不实现标题/正文持久化或公告 workflow。
- 新增 `audit/announcement_contract.py` 并接入 `audit.services.record_event()`：
  - `ANNOUNCEMENT_PUBLISHED`：手动公告，支持 `PLATFORM_ADMIN` + `PLATFORM`（`lab_id=None`）或当地 `LEADER` + `LAB`（实际 `lab_id`），目标 `ANNOUNCEMENT`，`None -> {source=MANUAL,status=PUBLISHED,revision_no=1}`。
  - `ANNOUNCEMENT_EDITED`：手动公告，支持 `PLATFORM_ADMIN` + `PLATFORM` 或当地 `LEADER` + `LAB`，完整快照由 `revision_no=n` 增至 `n+1`，`source/status` 保持 `MANUAL/PUBLISHED`。
  - `ANNOUNCEMENT_WITHDRAWN`：手动公告，支持 `PLATFORM_ADMIN` + `PLATFORM` 或当地 `LEADER` + `LAB`，`PUBLISHED -> WITHDRAWN` 且撤回不递增版本号。
  - `SYSTEM_ANNOUNCEMENT_CREATED`：`SYSTEM` + `LAB`、无人类 actor，`None -> {source=SYSTEM,status=PUBLISHED,revision_no=1}`。
- P2-01 根因：初版 `_SUCCESS_RULES` 把发布固定为 `PLATFORM_ADMIN/PLATFORM`、把编辑和撤回固定为 `LEADER/LAB`，漏掉 A/B 冻结契约中三个手动动作均支持两种角色/范围组合的要求。整改后按动作维护允许组合集合；仍拒绝 `PLATFORM_ADMIN/LAB`、`LEADER/PLATFORM`、`MEMBER`、`BUSINESS_USER`、`SYSTEM` 执行手动动作；`SYSTEM_ANNOUNCEMENT_CREATED` 仅允许 `SYSTEM/LAB`。
- P2-02 根因：初版系统公告重放只按 `action/result/target_type/target_id` 查已有成功审计即返回，未核对实验室、actor、reason 与前后快照。整改后必须同时满足 `action=SYSTEM_ANNOUNCEMENT_CREATED`、`result=SUCCESS`、`actor_role=SYSTEM`、`actor_id=None`、`scope=LAB`、`lab_id` 与当前可信上下文一致、`target_type=ANNOUNCEMENT`、`target_id` 一致、`reason_code` 空、`before_data=None`、`after_data={source=SYSTEM,status=PUBLISHED,revision_no=1}` 才返回原记录；存在同目标但语义冲突的记录时抛出 `ValueError` 并回滚外层业务保存点，不新增审计。合法跨请求重试不要求相同 `request_id` 或 `occurred_at`；跨请求并发仍由公告 `event_key` 唯一约束、父行锁及 `created` 门控负责，不引入迁移。
- `before_data/after_data` 只允许 `source`、`status`、`revision_no` 三个键；标题、正文、修改原因、事件键及其他自由文本/扩展字段均拒绝。版本必须为非布尔正整数，并校验初始版本、编辑递增和撤回版本不变。系统公告手动编辑/撤回被拒绝。ORG 既有审计动作未修改。
- 初版 10/10（0.288 秒）证据保留为历史记录；P2 整改后使用一次性独立 MySQL 8.0.46/InnoDB 仅运行 `audit.test_announcement_contract` 与 `audit.test_announcement_contract_mysql`：**16/16 通过（离线 7 + MySQL 9），0.693 秒，0 失败/错误/跳过**，测试库和临时实例已清理。覆盖六种手动角色/范围组合真实落库、错误组合、系统公告手动编辑/撤回拒绝、合法同语义重放返回原审计 ID 且不新增记录、跨实验室重放拒绝、快照及其他审计语义冲突拒绝且不新增成功审计、冲突后外层业务事务回滚、非法载荷与审计写入失败回滚。未重复 QUAL 5 项、A 公告业务测试、M2 全量或 P09。Django check 与 `git diff --check` 通过。

## 2026-12-16 M3.C02 维修及恢复开放（C，内部服务 TESTED）

- 基于 `main` `9ade2ccd1e95424c906c355a22f9bceb7c6e6ab6`。维修及恢复内部入口调用 #53 真实设备门禁，只有实际开放才写 #50 一对一恢复记录。调用方使用 #55 审计版公告入口，在同一保存点联验合并公告、分步公告、恢复 ID 绑定及回滚。正式故障业务审计、确认/误报/报废 workflow 与页面另行交付。
- 独立 MySQL 8.0.46/InnoDB 执行 `python manage.py test --noinput --verbosity 2 fault.test_repair_lifecycle_mysql`，**7/7 通过，0.362 秒，0 失败、0 错误、0 跳过**。覆盖合并和分步、跨实验室双连接行锁隔离、误报后恢复、实际使用门禁，以及故障、设备、恢复记录、公告首版和公告审计共同回滚。Django check、迁移一致性和空库迁移 **31/31** 通过，临时库和实例已清理。

## M3.C02 确认、误报、报废及误报接收人（C，内部服务 TESTED）

- 确认、误报和报废状态操作已接入 #53。此前独立 MySQL `fault.test_repair_lifecycle_mysql` **9/9** 通过，0 跳过，0.464 秒，包含真实确认公告、按真实范围取消及无占用报废门禁。
- 在已合入 #36 的 `52414ea` 上，误报接收人选择专项 **2/2** 通过，0 跳过。使用真实首报、使用异常与审计，核对关联使用者、同一首报的实际异常使用者、仍未执行的预约人和错误实验室、设备、事件关联及时段边界。正式 workflow 的 AUDIT/NOTICE 绑定与页面联验按 #59 对齐。
- 2026-12-17，#59 同步 `c0c0b2b`（包含 #56、#63），`python manage.py test --noinput --verbosity 2 fault.test_dismissal_recipients_mysql fault.test_repair_lifecycle_mysql` 在独立 MySQL 8.0.46/InnoDB **11/11 通过，0.556 秒，0 跳过**。Django check、迁移一致性、空库迁移 32/32 通过，测试库已清理。误报接收人查询与内部状态服务作为 #64 的独立前置评审。

## 2026-12-16 M3.C02 故障恢复记录与范围查询（C，首批 TESTED）

- 基于 `main` `5235ad8`，关联 UC-19、BR-FAULT-19～23/26/27、BR-NOTICE-28/29 和 SEC-REQ-23。`FaultBookingRecovery` 按故障一对一保存真实恢复主键、操作者、开放时间和 `with_repair`。`fault.selectors.get_booking_recovery_in_lab` 同时核验实验室、故障和恢复记录，供 A03 使用实际 `recovery_id` 绑定公告。[接口及事件契约](interfaces.md#c02-故障恢复记录与-a03-系统公告)
- macOS arm64、Python 3.13.12、Django 5.2.20、独立 MySQL 8.0.46/InnoDB 上执行 `python manage.py test --noinput --verbosity 2 fault equipment.test_fault_intake_mysql notice.test_c_notifications_mysql`，**39/39** 通过，耗时 3.290 秒，0 失败、0 错误、0 跳过。新增测试验证双连接一对一约束、必填字段及外键保护、已归档历史查询与跨实验室绑定反例。Django check、迁移一致性和空库迁移 **30/30** 通过，测试库及临时实例已清理。
- 真实修复、开放预约、三类系统公告及成功审计的同事务联验归 C02 下一批，M3.C02 保持 IN_PROGRESS。

## 2026-12-16 M3.C02 解散故障关闭（C，A01 前置 TESTED）

- 基于 `main` `95433cc`，关联 BR-ORG-16、BR-FAULT-15/16 和 SEC-REQ-10。`fault.services.close_fault_for_lab_dissolution(*, equipment_id, ctx)` 返回实际 `LAB_CLOSED` 故障 ID 或 `None`。校验本次归档、实际管理员、设备范围、使用门禁和开放标记。保留故障历史及实际占用。
- 独立 MySQL 8.0.46/InnoDB 执行 `python manage.py test --noinput --verbosity 2 fault.test_dissolution_mysql`，**7/7 通过，0.310 秒，0 失败、0 错误、0 跳过**。覆盖两类开放状态、重复、越界、实际占用、标记异常和外层回滚。Django check、迁移一致性和空库迁移 30/30 通过，临时库和实例已清理。
- C 已在 PR #52 确认 `FAULT_CLOSED` 状态快照、`LAB_DISSOLVED` 原因码和写入方。#56 采用 B 的 `cbe59f0` 注册及测试。C 仅在实际关闭时写入成功审计，故障关闭、开放标记删除和审计共用保存点。A01 完整解散流程待联验。[B 的审计注册与测试](https://github.com/AliceChennnn/lab-safety-management/commit/cbe59f0465503c4cb3854bde325f994fb8a347d4)
- C 的历史验收使用审计注册候选 `4f996f8`。初版在独立 MySQL 运行 `python manage.py test --noinput --verbosity 2 audit.test_fault_closure_contract_mysql fault.test_dissolution_mysql`，**11/11 通过，0.363 秒**。同步主线 `52414ea` 后在 #56 `0927bd9` 追加 `workflows.test_fault_mysql`，**18/18 通过，0.706 秒**，覆盖审计、解散关闭和 C08 首报。两次均零失败、零错误、零跳过。
- B 在 `cbe59f0` 上运行 `python manage.py test audit.test_fault_closed_contract audit.test_fault_closed_mysql`，**6/6 通过（3 项离线、3 项 MySQL），0.202 秒，零失败、零错误、零跳过**。
- 接入 B 的确切注册后，C 在 macOS arm64、Python 3.13.12、Django 5.2.20、独立 MySQL 8.0.46/InnoDB 执行 `python manage.py test --noinput --verbosity 2 fault.test_dissolution_mysql`，**8/8 通过，0.290 秒，零失败、零错误、零跳过**。第二项故障关闭审计触发实库约束时，实验室归档、设备停约、两项故障和开放标记、成功审计整批回滚。Django check、迁移一致性和首次空库迁移 32/32 通过，测试库和临时实例已清理。

## 2026-12-16 M3.B02 PR #48 P2 审批成员关系区间整改（B，待 C 复审）

- 基线为 PR #48 HEAD `2d91815ba68b837522a6358e46e672a430cec483`。C 独立 MySQL 复验 49/49 通过、5.685 秒、0 跳过，并确认 Django check、迁移一致性和空库迁移 29/29；本批未重复这些全量检查。
- P2 根因：`equipment.services._review_creation()` 只通过 `require_lab_leader()` 检查申请人“当前”是否为负责人。成员退出后旧 `LabMembership` 以 `ENDED`/`active_marker=None` 保留，重新加入并获任负责人会建立新的 `joined_at` 区间；旧 PENDING 创建申请没有成员关系外键，仅按当前用户和实验室无法识别它属于上一段成员关系，因此可能在重新获任后被批准。
- 修复不引入迁移：复用 `EquipmentPolicyRequest.created_at` 与当前 `LabMembership.joined_at`（及可能的 `ended_at`）做区间校验。批准和驳回共享 `_review_creation()`，当前负责人身份失效或申请创建时间不属于当前成员关系区间时，统一走既有 `_invalidate()` 转为 `INVALIDATED`，不创建设备/类别、不写驳回理由或审批人；后续 workflow 按实际状态只组合一次 `EQUIPMENT_POLICY_INVALIDATED` 审计和通知。终态记录仍由前置状态检查拒绝，不被修改。
- 新增 4 个真实 MySQL workflow 回归：批准/驳回两个入口均把退出重入前遗留单失效；当前成员关系内新单可正常批准；历史终态单不被覆盖；失效审计或通知失败时 PENDING 状态及目标创建整体回滚。另运行 4 个既有创建审批/驳回/策略失效/权限恢复用例和 5 个 workflow 审批、通知、目标绑定及回滚用例。
- 一次性 MySQL 8.0.46/InnoDB 定向命令共 **13/13 通过，14.454 秒，0 失败、0 错误、0 跳过**，测试库和临时实例自动清理。未运行 PR #48 已通过的全部 49 项、M2 全量或 P09。
- 三个已确认的 `equipment.lifecycle` 失权入口、免职/解散审计顺序、同保存点要求及 A01 真实 workflow 联合验收边界均未改变。

## 2026-12-16 M3.A03 账号通知（A，子项 TESTED）

- `feature/account-notice`，UC-02/21、BR-AUTH-08/09/11、BR-NOTICE-11/24/26/27、SEC-REQ-04/06/15/21/24。按 B01 `40376fc` 补齐首次投递的成功审计、动作、精确快照及状态绑定，解除 12-15 的契约阻塞。接口见 §6。
- 离线 `python -B manage.py test notice.tests notice.test_page_urls workflows.test_notice` 43/43 通过，`python -B manage.py check` 通过。DiscoverRunner 发现 `notice.test_account_notifications_mysql` 5 项。测试直接写入 AuditLog，调用 NOTICE 验证两类账号各两轮投递、历史、错误快照、接收人及回滚。
- 据成员反馈，真实 MySQL 定向验收（`notice.test_account_notifications_mysql`、`notice.test_notifications_mysql`）27/27 通过，耗时 10.109 秒，测试库正常销毁。B01 工作流联调及全量测试仍待执行。
- P2 修复后，账号通知在空批次返回前校验接收人和上下文键。修复前复现 4 个失败子例，修复后 `python -B manage.py test notice.tests` 19/19 通过，覆盖两个账号事件拒绝空批次及其他 35 个事件保持原行为。上述 10.109 秒为修复前结果。据成员反馈，整改后同范围真实 MySQL 定向复验 27/27 通过，耗时 9.835 秒。

## 2026-12-15 M2.P07 对接 C07/C08/C09 的通知绑定（A，TESTED，分阶段验收）

`feature/c-notice-events` 基于 `origin/main` 的 `3a41d37`（含 #34、#35、#38）。关联 BR-RES-21、BR-FAULT-03/05、BR-USAGE-18、BR-NOTICE-11/21/23～27，UC-13/14/15/16/18，SEC-REQ-07/15/21/24。

- `notice/services.py` 按接口 §6 校验五种预约事件、疑似故障及两种使用异常通知。区分异常主键与使用记录目标，保留历史回执及新增接收人校验。修正 §6 EQUIP 键的限定措辞和预约过期示例。
- 只读核对 #36 `7bc359e` 的 reservation、usage、fault、c_context 四个 workflow，未发现本批调用冲突。被动取消兼容 LEADER_CANCELLED、LEAVE_APPROVED。未引入 #36 代码，M3 事件和页面目标链接未扩展。
- 新增 `notice/test_c_notifications_mysql.py` 11 项，覆盖范围、状态、接收人、键与目标错配、异常 ID 混淆、失权、重放和混合批次。`notice/test_notifications_mysql.py` 保留原 22 项，用真实预约、故障和多负责人验证写入与回滚，通用语义冲突使用请假事件。`notice/tests.py` 更新键样例并补空批次反例。

### IMPLEMENTED 阶段的离线验证

进程内离线占位配置下执行 `python -B manage.py test notice.tests`，16/16 通过（0.054 秒），系统检查无问题。四个 Python 文件通过 `compile()`，离线生成三类 ORM 查询，未连接数据库。五个模块共发现 63 项。测试环境需人工输入 MySQL 密码，当时未执行 47 项 MySQL 用例，未跑全量。

### TESTED 阶段的真实 MySQL 联合回归

A 随后在本地执行 NOTICE 联合回归，63/63 通过（16 项普通测试、47 项真实 MySQL 测试），耗时 18.347 秒，失败、错误、跳过均为 0。Django 系统检查正常，测试库正常创建并销毁。

本次验收仅覆盖 NOTICE 写服务及事件绑定。#36 正式 workflow 联合验收待共同基线后由 C 执行，C13 仍待验收。

以下保留实现阶段提供的联合回归参考命令（使用 --keepdb 保留测试库）。

```powershell
& ..\lab-safety-management\.venv\Scripts\python.exe -B manage.py test notice.test_c_notifications_mysql notice.test_notifications_mysql notice.test_equipment_notifications_mysql notice.test_qualification_notifications_mysql notice.tests --keepdb
```

## 2026-12-15 M2.P07 配套 B11 QUAL 通知绑定（A，TESTED，分阶段验收）

基于 `origin/main` 的 `a664df8`（PR #33），分支 `feature/qualification-notice-events`。关联 BR-QUAL-01/02、BR-NOTICE-11/24/26/27、UC-11、SEC-REQ-07/08/21/24。

- `notice/services.py` 按接口 §6 校验四事件稳定键、目标、状态、成员与类别归属及新增接收人。沿用现有幂等和历史重放机制，B11 workflow、文案、模型和迁移保持原样。
- 新增 `notice/test_qualification_notifications_mysql.py`，覆盖申请人兼负责人、结果接收人、错误目标与状态、跨实验室、成员关系错配、重新加入、键不符、混合批次与历史重放。`notice/test_notifications_mysql.py` 的授予用例改用真实资格和 B11 稳定键。
- 三个 Python 文件通过 `compile()` 语法检查。最初在工具环境执行以下命令时，Django 加载设置时因缺少 `DJANGO_SECRET_KEY` 中止，未连接 MySQL，未执行测试。随后由 A 在本地执行，结果见下文。未跑全量回归。

```powershell
& ..\lab-safety-management\.venv\Scripts\python.exe -B manage.py test notice.test_qualification_notifications_mysql notice.test_notifications_mysql notice.test_equipment_notifications_mysql notice.tests workflows.test_qualification_mysql --keepdb
```

### 分阶段验收证据

- 首轮由 A 本地执行上述 MySQL 联合回归，79 项，94.523 秒，`FAILED (errors=4)`。四个错误均来自 `notice.tests.NotificationContractTests.test_all_templates_use_bounded_fixed_plain_text_and_no_data` 的 QUAL 子测试，其余测试未报告失败。事件键映射遗漏四项，回退到 `reservation:3:1:expired`，触发 `notice/services.py:113` 的键与目标不匹配校验。
- 修复仅调整 `notice/tests.py` 的测试参数，补齐与 `target_id=3` 一致的四个 B11 稳定键，保留全部断言。生产代码和 MySQL 测试均未修改。
- 第二轮在共享虚拟环境使用进程级离线占位配置执行 `python -B manage.py test notice.tests -v 2`，15/15 通过（0.078 秒），系统检查无问题，跳过数据库初始化。

依据以上两轮证据，本批 QUAL 通知绑定标记为 TESTED（分阶段验收），待 PR 评审。修复后未重新执行完整的 79 项联合回归。

## 2026-12-15 M2.B11 QUAL 首次取得 workflow · B04/P04 QUAL 审计子批（B，TESTED）

基线 `origin/main` = `1c7b63f`，分支 `feature/qualification-workflows`。PR #30（`feature/audit-org-leave-events`，CONFLICTING）与 PR #31（`feature/equipment-pages`，B08，CLEAN）均未合入，故 B08 页面改动不进入本分支；本分支只含 QUAL 首次取得相关文件，无页面、无迁移。

**公共依赖核对**：`qualification.services` 四个内部服务齐全并复用；`qualification.selectors`、`audit.services`、`notice.events`/`notice.services`、`common.transactions`、`accounts.permissions`、`org.permissions`/`selectors` 按现状复用。NOTICE 的 `QUALIFICATION_SUBMITTED/APPROVED/REJECTED/GRANTED` 四类事件已存在，事件键格式 `name:id:version:action` 与历史重放契约直接沿用，未重复定义。**AUDIT 侧四个 QUAL 动作原先不存在**，本次补齐（见下）。B07 的 workflow 骨架、公共锁序、保存点与失败处理方式按 QUAL 业务条件改判后复用，未机械照搬：申请入口允许有效 `MEMBER`，提交通知不做申请人排除，直接授予按人工授权处理而非 B07 的“排除申请人”口径。

**实现**：

- `audit/services.py`：新增 `Action.QUALIFICATION_SUBMITTED/APPROVED/REJECTED/GRANTED`，接入 QUAL 字段与快照校验分支。
- `audit/qualification_contract.py`（新）：白名单。目标分别为 `QUALIFICATION_REQUEST`/`QUALIFICATION`；成功快照只允许 `{"status": ...}`（批准另带 `qualification_id`）；提交接受 `MEMBER`/`LEADER`，审批与授予仅 `LEADER`；拒绝与已确认失败限定 `PLATFORM`、无客户端目标。
- `workflows/qualification.py`（新）：`submit_qualification_request`/`approve_qualification_request`/`reject_qualification_request`/`grant_qualification`。锁序 `SystemWriteLock` → 计划内 `User`（升序，提交含全部应通知负责人）→ Session → Lab → 成员关系 → 申请单 → 类别；锁后采样并重验 Session、账号类型、当前成员关系与负责人身份；业务变更、成功审计、必要通知、合法 Session 续期同一保存点；受理后不追加 `User` 锁，接收人必须在锁计划内。批准只写一个成功事件（不再重复 `QUALIFICATION_GRANTED`）。
- `docs/interfaces.md`：补 §5“QUAL 首次取得 workflow（B11）”与 §8“QUAL 首次取得审计（B04/P04、B11）”。
- 未改 `notice/*`，未新增迁移（`makemigrations --check` 无变化）。

**测试（独立 MySQL 8.0.46 / InnoDB，临时实例，未触碰开发库）**：

| 运行 | 范围 | 结果 |
| --- | --- | --- |
| QUAL 专项 | `audit.test_qualification_contract` + `workflows.test_qualification_mysql`（28 真实 workflow + 5 契约） | 33/33 通过，87.2s |
| 相邻回归 | `audit`、`qualification`、`workflows.test_equipment_mysql`、`workflows.test_notice_mysql` | 94/94 通过，76.7s |
| 轻量单测 | `common.test_context`、`audit.tests`、`org.test_permissions`、`accounts.test_inputs` | 48/48 通过，0.05s（不访问数据库） |
| 合并 main 后复验 | 合入 `e47606c`（PR #31 B08 页面）无冲突；`audit`、`qualification`、`workflows.test_qualification_mysql`、`workflows.test_equipment_mysql` | 111/111 通过，87.3s |

覆盖场景：正常申请/批准/驳回/直接授予；单负责人例外（正式与有效负责人数分别判定，含“正式 2 人但有效 1 人”仍拒绝自授）；待审申请强制人工交叉审批；普通成员越权、跨实验室、伪造受益关系/类别/角色/审批结论；培训版本变化、期限无效（含永久与临时、日期类型）、重复取得；旧成员关系与重新加入后的历史申请；并发审批（双连接仅一授予）；Session 撤权与等锁期间负责人降级；成功审计写入失败、必要通知写入失败的整体回滚（含 Session 续期回滚）；通知接收人集合与真实对象绑定；重复通知/事件键冲突/历史重放保留已读；`CommitOutcomeUnknown` 与 `PostCommitError` 不重放不补写；审计白名单不含培训证明确认、培训人、培训日期、驳回理由与期限。

**遗留与联调**：

- NOTICE 未对 QUAL 目标做服务端绑定校验（ORG/EQUIP 有），本轮由 workflow 在锁内复核申请单/资格与受益人，未改 `notice/*`；建议 A 在 QUAL 目标上补同类校验，随后可去掉 workflow 侧的冗余复核。
- B12 页面、M3 撤销/重新授予/续期/到期物化/策略失效与跨模块联动不在本批。
- 与 PR #30/#31 在 `docs/PLAN.md`、`docs/PROGRESS.md` 上预计文本冲突，按先合者为准的顺序处理。
- 本批未新增迁移，未改配置、未改页面。

## 2026-12-14 M3.A01 整改前记录 · 第一阶段（A，IN_PROGRESS）

- 独立分支 `feature/org-governance`，基于 `origin/main fc05de5`。关联 UC-04/05/07、BR-ORG-05～12/14/18、BR-AUTH-06/07/09～12、SEC-REQ-04～07/10/15/17/20/21/24。未完成整体安全验收。
- `org/governance.py` 使用调用方公共事务与保存点，按序锁账号、Session、实验室与成员关系，锁后重验。ADMIN 仅对有效 BUSINESS 成员变更角色，复用正式及有效负责人计数，正常免职后无有效负责人则回滚。交接复用先任命再免职，允许在紧急禁用后从已有有效成员中任命。普通成员本人退出或被当地负责人移除前按具体 membership_id 查询实际占用。保留原记录，终止原因暂用 LEFT、REMOVED。
- `org/governance_queries.py` 提供 ADMIN 可任免目标、负责人当地有效成员名单、本人当前关系和已结束关系摘要。历史暂仅返回关系 ID、实验室 ID、加入及结束时间，不读取当前实验室信息。负责人直接退出、禁用目标的免职或移除暂不开放，交接是否需单事务、历史字段及终止原因码待确认。
- 内部转换未开放 HTTP。完整 workflow 仍需 B 的待审策略及资格失效、ORG 审计，C 的未执行预约取消和独立到期，A02 未完成请假终止、待办处理及 NOTICE 通知。解散后续另需故障关闭及设备状态协调。跨步骤由协调层预锁相关账号全集并保证联动原子性。
- 共享虚拟环境离线执行 `python manage.py test org.test_governance org.tests org.test_permissions org.test_approvals org.test_lab_creation_services org.test_lab_join_services org.test_page_forms org.test_page_urls org.test_join_pages workflows.test_org workflows.test_org_context -v 1`，112/112 通过（0.479 秒，含 org/test_governance.py 新增 6 项），System Check 通过。`org/test_governance_mysql.py` 新增 12 项。A 在 F:\Projects\lab-safety-governance（feature/org-governance）完成合并定向验收。原计划命令为 `python manage.py test org workflows.test_org workflows.test_org_context workflows.test_org_mysql workflows.test_org_context_mysql -v 2`，整改前真实 MySQL 258/258 通过（133.773 秒，失败、错误、跳过均为 0），测试数据库正常销毁。第一阶段核心服务 TESTED，M3.A01 整体 IN_PROGRESS。未执行全项目回归或正式迁移。

## 2026-12-14 M3.A01 集中整改（IN_PROGRESS）

- 上节为整改前 TESTED 证据，历史暂行口径以本节及 interfaces.md 为准。O01～O10 已落实，免职与移除允许禁用 BUSINESS 目标，免职后仍须保留有效负责人。操作者仍重验账号和 Session。历史新增保留的实验室名称和结束原因，禁用目标恢复后原关系不复活。O11/O12 留解散流程。
- 共享虚拟环境、离线占位配置执行 `python manage.py test org.test_governance org.test_permissions -v 1`，14/14，补充名单回归后单跑 org.test_governance 7/7（最终 7 项治理、8 项公共权限），Django System Check 通过。整改后 13 项 MySQL 服务测试已导入发现，未运行。A 独占测试库时执行 `python manage.py test org.test_governance_mysql org.test_permissions_mysql -v 2`。未执行全量、开发库迁移或外部业务接入。


- A 已执行上述整改后真实 MySQL 定向验收，26/27，7.892 秒，1 ERROR。测试库创建、迁移及销毁正常。该次验收未全部通过，M3.A01 整体 IN_PROGRESS。原始错误保留。失败用例 `org.test_governance_mysql.GovernanceMySQLTests.test_wrong_actor_scope_disabled_and_invalid_admin_membership` 在恢复账号后构造新 Session 时仍读取旧实例版本 1，数据库版本已为 10，触发 AuthRequired。仅在原 Session 拒绝断言后、新 Session 创建前刷新 self.member，保留全部断言和生产校验。
- 修复后运行 `python manage.py test org.test_governance accounts.test_authentication.SessionPolicyTests -v 1`，11/11 通过，0.020 秒，系统检查通过。
- A 随后执行真实 MySQL 单项复验 `python manage.py test org.test_governance_mysql.GovernanceMySQLTests.test_wrong_actor_scope_disabled_and_invalid_admin_membership -v 2`，1/1 通过，0.336 秒，零失败、零错误、零跳过，测试数据库正常销毁。第一阶段核心服务 TESTED，M3.A01 整体保持 IN_PROGRESS。

## 2026-12-14 M3.A02 整改前记录 · 第一阶段（A，IN_PROGRESS）

- 基于 `origin/main fc05de5`，分支 `feature/leave-services`。UC-22/23，BR-LEAVE-01～15、24～29、35～39，SEC-REQ-03～05/07/08/10/11/15/17/20/21/24 为关联范围，未完成整体安全验收。M2.P09 状态不变。
- `leave/services.py` 复用 A3、A5、公共事务和 Session 重验，提供人工待审提交、驳回、撤回、提前结束与显式 ID 的 SYSTEM 到期。新申请暂要求开始严格晚于锁后时间且另有有效审批人，边界及无审批人处理待确认。单负责人免审、人工批准、HTTP、审计和通知未接入。
- `leave/_candidates.py` 隔离本人取消、账号禁用取消待审、成员退出/移除及实验室解散终止候选。拟在触发方同事务写入禁用、结束关系或归档事实后调用，调用方负责完整锁集、身份和授权。生效前截止取原开始，实际处理时刻另记；生效后截止取实际处理时刻。原因码、字段及触发顺序待 A/B/C 评审。SYSTEM 到期由调用方在人工保存点外独立处理，业务拒绝与外层提交结果分开判断。
- 使用共享虚拟环境和离线占位配置执行 `python manage.py test leave.tests leave.test_services -v 1`，19 项通过，未连接数据库。`leave/test_services_mysql.py` 新增 11 项，模块导入成功。A 在本工作树执行 `python manage.py test leave -v 2`，真实 MySQL 49/49 通过（7.783 秒，失败、错误、跳过均为 0）。原 A5 MySQL 19 项、原模型与输入 13 项、新服务规则 6 项、新 MySQL 服务 11 项。test_lab_safety_dev 创建、迁移、销毁正常，Django System Check 通过。第一阶段内部服务 TESTED，候选语义待确认，整体 IN_PROGRESS。全项目回归留待完整 A02 集成。

## 2026-12-14 M3.A02 集中整改（IN_PROGRESS）

- 上节为整改前 TESTED 证据，历史暂行口径以本节及 interfaces.md 为准。L01～L08 已落实。原 _candidates 整理为 leave.lifecycle。本人有限历史独立授权。被动写入前先处理自然到期，返回分开的 due_ids 与 changed_ids。原因码待 B 白名单，真实批准及免审未接入。
- 共享虚拟环境、离线占位配置执行 `python manage.py test leave.test_services -v 1`，7/7，Django System Check 通过。当时仅完成 14 项 MySQL 服务测试的导入发现，未执行全量或开发库迁移。
- A 随后执行 `python manage.py test leave.test_services_mysql -v 2`，整改后真实 MySQL 定向验收 14/14，4.145 秒。测试库创建、迁移及销毁正常。核心服务整改后定向验收 TESTED，M3.A02 整体 IN_PROGRESS。覆盖请假服务、到期优先、被动撤权及本人历史。人工批准、免审和完整联动仍待 B/C 接口。

## 2026-12-14 M3.A02 · PR #25 独立评审整改（IN_PROGRESS）

- 上述 49/49 和 14/14 为评审整改前的独立验收证据。评审 HEAD 为 `20735d8fabfeaa7d07e57c981462b5ba2cd19145`，结论 REQUEST_CHANGES，P0/P1/P2/P3 为 0/0/1/2。
- P2-01（UC-22/23、BR-LEAVE-09～13、SEC-REQ-04/05/07）：预读只规划账号锁，锁后先重验 Session、账号与当地功能权限，再判断对象及归属。保留交叉审批。新增拒绝一致性和无写入断言。
- P3-01：新增同一外层事务内先处理 SYSTEM 到期、再在用户保存点实际撤回并因重复撤回回滚的 MySQL 用例，核对提交回执和重新读取的两条记录。
- P3-02：在 interfaces.md 补充内部撤权 AccessDenied 专用约定，普通对象授权规则不变。
- 本轮离线执行 `python manage.py test leave.test_services -v 1`，7/7 通过，`python manage.py check` 无问题。当时已导入发现 16 项 MySQL 服务测试，未执行全量回归。
- A 随后执行 `python manage.py test leave.test_services_mysql -v 2`，PR #25 评审整改后真实 MySQL 定向验收 16/16 通过，5.551 秒，零失败、零错误、零跳过。测试数据库正常创建、迁移及销毁。新增的人工操作授权拒绝一致性和用户保存点回滚保留 SYSTEM 到期事实两项测试均通过。评审整改已验收，待增量复核。M3.A02 整体仍为 IN_PROGRESS。

## 1. 里程碑（相对排期）

| 阶段 | 时间 | 验收目标 | 当前状态 |
| --- | --- | --- | --- |
| M1 | 第1–4天 | 需求、设计、接口、骨架及公共基础能力 | 骨架 PR #5、公共 MySQL 测试基础 PR #6 已 MERGED；正式需求设计及接口整体评审仍待办，不将工程完成等同于全部门槛完成。 |
| M2 | 第5–10天 | 注册登录、创建/加入实验室、分类与设备、资格、预约、开始/结束及安全通知审计闭环 | IN_PROGRESS；ORG/NOTICE/LEAVE 基础已合并，ORG 内部服务在独立分支验收，真实 workflow 与全组集成未完成。 |
| M3 | 第11–16天 | 完成10个 MVP 模块及复杂安全联动；原计划第16天功能冻结 | M3.A01 TESTED（集中 MySQL 344/344）；A03 公告内部服务 IN_PROGRESS；其他本地增量待同步，尚无全组退出验收。 |
| M4 | 第17–21天 | 全量回归、安全测试、跨平台、部署及最终交付 | TODO；正式课程材料与汇报由成员独立完成。 |

沿用章程相对排期；正式截止日期及日历安排待全组确认。进入条件、交付物和退出门槛见 [PLAN 第 2 节](PLAN.md#2-里程碑与验收门槛)。

## 2. M1 任务清单

| 编号 | 任务 | 主责/协作 | 状态 |
| --- | --- | --- | --- |
| M1.1 | 项目章程 | A；B/C 核对 | 已入库，待核对与评审 |
| M1.2 | SRS v1.0 | A；B/C 核对 | 已入库，待同步需求变更 |
| M1.3 | 业务规则 v1.2-MVP | A；B/C 核对 | 已入库，待修订及评审 |
| M1.4 | 普通用例图 | A | 5张 SVG 已入库，待核对新规则 |
| M1.5 | 滥用用例图 | A | 4张 SVG 已入库，待核对新规则 |
| M1.6 | 核心活动图 | A | 3张 SVG 已入库，待核对新规则 |
| M1.7 | SDD、数据字典 | A 牵头，B/C 参与 | D01–D75 及一致性修正经组长讨论确认；内部设计评审稿及源图已整理，待全组评审 |
| M1.8 | STRIDE 威胁建模 | A 牵头，B/C 参与 | D76–D82 讨论确认；内部 DFD 源与威胁工作稿已整理，待评审 |
| M1.9 | 公共接口约定 | A/B/C | D83–D92 讨论确认；候选接口文件已整理，待全组评审 |
| M1.10 | AGENTS.md 与基线同步 | A/B/C | 基础版已入库；工程约定候选更新待评审，需求候选稿已修订，待全组评审 |
| M1.11 | Git 仓库与项目骨架 | A/B/C | `MERGED`。Django 骨架、自定义 `User`、初始迁移、公共前端模板和接入指南随 PR #5 合入 `main`。 |
| M1.12 | 公共基础实现与验收 | A/B/C | `TESTED`、`REVIEWED`、`MERGED`。A 和 C 验证首次迁移及完整回归，B 独立验证普通测试并批准修复。 |
| M1.14 | 工程进度与验收证据收尾 | A/B/C | `IMPLEMENTED`。已归档 Windows、macOS arm64 和 PR #5 的最终验收及评审证据。 |

上述编号为组内任务管理编号；分工和验收范围以章程及全组决议为准。

## 3. 仓库状态

截至 2026-12-12，PR #12 分支 `docs/development-plan` 的 HEAD 为 `3f8eb53`，本次同步的 `origin/main` 为 `11ff53c`。M2 仍为 IN_PROGRESS。以下为当时的状态，A6/A7 最新分支验收见文末，各分支验收仅对应各自快照，不相加为集成结果。

- MERGED：PR #10 EQUIP 基础（`9d4e864`）、PR #11 有效负责人查询、PR #13 共享事务机制及 PR #8 AUTH/AUDIT 基础（最终 HEAD `a212e01`）。
- PR #8 最终验收 333/333 通过，55.684 秒（215 项普通、118 项真实 MySQL）。Bandit 扫描 6787 行，H0/M0/L11，无新增告警；八项评审问题全部关闭。
- PR #15（HEAD `4db3d89`）已 Ready for review，未合并。分支验收 255/255；C04–C06 首批内部服务本地验收 276/276，尚无独立提交。详见 [C 线基础验收](#c-线基础验收)。

### 早期仓库核对快照（保留当时状态，不代表当前进度）

2026-12-12 在 `F:\Projects\lab-safety-plan` 核对：分支 `docs/development-plan`，开始时工作区干净，HEAD 与本地 `origin/main` 均为 `1104fd5`。GitHub 连接器实时读取远程 main 也为 `1104fd5f10ce557e359b755273ddb0b9850b8901`。未 fetch、切换分支或改其他 worktree；本地 PR #8 跟踪 ref 仍为旧提交，以下最新 HEAD 以远程 PR 为准。

| 证据 / 来源 | 当前事实与范围 |
| --- | --- |
| [PR #1](https://github.com/AliceChennnn/lab-safety-management/pull/1)、[PR #2](https://github.com/AliceChennnn/lab-safety-management/pull/2) | 冻结需求基线与候选设计分别入库，合并提交 `ba5ca30`、`4c67492`；不代表 v1.3 全组冻结。 |
| [PR #5](https://github.com/AliceChennnn/lab-safety-management/pull/5)、[PR #6](https://github.com/AliceChennnn/lab-safety-management/pull/6) | M1 骨架 `25fdee3`、A0 公共 MySQL 测试基础 `a7538b2` 已合并；User 与初始迁移经 PR #4 汇入骨架。历史验收见第 7、9 节。 |
| [PR #7](https://github.com/AliceChennnn/lab-safety-management/pull/7) | A1～A3 已 MERGED，`fc42183`，B/C 均 APPROVED。原“待联合 PR 评审/合并”仅保留为下文历史时点记录。 |
| [PR #9](https://github.com/AliceChennnn/lab-safety-management/pull/9) | A4/A5 已 MERGED，`1104fd5`，B/C 均 APPROVED。A 基线全量 203/203（120 普通 + 83 真实 MySQL），27.670 秒；C 对 `fd7bc28` 在 macOS 独立复验 203/203，5.053 秒、21/21 迁移成功。B/C 批准基础契约并提出有效负责人 User ID 查询需求。 |
| `feature/org-workflows` 的 Git 提交及分支 PROGRESS | 已推送 HEAD `77f4724`，包含 A6.1 `1743055`、A7.1 `77f4724`，未合 main。分支记录 A 的全量 263/263（138 普通 + 125 真实 MySQL），40.220 秒；A7.1 MySQL 专项 23/23，7.088 秒。内部服务技术验收及独立 AI 评审完成；A6.2/A7.2 未完成，不代表完整 UC。 |
| [PR #11](https://github.com/AliceChennnn/lab-safety-management/pull/11)、`e090bde:docs/PROGRESS.md` | 新增有效负责人查询，分支 `feature/org-leader-recipients`，HEAD `e090bde`，OPEN / TESTED，未合 main。A 全量 214/214（125 普通 + 89 真实 MySQL），31.949 秒；独立 AI 评审及 P3 文档整改完成。查询时尚无人工 Review，待 B/C 评审。 |
| [PR #8](https://github.com/AliceChennnn/lab-safety-management/pull/8)、[最新整改提交](https://github.com/AliceChennnn/lab-safety-management/commit/dab6390fb9d801f291b37039cf8263c8aa5f3864) | AUTH/AUDIT 基础 OPEN，远程 HEAD 已从 `b7f6cf7` 更新为 `dab6390f`。A 原评审为 2 P1、2 P2、1 P3，意见已同步 B。新提交已有公开 Session 锁/续期、改密旁路及失败认证审计等整改；尚无最新 HEAD 人工复核和实库验收记录。P1 公共事务结果机制仍待 A/B 协调，不沿用旧 HEAD 的测试结论为新提交背书。 |
| [PR #10](https://github.com/AliceChennnn/lab-safety-management/pull/10) | 2026-12-12 再核对：仍 OPEN、未合并，HEAD 0e2ab14。A 在[整改复核](https://github.com/AliceChennnn/lab-safety-management/pull/10#pullrequestreview-6311014220)确认原 1 P2/2 P3 关闭并 APPROVED；Windows 全量 157/157（103 普通 + 54 真实 MySQL），20.657 秒，EQUIP 专项 12/12、3.976 秒，20/20 迁移成功。引用 A 评审记录，本轮未重跑；旧 f55e455 证据不混用。类别独立查询与设备写服务仍属后续交付。 |
| 当前 main 的文件及 C 的进度边界 | QUAL、RES、USAGE、FAULT 仍仅 App 骨架，workflows 仅初始化文件；C 本地 RES/USAGE/FAULT 实际开发进度未同步，不能写为“尚未开发”。 |

上述 PR 状态、HEAD 和人工评审由本次 GitHub 只读查询核对；本地提交关系由 `git log --all`、`git branch -avv`、`git show <ref>:<path>` 核对。203、263、214 属于不同分支/快照，**不可相加为全仓集成结果**。本次整理未运行业务测试、数据库迁移或静态扫描，测试数字均引用明确来源。

仍待全组正式评审候选需求/设计、确认实际排期及公共接口交付责任，并由各成员独立核对课程交付材料。

## 4. 设计基线同步待办

- [ ] v1.3-MVP 候选需求与 SRS 待全组评审。基准提交 5088cf4 包含 22 对 PlantUML 与 SVG，上一轮 5 张修订图均有对应 SVG。
- [ ] SDD、23 个模型的数据字典与 8 张设计图待成员评审，代码映射待实现后核对。
- [ ] 总体及详细 DFD 已本地渲染，20条 STRIDE 工作稿已整理；六类覆盖，评级核对与评审待完成。
- [ ] 确认公共接口、事务责任、异常、事件去重及精确类型。
- [ ] 评审 AGENTS.md 工程约定候选更新。
- [x] 本地完成 FDR-01～07 定向修订，覆盖预约事务、拒绝审计、提交结果未知、锁后取时、故障首报协作、UC-15 后置条件及图件引用。三张预约活动图和两张时序图用已有 PlantUML JAR / Smetana 在临时目录重新渲染，经 XML、显示文字和内嵌源检查后更新对应 SVG。
- [ ] A/B/C 核对图文、事务与模块接口。业务功能、安全及业务并发场景待对应模块实现后验证，场景见[验证计划](threat-model.md)。

重点核对：独立管理账号、最后有效管理员保护、动态 Session 校验、统一锁顺序、到期事件与失败事务边界、可空唯一标记、资格重新授予、继续使用授权不可恢复、设备重新开放及故障联动。

## 5. 开发环境与初始化状态

### Windows（A）

| 检查项 | 已取得结果 |
| --- | --- |
| 本地工作目录 | F:\Projects\lab-safety-management |
| 独立虚拟环境 | 已使用项目内 `.venv` |
| Python | 3.13.1 |
| Django / mysqlclient / Bandit | 5.2.20 / 2.3.2 / 1.9.4（pip freeze） |
| MySQL 服务端 | 8.0.46 |
| 存储引擎与字符集 | InnoDB、`utf8mb4` |
| 项目连接隔离级别 | `READ COMMITTED` |
| 开发数据库 | `lab_safety_dev`，已配置独立开发库与专用账号 |
| 测试数据库 | `test_lab_safety_dev`，M1 验收自动创建和销毁成功 |

环境和数据库结果来自 2026-12-11 的 Windows 验收，检查结果见[第 7 节](#7-m1-骨架验收证据)。

### 华为云 Ubuntu

| 检查项 | 已取得结果 |
| --- | --- |
| 系统 | Ubuntu 22.04.5 LTS，x86_64 |
| 资源 | 1核、1.7 GiB 内存、40 GB 系统盘；检查时约33 GB剩余，无 Swap |
| 系统 Python | 3.10.12；拟另装3.13，不替换系统解释器 |
| MySQL / Nginx | 客户端8.0.46 / Nginx 1.18.0，服务均 active |
| 监听情况 | 22、80；MySQL 3306/33060 仅监听回环地址；未见443 |
| uWSGI | 全局命令未找到；已有 Lab4 应用服务和虚拟环境状态待核实 |

仅进行了只读检查；未安装软件、修改服务配置、操作数据库或部署大作业。资源是否满足负载目标待实际测试。

### macOS 与统一依赖

- [x] C 在 macOS arm64、Python 3.13.12、MySQL 8.0.46 上完成项目依赖接入、独立库连接、首次迁移和全量测试，开发库与测试库隔离正常。[C 的验收记录](#7-m1-骨架验收证据)
- [ ] 核对 B 的开发环境兼容性，以及其他目标平台的依赖清单和数据库配置。

## 6. 模块状态与当前任务汇总

| 主责 / 模块 | 已有证据支持的阶段 | 当前工作与边界 |
| --- | --- | --- |
| A / ORG、common | A0～A3、P01、P02 MERGED，A6.1、A6.2、A7.1、A7.2 TESTED，A6/A7 汇总 IN_PROGRESS，A8 TESTED，A9 TESTED（独立静态评审 APPROVE，待人工评审及合并） | PR #19 全量 476/476 通过，按 A 交接已完成最终独立复核，已合并。A8 前三批 ORG 页面 TESTED，L3 全量 538/538 通过，PR #21 R01～R03 整改专项验收通过，已通过最终独立代码复核并封版。第四批 NOTICE 查询及标已读 TESTED，L1 50/50、真实 MySQL 54/54 通过，局部复核无阻断项；第五批功能 TESTED（普通 103/103，A 反馈真实 MySQL 49/49，浏览器 12 通过、2 跳过）。第六批普通定向 171/171，A 样式复看 3/3。真实 MySQL 集中验收 53/54，修正测试观察器后单项复验 1/1。PR #21 已合并，合并提交生成前的集成工作区全量 678/678 通过，`5874cb2` 固化结果，`b810ed0` 仅更新文档。PR #24 已合入 main（`a85f5e2`）。页面 MySQL 25/25 通过，人工检查 24+7 项已完成。角标显示问题已修复并用本地 Edge 验证，原浏览器环境待复看。 |
| A / NOTICE、LEAVE | A4/A5 MERGED，PR #9 B/C 批准，当时 main 基线 203/203 | 真实业务调用、通知页面/已读、完整请假及复杂联动待办；请假终态时间字段仍须写流程确认。 |
| B / AUTH、AUDIT | PR #8 的 B01 模型迁移、B02/B03 认证基础及 P03 接口 MERGED | A 侧 ORG 真实 Session 调用、锁内重验及续期已通过分支专项验收，正式 workflow 多连接动态撤权已通过 A9 最新主线定向验收，C 侧真实调用按其任务单独跟踪；B04/P04 的 AUTH 批已合并，整体 IN_PROGRESS，ORG 六个审计动作及实际写能力已通过 PR #16 合并。审计范围查询与后续功能另计。 |
| B / EQUIP、QUAL | EQUIP PR #10 基础 MERGED；QUAL B09/P06 经 A/C 评审后随 PR #17 合并，EQUIP 首报受限写随 PR #18 合并，C08 组合验收待完成 | QUAL 模型、迁移及查询接口已交付并补齐评审建议测试；C 在预约提交、人工批准、正常开始及继续使用中的实际接入待验收，资格写流程和页面另行推进。 |
| C / RES、USAGE、FAULT | C01–C03、P08 查询批 TESTED（PR #15 待评审合并）；C04–C06 IN_PROGRESS，首批内部服务仅本地验收 | 继续补齐状态转换，分批交接取消、异常与首报写能力；真实 workflow 和全组集成待验收。 |

任务 ID、细分交付、依赖、主责、验收条件及预计时间统一见 [PLAN 第 3 节](PLAN.md#3-m2-详细任务)。当前推进 A6.2/A7.2 的评审和 B/C 公共能力联调。模型/查询和独立内部能力可按确认契约并行，不等待完整页面链。

各自负责模块测试；C 统筹全组集成。各分支验收、独立 AI 评审、人工批准及合并分别记录，不相互替代。下方保留原详细测试及历史记录，历史“待评审/合并”描述以第 3 节最新快照为准。

### M2 公共准备任务

| 编号 | 任务 | 主责 | 状态 |
| --- | --- | --- | --- |
| M2.A6.1 | 实验室创建申请及审批内部写服务 | A | `TESTED`，独立 AI 评审及定向复核完成，原 P2 已关闭，无新增缺陷。A 在真实 MySQL 环境全量复验 234/234 通过。 |
| M2.A7.1 | 实验室加入申请及审批内部写服务 | A | `TESTED`，独立 AI 评审完成，P0/P1/P2/P3 均无可确认的增量缺陷。A 的真实 MySQL 专项 23/23、全量 263/263 通过。 |

## 7. M1 骨架验收证据

### Windows 本机验收（P2 修复前，2026-12-11）

以下结果由组长在 Windows 本机实测并提供，运行环境和库名见[第 5 节](#5-开发环境与初始化状态)。

| 检查 | 实测结果 |
| --- | --- |
| `python manage.py check` | 0 issues |
| `python manage.py makemigrations --check --dry-run` | `No changes detected` |
| 首次 MySQL 迁移 | 18 项全部成功，共创建 10 张表。`accounts_user` 存在，`auth_user` 不存在。 |
| 迁移后初始数据 | `SystemWriteLock` 的初始主键为 `[1]`，初始 `User` 数量为 0。 |
| Django 全量测试 | 83 项全部通过，耗时 7.417 秒，含 72 项普通测试和 11 项真实 MySQL 测试。测试库自动创建和销毁成功，测试后开发库状态复核正常。此耗时属于 P2 修复前的历史验收。 |
| `python -m pip check` 与 Git 差异检查 | 均通过。 |

### Bandit 最终扫描与人工研判

M1 最终扫描覆盖以下范围，扫描进程关闭了插件磁盘缓存。

```sh
python -m bandit -r accounts org equipment qualification reservation usage fault leave notice audit common config workflows
```

扫描 1531 行，High 0、Medium 0、Low 1，退出码 1，跳过文件 0 个，`nosec` 跳过 0 行。唯一告警为 B105，指向 `accounts/tests.py` 第 72 行的固定测试字符串。人工研判确认为密码哈希单元测试的合成输入，保留原测试和扫描告警。P2 修复前扫描为 1521 行，告警统计相同。[测试代码](../accounts/tests.py#L72)

### PR #5 最终代码评审与人工回归（2026-12-11）

B 发现 P2 问题，`on_commit` 回调里的普通 `atomic()` 错误允许开启业务保存点。`24fe092` 让 `business_savepoint()` 与 `lock_users()` 共用事务边界检查。新增用例验证该场景收到 `TransactionManagementError`，外层回执仍为 `COMMITTED`。最终评审代码共 84 项测试，含 73 项普通测试和 11 项真实 MySQL 测试。[回归用例](../common/tests.py#L311)

| 成员 | 最终证据 |
| --- | --- |
| B | 修复后评审为 `APPROVED`，评审编号 `6292217593`。独立复跑 73 项普通测试并通过。11 项 MySQL 结果引用 A 的验收记录，B 未独立重跑该部分。[B 的评审](https://github.com/AliceChennnn/lab-safety-management/pull/5#pullrequestreview-6292217593) |
| A | 在 PR 回复确认修复后的完整 84 项回归通过。修复后人工回归耗时未知。 |
| C | 评审编号 `6292379686`。macOS arm64、Python 3.13.12、MySQL 8.0.46。首次迁移 18 项成功，共 10 张 InnoDB 表。84/84 通过（73 普通 + 11 MySQL），3.482 秒，0 跳过。开发库与测试库隔离正常。[C 的评审](https://github.com/AliceChennnn/lab-safety-management/pull/5#pullrequestreview-6292379686) |

修复后的早期工程检查另有记录。普通测试命令跑完 73 项（2.633 秒）。`python manage.py test --noinput --verbosity 2` 在当时的临时独立 MySQL 8.0.46 实例上退出码为 0，测试库及临时实例随后已清理。

## 8. 当前遗留事项索引

- B09/P06 在 `feature/qualification-foundation` 为 TESTED，PR #17 已获 A/C Approve，待合并及 C 实际 workflow 接入验收。原 HEAD `04da877` 的 QUAL/EQUIP MySQL 回归 25/25（3.593 秒）和离线 20/20 为历史证据。本轮同步 `main@a8a067c` 后的 QUAL 定向回归与新增边界见下方记录。

- 需求设计正式评审与 v1.3 是否冻结仍待全组确认。
- P02 已验收合并，P03 公共接口 MERGED（PR #8）。A 侧 ORG 协调层和正式 workflow 的 MySQL 专项分别通过 11/11、15/15。A9 在 `8c79fca` 已通过多连接动态撤权定向验收，C 侧真实调用及其业务联动按自身任务跟踪。
- A6.2/A7.2 已通过专项，最小真实业务链及复杂安全联动未完成；真实网络级 COMMIT 回执丢失实验仍待完成。
- 全量集成、安全测试、跨平台回归、ZAP/静态分析整改及部署按实际实施记录，不预记通过。

负责人、阻塞原因及解除条件见 [PLAN 第 8 节](PLAN.md#8-当前需要全组确认的事项)。详细历史验收保留如下。

## M2.A8 第一批授权实验室查询（2026-12-13）

在 `feature/org-pages` 基于 PR #19 的 `1c322b3` 实施。第一批自动化验收通过，人工视觉验收部分完成，A8 整体 IN_PROGRESS。关联 UC-07 当前查询、BR-AUTH-02、BR-ORG-01/02/08/10、SEC-REQ-04/05/06/13/14/15。复用账号主页、AUTH 和 AUDIT，新增本人实验室、发现、公开简介与成员首页。前台 GET 按 User → Session 锁序重验账号，查询授权通过后调用一次 `refresh_locked_session`。HEAD、可识别的后台请求和拒绝不续期。普通缺失与已确认越权均返回 404，仅后者记录平台范围权限拒绝。

- Windows / Python 3.13.1，离线临时环境。运行 `python manage.py test org.test_page_urls org.test_permissions accounts.test_authentication.AuthenticationEndpointTests`，34/34 通过，含新增 13 项。未重跑 476 项。
- `python manage.py check` 无问题。`python manage.py makemigrations --check --dry-run` 无模型差异，离线占位连接报 10061，改用进程内 dummy 后端复核无差异。该次离线检查未验证真实数据库迁移历史。
- Bandit 进程内关闭插件磁盘缓存，定向扫描 common/page_responses.py、config/urls.py 和 org 下 selectors、views、urls、test_page_urls、test_lab_pages_mysql 共 7 个 Python 文件，498 行，H0/M0/L0，跳过文件 0。
- 据 A 本地验收反馈，真实 MySQL 执行 `python manage.py test org.test_lab_pages_mysql org.test_permissions_mysql --noinput --verbosity 2`，22/22 通过（新增 8 项、既有 14 项），19.760 秒，0 失败、0 错误、0 跳过。系统检查通过，测试库正常创建、迁移及销毁。覆盖真实登录、授权投影、只读快照、拒绝审计、Session 及双连接撤权。
- 本地开发库已完成迁移。通过正常流程创建业务测试账号和平台管理员账号，两种账号均成功登录。人工检查账号主页、我的实验室、实验室发现均正常。创建申请及审批页面尚未接入，公开概览和实验室工作台的人工视觉验收延至第二批。
- 本轮仅局部复核代码并补录证据，未重跑测试。公共页面适配、锁内授权、Session 续期及拒绝审计未发现阻断问题。后台请求须带可识别标记。

## M2.A8 第二批创建申请及平台审批（2026-12-13）

第二批自动化验收通过，人工验收部分完成，A8 整体 IN_PROGRESS。关联 UC-03、BR-ORG-03/13、SEC-REQ-04/06/13/14/17/20/21/24。按 A 本轮确认，BUSINESS 仅查本人申请，ADMIN 可查平台申请及终态，展示用户名和必要申请字段。退出、归档后的长期历史范围留 M3。新增五个页面和两个独立 POST 动作，提交、批准和驳回复用 A6.2，页面不重复续期和审计。

- `python manage.py test org.test_page_forms org.test_page_urls org.test_permissions accounts.test_authentication.AuthenticationEndpointTests workflows.test_org` 通过 58/58（新增 12 项），0.318 秒。未运行全量。
- `python manage.py check` 无问题。`python manage.py makemigrations --check --dry-run` 无差异，离线占位连接报 10061，进程内 dummy 后端复核无差异。真实库迁移历史未核验。
- Bandit 定向检查 common/page_responses.py 及 org 下 forms、selectors、urls、views、test_page_forms、test_creation_pages_mysql，611 行，H0/M0/L0，跳过文件 0。
- 据 A 本地反馈，真实 MySQL 执行 `python manage.py test org.test_creation_pages_mysql org.test_lab_pages_mysql --noinput --verbosity 2`，14/14 通过（创建申请页面 6 项、第一批页面回归 8 项），37.769 秒，0 失败、0 错误、0 跳过。系统检查通过，测试库正常创建、迁移及销毁。
- 人工确认通过正常网页流程提交创建申请、平台管理员批准、申请状态更新、申请人成为实验室负责人并成功进入 `test1` 实验室工作台。公开概览、工作台完整视觉检查及驳回流程未收到人工验收结论。
- 本轮仅局部复核代码并补录证据，未重跑测试。本人查询按申请人过滤，平台入口校验 ADMIN，终态不展示审批操作。表单按白名单传参，POST 由 A6.2 锁后重验并续期，页面不重复记录 workflow 拒绝。提交结果未知和提交后异常分别返回 503，提示查询状态或避免重复提交，均不重放。复核范围内未发现阻断项。A6 汇总保持 IN_PROGRESS。

## M2.A8 第三批加入申请及当地审批（2026-12-13）

第三批 IMPLEMENTED，A7 汇总及 A8 整体 IN_PROGRESS。关联 UC-04 加入部分、BR-ORG-01/02/04/08/10/11、SEC-REQ-04/05/06/13/14/15/17/21/24。本人查询限定申请人，审批入口校验当前当地负责人，按实验室和申请 ID 共同过滤。复用驳回表单、审批组件和 A7.2。页面前置拒绝独立处理，正式写入、续期、业务审计和通知仍由 workflow 协调。

- `python manage.py test org.test_page_forms org.test_page_urls org.test_permissions accounts.test_authentication.AuthenticationEndpointTests workflows.test_org org.test_join_pages org.test_lab_join_services` 最终 75/75 通过，0.358 秒，新增 11 项，未执行全量。
- `python manage.py check` 无问题。`python manage.py makemigrations --check --dry-run` 无模型差异，离线占位连接报 10061，进程内 dummy 后端复核无差异，真实迁移历史未验证。Bandit 定向扫描 common/page_responses.py 和 org 下 selectors、views、urls、test_page_urls、test_join_pages、test_join_pages_mysql，854 行，H0/M0/L0，跳过文件 0。
- 当前终端未配置独立 MySQL 测试库。Django 发现 `org.test_join_pages_mysql` 新增 9 项，含重复操作、跨实验室、角色隔离、重新加入及通知失败回滚。前三批页面合并命令 `python manage.py test org.test_join_pages_mysql org.test_creation_pages_mysql org.test_lab_pages_mysql --noinput --verbosity 2` 共 23 项，本轮未执行。
- 公开概览、工作台、创建与加入审批等人工检查及页面 MySQL 结果见下方统一验收记录，独立评审待开展。

### A8 统一验收前补充（2026-12-13）

UC-03/04 待审批角标按 PENDING 实时查询，ADMIN 统计创建申请，当前负责人仅统计当地加入申请。主页和侧栏共用一次计数，零值隐藏，与 NOTICE 无关。A8 保持 IN_PROGRESS。

- `python manage.py test org.test_page_urls org.test_page_forms org.test_join_pages accounts.test_authentication.AuthenticationEndpointTests` 通过 50/50，系统检查无问题。Bandit 定向扫描 1372 行，H0/M0/L0。
- 新增创建与加入角标 MySQL 测试各 1 项，覆盖批准、驳回后减少及多实验室隔离，纳入下方 25 项统一验收。

### A8 前三批页面统一验收与角标修复（2026-12-13）

- 据 A 反馈，真实 MySQL 页面回归 25/25 通过，70.894 秒，0 失败、0 错误、0 跳过。系统检查及迁移一致性检查通过，测试库正常创建、迁移及销毁。原 24 项人工验收和补充 7 项检查均已完成，发现待审批数字紧贴文字、无红底。
- 修正公共角标样式，给组件样式表 URL 添加版本标记。Django findstatic 确认样式表路径唯一。无头 Edge 加载本地渲染的平台主页和实验室工作台验证红底白字、字号、尺寸、间距、对齐及零值隐藏。原浏览器环境未复验。
- 本轮执行 `python manage.py test org.test_page_urls org.test_page_forms org.test_join_pages`，37/37 通过。Django DiscoverRunner 发现 538 个唯一用例，加载错误 0。未重跑 MySQL 或全量测试，A8 保持 IN_PROGRESS。

### A8 前三批 ORG 页面最终 L3 全量集成验收（2026-12-13）

据 A 提供的本地执行结果，`feature/org-pages` 前三批 ORG 页面（UC-03、UC-04 加入部分、UC-07 当前实验室查询）标记为 **TESTED**，待独立评审。A8 整体保持 **IN_PROGRESS**，NOTICE 第四至六批尚未实施。

| 实际执行命令 | 验收结果 |
| --- | --- |
| `python manage.py check --database default` | 0 issues |
| `python manage.py makemigrations --check --dry-run` | No changes detected |
| `python manage.py test --noinput --verbosity 1` | 538/538 通过，229.503 秒，0 失败、0 错误、0 跳过。测试库正常创建和销毁。 |

普通测试 299 项，真实 MySQL 测试 239 项。相较 PR #19（`1c322b3`，476 项）增加 62 项。上方 25 项页面 MySQL 专项已包含在全量测试中，31 项人工检查及角标视觉修复单独留证。本次仅补录验收结果，未重新执行测试。

### PR #21 独立评审整改（2026-12-13）

分支 `feature/org-pages`，PR 增量基准 `1c322b3`，原评审 HEAD `f992b5556719556a655f1744a43b1a38eb827517`。上方 538/538 为整改前 L3 历史证据。A8 整体 IN_PROGRESS，R01～R03 整改专项验收通过，待原评审会话独立增量复核。

- R01（P2，UC-03/04）：创建和加入审批的无效驳回表单按已授权申请状态处理。PENDING 返回 400 并显示字段错误，终态返回 409，说明本次驳回未执行并链接对应审批列表。无效表单不调用正式 workflow。覆盖 PENDING、APPROVED、REJECTED。
- R02（P3）：四类列表的普通页面测试使用给定数据验证 21 条记录的 20+1 分页、前后页及详情链接。新增 MySQL 用例验证相同创建时间按主键倒序，再调整最小主键记录的创建时间验证时间优先及跨页移动。四项新增数据库分页及稳定排序测试均已在真实 MySQL 上执行通过。
- R03（P3）：加入审批异常逐场景断言 workflow 仅调用一次，补充事务管理异常的 500 安全响应、查询入口及无重复续期和审计检查。
- R04（P3）：同名实验室的区分提示列为非阻塞后续易用性增强事项，本轮未实施，不增加名称唯一约束。
- 新增普通测试 4 项、MySQL 测试 4 项，共 8 项。运行 `python manage.py test org.test_page_forms org.test_join_pages org.test_page_urls`，41/41 通过，0.378 秒。`python manage.py check` 无问题。Bandit 定向扫描 6 个 Python 文件，919 行，H0/M0/L0，跳过文件 0。
- 据 A 本地验收反馈，实际执行 `python manage.py test org.test_creation_pages_mysql org.test_join_pages_mysql --noinput --verbosity 2`，真实 MySQL 21/21 通过（创建申请页面 9 项、加入申请页面 12 项），69.318 秒，0 失败、0 错误、0 跳过。系统检查通过，测试库正常创建、迁移及销毁。
- 整改后累计预计 546 项（原 538 项加新增 8 项），尚未执行整改后全量测试。

### M2.A8 第四批 NOTICE 查询与标已读（2026-12-13）

按 A 交接，PR #21 已通过最终独立代码复核并封版。第四批在 `feature/notice-pages` 基于 `c35393c` 开发，状态 TESTED，A8 整体 IN_PROGRESS。关联 UC-21、BR-NOTICE-12～16/21～24/30、SEC-REQ-04/05/15/20/24。

- 本人列表按创建时间和主键倒序，可仅查未读。详情仅增加正文。有效账号查询历史通知无需当前实验室成员身份，复用未读计数。未接入 URL、页面、角标或目标解析。
- 单条及全部标已读按公共写锁 → User → Session → 本人通知记录加锁，锁后采时和重验，续期与更新同事务。仅修改未读记录，保留首次已读时间。普通成功免审计。会话拒绝在确认回滚后独立记录匿名 PROTECTED_ACCESS；本人范围内未命中统一按缺失处理，不探查其他接收人。提交未知及提交后异常直接传播。
- 运行 `python manage.py test workflows.test_notice notice.tests workflows.test_org workflows.test_org_context`，50/50 通过（新增 12 项），0.099 秒。系统检查无问题，进程内 dummy 后端离线检查模型与迁移无差异。Bandit 定向扫描 6 个 Python 文件，729 行，H0/M0/L0，跳过文件 0。Git 空白检查无告警。
- 据 A 本地验收反馈，实际执行 `python manage.py test notice.test_inbox_selectors_mysql workflows.test_notice_mysql notice.test_notifications_mysql workflows.test_org_mysql --noinput --verbosity 2`，54/54 通过，42.850 秒，0 失败、0 错误、0 跳过。新增通知查询 4/4、新增标已读 workflow 11/11、原有通知创建 22/22、ORG workflow 回归 17/17。系统检查及测试库创建、迁移、销毁正常。
- 局部复核未发现阻断问题。查询及更新限定本人，重复标记保留首次 read_at，批量更新核对锁定数。锁后重验通过且目标在本人范围内才续期，续期与更新同事务回滚。拒绝审计仅在确认回滚后独立尽力记录。提交结果未知及提交后异常原样传播，不自动重放。相关提交异常采用故障注入验证。
- 累计预计 573 项（此前预计 546 项，加本批普通 12 项、真实 MySQL 15 项）。本次收尾未重跑测试，未执行 573 项全量验收。第四批收尾时第五、六批尚未实施。

### M2.A8 第五批 NOTICE 页面与导航（2026-12-13）

基于同一分支和第四批工作区，状态 IMPLEMENTED，A8 整体 IN_PROGRESS。关联 UC-21、UC-03/04/07、BR-NOTICE-12～16/21～24/30、BR-ORG-10、SEC-REQ-04/05/15/20/24。

- 接入本人通知列表、仅未读筛选（`?unread=1`）、每页 20 条、详情及两个已读 POST。两类账号共享入口，未认证沿用默认登录。首页与工作区显示独立未读角标。详情按本人范围读取目标绑定，六类 ORG 事件重新校验账号、申请或当地负责人权限。未授权或未接入的目标不显示链接。
- 公共页面适配及模板接入，ORG 仅补普通测试的未读统计替身。已读委托第四批 workflow，提交异常仅提供查询链接。未改 AUTH、ORG 业务、模型、迁移及依赖。
- 初次 check 缺少环境变量，后用进程内临时离线配置。新增 HTTP 测试初跑遇到 mock 默认值错误，修正后 `python manage.py check` 无问题，`python manage.py test org.test_page_urls org.test_page_forms org.test_join_pages workflows.test_notice notice.tests workflows.test_org workflows.test_org_context notice.test_page_urls` 103/103 通过（0.649 秒，失败、错误、跳过均 0），含新增 12 项。
- Bandit 首次等待无输出后终止，进程内将 LOCALAPPDATA 指向 TEMP，`python -m bandit common/page_responses.py config/urls.py notice/targets.py notice/views.py notice/urls.py notice/test_page_urls.py notice/test_notification_pages_mysql.py org/test_page_forms.py org/test_join_pages.py org/test_page_urls.py` 扫描 1054 行，H0/M0/L0，跳过文件 0。Git 空白检查通过。
- 新增真实 MySQL 页面测试已离线导入并发现 5 项，未执行。待 A 使用专用测试库运行 `python manage.py test notice.test_notification_pages_mysql notice.test_inbox_selectors_mysql workflows.test_notice_mysql org.test_lab_pages_mysql org.test_creation_pages_mysql org.test_join_pages_mysql --noinput --verbosity 2`，并验收浏览器导航、历史链接与读写。累计预计 590 项，未跑全量。当时第六批等待 A 验收。

### M2.A8 最终集成回归（2026-12-14）

- A8 状态 TESTED。分支 `feature/notice-pages` 的本地检查点为 `2e91bb5`，与 main `fc05de5` 的集成结果由 `5874cb2` 固化，`b810ed0` 仅更新工程记录。按 A 反馈，PR #24 独立评审 APPROVE，待合入 main。
- 据 A 反馈，在生成合并提交 `5874cb2` 前的集成工作区执行全量回归，678/678 通过，349.771 秒，0 失败、0 错误、0 跳过。Django 系统检查通过，`makemigrations --check --dry-run` 返回 `No changes detected`，测试数据库正常创建及销毁。本轮只更新记录并核对增量，未重复测试。
- `git diff fc05de5...5874cb2` 涉及 26 个文件，新增 50 个测试方法。范围为 NOTICE 查询、已读 workflow、页面及目标重授权、公共导航与样式、相关测试和工程记录。ORG 仅涉及测试，无模型、迁移、依赖变更。
- 第六批历史集中验收 53/54 与测试观察器整改后的单项复验 1/1 单独保留。浏览器功能验收 12 项通过、2 项跳过，样式复看 3/3。创建批准、加入批准通知跳转已有自动化覆盖，仍未人工验证。

### M2.A8 单项复验与集成交付准备（2026-12-14）

- 据 A 反馈，第六批真实 MySQL 集中验收原结果为 53/54，109.422 秒，1 失败、0 错误、0 跳过。唯一失败项为 `test_session_version_changes_while_read_post_waits`，工作线程遗漏 `execute_wrapper` 注册。整改只涉及测试同步与诊断，未改生产代码。整改后普通定向 25/25。
- A 按下方单项命令在真实 MySQL 上复验 1/1 通过，2.261 秒，测试库正常创建及销毁。集中验收与整改后单项复验分列，未在整改后重新执行整组。本轮仅核查交付内容，未重复执行测试。
- `git fetch --no-tags origin main` 核实 #20、#21、#23 均已合并，origin/main 为 `fc05de5`。A 另报 #23 真实 MySQL 独立验收 64/64，不计入 A8。`git merge-base --is-ancestor c35393c origin/main` 返回 0。第四至六批与上游仅 PLAN、PROGRESS 两个路径重叠，修改段落分离。
- A8 IN_PROGRESS。待 A 保存本地检查点、同步 main、核对同步后增量与受影响范围并交独立复核。样式复看 3/3，创建批准、加入批准通知跳转仍仅自动化覆盖，人工未测。历史预计用例总数不代表同步后的实测结果。

### M2.A8 第六批 NOTICE 会话版本并发用例整改（2026-12-13）

- A 反馈集中 MySQL 53/54 通过，109.422 秒，1 失败、0 错误、0 跳过。真实数据库系统检查通过，迁移一致性检查 No changes detected。样式复看 3/3 通过，创建批准、加入批准通知跳转仍仅自动化覆盖，人工未测。
- 唯一失败为 `test_session_version_changes_while_read_post_waits`。原工作线程未注册 SQL 观察器，无法发出账号锁同步信号。仅在工作线程连接上为 POST 注册观察器，提前结束时取回异常或报告响应状态。保留 10 秒同步等待、真实双连接、版本变更、拒绝写入、不续期、Cookie 及拒绝审计断言。未修改生产代码。
- 离线用模拟 SQL 验证工作线程观察器注册、过滤和清理，不验证实际锁等待。`python manage.py test notice.test_page_urls workflows.test_notice` 25/25 通过（0.200 秒），系统检查无问题。`python -m bandit notice/test_notification_pages_mysql.py` 0 告警、0 跳过文件。当时待 A 真实 MySQL 单项复验，结果见上方 2026-12-14 记录。
- 复验命令 `python manage.py test notice.test_notification_pages_mysql.NotificationPagesMySQLTests.test_session_version_changes_while_read_post_waits --noinput --verbosity 2`。

### M2.A8 第五批收尾与第六批 HTTP 回归（2026-12-13）

A8 IN_PROGRESS，A9 TODO。沿用 UC-03/04/07/21、BR-ORG-10、BR-AUTH-02～05/08/10～12、BR-NOTICE-12～16/21～24/30、SEC-REQ-04/05/13～15/20/24。

- 第五批样式调整前，普通 103/103。按 A 验收反馈，真实 MySQL 专项 49/49，浏览器 14 项中 12 项通过，创建批准、加入批准通知跳转 2 项人工跳过。两条路径已有第五批自动化覆盖，未计入人工通过。第四批的 54 项为另一组历史专项。
- 仅调整 NOTICE 两个模板、公共组件 CSS 及缓存版本。收件箱采用卡片分隔、未读强调、筛选选项卡、右侧批量按钮和窄屏分行时间，详情复用表单操作区。未改业务、授权、目标映射或请求方式。
- 复用原双账号、创建/加入六类通知、成员及对象隔离、审批终态、分页、GET/HEAD、续期、通知写失败回滚、读写归属和幂等测试。新增普通 1 项检查已读及空筛选的写入口与标题转义。扩充现有用例验证错误 CSRF、跨实验室目标错配及失权后直接访问。
- 新增 MySQL HTTP 5 项，覆盖 NOTICE POST 等待账号锁时会话版本变化、锁后到期边界、提交后回调失败，以及 ORG 成功审计失败回滚、提交确认丢失。异常采用故障注入。正式 ORG workflow 与注销的双向多连接撤权仍留 A9。
- 本轮用进程内离线配置执行 `python manage.py test org.test_page_urls org.test_page_forms org.test_join_pages workflows.test_notice notice.tests workflows.test_org workflows.test_org_context notice.test_page_urls common.tests`，171/171 通过（0.759 秒，无失败、错误、跳过）。`python manage.py check` 无问题。仅进程内改用 dummy 后端调用 `makemigrations --check --dry-run` 无差异，未验证数据库迁移历史。临时将 LOCALAPPDATA 指向 TEMP 后执行 `python -m bandit notice/test_notification_pages_mysql.py notice/test_page_urls.py org/test_creation_pages_mysql.py`，581 行，H0/M0/L0，无跳过文件。Git 空白检查通过。
- 无头 Edge 用本地模板、CSS 和长标题样例检查列表、空列表、详情在 320/375/768/1280 px 下的布局，12 组均无横向溢出，前三档时间在标题下方。未代替登录后人工视觉验收。待 A 复看颜色、筛选、工具栏、详情、分页和缓存更新，可补验两条批准通知。
- 当前进程未配置 MySQL，仅离线发现 54 项。待 A 在专用测试环境执行 `python manage.py test notice.test_notification_pages_mysql notice.test_inbox_selectors_mysql workflows.test_notice_mysql org.test_lab_pages_mysql org.test_creation_pages_mysql org.test_join_pages_mysql --noinput --verbosity 2`。此前预计 590 项，本分支新增 6 项后预计 596 项，未跑全量，未计其他分支变动。
- GitHub 查询时 PR #19 已合并，PR #21 仍开放，头提交与本分支基准均为 `c35393c`。远端 main 为 `c3518fc`，本地 main 与缓存 origin/main 为 `d9fa639`。待 #21 合入后按实际合并方式在最新 main 上核对第四至六批增量，复验受同步影响的范围并交独立评审。未执行 Git 同步或提交。

## M2.A1 ORG 模型与初始迁移

2026-12-11，任务分支 `feature/org-models`，基准提交 `25fdee3`。状态 `TESTED`，人工评审及合并待完成。

- 新增 `Lab`、`LabMembership`、`LabCreationRequest` 和 `LabJoinRequest`，以及依赖 `AUTH_USER_MODEL` 的 `org.0001_initial`。历史外键使用 `PROTECT`，两项申请结果为可空的 OneToOne。
- 成员关系由普通复合 UNIQUE 和显式处理 NULL 的 CHECK 约束。默认组合为 `ACTIVE` / `1`，服务结束成员关系时须同时写入 `ENDED` / `NULL`。时间默认使用 `timezone.now`，服务可显式传入锁后时间。
- 关联 BR-ORG-01～06、11、13、17，UC-03～07 和 BR-AUTH-03、04、09、10。字段长度与模型校验对应 SEC-REQ-13。权限、状态转换和跨表一致性留待后续服务按 SEC-REQ-04～06、20、21 实现。
- 待全组确认两类申请进入 `INVALIDATED` 的具体事件及记录方式，尤其是账号禁用和目标实验室归档。待审去重和候选成员查询索引留待对应业务评审。

| 检查 | 本轮结果 |
| --- | --- |
| `python manage.py test org.tests common.tests common.test_context accounts.tests --settings a1_offline_settings --verbosity 2` | 82/82 通过，0 失败、0 跳过，含 A1 新增 9 项。单独执行 `org.tests` 也通过 9/9。 |
| `python manage.py check --settings a1_offline_settings` | 0 issues。 |
| `python manage.py makemigrations --check --dry-run --settings a1_offline_settings` | `No changes detected`。 |
| Bandit（扫描范围为 org） | High、Medium、Low 均为 0，跳过文件 0 个。 |
| A 首次真实 MySQL 专项 | `python manage.py test org --noinput --verbosity 2` 发现 20 项，19 项通过、1 项失败，耗时 1.288 秒。19 项迁移全部成功，独立测试库正常创建和销毁。 |
| 外键保护测试兼容性 | `test_lab_creator_is_protected_in_django_and_mysql` 的原始 DELETE 已被外键拒绝。断言只接受 `1451`，实测返回 `1217`。两者均表示外键引用阻止删除父记录。已接受这两个错误码，并在失败后重新查询创建者、实验室及其外键关系。 |
| A 修复后人工全量回归（Windows / 真实 MySQL） | 104/104 通过，耗时 10.364 秒，测试库正常销毁。 |

局部自查确认四个模型及初始迁移的字段、枚举、默认值、历史外键、结果关联和成员关系约束与数据字典一致。对应模型与 MySQL 测试覆盖这些约定。离线检查使用 Django dummy backend。待 A0 合并后统一复用公共 MySQL 测试基类。

## M2.A2 ORG 成员查询、权限及负责人计数

2026-12-11，任务分支 `feature/org-models`，基于 A1 独立提交 `5c6c740`。状态 `TESTED`，A 已确认真实 MySQL 全量回归及验收检查通过。B/C 人工确认及正式合并待完成。关联 BR-ORG-01、02、05、08、10～12、14、17、18，BR-AUTH-03、04、06～08、10、12，UC-02、04～07，SEC-REQ-04～07。

- `org.permissions` 提供有效实验室、当前成员和当前负责人校验。成员校验按用户与实验室 ID 联查有效 BUSINESS 账号、ACTIVE 实验室和 ACTIVE 成员关系。负责人在此基础上核对当地角色。`require_active_lab` 的调用者须先验证适用范围。关键写操作由调用者持公共事务及必要行锁，在 AUTH 重验当前 Session 和账号后重新执行范围、角色及目标对象校验。
- `org.selectors` 的正式计数按指定实验室 ACTIVE/LEADER 成员记录统计。有效计数再过滤 ACTIVE 实验室及有效 BUSINESS 账号。临时登录锁定与两种计数、当前成员权限独立。查询只读，数据库异常向上传播。
- A2 采用 `ResourceNotFound`（404）统一处理无法确认有效对象范围的情况，包括不存在的账号或实验室、无当前成员关系、账号禁用、ADMIN 和实验室归档。确认当前当地成员后，负责人角色不足返回 `AccessDenied`（403）。Session 拒绝由 AUTH 处理。
- 缺失实验室的两种计数均为 0。按成员记录统计的正式计数包含归档实验室异常残留的 ACTIVE/LEADER 记录及异常 ADMIN 的 ACTIVE/LEADER 记录，有效计数排除这两类记录。异常映射与计数边界见 [A 提出的接口细化](interfaces.md#4-orga)，待 B/C 人工确认。
- 新增普通测试 3 项、真实 MySQL 测试 8 项。MySQL 用例覆盖跨实验室角色、无权对象、禁用与登录锁定、归档、异常 ADMIN、免职、结束与重入、只读性。A0 的公共测试支持待评审，本轮测试使用 ORG 自身数据，无需初始化 `SystemWriteLock`。

| 检查 | A2 初次实现结果 |
| --- | --- |
| `test org.tests org.test_permissions common.tests common.test_context accounts.tests --verbosity 2` | 通过进程内临时 Django 设置调用，85/85 通过，0 失败、0 跳过，耗时 2.079 秒。 |
| `check`、`makemigrations --check --dry-run` | 同一离线方式分别执行，0 issues、`No changes detected`。仅核对模型与迁移文件。 |
| `bandit -r org` | 退出码 0，扫描 752 行，High、Medium、Low 均为 0，跳过文件 0 个。扫描进程内关闭插件磁盘缓存。 |
| Django `DiscoverRunner.build_suite()` | 全量发现 115 项，ORG 发现 31 项，A2 发现 11 项。 |
| `git diff --check` 及新增文件空白检查 | 通过。 |
| 真实 MySQL | 初次实现阶段未继承数据库环境变量，未执行。后续结果见下方 A 的人工验收记录。 |

离线 Django 检查使用 dummy backend。全量 115 项由 85 项普通测试和 30 项真实 MySQL 测试组成，包含 A1 已执行并通过的测试。

### A1/A2 独立 AI 评审与组长决议（2026-12-11）

- A1 和 A2 的独立 AI 代码评审已完成。A1 未发现阻断性缺陷。A2 记录了一项 P1，来源是 v1.2-MVP 的 BR-AUTH-03～05、BR-ORG-01/02 与 v1.3-MVP 候选设计之间的账号权限差异。按 v1.2，平台管理员另有当地角色时可按该身份参与内部业务。A2 的 `BUSINESS` 过滤符合 v1.3 候选的独立账号规则。
- A 以组长身份确认采用 v1.3 独立账号规则作为后续开发依据。A2 保留 `BUSINESS` 过滤，补充只读接口文档字符串和异常数据边界。P1 已有组长开发决议，A2 可继续推进，A3 可按本轮确认的开发规则实现。规则对照见 [账号权限开发决议](business-rules.md#账号权限开发决议2026-12-11)。
- A3 判断免审批前，须在公共事务及必要行锁内重验有效实验室、当前 Session 和账号、当地身份及适用业务规则。单个计数为 `1` 不足以放行，异常成员记录不得用于自动放行。A3 本轮保持待实现。
- B/C 对独立账号规则和 A2 接口细化的人工确认仍待完成，A1+A2 最终合并须完成相应人工确认及验收。v1.2-MVP 仍是已冻结基线，v1.3-MVP 的完整评审与冻结仍待完成。

| 检查 | 评审整改结果 |
| --- | --- |
| `test org.tests org.test_permissions common.tests common.test_context accounts.tests --verbosity 1` | 使用进程内 dummy backend 设置，85/85 通过，耗时 1.952 秒，0 失败、0 跳过。 |
| `check`、`makemigrations --check --dry-run` | 同一离线方式分别执行，0 issues、`No changes detected`。 |
| Django `DiscoverRunner.build_suite()` | 发现 115 项，其中 85 项普通测试、30 项真实 MySQL 测试。既有用例内容保留。 |
| A 人工全量回归（真实 MySQL） | A 确认 115/115 通过，其中 85 项普通测试、30 项真实 MySQL 测试。 |
| 全量 Bandit 及其余验收检查 | A 确认全部通过。 |

## M2.A3 ORG 交叉审批授权与单负责人例外判断

2026-12-11，`feature/org-models`，基于 A2 独立提交 `3a6fad6`（A 已验收 115/115）。状态 `TESTED`；A3 及 A0 集成适配的独立 AI 评审已完成，结论见文末，B/C 人工确认及联合 PR 评审仍待完成。A1/A2/A3 计划联合 PR，各自保留独立提交。A3 已形成独立本地提交 `dbfec25`；下方初次实现及人工验收记录对应提交前工作区版本。

- A 已确认按 BUSINESS / ADMIN 独立账号开发。B/C 人工确认及 v1.3-MVP 完整冻结待完成。
- `org.permissions.require_cross_approval` 对人工授权验证操作者、实际受益成员关系或策略申请人，拒绝本人批准。`is_sole_leader_exception_applicable` 仅用于列明的新提交或直接执行操作，锁内重读 A2 范围、角色和计数。正式数和有效数均为 1，且唯一负责人为本人时才满足例外。具体签名、枚举和异常见 [ORG 接口](interfaces.md#4-orga)。
- 追踪 BR-AUTH-06/07/10/12、BR-EQUIP-11～15、BR-QUAL-03/04/07～09、BR-RES-02/03/15/17/34/35、BR-LEAVE-09～13，UC-08/09/11/13/14/22，SEC-REQ-04～07。SEC-REQ-07 的 ORG 证据为本人授权判断、阶段限制及双计数测试。业务条件和审计另需集成证据。
- 新增 7 项普通测试和 10 项真实 MySQL 测试。后者按现有方式初始化测试锁行，在公共事务及账号行锁内调用，包括另一连接提交免职后重新判断人工审批、归档、成员结束重入、禁用与临时登录锁定、异常 ADMIN、跨实验室和只读 SQL 检查。

| 初次实现检查 | 实际结果 |
|---|---|
| `test common.tests common.test_context accounts.tests org.tests org.test_permissions org.test_approvals --verbosity 1` | 进程内 dummy backend，92/92 通过，0 失败、0 跳过，耗时 1.914 秒。 |
| `check`、`makemigrations --check --dry-run` | 同一离线配置，0 issues、No changes detected。 |
| Django `DiscoverRunner.build_suite()` | 共发现 132 项（92 项普通、40 项 MySQL），其中 ORG 48 项。 |
| `bandit -r org` | 退出码 0，0 项告警。 |
| `bandit -r accounts org equipment qualification reservation usage fault leave notice audit common config workflows` | 退出码 1。High 0、Medium 0、Low 1，既有 B105 位于 `accounts/tests.py:72` 的合成测试输入，跳过文件 0 个。两次扫描均只在进程内关闭插件磁盘缓存。 |
| `git diff --check` 及两个新增文件空白检查 | 通过。 |

### A 人工验收（A0 合入前）

以下结果对应 `feature/org-models` 尚未合入 M2.A0 的 A3 工作区版本。

| 验收项 | A 确认结果 |
|---|---|
| A3 真实 MySQL 专项 | 10/10 通过，耗时 1.731 秒。 |
| 全量回归 | 132/132 通过，耗时 13.267 秒，0 失败、0 跳过。包括 92 项普通测试和 40 项真实 MySQL 测试。独立测试库 `test_lab_safety_dev` 正常创建、迁移及销毁。 |
| `check --database default` | 0 issues。 |
| `makemigrations --check --dry-run` | `No changes detected`。 |
| 全量 Bandit | 扫描 2729 行，High 0、Medium 0、Low 1。唯一告警为既有 `accounts/tests.py:72` B105，跳过文件 0 个，`nosec` 跳过 0 行。 |

A 当时确认 M2.A0 PR #6 已合并，远程 `main` 为 `a7538b2d9303718fc9bcb0ad56e3ed12fb469beb`。随后 ORG 分支在 `01468ee` 完成 A0 集成及公共测试基类适配，并通过合并后全量回归，证据见文末。

集成待办：C 从真实预约的审核阶段和受益关系选择入口，验证人数或策略变化后旧待审预约仍走人工审批。B 按真实资格受益人、策略申请人及当前/原版本接入，A 接入请假。B/C 与 A 核对既有待审请假、资格、策略申请在人数变化后的处置，目前本人批准一律拒绝。各 workflow 需用真实 MySQL 验证持锁、Session 撤权、对象绑定（含同实验室替换受益人或 action）、实际状态转换、业务校验、通知与成功审计原子性。
## 9. M2.A0 验证记录

2026-12-11，工作分支 `feature/common-mysql-test-support`，基准提交 `25fdee3ef9b95b99607c6e770ade63dfb42ce33a`。原有 11 项 MySQL 用例均保留，新增 2 项独立用例分别检查标准 `flush` 后的业务事务提交和回滚。

### A 的 Windows 人工验收

A 在已配置的 PowerShell 中完成真实 MySQL 验收，解除离线检查阶段的数据库验证阻塞。

| 检查 | 实测结果 |
| --- | --- |
| `python manage.py check` | 0 issues。 |
| `python manage.py check --database default` | 0 issues。 |
| `python manage.py makemigrations --check --dry-run` | `No changes detected`，0 条数据库连接告警。 |
| `python manage.py test --noinput --verbosity 2` | 86/86 通过，8.307 秒，0 失败、0 跳过。73 项普通测试和 13 项真实 MySQL 测试全部通过。 |
| 公共 MySQL 回归 | 两个新增用例均通过，验证 `flush` 后初始化全局锁及业务事务的提交和回滚。原有迁移播种和缺锁拒绝用例均通过。 |
| 独立测试库 | `test_lab_safety_dev` 成功创建，执行全部 18 项迁移并在测试结束后销毁。 |
| `python -m pip check` | `No broken requirements found`。 |
| Bandit（A 直接运行，扫描范围含 `tests/`） | 扫描 1566 行，High 0、Medium 0、Low 1，跳过文件 0 个，`nosec` 跳过 0 行。唯一告警为 `accounts/tests.py:72` 的 B105 固定测试字符串。 |
| `git diff --check` | 通过。 |

### Codex 离线检查（历史）

| 检查 | 当时结果 |
| --- | --- |
| `python manage.py test common.tests common.test_context accounts.tests` | 73/73 通过，2.159 秒，0 跳过。 |
| `python manage.py check` | 0 issues。 |
| `python manage.py makemigrations --check --dry-run` | 退出码 0，`No changes detected`。使用离线占位配置，连接不可用，实际数据库迁移历史未核对。 |
| `python -m pip check` | `No broken requirements found`。 |
| Bandit（下方命令） | 扫描 1566 行，High 0、Medium 0、Low 1，跳过文件 0 个，`nosec` 跳过 0 行。退出码 1，唯一告警是原有 `accounts/tests.py` 第 72 行的 B105 固定测试字符串。 |
| `git diff --check` | 通过。 |
| 真实 MySQL 与数据库系统检查 | 当时进程未继承项目数据库环境变量，13 项真实 MySQL 用例和 `python manage.py check --database default` 留待 A 人工执行。 |

Bandit 的直接启动未返回扫描结果，随后在扫描进程内关闭插件磁盘缓存并完成扫描。

```powershell
& .\.venv\Scripts\python.exe -c 'from stevedore import _cache; _cache._c._disable_caching = True; from bandit.cli import main; main.main()' -r accounts org equipment qualification reservation usage fault leave notice audit common config workflows tests
```

## M2.A0 与 A1～A3 集成适配（2026-12-11）

状态 `IMPLEMENTED`、`TESTED`；A 已手动在 `01468ee` 完成 A0 到 ORG 分支的集成合并，合并后 134/134 全量回归通过。独立 AI 评审已完成；A1～A3 联合 PR 的 B/C 人工确认、评审及合入 main 仍待完成。

- A0 PR #6 已正式合入 `main`，提交 `a7538b2d9303718fc9bcb0ad56e3ed12fb469beb`。适配开始时 HEAD 为 A3 独立提交 `dbfec25`，合并曾因本文件冲突暂停。冲突处理保留了 A0 完整工程记录与 A1～A3 实现、真实测试证据、AI 评审发现及组长需求决议。A 随后手动完成合并提交 `01468ee0e075832f8f4640e56628d901f67a6e89`，父提交为 `dbfec25` 和 `a7538b2`。本轮本地 Git 核对 HEAD 与该合并提交一致，工作区开始时干净，已无 MERGE_HEAD；不推定联合 PR 已合入 main 或需求已冻结。
- `org/test_models_mysql.py`、`org/test_permissions_mysql.py` 改用 `MySQLTransactionTestCase`，无需业务锁。查询测试由 `setUpTestData` 改为每例 `setUp`。`org/test_approvals_mysql.py` 全部 10 项测试进入业务事务，使用 `BusinessMySQLTestCase`。三个 setUp 均调用 `super().setUp()` 并通过公共方法断言相关表为 InnoDB；锁表检查与初始化由公共基类负责。
- 删除 ORG 重复后端判断、引擎检查实现及本地锁初始化。未修改生产权限、模型、迁移、公共事务实现或 A3 接口，未开展 A4。关联 BR / UC / SEC-REQ 沿用上文 A1～A3，尤其 SEC-REQ-04～07、12、13；本次不变更需求或授权行为。

| 集成适配阶段 Codex 离线检查（历史） | 结果与范围 |
| --- | --- |
| `DiscoverRunner.build_suite()`，递归按公共 MySQL 基类区分 | 134 项 = 92 普通 + 42 MySQL，测试 ID 无重复。MySQL：common 13、ORG 模型 11、成员查询 8、交叉审批 10。 |
| `DiscoverRunner(verbosity=1, interactive=False).run_tests(labels)`；labels 为 `accounts.tests common.test_context common.tests org.test_approvals org.test_permissions org.tests` | 92/92 通过，1.593 秒，0 失败、0 跳过。 |
| `call_command('check')` | 0 issues。 |
| `call_command('makemigrations', check=True, dry_run=True)` | `No changes detected`。仅核对模型与迁移文件，未验证数据库迁移历史。 |
| Python AST 对比 HEAD 与工作区 | ORG 29 项 MySQL 测试方法体全部不变，业务断言及并发流程保留。全仓原有 132 项测试方法均保留，仅新增 A0 的 flush 后提交和回滚 2 项。首次按完整类名比较时发现 A0 将缺锁测试移至独立类；按文件、方法名及出现次数核对后确认没有丢失。 |
| `git diff --check`、`git diff --cached --check` | 通过。 |
| 真实 MySQL 及 `check --database default` | Codex 在该离线阶段未执行；A 随后已提供 `01468ee` 的真实验收终端输出，见下文。 |

Django 命令通过 PowerShell here-string 管道交给 `& .\.venv\Scripts\python.exe -` 执行。脚本只在子进程内设置必需环境变量的离线占位值，通过 `runpy.run_path('config/settings.py')` 读取公开配置，将 DATABASES 替换为 `django.db.backends.dummy` 后执行 `settings.configure` / `django.setup()`。未读取数据库凭据、连接数据库、另建数据库实例、执行开发库迁移或安装依赖。

证据分界：A0 独立验收为 86/86；A3 在合入 A0 前由 A 验收 132/132（92 + 40，13.267 秒）。集成适配阶段 Codex 离线检查发现 134 项及普通测试 92/92（1.593 秒）。A 在合并提交 `01468ee` 上的实际全量验收为 134/134（92 + 42，16.797 秒），独立 AI 评审另行复跑普通测试 92/92（1.691 秒）。各次结果独立记录，不混用耗时或验证范围。

### A 合并后实际验收（2026-12-11，01468ee）

A 提供的 Windows PowerShell 终端输出先执行 `git rev-parse HEAD`，返回 `01468ee0e075832f8f4640e56628d901f67a6e89`，随后执行下列验收命令。原始证据为本轮 A 附件《已粘贴的文本.txt》，此处据实际输出补录，未在本轮重新运行数据库测试或 Bandit。

| 实际命令 / 验收项 | 终端输出与结论 |
| --- | --- |
| `python manage.py check --database default` | `System check identified no issues (0 silenced).` |
| `python manage.py makemigrations --check --dry-run` | `No changes detected`。 |
| `python manage.py test --noinput --verbosity 2` | 发现并运行 134 项，134 项逐项 `ok`，最终 `OK`；134 通过、0 失败、0 错误、0 跳过，耗时 16.797 秒。包括普通测试 92 项和真实 MySQL 测试 42 项。 |
| 独立测试库生命周期 | 创建 `test_lab_safety_dev`，19 项迁移逐项 `OK`（含 `org.0001_initial`）；测试后输出销毁该测试库。测试内系统检查为 0 issues。 |
| `python -m bandit -r accounts org equipment qualification reservation usage fault leave notice audit common config workflows tests` | Python 3.13.1，扫描 2740 行；High 0、Medium 0、Low 1，跳过文件 0 个，`nosec` 跳过 0 行。唯一告警为 `accounts/tests.py:72:19` 的 B105，Severity Low、Confidence Medium；对应既有密码哈希测试合成输入，保留告警。附件未显示进程退出码，不补写退出码或“零告警通过”。 |

按测试来源统计如下：

| 测试来源 | 数量 |
| --- | ---: |
| M1 | 84 |
| A0 | 2 |
| A1 | 20 |
| A2 | 11 |
| A3 | 17 |
| **合计** | **134** |

来源合计与普通/真实 MySQL 分类合计一致，均为 134 项。此次终端明细补齐了此前仅有数量统计的验收记录。

### A3 及 A0 集成适配的独立 AI 评审记录

以下为 A 提供的已完成独立 AI 评审结论，评审提交 `01468ee`；本轮仅归档和修正文档，未重新开展代码评审。

- 无新增 P0/P1，未发现 A3 授权逻辑或 A0 测试基类适配的实现缺陷。
- 29 项 ORG MySQL 测试方法体经 AST 比对完全一致；独立普通测试 92/92 通过，耗时 1.691 秒。这些独立证据不代替 A 的 42 项真实 MySQL 验收。
- P2：合并后 134 项真实回归缺少可核验的验收明细。本轮已依据 A 的终端输出补齐提交、命令、通过/失败/跳过数、耗时、数据库检查及 Bandit 结果，工程记录整改完成。
- P3：PROGRESS.md 仍将已完成的合并列为待办。本轮已核对 `01468ee` 的双亲及当前合并状态，修正相关待办与描述，工程记录整改完成。

后续待办：B/C 对独立账号规则、A2/A3 接口及联合 PR 的人工确认和评审；C/B/A 分别完成真实预约、资格/策略、请假 workflow 的业务集成验证，覆盖 Session 撤权、对象绑定、状态转换、通知与审计原子性；v1.3 候选需求与设计完整评审及冻结仍待完成。上述 AI 评审、ORG 契约测试及本次回归不代表这些业务场景已验收。

QUAL 集成测试建议（待 B 后续实施）：增加“唯一正式且有效的当地负责人向同实验室普通成员授予资格”和“向该普通成员重新授予资格”的显式成功正例，使用真实业务对象、受益成员关系及相应人工授权入口，验证资格实际变更、成功审计及必要通知。与本人例外场景分别覆盖，不将此建议记为已有测试或改变 A3 接口。

本轮仅修改 `docs/PROGRESS.md`，执行 `git diff --check` 验证工程记录空白格式；未自动 commit、push、merge 或创建 PR，未进入 A4。

## M2.A4 NOTICE 个人通知最小基础能力

2026-12-11，任务分支 `feature/notice-leave-foundation`，起点为通过验收的 ORG 提交 `a64c38f`。整改后状态 `TESTED`，独立 AI 评审及定向复核完成。关联 BR-NOTICE-11～18、21～31 及 MVP 通知事件清单，UC-03、04、11、12、13、14、17、18、21、22，SEC-REQ-05/12/13/15/20/21/24。页面、已读和成功审计集成仍待实现。

- `notice.0001_initial` 依赖自定义 User 和 `org.0001_initial`，包含接收人及事件键复合唯一约束和目标配对 CHECK。NOTICE 提供 27 种固定纯文本模板，限定事件范围、接收人和目标类型。创建／加入申请用真实 ORG 模型核对范围与申请人，其他业务对象绑定由对应 workflow 实施。事件、数据白名单、规范事件键及历史重放契约见 [接口第 6 节](interfaces.md#6-leave--noticea)。
- NOTICE 调用 common 的公开业务保存点，复用调用方事务及公共写锁。重复调用校验事件语义并保留原记录。新写入校验当前角色及范围，契约冲突和数据库异常向外传播。MySQL 用例以真实 ORG 数据验证基础设施事务边界。真实业务变更、成功审计与必要通知的联动，以及各模块稳定键及对象绑定约定，留待 A/B/C 对接验收。

### 整改前实施阶段离线检查

| 检查 | A4 结果 |
| --- | --- |
| `test common.tests common.test_context accounts.tests org.tests org.test_permissions org.test_approvals notice.tests` | 离线 105/105 通过，0 失败、0 跳过，含 A4 新增 13 项。 |
| `check`、`makemigrations --check --dry-run` | 离线分别为 0 issues、`No changes detected`。迁移检查覆盖模型和迁移文件一致性。 |
| `DiscoverRunner.build_suite()` | 发现 165 项，共 105 项普通测试和 60 项真实 MySQL 测试，其中新增 18 项真实 MySQL 测试。 |
| `python -m bandit -r accounts org equipment qualification reservation usage fault leave notice audit common config workflows tests` | High 0、Medium 0、Low 1，退出码 1。唯一告警为既有 `accounts/tests.py:72` 合成密码哈希测试值（B105）。 |
| Git 空白检查 | 已跟踪差异和新增文件均通过。 |

离线检查以进程内 Django dummy backend 执行，数据库连接配置使用占位值。

### 整改前 A 的 Windows 真实 MySQL 人工验收

以下结果由 A 提供。专项覆盖 NOTICE 表的 InnoDB 引擎、目标配对和多连接唯一约束、接收人及实验室范围、事件去重与冲突、批量写入与事务回滚、未读计数隔离。全量回归覆盖原有 134 项和 A4 新增的 31 项。

| 命令或验收项 | 实际结果 |
| --- | --- |
| `python manage.py test notice.test_notifications_mysql --noinput --verbosity 2` | 18/18 通过，4.971 秒，0 失败、0 错误、0 跳过。 |
| `python manage.py test --noinput --verbosity 2` | 165/165 通过，23.020 秒。普通测试 105 项，真实 MySQL 测试 60 项，0 失败、0 错误、0 跳过。 |
| 独立测试库、迁移及系统检查 | `test_lab_safety_dev` 正常创建及销毁。20 项迁移全部成功，包含 `notice.0001_initial`。两次测试内 Django 系统检查均为 0 issues。 |
| 全量 Bandit 扫描 | 3538 行，High 0、Medium 0、Low 1，0 跳过文件，0 行 `nosec`。唯一告警为既有 `accounts/tests.py:72` 的 B105 合成密码哈希测试输入。 |
| `git diff --check` | 仅有 `docs/PROGRESS.md` 的 CRLF 转换提示，无空白错误。 |

此次终端日志中的 Django 系统检查来自两次测试运行。单独执行 `python manage.py check --database default` 和 `python manage.py makemigrations --check --dry-run` 的人工结果未记录。

### 独立 AI 评审与整改

独立 AI 评审未发现 P0/P1，模型、迁移、去重、事务和未读计数未发现实现缺陷。

- P2（BR-FAULT-25）。新增 `RESERVATION_CANCELLED_BY_FAULT`，明确设备已确认故障及相关预约已取消。通用取消模板继续保留，事件由 26 种增至 27 种。普通测试核对专用取消、通用取消和疑似故障的正文。
- P2（BR-USAGE-18）。两种使用异常通知均明确确认实际安全停止后由有权人员完成结束登记。普通测试精确核对使用者和负责人正文。
- P3。普通测试以独立期望表核对 27 种事件的名称、接收人类别、范围、目标类型及清单完整性。MySQL 批量顺序测试用 `[member, leader, member]` 首次写入，再用 `[leader, member]` 重放，断言按新输入顺序返回原主键且记录总数不变。
- A 提议的历史重放细化已记录，待 B/C 人工确认。已授权 workflow 可取得原记录作为去重回执，新接收人须满足当前资格和对象范围，语义冲突维持严格拒绝。新增 MySQL 用例覆盖免职、退出、申请状态变化以及混合批次中新增接收人无权四种场景。

定向复核已关闭上述两项 P2 和一项 P3，无新增缺陷。27 种事件契约和四项历史重放回归均通过复核。

| 整改后本地检查 | 实际结果 |
| --- | --- |
| `test common.tests common.test_context accounts.tests org.tests org.test_permissions org.test_approvals notice.tests` | 离线 107/107 通过，2.710 秒，0 失败、0 错误、0 跳过。 |
| `check`、`makemigrations --check --dry-run` | Django dummy backend 下分别为 0 issues、`No changes detected`。 |
| `DiscoverRunner.build_suite()` | 发现 171 项（普通 107、真实 MySQL 64）。NOTICE 共 15 项普通和 22 项真实 MySQL 测试，本轮分别新增 2 项和 4 项。 |
| `python -m bandit -r accounts org equipment qualification reservation usage fault leave notice audit common config workflows tests` | 扫描 3677 行，High 0、Medium 0、Low 1，退出码 1，0 跳过文件、0 行 `nosec`。唯一告警为既有 `accounts/tests.py:72` 的 B105 合成密码哈希测试输入。 |
| Git 空白检查 | 已跟踪差异及本轮修改的未跟踪文件无空白错误。 |

### 整改后 A 的真实 MySQL 验收

以下结果由 A 在现有独立测试环境实测并提供。

| 命令或验收项 | 实际结果 |
| --- | --- |
| `python manage.py test notice.test_notifications_mysql --noinput --verbosity 2` | 22/22 通过，7.640 秒，0 失败、0 错误、0 跳过。 |
| `python manage.py test --noinput --verbosity 2` | 171/171 通过，24.536 秒。普通测试 107 项，真实 MySQL 测试 64 项，0 失败、0 错误、0 跳过。 |
| 数据库检查、迁移一致性检查及迁移 | 两项检查均通过，20 项迁移全部成功。 |
| 全量 Bandit 扫描 | 3677 行，High 0、Medium 0、Low 1。唯一告警为既有 `accounts/tests.py:72` 的 B105 合成密码哈希测试输入。 |

B/C 人工确认历史重放细化以及真实 QUAL、RES、USAGE、FAULT 业务联调仍待完成。确认故障导致预约实际取消的触发契约与业务变更、成功审计及必要通知的联合事务验收由对应 workflow 完成。

## M2.A5 LEAVE 模型与只读冲突查询

2026-12-11，`feature/notice-leave-foundation` 起始工作区干净，HEAD 为 A4 独立本地提交 `2294dd4`。A5 状态为 `TESTED`，A 的真实 MySQL 验收及独立 AI 评审均已完成。正式需求基线仍为 v1.2-MVP，下面的实施细化属于 v1.3-MVP 内部开发评审范围。

- `leave/models.py` 与 `leave.0001_initial` 实现原始区间、有效截止、审批及历史字段，依赖 `org.0001_initial` 和自定义 User 首迁移。两条历史外键受保护，索引按成员关系、状态和开始时间组织。有效截止不晚于原结束，原区间及待审、批准的有效区间均为正长度。终态截止与原开始的具体关系由后续写流程核对。
- `leave/selectors.py` 提供预约侧已批准请假查询及请假侧待审、已批准申请查重。两个查询按具体成员关系和半开区间匹配目标剩余时间。已到有效截止的批准和已到开始的待审即使状态待同步也解除限制。精确签名、调用前置条件及 B/C 联动待办见[接口第 6 节](interfaces.md#6-leave--noticea)。
- 追踪 BR-LEAVE-02～08、15～19、22～29、35～37，UC-22/23，SEC-REQ-05/08/11/12/13/15/20。本轮提供成员关系隔离、时段证据、ORM 及必要参数校验、只读查询。对象授权、事务内审批与预约变更的互斥、状态转换、实际占用、审计及通知仍待相应流程联调和验收。

### A5 离线验收

| 检查 | 实际结果 |
|---|---|
| `DiscoverRunner.run_tests()`，标签为 `common.tests common.test_context accounts.tests org.tests org.test_permissions org.test_approvals notice.tests leave.tests`，verbosity 1 | 120/120 通过，2.065 秒，0 失败、0 错误、0 跳过。 |
| `DiscoverRunner.build_suite()`，按公共 MySQL 基类分类 | 发现 203 项，测试 ID 无重复。保留基线 107 项普通和 64 项真实 MySQL，A5 新增 13 项普通和 19 项真实 MySQL。 |
| `check` 与 `makemigrations --check --dry-run` | 0 issues 和 `No changes detected`。 |
| `Bandit -r accounts org equipment qualification reservation usage fault leave notice audit common config workflows tests` | 扫描 4304 行，High 0、Medium 0、Low 1，退出码 1。唯一告警是 `accounts/tests.py:72` 既有合成密码输入 B105，0 跳过文件。 |
| `git diff --check`、`git diff --cached --check` 及新增文件的 `git diff --no-index --check` | 无空白错误。 |

Django 离线检查使用进程内 dummy backend 及占位配置，迁移一致性结果覆盖模型与迁移文件。

### A 的 A5 真实 MySQL 验收

以下结果由 A 在现有独立环境实测并提供。

| 检查 | 实际结果 |
|---|---|
| `python manage.py test --noinput --verbosity 1` | 203/203 通过，27.670 秒，0 失败、0 错误、0 跳过。包含 120 项普通测试和 83 项真实 MySQL 测试。独立测试库正常创建和销毁。 |
| `python manage.py check --database default` | 0 issues。 |
| `python manage.py makemigrations --check --dry-run` | `No changes detected`。 |
| 全量 Bandit 扫描 | 扫描 4304 行，High 0、Medium 0、Low 1。唯一告警为 `accounts/tests.py:72` 既有 B105，0 跳过文件、0 行 `nosec`。 |
| `git diff --check` | 仅有 CRLF 转换提示。 |

A5 新增的 19 项 MySQL 专项随全量执行并全部通过，覆盖 InnoDB、历史外键、时间约束、有效时段、成员关系隔离和只读行为。专项未单独执行，27.670 秒为全量耗时。

### A5 独立 AI 评审

A 提供的评审结论为 P0、P1、P2、P3 均无可确认的增量缺陷。独立普通测试 120/120 通过，耗时 2.021 秒。全量发现 203 个唯一测试 ID，含 120 项普通测试和 83 项真实 MySQL 测试，既有 171 项测试全部保留。A 的真实 MySQL 全量结果、数据库检查、迁移一致性检查及 Bandit 结果见上节实测记录。

### A5 后续确认与联调

- 查询按 `[max(start_at, now), end_at)` 判断目标剩余区间，此口径待 A/C 确认。
- 生效前取消或终止时 `effective_end_at` 与 `terminated_at` 的具体赋值待写流程确认。
- 真实业务联调仍需验证请假审批与预约写入的并发互斥，以及审批、取消冲突预约、成功审计及必要通知的原子性。

## M2.A6.1 实验室创建申请及审批内部写服务

2026-12-11，分支 `feature/org-workflows`，起点 `fd7bc28`（A5），历史包含 `2294dd4`（A4）和 `a64c38f`（A1～A3 验收记录）。A6.1 状态为 `TESTED`，A 的真实 MySQL 全量复验、独立 AI 评审及定向复核均已完成。

- `org/services.py` 实现提交、批准、驳回。提交绑定当前有效 `BUSINESS` 并创建待审申请。有效 `ADMIN` 在平台范围重验待审申请，批准时依序创建实验室和申请人的首任负责人关系，再写回申请审批结果。驳回仅写申请评审信息。接口检查当前数据库账号、允许字段及对象状态，复用公共事务保存点。
- `org/test_lab_creation_services.py` 新增 8 项普通测试。`org/test_lab_creation_services_mysql.py` 新增 16 项真实 MySQL 测试，覆盖权限、真实主体绑定、终态保护、公共事务入口、整笔回滚、成员关系约束失败、双连接竞争及真实 NOTICE 联动。测试构造受控内部上下文。
- `docs/interfaces.md` 记录实际接口、行锁和异常契约，以及 A6.2 候选通知键、范围派生、AUTH/AUDIT 依赖及事件白名单。名称冲突、重复待审限制和禁用自动失效口径待全组确认。无效申请人无法获批，仍处于 `PENDING` 的记录可正式驳回。
- 关联 BR-ORG-03/13、BR-AUTH-03～05/08、UC-03、SEC-REQ-04/05/06/12/13/17/20/21/24。Session 重验及审计属于 A6.2 验收证据。本轮提供 ORG 和 NOTICE 的接口组合用例。

### A6.1 整改前离线检查

| 检查 | 实际结果 |
|---|---|
| `DiscoverRunner.build_suite()` 和 `DiscoverRunner.run_tests()`，verbosity 1 | 发现 227 个唯一测试 ID，保留 203 项基线。使用 Django dummy backend 运行 128 项普通测试，全部通过，2.325 秒，0 失败、0 错误、0 跳过。99 项 MySQL 用例仅发现。 |
| `call_command('check')`、`call_command('makemigrations', check=True, dry_run=True)` | Django dummy backend 下分别为 0 issues、`No changes detected`，仅核对模型与迁移文件一致性。 |
| Bandit 扫描 `org/services.py` 及两个新增测试文件 | 退出码 0，扫描 566 行，0 告警、0 跳过文件。 |
| `bandit -r accounts org equipment qualification reservation usage fault leave notice audit common config workflows tests` | 退出码 1，扫描 4870 行，High 0、Medium 0、Low 1。唯一告警为 `accounts/tests.py:72` 既有合成密码输入 B105，0 跳过文件。两次扫描在进程内关闭插件磁盘缓存。 |
| `git diff --check`、`git diff --cached --check` 及新增文件的 `git diff --no-index --check` | 无空白错误，`docs/PROGRESS.md` 有 CRLF 转 LF 提示。 |

### A 的 A6.1 整改前真实 MySQL 验收

以下为 A 在独立测试环境实测并提供的结果。

| 检查 | 实际结果 |
|---|---|
| 全量测试 | 227/227 通过，耗时 34.893 秒。包含 128 项普通测试和 99 项真实 MySQL 测试，0 失败、0 错误、0 跳过。独立测试库正常创建和销毁。 |
| A6.1 新增 MySQL 专项 | 16 项随全量执行并全部通过，未单独运行。 |
| `check --database default` | 0 issues。 |
| `makemigrations --check --dry-run` | `No changes detected`。 |
| 全量 Bandit 扫描 | 扫描 4870 行，High 0、Medium 0、Low 1。唯一告警为既有 B105，0 跳过文件、0 行 `nosec`。 |

### A6.1 独立 AI 评审及整改

- 独立评审发现 1 项 P2，P0、P1、P3 各 0 项。批准服务此前直接从待审申请复制名称和描述，可能将绕过提交校验的异常文本带入正式实验室。整改前用普通回归测试复现了纯空白名称、超长名称、超长描述三个子用例的失败。关联 UC-03、BR-ORG-03/13、SEC-REQ-13/20。
- `org/services.py` 在批准的首次业务写入前使用与提交相同的名称及描述校验。申请文本无效时抛出 `StateConflict` 并保留原申请。有效申请的原始文本按原样用于创建实验室。提交无效输入仍抛出 `InvalidInput`，数据库异常继续原样传播。
- 两个服务测试文件新增 4 项普通测试和 3 项真实 MySQL 测试，覆盖写入前拒绝、原申请完整保留、边界文本原样批准，以及仅有 `reviewed_at` 或仅有 `review_reason` 的待审申请同时被批准和驳回路径拒绝。普通测试验证实验室写入数据库异常继续传播。

| 整改后离线检查 | 实际结果 |
|---|---|
| `DiscoverRunner.build_suite()` 和 `DiscoverRunner.run_tests()`，verbosity 1 | 发现 234 个唯一测试 ID，逐一核对原 227 个 ID 均保留。使用 Django dummy backend 运行 132 项普通测试，全部通过，耗时 2.702 秒，0 失败、0 错误、0 跳过。102 项真实 MySQL 用例仅发现。 |
| `call_command('check')`、`call_command('makemigrations', check=True, dry_run=True)` | Django dummy backend 下分别为 0 issues、`No changes detected`。迁移检查覆盖模型与迁移文件。 |
| Bandit 扫描 `org/services.py` 及对应两个测试文件 | 退出码 0，扫描 697 行，0 告警、0 跳过文件、0 行 `nosec`。 |
| `bandit -r accounts org equipment qualification reservation usage fault leave notice audit common config workflows tests` | 退出码 1，扫描 5001 行，High 0、Medium 0、Low 1。唯一告警为 `accounts/tests.py:72` 既有 B105，0 跳过文件、0 行 `nosec`。两次扫描在进程内关闭插件磁盘缓存。 |
| `git diff --check` 及新增文件的 `git diff --no-index --check` | 无空白错误，`docs/PROGRESS.md` 有 CRLF 转 LF 提示。 |

### A 的 A6.1 整改后真实 MySQL 验收

以下为 A 在独立测试环境实测并提供的结果。

| 检查 | 实际结果 |
|---|---|
| 全量测试 | 234/234 通过，耗时 36.585 秒。包含 132 项普通测试和 102 项真实 MySQL 测试，0 失败、0 错误、0 跳过。独立测试库正常创建和销毁。 |
| 测试运行内 Django 系统检查 | 0 issues。 |
| 全量 Bandit 扫描 | 扫描 5001 行，High 0、Medium 0、Low 1。唯一告警为既有 B105，0 跳过文件、0 行 `nosec`。 |

### A6.1 独立 AI 定向复核

定向复核确认原 P2 已关闭，无新增缺陷。独立普通测试 132/132 通过，发现 234 个唯一测试 ID，整改前的 227 项全部保留。复核确认 A 的真实全量验收 234/234 通过，耗时 36.585 秒，包含 132 项普通测试和 102 项真实 MySQL 测试。Bandit 扫描 5001 行，High 0、Medium 0、Low 1，唯一告警为既有 B105。

### 后续待办

- A6.2 及完整 UC-03 的 AUTH、AUDIT 和 NOTICE 联调与验收。
- 账号禁用是否使待审创建申请自动转为 `INVALIDATED`，以及恢复后的处理规则待全组确认。

## M2.A7.1 实验室加入申请及审批内部写服务

2026-12-11，在 `feature/org-workflows` 的 A6.1 提交 `1743055` 上实现。涉及 UC-04 的加入部分、BR-ORG-01～04/08/10/11、BR-AUTH-03～05，以及 SEC-REQ-04/05/06/10/12/15/17/20/21/24 的相关部分。[接口及锁顺序](interfaces.md#a71-加入实验室申请内部写接口)

- `org/services.py` 提供提交、批准及驳回。提交以当前启用的业务账号作为申请人，在同一公共事务内检查当地成员及待审申请后新建申请。审批先验证当前当地负责人，再查询授权实验室内的申请。批准原子写入新成员关系和申请结果，重新加入保留历史关系。正式驳回记录审批人、时间和原因。
- 保留 A6.1 的 234 项测试，本轮新增 6 项普通测试及 23 项真实 MySQL 测试。后者覆盖独立连接竞争、成员及申请写入失败、真实 NOTICE 组合及回滚。新旧成员关系隔离可独立验证，QUAL、RES、LEAVE 联动由对应流程验收。

### A7.1 实施阶段离线检查

| 离线检查 | 实际结果 |
|---|---|
| Django `DiscoverRunner.build_suite()` 和 `run_tests()`，verbosity 1 | 发现 263 个唯一用例，其中普通测试 138 项、真实 MySQL 125 项。Django dummy backend 下普通测试 138/138 通过，0 失败、0 错误、0 跳过。125 项 MySQL 用例仅发现。 |
| `call_command('check')`、`call_command('makemigrations', check=True, dry_run=True)` | Django dummy backend 下为 0 issues 和 `No changes detected`，迁移检查核对模型与迁移文件。 |
| Bandit 扫描 `org/services.py` 及两个新增测试文件 | 退出码 0，0 告警、0 跳过文件。 |
| `bandit -r accounts org equipment qualification reservation usage fault leave notice audit common config workflows tests` | 退出码 1，High 0、Medium 0、Low 1。唯一告警为 `accounts/tests.py:72` 既有合成密码测试数据 B105。 |
| Git 工作区、暂存区及两个新增文件的空白检查 | 无空白错误。已有 `docs/development-guide.md` 修改保留，文件哈希与任务开始时相同。 |

### A 的 A7.1 真实 MySQL 验收

A 在既有独立 MySQL 测试环境中完成专项及全量验收，A7.1 状态为 `TESTED`。

| 检查 | A 提供的实际结果 |
|---|---|
| 加入申请 MySQL 专项 | 23/23 通过，耗时 7.088 秒。 |
| 全量测试 | 263/263 通过，耗时 40.220 秒，含 138 项普通测试及 125 项真实 MySQL 测试。 |
| 两次测试运行 | 0 失败、0 错误、0 跳过。Django 系统检查均为 0 issues，独立测试库正常创建及销毁。 |

Bandit 及模型与迁移文件一致性以此前的实施阶段离线检查记录为准。

### A7.1 独立 AI 评审

- P0/P1/P2/P3 均无可确认的增量缺陷。
- 独立发现 263 个唯一测试 ID，含 138 项普通测试及 125 项真实 MySQL 测试，原 234 项测试均保留。A6.1 和 A7.1 普通服务测试 18/18 通过，耗时 0.035 秒。未发现共享辅助函数破坏 A6.1 行为。
- 评审核对了 A 的真实 MySQL 验收记录。专项 23/23 通过，耗时 7.088 秒。全量 263/263 通过，耗时 40.220 秒，0 失败、0 错误、0 跳过。

### 后续待办

- A6.2、A7.2 的真实 Session 重验、AUDIT 和 NOTICE 联调待完成。A7 与 UC-04 的整体验收留待后续。
- A7.2 建议新增收件人集合反例测试。在提交工作流中同时安排多名有效当地负责人、当地普通成员、已禁用或成员关系已终止的当地负责人、其他实验室负责人和平台管理员。断言 `LAB_JOIN_SUBMITTED` 的实际收件人集合与全部有效当地负责人完全一致，覆盖漏发和误发。批准、驳回结果的收件人集合应仅包含实际申请人。
- 禁用申请人的待审申请仍允许有权负责人正式驳回，批准因申请人资格无效而拒绝。禁用时是否转 `INVALIDATED` 和恢复后的最终处理尚待全组确认。

## M2 ORG 公共接口补充：有效负责人通知接收人查询

2026-12-12，状态 `TESTED`，A 真实 MySQL 全量验收及独立 AI 评审通过，待 B/C 人工评审。工作目录为 `F:\Projects\lab-safety-org-leaders`，分支 `feature/org-leader-recipients`；起始工作区干净，HEAD 与本地 `origin/main` 均为 `1104fd5f10ce557e359b755273ddb0b9850b8901`。本任务按 B/C 人工评审提出的复用需求补充接口，不进入 A6.2/A7.2，不变更需求基线。

- `org/selectors.py` 新增 `get_effective_leader_user_ids(lab_id: int) -> list[int]`，与有效计数共用 `_effective_lab_leaders`。返回有效当地负责人的 User 主键升序列表，筛选口径和现有权限、正式数、单负责人例外保持一致；缺失、归档或无有效负责人返回空列表。无缓存、写入、行锁及通知副作用，数据库异常原样传播。
- `docs/interfaces.md` 记录内部调用及公共事务、必要 User 锁顺序、锁后接收人集合重查与授权前置条件；USAGE 的使用者兼任负责人排除规则由具体 workflow 实施。
- 对应测试仅修改 `org/test_permissions.py` 与 `org/test_permissions_mysql.py`，复用既有数据和 `MySQLTransactionTestCase`，新增 5 项普通测试、6 项真实 MySQL 回归测试；既有计数断言增加接收人数量一致性检查。覆盖主键排序与 User/关系 ID 区别、范围隔离、禁用/ADMIN 排除、临时登录锁定保留、降级及结束关系后的即时变化、空结果、只读无锁及数据库错误传播。
- 追踪：BR-ORG-01/02/05、BR-AUTH-03、BR-QUAL-12、BR-USAGE-18、BR-FAULT-11、BR-NOTICE-11 及 MVP 通知事件清单；UC-04/11/13/17/21/22；SEC-REQ-04/05/06/12。接口提供接收人查询，认证、对象授权及通知原子性仍由实际 workflow 联调验收。

### 实现阶段实际离线检查

指定的 `F:\Projects\lab-safety-management.venv` 不存在，复用现有 `F:\Projects\lab-safety-management\.venv\Scripts\python.exe`，未安装依赖。离线命令通过 PowerShell here-string 管道传入 Python；仅在该 Python 进程中设置占位环境变量并将数据库后端替换为 Django dummy，不读取数据库凭据、不连接数据库、不执行开发库迁移。

| 实际执行内容 | 结果 |
|---|---|
| `DiscoverRunner.run_tests()`，标签为 `accounts.tests common.test_context common.tests leave.tests notice.tests org.test_approvals org.test_permissions org.tests` | 125/125 通过，2.831 秒，0 失败、0 错误、0 跳过。 |
| `DiscoverRunner.build_suite()` | 214 个唯一测试 ID：125 项普通测试、89 项真实 MySQL 测试；该次离线检查未执行 MySQL 测试；A 的全量实测结果见下节。 |
| 对 `git show origin/main:<测试文件>` 和当前测试文件进行 AST 方法名集合比较 | 基线 203 项全部保留，当前 214 项，新增 11 项。 |
| `call_command('check')` | `System check identified no issues (0 silenced).` |
| `call_command('makemigrations', check=True, dry_run=True)` | `No changes detected`；仅模型/迁移文件一致性检查。 |
| `git diff --check`、`git diff --cached --check` | 无空白错误；仅有 Windows CRLF 转 LF 提示。 |

离线初始化顺序为：先将 `DJANGO_SETTINGS_MODULE=config.settings`、`DJANGO_SECRET_KEY` 及三个必需的 `MYSQL_*` 变量设为非空占位值，再将 `settings.DATABASES` 设为 `{'default': {'ENGINE': 'django.db.backends.dummy'}}`，随后 `django.setup()`；执行上述管理命令和普通测试标签。

### A 的真实 MySQL 全量验收与 Bandit

以下结果由 A 在现有环境实测并提供，本次仅补录工程记录，未重复运行测试或扫描。

| 验收项 | 实际结果 |
|---|---|
| 真实 MySQL 全量回归 | 214/214 通过，31.949 秒，含 125 项普通测试和 89 项真实 MySQL 测试；0 失败、0 错误、0 跳过。 |
| Bandit 全量扫描 | 扫描 4444 行，High=0、Medium=0、Low=1。唯一告警为既有 `accounts/tests.py:72` 的 B105 测试口令；0 跳过文件、0 抑制行。 |

### 独立 AI 评审及 P3 文档整改

独立 AI 评审通过：P0=0、P1=0、P2=0、P3=1。唯一 P3 为 `docs/interfaces.md` 和 `docs/PROGRESS.md` 的验收状态未同步。本次已补录 A 的真实 MySQL 全量验收、Bandit 及独立 AI 评审结论，将两处任务状态同步为 `TESTED`，删除过时的待 MySQL 验收描述，P3 文档整改完成。待 B/C 人工评审，独立 AI 评审不替代人工评审。

### 后续联调与本次范围

实际通知 workflow 仍须验证公共事务内接收人范围确定、必要 User 按序加锁及锁后重查的并发行为，以及业务变更、成功审计、必要通知的原子性；查询接口测试及独立评审不代表这些业务联调已完成。

本次仅修改 `docs/interfaces.md` 和 `docs/PROGRESS.md`，保留既有业务代码与测试变更，未重复运行测试，未修改主开发 worktree 文件，未自动 commit、push、merge 或创建 PR。文档交付检查为 `git diff --check`、`git diff --stat` 和 `git status -sb`。

## common 共享外层事务结果判定

2026-12-12，`feature/common-transaction-outcome`，基线 `9d4e864`。当前状态 `TESTED`，第二轮独立 AI 复核通过，B/C 人工评审待完成。本任务为 PR #8 剩余 P1 提供 common 侧依赖，AUTH 参考提交为 `dab6390`。PR #8 的 AUTH 适配、复测及关闭由 B 完成。

- [common 接口](interfaces.md#2-commona)提供 `observed_outer_transaction(*, request_id=None)`，共用外层事务回执、连接清理及异常分类。`business_transaction` 包装该入口并持有全局写锁。共享占用覆盖连接检查到退出回调，业务权限在当前连接取得全局锁后授予，在退出和回调前撤销。
- 关联 UC-01、BR-AUTH-01/05、BR-AUDIT-02/06/18/19 和 SEC-REQ-21。成功审计与关键写入同事务，确认未提交后才可记录相应失败。UNKNOWN 仅记允许的运行日志，交由调用方按当前权限核实，不自动重放。已确认提交的后续异常继续按已提交处理。
- 保留原有测试 ID 和断言。新增 16 项普通测试，覆盖回执发布、事务进入及回滚、双向重入、业务权限隔离、提交异常和清理失败、回调异常、连接关闭与日志白名单。新增 3 项 MySQL 测试，覆盖缺全局锁记录时的写入提交及权限隔离、实际回滚、另一连接持有全局锁时共享事务仍可提交。

| 检查 | 实际结果 |
| --- | --- |
| `DiscoverRunner.build_suite()` 基线与修改后比较 | 基线 226 个唯一 ID（131 普通、95 MySQL）。修改后 245 个（147 普通、98 MySQL），保留全部基线 ID。 |
| 原 common 测试 AST 比对 | `common/tests.py` 原 44 项、`common/test_transactions_mysql.py` 原 13 项测试方法体均相同。普通事务测试的 `setUp` 原样移入共享测试基类。 |
| `DiscoverRunner.run_tests()` 运行全部普通测试 ID | 147/147 通过，2.805 秒，0 失败、0 错误、0 跳过。提交故障注入使用 Django 5.2.20 MySQL wrapper、真实 `atomic` 和替身驱动。 |
| 进程内 dummy backend 执行 `check`、`makemigrations --check --dry-run` | 0 issues，`No changes detected`。迁移检查覆盖模型与迁移文件的一致性。 |
| `git diff --check`、`git diff --cached --check` | 通过。 |
| `python -B -m bandit -r accounts org equipment qualification reservation usage fault leave notice audit common config workflows tests` | 等待无输出后中止，本轮无扫描结果。未修改虚拟环境或缓存配置，交由 A 人工复跑。 |

初版离线核对期间未连接 MySQL。初版实库结果见下方历史验收记录。

### 第一轮独立评审与定向整改

2026-12-12，沿用 `feature/common-transaction-outcome` 和未提交实现，基线 `9d4e864`。第一轮独立评审发现 1 项 P1、2 项 P2、1 项 P3。该轮整改完成时状态为 `IMPLEMENTED`，A 复验尚未执行。关联 PR #8 的 common 依赖、BR-AUDIT-18/19 和 SEC-REQ-21，AUTH 接入仍待 B 完成。

- P1 将退出观察绑定到进入外层 `atomic` 后的原始驱动连接。COMMIT 确认后、回滚开始前或异常关闭连接前恢复 wrapper 方法，避免重连和提交回调中的独立事务被计入原回执。用真实 Django `atomic`、`connection_created` 和两个替身驱动复现三条路径。整改前均误报 `PostCommitError`。整改后，COMMIT 抛 `InterfaceError`、COMMIT 与补偿回滚均失败两条路径保持 `UNKNOWN`。事务体拒绝且回滚失败时，原连接未调用 COMMIT，原拒绝透传，回执保持 `ROLLED_BACK`。三个用例均确认新连接独立提交一次，以及信号运行前原方法已恢复。
- 两项 P2 分别覆盖日志处理器抛 `RuntimeError` 或 Django `OperationalError` 后仍收到 `CommitOutcomeUnknown`，以及预检连接信号失败后关闭未完成初始化的连接。即使关闭本身报错，仍透传原初始化异常并释放占用。下一次进入重新初始化。日志保护限于普通异常，`KeyboardInterrupt` 仍传播。
- P3 补明提交后回调只有普通异常传播出 Django 时才包装为 `PostCommitError`。回归确认 `robust=True` 的普通异常被 Django 捕获后，后续回调继续执行，事务正常返回 `COMMITTED`。必要写入在事务体完成，回调与异常禁止携带敏感数据。

| 本轮检查 | 实际结果 |
| --- | --- |
| `DiscoverRunner.build_suite()` 与整改前工作树对比 | 245 个既有 ID 全部保留，共 252 个唯一 ID。普通测试由 147 增至 154 项，MySQL 保持 98 项。AST 指纹核对确认两个 common 事务测试文件中既有方法及断言均保留。 |
| 新增用例及 `DiscoverRunner.run_tests()` 全部普通测试 | 专项 7/7 通过。普通测试 154/154 通过，2.705 秒，0 失败、0 错误、0 跳过。 |
| 离线 `check`、`makemigrations --check --dry-run` 和 Git 空白检查 | 进程内 dummy backend 报 0 issues 和 `No changes detected`。工作树和暂存区空白检查通过。 |

初版实库 245/245 通过及 Bandit 扫描 4961 行是用户提供的历史验收证据。定向整改阶段执行离线核对，整改后 A 的实库与 Bandit 结果单独记录如下。

### A 的整改后验收与第二轮独立复核

原 226 项基线测试全部保留。初版新增 19 项，定向整改新增 7 项，最终共 252 个唯一测试 ID，含 154 项普通测试和 98 项真实 MySQL 测试。

| 验收项 | 实际结果 |
| --- | --- |
| A 在 Windows 真实 MySQL 环境的全量测试 | 252/252 通过，34.102 秒，0 失败、0 错误、0 跳过。 |
| Django 数据库检查与迁移一致性 | 数据库检查通过，迁移一致性检查无变化。 |
| Bandit | 扫描 5130 行，High 0、Medium 0、Low 1。唯一告警为既有 `accounts/tests.py:72` 的 B105 合成测试口令。0 跳过文件、0 抑制行。 |
| 第二轮独立 AI 复核 | 确认第一轮的 1 项 P1、2 项 P2、1 项 P3 均已关闭，无新增缺陷。普通测试 154/154 通过，2.628 秒，整改专项 7/7 通过。两个事务入口各复测三条重连异常路径，共六次通过。共享接口与既有业务事务契约保持兼容。 |

### 后续事项

- AUTH 接入尚未完成，PR #8 的 P1 尚未正式关闭。
- 真实网络级 COMMIT 回执丢失实验仍为独立待办。

### PR #13 与 main（e1ff633）的集成验收

2026-12-12，`feature/common-transaction-outcome` 合入 `origin/main`（`e1ff633`）后的待提交合并状态。唯一冲突是 `docs/PROGRESS.md` 末尾的追加记录，已完整保留双方历史，先 PR #11，后 PR #13。`docs/interfaces.md` 自动合并正确，保留第 2 节共享事务接口和第 4 节有效负责人查询接口。合并过程中未额外修改 `common` 或 `org` 的业务代码及测试。

| 验收项 | 实际结果 |
| --- | --- |
| A 在真实 MySQL 环境的全量测试 | 263/263 通过，30.470 秒，0 失败、0 错误、0 跳过。 |
| 数据库检查 | 0 issues。 |
| 迁移一致性检查 | `No changes detected`。 |
| Git 暂存区空白检查（`git diff --cached --check`） | 通过。 |

本轮未重新执行 Bandit 或独立 AI 评审。

## B 的 AUTH 事务适配及 Cookie 决议验收（2026-12-12）

初次验证工作树以 AUTH 提交 `dab6390fb9d801f291b37039cf8263c8aa5f3864` 为基础，在本地合入 PR #13 提交 `73a34c7ccef1145a3229b0e7e6b1ce6b03a8ce64` 后叠加 AUTH 适配及响应回归。PR #13 正式合并后，PR #8 分支同步到 main `2a73bbbb5f44383239cf1aa0af7219f644c2a4eb`，保留 A 和 B 的验收记录。

### 公共接口与 Cookie 决议

A 已确认 Cookie 处理口径。独立 AUTH 事务使用 `observed_outer_transaction`，账号与 Session 的行锁仍由 AUTH 取得。事务管理错误、UNKNOWN 及提交后异常保留各自语义。失效、退出和改密响应依赖服务端撤销或拒绝，不删除同名 Cookie，避免旧响应晚到后清除新登录。当前生产代码只有成功登录入口设置 Session Cookie，自定义中间件响应阶段不保存 Session、不改写 Cookie。

回归覆盖旧失效响应和旧注销响应晚于新登录响应到达，浏览器最终仍保留新登录标识；数据库用例覆盖注销后旧请求无法恢复 Session、改密后旧版本拒绝及当前有效性重验。公共契约详见 interfaces.md 第 3 节。

### 实际验证与环境

Windows x86_64，项目独立 Python 3.13.2 虚拟环境，Django 5.2.20，mysqlclient 2.3.2，MySQL Server 8.0.46/InnoDB。MySQL 验证使用随机本机端口和全新数据目录，Django 测试账号仅获本次随机测试库权限。开发库未连接、未迁移。测试库成功创建、应用迁移、销毁，临时服务已停止并移除数据目录。

| 验证 | 结果 |
| --- | --- |
| 前一轮 AUTH 适配离线回归 | 205/205 通过，1.549 秒 |
| 前一轮 AUTH 独立 MySQL 回归 | 14/14 通过，14.173 秒，0 失败、0 错误、0 跳过 |
| 本次记录证据时复跑离线回归 | 205/205 通过，1.597 秒，0 失败、0 错误、0 跳过 |
| 本次独立 MySQL 复跑 | 14/14 通过，14.614 秒，0 失败、0 错误、0 跳过 |
| Django check / 离线迁移一致性 | 0 issues / No changes detected |

离线测试标签为 `accounts.tests accounts.test_inputs accounts.test_authentication accounts.test_transaction_outcome audit.tests common.tests common.test_context org.tests org.test_permissions org.test_approvals leave.tests notice.tests equipment.tests`。真实 Django atomic 与替身 MySQL 驱动用于提交边界注入，直接 MySQLdb.connect 被禁止；重连替身测试可正常执行。实库命令目标为 `python manage.py test accounts.test_authentication_mysql --noinput --verbosity 2`，临时运行配置明确设置随机 `TEST.NAME` 及独立实例连接。

本地实际执行器为仓库外 `work/run_auth_offline.py` 和 `work/run_auth_mysql_isolated.py`，使用本项目 `.venv/Scripts/python.exe`。完整终端记录保留在 `work/auth13-offline-verification.log`、`work/auth13-mysql-verification.log`。提交基础、依赖、Python/Django 版本及验证文件 SHA-256 留存于 `work/auth13-verification-manifest.json`。关键生产文件摘要如下，均为本次被测工作树内容：

| 文件 | SHA-256 |
| --- | --- |
| accounts/services.py | `026e3376b9ab2fcf281e9a988a57ad034c42363a95f11015e7ea6734bab8c939` |
| accounts/middleware.py | `88b3d250fc6af655be8a5f5ca0edc335db8afd04b2168c6ecdab8e8de559542d` |
| accounts/views.py | `464bea0ec86d923734eb015ab1be3fa39fedde75355d0aabda27f4b27f80a99c` |

### 同步正式 main 后复验

以 main `2a73bbbb5f44383239cf1aa0af7219f644c2a4eb` 和原 PR #8 HEAD `dab6390fb9d801f291b37039cf8263c8aa5f3864` 为双亲，保留原 AUTH 整改。本次复验的 Git 文件树为 `919e7038d62f6cc336c9c7d8f6b0e8887d479b47`。复验后仅在本文件补记结果。

| 验收项 | 实际结果 |
| --- | --- |
| 独立 MySQL 8.0.46/InnoDB 全量 `manage.py test --noinput --verbosity 2` | 328/328 通过，含 210 项离线用例和 118 项实库用例，耗时 27.848 秒，0 失败、0 错误、0 跳过。 |
| 上述标签的离线回归 | 210/210 通过，1.653 秒。 |
| Django 系统检查、空测试库应用迁移及离线迁移一致性 | 0 issues，23 项迁移成功，`No changes detected`。 |

环境为 Windows AMD64、Python 3.13.2、Django 5.2.20、mysqlclient 2.3.2。分别使用 `work/run_auth_offline.py` 与 `work/run_auth_integrated_mysql.py` 执行，后者仅连接新建的本机 MySQL 实例。开发库未连接，测试库及临时实例均已清理。A 的最新 HEAD 复核与集成验收待执行。

真实网络级 COMMIT 回执丢失实验仍待完成。

## PR #8 末轮整改（2026-12-12）

基准 `5f005e6` 的独立复核已关闭原五项问题。P1 两项为 AUTH 事务结果判定、默认改密命令，P2 两项为登录失败匿名审计、Session 公共接口，P3 为旧响应不删除同名 Session Cookie。整改前 B 与 A 分别完成 328/328 全量测试（27.848 秒、58.179 秒）。这些结果仅适用于整改前版本。

A 完成三项收尾工作，本轮整改状态为 TESTED。

- 拒绝默认 `createsuperuser`，引导使用 `create_platform_admin`，补充命令解析及拒绝测试。
- 明确 `record_event` 的返回值与成功、失败写入契约，审计实现保持不变。
- AUTH 页面区分结果未知、提交后异常、确认未提交及内部事务管理错误，补充状态码、提示及 Session Cookie 回归测试。

### A 的实际验收结果

- 全量测试 333/333 通过，耗时 55.684 秒，0 失败、0 错误、0 跳过。其中普通测试 215 项，真实 MySQL 测试 118 项。
- 数据库检查返回 `0 issues`，迁移一致性检查返回 `No changes detected`。
- Bandit 扫描 6787 行，H0/M0/L11，跳过文件 0 个，抑制行 0 行。11 项告警均与整改前一致，无新增告警。
- `git diff --check` 通过。

### 独立增量复核

新增五项测试 5/5 通过，原 328 项测试完整保留。本轮未修改 common、AUTH 核心服务、审计服务、锁顺序及 Cookie 机制。新增三项整改全部通过复核，连同原五项，八项评审问题均已关闭，无新增阻塞性缺陷。

人工批准和合并仍待完成。真实网络级 COMMIT 回执丢失实验仍待完成。

## C 线基础验收

截至 2026-12-12，[PR #15](https://github.com/AliceChennnn/lab-safety-management/pull/15) 的 `4db3d89` 基于已合入 EQUIP #10 的 `main`（`9d4e864`）。RES、USAGE 和 FAULT 的基础模型、迁移及内部只读查询已通过分支验收。环境为 macOS arm64、Python 3.13.12、Django 5.2.20 和独立 MySQL 8.0.46/InnoDB。

| 命令 | 实际结果 |
| --- | --- |
| `python manage.py check --database default` | 系统检查无问题。 |
| `python manage.py makemigrations --check --dry-run` | 模型与迁移一致。 |
| `python manage.py migrate --noinput` | 独立空库应用全部 26 项迁移，包含 `fault.0002_initial`。建成 25 张 InnoDB 表。 |
| `python manage.py test --noinput --verbosity 2` | 255/255 通过，0 失败、0 错误、0 跳过，耗时 9.424 秒。新增 29 项，其中 7 项普通测试、22 项真实 MySQL 测试。独立测试库 `test_labsafetyc` 正常创建及销毁，测试后查询确认已清理。 |

验收范围包括时段约束、实际占用、请假冲突查询及开放故障唯一性。当前及本人历史记录的访问授权、真实 Session 重验和写流程仍待联调与验收。

2026-12-12 的分支记录。PR #15 已转为 Ready for review，HEAD 保持 `4db3d89`。本地 `feature/res-usage-fault-services` 已完成时段分配与释放、使用异常状态记录、故障首报及去重三项内部能力，代码尚无独立提交。macOS arm64、Python 3.13.12、独立 MySQL 8.0.46 上运行 `python manage.py test --noinput --verbosity 2`，全量 276/276 通过，0 跳过，新增 21 项真实 MySQL 测试。

### PR #15 评审整改

2026-12-13，PR #15 源分支同步 `origin/main`（`4a8739e`）。半开区间用例的两笔预约均与实际写入的 30 分钟时段一致。新增 `ActiveUsage` 单设备双连接测试，使用不同使用记录验证未提交时锁等待，同一竞争连接在持锁方提交后重试得到 1062，持锁方回滚后重试成功。两种结果均核对最终唯一占用归属。

- 在 macOS arm64、Python 3.13.12、Django 5.2.20 和独立 MySQL 8.0.46/InnoDB 上，`python manage.py check --database default` 和 `python manage.py makemigrations --check --dry-run` 通过。空库应用 28/28 条迁移，建立 28 张 InnoDB 表。
- `python manage.py test --noinput --verbosity 2 reservation usage fault tests.test_c_foundation_mysql` 专项 **30/30** 通过，其中 7 项普通测试和 23 项真实 MySQL 测试，耗时 4.741 秒。全量 `python manage.py test --noinput --verbosity 2` **506/506** 通过，耗时 25.437 秒。两次均无失败、错误或跳过，测试库已销毁。

### P08 预约取消与到期接口

2026-12-14，`feature/reservation-cancellation-expiry` 基于 `main`（`fc05de5`），内部接口为 TESTED。关联 UC-14、BR-RES-19～26、BR-LEAVE-17/20、BR-ORG-08/16、BR-FAULT-14/25 和 SEC-REQ-09/10。已实现已授权范围内的未执行预约筛选、批量取消、SYSTEM 到期和相应时段释放。触发流程负责按实际变更 ID 组合审计与通知。完整 LEAVE、ORG、FAULT 及统一调度联调待接入。

- macOS arm64、Python 3.13.12、Django 5.2.20、独立 MySQL 8.0.46/InnoDB。执行 `python manage.py check --database default` 和 `python manage.py makemigrations --check --dry-run`，系统检查无问题且迁移一致。空库 `python manage.py migrate --noinput` 应用 28/28 条迁移。
- 执行 `python manage.py test --noinput --verbosity 2 reservation.test_reservation_lifecycle_mysql`，专项 9/9 通过，耗时 0.288 秒。覆盖半开区间、跨实验室、到期边界、实际占用保留、幂等、批量回滚和独立到期保存点。
- 执行 `python manage.py test --noinput --verbosity 2`，全量 637/637 通过，耗时 35.859 秒。专项与全量均无失败、错误或跳过，测试库已销毁。Git 空白检查和改动 Python 文件的 Bandit 扫描通过。

### M2.C04～C13 剩余实现与模块定向验收

2026-12-15，`feature/m2-c-res-usage-fault` 基于取消及到期 PR #35（`049d8ca`）。C04/C05/C06 内部服务、C08 真实故障首报、C10～C12 页面及权限回归已实测，覆盖 UC-13～18、BR-RES-01～28、BR-USAGE-01～31 和 BR-FAULT-01～12。正常预约、开始和结束 workflow 已接好公共事务、真实 Session、资格、请假等接口，等待 B 的普通 RES/USAGE 成功审计动作及 A 的 NOTICE 对象绑定。当前缺少正式审计动作时拒绝相应写入。C13 的正式成功链路与 P09 验收待依赖合入。

- macOS arm64、Python 3.13.12、Django 5.2.20、独立 MySQL 8.0.46/InnoDB。系统检查无问题，`makemigrations --check --dry-run` 无差异，首次空库应用 30/30 条迁移，测试库运行后已销毁。
- `python manage.py test --noinput --verbosity 2 reservation usage fault workflows.test_reservation_m2_mysql workflows.test_fault_mysql audit.test_res_leave_mysql org.test_lab_pages_mysql equipment.test_pages_mysql notice.test_notification_pages_mysql` 定向 **122/122** 通过，耗时 18.862 秒，0 失败、错误或跳过。
- 真实 MySQL 用例覆盖实际占用、互斥时段、独立到期审计和通知随拒绝保留、实际故障首报的停约与异常、必要通知失败时的共同回滚。页面测试覆盖所属范围、CSRF、XSS、预约冲突 409、故障未知结果和负责人代结束的状态查询。延期补齐普通预约与使用成功审计后，需通过真实 Session、页面和正式 AUDIT/NOTICE 跑完整闭环。

### M2.C13 真实 workflow 定向回归与 NOTICE 合成预验

2026-12-15，C 测试提交 `3489d5e`（PR #36），同步 `main` `fe3c7c7`，包含 #35、#37 和 #38。NOTICE 还使用 PR #39 `c0485ae` 临时合成预验。正式 C13 仍为 IN_PROGRESS，待 #39 合入并在共同基线复验。通知目标链接与权限回归由 A 后续交付，P09 单独组织全组集成和全量回归。

- 已合入 #38 的基线运行新增 C13 定向测试 **18/18 通过**，5.267 秒。测试采用真实 Session，覆盖实际资格授予、人工预约到开始和结束的正常链路、两种取消原因与审计脱敏、负责人代结束、SYSTEM 超时去重、双连接竞争同一预约时段或审批、等待 User 锁时撤权、过时培训版本及完整原预约区间资格。模拟实际 AUDIT 或必要 NOTICE 写入失败时，核对业务状态、时段、异常、审计和通知一并回滚。
- 与 #39 的代码合成后，C、AUDIT、C NOTICE 绑定和相邻页面定向 **201/201 通过**，25.553 秒。两轮均为 0 失败、错误或跳过。macOS arm64、Python 3.13.12、Django 5.2.20、独立 MySQL 8.0.46/InnoDB，系统检查通过、迁移一致、空库迁移 30/30，测试库已销毁。

```sh
python manage.py test --noinput --verbosity 2 \
  workflows.test_reservation_c13_mysql workflows.test_usage_c13_mysql \
  workflows.test_reservation_c13_parallel_mysql workflows.test_reservation_c13_approval_mysql \
  workflows.test_c13_session_qualification_mysql
python manage.py test --noinput --verbosity 2 \
  audit reservation usage fault workflows.test_reservation_m2_mysql workflows.test_fault_mysql \
  workflows.test_reservation_c13_mysql workflows.test_usage_c13_mysql \
  workflows.test_reservation_c13_parallel_mysql workflows.test_reservation_c13_approval_mysql \
  workflows.test_c13_session_qualification_mysql notice.test_c_notifications_mysql \
  org.test_lab_pages_mysql equipment.test_pages_mysql notice.test_notification_pages_mysql
```

### M2.C13 PR #36 独立审计与到期回执整改

2026-12-15，C 代码和测试提交 `f808cfd`，基于 `main` `fe3c7c7`。业务拒绝及确认回滚的失败在事务退出后独立审计，预约自然到期校验实际审计和通知回执。三项原回归将断言精确到成功审计，以便同时保留本次新增的拒绝或失败记录。

- 独立 MySQL 8.0.46/InnoDB、macOS arm64、Python 3.13.12、Django 5.2.20。C 分支定向 **30/30** 通过（3.615 秒）。与 #39 `c0485ae`、#41 初版 `a4032f6` 的临时合成定向 **34/34** 通过（3.795 秒）。#41 更新到 `3437c83` 后，临时合成中新增的 5 项真实 AUDIT 契约预验 **5/5** 通过（0.222 秒），覆盖 SYSTEM 到期先提交、必要通知故障下的事务回滚、代结束归因、首报拒绝以及权限拒绝仅写 `PROTECTED_ACCESS`。
- #39 合入 `main` `15e6f3e` 后，PR #36 同步到 `811ef06`。在共同基线重跑上节第一组 C13 workflow 测试，**18/18** 通过（5.420 秒）。覆盖正常预约和使用链路、并发预约与审批、Session 锁内重验、资格原区间及必要审计或通知失败的回滚。
- 各轮均无失败、错误或跳过。Django check、迁移一致性、空库首次迁移 30/30、Git 空白检查和本次 C 生产文件 Bandit 检查通过，Django 测试库销毁，独立实例已停止。
- C13 保持 IN_PROGRESS，待 #41 合入后在共同基线验收独立拒绝与失败审计。C 线 NOTICE 目标链接归 P09 验收，本轮未运行 P09 全量回归。

```sh
python manage.py test --noinput --verbosity 2 \
  workflows.test_c_operation_audit_mysql workflows.test_c_expiry_receipts_mysql \
  workflows.test_reservation_m2_mysql workflows.test_fault_mysql workflows.test_usage_c13_mysql
# 临时合成预验使用相同定向范围，并增加各动作实际写入的契约测试。
python manage.py test --noinput --verbosity 2 workflows.test_c_independent_audit_contract_mysql
```

### M2.P09 通知目标与真实业务完整链（C，验收进行中）

- PR #36 已在 `52414ea24cf423d12940c4a2e8eaf281b3cd91ea` 合入。RES、USAGE、FAULT 通知目标复用真实详情页范围；旧成员关系、降权、已归档或当前对象范围不匹配时只显示本人消息。
- macOS arm64、Python 3.13.12、Django 5.2.20、独立 MySQL 8.0.46/InnoDB，链接及直接影响页面 **6/6** 通过，0 跳过（0.575 秒）。`tests.test_m2_integration_mysql` 通过 **1/1**，0 跳过（0.328 秒）。完整链通过真实 CSRF 页面执行注册、登录、创建及加入实验室、添加类别与设备、申请并批准资格、人工预约、开始和确认结束、独立故障首报、审计及通知跳转。测试采用固定的半小时时段，并推进业务时钟进入预约窗口。
- 首轮全量在 `9d71848` 发现 8 项断言失败。修正完整链的时段对齐，更新 C13 的独立审计断言，分别核验成功、业务拒绝、明确回滚后的失败，以及原有状态、时段和通知回滚。八项定向整改 **8/8** 通过，0 跳过（2.082 秒）。
- 整改提交 `f7768cf2222842f7616896faa9b10793ec48b387` 在同一环境执行 `python manage.py test --noinput --verbosity 2`，真实 MySQL 全量 **1166/1166 通过，104.210 秒，0 失败、0 错误、0 跳过**。本次全量覆盖真实页面主链及既有跨实验室、撤权、并发、业务拒绝、审计和通知失败回滚反例。
- Django check、迁移一致性、空库迁移 **32/32** 通过，临时 MySQL 实例和测试库已清理。Windows 同提交复验及 PR #60 代码评审见 2026-12-19 P09 补录。

### M2.C13 PR #36 共同基线收口（C，TESTED）

2026-12-16，PR #36 同步 `main` `95433cc`，包含 #41 的独立审计契约及 #42～#54 已合入增量。合并解决 `common/page_responses.py`、`config/urls.py` 和 `docs/interfaces.md` 三处冲突。保留 RES 冲突 409、故障查询提示、AUDIT 404 拒绝留痕，以及 RES、USAGE、FAULT、LEAVE、AUDIT 路由。

- C 定向验收提交 `3ce4ac2`。macOS arm64、Python 3.13.12、Django 5.2.20、独立 MySQL 8.0.46/InnoDB 上 **20/20 通过**，1.828 秒，0 失败、0 错误、0 跳过。Django check、迁移一致性及空库迁移 **31/31** 通过，临时测试库和实例已清理。
- 按真实 AUDIT 契约断言 SYSTEM 预约到期与业务拒绝独立落库、确认回滚后仅记录失败审计、代结束操作归因、首报拒绝和权限边界。验证提交结果不明或提交后异常不补记业务失败。新增未知表单字段拒绝及无有效负责人仍保留首报、停约、审计和实际占用的回归。
- 既有成功链、并发审批、Session 锁内重验和资格完整区间证据沿用上节。C13 为 TESTED，#36 待交叉评审。A 的 C 线 NOTICE 跳转与全组完整链归 P09，当前未执行 P09。
- #51、#55 合入后同步 `main` `9ade2cc`，解决 `config/urls.py` 的并行路由冲突，保留既有 C 路由与新增公告路由。一次性 MySQL 同环境执行 `notice.test_announcement_pages.AnnouncementPageTests`、公告六项手工 POST 路由用例、系统公告审计/回滚用例及 C 的使用和故障页面各一项，**7/7 通过**，0.356 秒，0 失败、0 错误、0 跳过。Django check、迁移一致性及空库迁移 **32/32** 通过，临时测试库和实例已清理。

```sh
python manage.py test --noinput --verbosity 2 \
  workflows.test_c_independent_audit_contract_mysql \
  workflows.test_c_operation_audit_mysql.CIndependentAuditTests.test_unknown_commit_keeps_the_real_success_audit_without_replay_or_failed_audit \
  workflows.test_c_operation_audit_mysql.CIndependentAuditTests.test_post_commit_exception_is_not_a_failed_business_operation \
  workflows.test_fault_mysql.FirstFaultWorkflowMySQLTests.test_first_report_with_no_effective_leader_keeps_the_safety_writes \
  reservation.test_m2_pages_mysql \
  fault.test_pages_mysql \
  audit.test_query_pages_mysql.AuditQueryPageMySQLTests.test_denied_queries_return_expected_status_and_record_one_safe_denial \
  leave.test_workflows_mysql.LeaveWorkflowTests.test_pages_csrf_strict_fields_escaped_reason_and_target_revocation
```


## M2.A6.2 / A7.2 共享事务协调基础

2026-12-12，`feature/org-workflows`，起点 `16a98b2`。共享基础 `TESTED`，两项完整 workflow 均为 `IN_PROGRESS`。关联 UC-03/04、BR-ORG-01～04/11/13、BR-AUTH-02～05/08、SEC-REQ-03～06/17/19/20/21/24。[接口及锁顺序](interfaces.md#a62--a72-共享事务协调基础)

- `workflows/org_context.py` 复用 P02 公共事务、P03 的 Session 锁、重验和续期，以及 P01 的有效负责人查询。按四种操作在业务记录锁后取时、核实角色与范围、确定收件人。通知上下文从持久化申请派生，保留业务操作者及角色。六个 ORG 内部服务沿用现有语义。
- 离线使用 Django dummy backend，`DiscoverRunner.run_tests()`，verbosity 1。新增 `workflows.test_org_context` 普通专项 11/11 通过。使用受控数据库读取及事务替身验证 AUTH 判断、锁序、空闲边界、角色、收件人重查、通知范围及异常透传。
- 受影响普通回归 160/160 通过，范围为 `common.test_context common.tests accounts.test_authentication accounts.test_transaction_outcome org.test_permissions org.test_lab_creation_services org.test_lab_join_services notice.tests`。两次运行均为 0 失败、0 错误、0 跳过，Django 系统检查均为 0 issues。
- A 在独立 MySQL 测试环境执行 `python manage.py test workflows.test_org_context_mysql --noinput --verbosity 1`，发现 11 项，11/11 通过，耗时 17.903 秒，0 失败、0 错误、0 跳过。Django 系统检查 0 issues（0 silenced），`default` 测试库正常创建及销毁。
- 专项覆盖真实登录与 Session 失效、数据库锁顺序、续期提交与回滚、收件人集合反例及六种通知上下文。通知实际发送、成功审计及业务同事务验收留待后续。
- 共享基础实施时，B04/P04 待 B 分批交付创建和加入各自的提交、批准、驳回审计动作、目标与字段白名单、成功及拒绝/失败写能力。正式业务入口和 UC-03/04 联调待完成，预计交付时间待 A 确认。

## M2.A6.2 / A7.2 创建与加入实验室正式 workflow

2026-12-12，`feature/org-workflows`，起点 `36f4a80`，含共享协调层 `fd09945` 以及 PR #16 合并提交 `8e5772c`。A6.2/A7.2 状态为 `TESTED`，真实 MySQL 专项通过，评审待办。[六个接口与事务契约](interfaces.md#a62--a72-正式-org-workflow)

- `workflows/org.py` 调用既有六个 ORG 服务，将 Session 续期、业务变更、成功审计和必要通知纳入同一事务。`workflows/org_context.py` 保留锁内核实的基础身份与事务回执，复用持久化结果查询绑定通知和审计。提交时收件人为空按 `StateConflict` 拒绝。正式驳回记成功，拒绝或已确认未提交的失败在事务退出后独立尽力记录。未知提交结果和已提交后的异常直接传播。
- 关联 UC-03、UC-04 加入部分，BR-ORG-01～04/11/13、BR-AUTH-02～05/08/12、SEC-REQ-03～06/15/17/19～21/24。页面及完整用例验收另由 A8 等任务推进。

| 离线检查 | 实际结果 |
|---|---|
| Django dummy backend，`DiscoverRunner.run_tests()`，verbosity 1 | 新增 `workflows.test_org` 10/10 通过，0.025 秒。覆盖范围派生、持久化目标及结果 ID、正式驳回、失败回滚分类、独立审计异常和不重放。 |
| 同一方式运行受影响普通回归 | `common.test_context common.tests accounts.test_authentication accounts.test_transaction_outcome org.test_permissions org.test_lab_creation_services org.test_lab_join_services notice.tests audit.tests audit.test_org workflows.test_org_context` 共 182/182 通过，0.314 秒。两次均为 0 失败、0 错误、0 跳过，Django 系统检查 0 issues。 |
| `bandit workflows/org.py workflows/org_context.py workflows/test_org.py workflows/test_org_mysql.py` | 退出码 0，扫描 822 行，0 告警、0 跳过文件。 |
| `DiscoverRunner.build_suite()` | 发现 `workflows.test_org_mysql` 15 项，离线阶段仅发现，A 的实测结果见下文。 |

### A 的 A6.2/A7.2 真实 MySQL 联合验收

A 执行 `python manage.py test workflows.test_org_mysql --noinput --verbosity 2`，15/15 通过，耗时 21.532 秒，0 失败、0 错误、0 跳过。Django 系统检查 0 issues，独立测试库正常创建、迁移及销毁。

专项覆盖六个入口、实际收件人、权限与 Session 失效、重复审批、审计与通知异常整笔回滚。通过受控故障注入验证 `UNKNOWN` 和提交后回调异常的处理。真实网络层 COMMIT 确认丢失仍待验收。

## M2.A6/A7 分支全量集成验收

A 提供的验收结果对应 `feature/org-workflows` 的 HEAD `9d0ae4d626b296e02dfcf85a84dea621f8c74f9f`。本次合入的 `origin/main` 基准为 `a8a067c477c52c718f2cdda7c273660e7668b42a`（PR #14），与 HEAD 第二父提交及合并基点一致。本地 `main` 引用仍为 `ba550bd`。六个正式 workflow 的实现提交为 `cda02a2`。

| A 执行的命令 | 实际结果 |
|---|---|
| `python manage.py check --database default` | 0 issues |
| `python manage.py makemigrations --check --dry-run` | No changes detected |
| `python manage.py test --noinput --verbosity 1` | 450/450 通过，耗时 102.293 秒，0 失败、0 错误、0 跳过。测试库正常创建及销毁。 |

A6.1、A6.2、A7.1、A7.2 均为 `TESTED`。按 PR #19 独立评审 ORG-R03 修正，A6/A7 汇总均为 `IN_PROGRESS`，等待 A8 页面验收。此前专项结果单独保留，不与全量计数累加。`UNKNOWN` 已通过受控故障注入验证，真实网络层 COMMIT 确认丢失仍待验收。

### PR #19 增量测试分类与后续事项

2026-12-13，对照合并基点 `a8a067c` 和分支提交 `598d59f`，使用 Django `DiscoverRunner.build_suite()` 离线发现 8 个新增测试文件中的 107 个唯一测试 ID，按 `MySQLTransactionTestCase` 继承关系分类。本次仅核对分类，历史执行结果见上表。

| 新增范围 | 普通 | 真实 MySQL | 合计 |
|---|---:|---:|---:|
| A6.1 创建内部服务 | 12 | 19 | 31 |
| A7.1 加入内部服务 | 6 | 23 | 29 |
| 共享协调层 | 11 | 11 | 22 |
| 正式 ORG workflow | 10 | 15 | 25 |
| 合计 | 39 | 68 | 107 |

### PR #19 ORG-R01/R02 整改与接口交接（2026-12-13）

- B 已在 [评论 7666946011](https://github.com/AliceChennnn/lab-safety-management/pull/19#issuecomment-7666946011) 确认 P04 契约。ORG 的 `FAILED` 增加 `TRANSACTION_MANAGEMENT_ERROR`，仅在取得回执且确认 `ROLLED_BACK` 后独立尽力记录，保留原异常供页面按 500 处理。无回执直接传播，`UNKNOWN` 和 `PostCommitError` 均禁止补记失败或重放。关联 UC-03/04、BR-AUDIT-18、SEC-REQ-21。
- 本轮另增普通测试 3 项、MySQL 测试 2 项，强化未确认回滚、提交未知和提交后异常的逐次调用断言。离线使用 Django `DiscoverRunner` 执行 `audit.tests audit.test_org workflows.test_org workflows.test_org_context`，35/35 通过，0.088 秒，系统检查 0 issues。五个改动 Python 文件 `py_compile` 通过。Bandit 定向扫描 `audit/services.py` 和 `workflows/org.py`，仅报告 HEAD 已有的 B105 低危提示（`AUTH_CHANGE_PASSWORD` 动作名），中高危均为 0。
- **ORG-R01/R02 整改专项验收通过，待独立增量复核。** A 执行 `python manage.py test workflows.test_org_mysql audit.test_org_mysql --noinput --verbosity 2`，真实 MySQL 专项 22/22 通过（ORG workflow 17 项、AUDIT 5 项），耗时 25.581 秒，0 失败、0 错误、0 跳过。系统检查 0 issues，测试库正常创建、迁移及销毁。
- 两项新增 MySQL 测试均实际执行通过，验证业务回滚后仅保留一条独立失败日志，以及嵌套事务无回执时跳过业务调用和审计。此前 15/15 专项及 450/450 全量结果均属整改前版本，本轮未执行全量回归。
- B 确认的首页分流、页面前置拒绝、通知标已读及共享入口会话失效约定见 `interfaces.md` §4。A8 仍为 TODO。P03 已合并，A 侧真实 Session 分支专项通过，C 侧按自身任务跟踪。
- A9 保留正式 ORG workflow 与注销的多连接撤权验收，覆盖注销先完成时旧会话被拒绝，以及业务先持锁时注销等待并在完成后撤权。后续结合安全需求覆盖审计细化测试计划。

### PR #19 同步 main 后的最终集成验收（2026-12-13）

A 在 `feature/org-workflows` 的合并提交 `a687087b04dfbce6680bd5f796d3bdfd0fd579fb` 上完成验收。第一父提交为整改提交 `07287bd`，第二父提交为集成基准 `origin/main@d9fa6390027e5cb6d2a0a824a99d7da487eb3343`（含 PR #17 QUAL、PR #18 EQUIP）。

| 实际执行命令 | 验收结果 |
|---|---|
| `python manage.py check --database default` | 0 issues |
| `python manage.py makemigrations --check --dry-run` | No changes detected |
| `python manage.py test --noinput --verbosity 1` | 476/476 通过，116.374 秒，0 失败、0 错误、0 跳过。测试库正常创建和销毁。 |

本次全量包含 262 项普通测试和 214 项真实 MySQL 测试。整改前全量 450/450 和整改专项 22/22 分别保留，均不累加。ORG-R01～R03 整改完成，待独立增量复核。A6/A7 汇总仍为 `IN_PROGRESS`，A8 页面验收和 A9 模块验收均为 `TODO`。

## PR #17 评审建议收尾（2026-12-13）

B09/P06 状态为 TESTED，原 HEAD `04da877` 已获 [A 的 Approve](https://github.com/AliceChennnn/lab-safety-management/pull/17#pullrequestreview-6313854330) 和 [C 的 Approve](https://github.com/AliceChennnn/lab-safety-management/pull/17#pullrequestreview-6317035561)。本轮在 `feature/qualification-foundation` 合入 `main@a8a067c`，文档自动合并成功。模型、选择器和初始迁移沿用评审版本。

补测覆盖设备换类别后完整区间校验拒绝，单独验证原资格仍有效且新旧类别培训版本相同的场景。本人历史摘要逐一断言完整八字段及其值。重新加入后旧成员资格只保留本人历史，新成员需重新授予后才可通过当前资格和完整区间校验，当前列表仅列新成员资格。

本轮定向回归使用 Windows、Python 3.13.2、Django 5.2.20、mysqlclient 2.3.2 和独立 MySQL 8.0.46/InnoDB。命令为 `python manage.py test qualification.test_mysql --noinput --verbosity 2`，15/15 通过（2.739 秒），0 失败、0 错误、0 跳过。临时实例端口 64943，测试库 `authm2testc4b0b7ae6316e47c`，空库迁移全部通过；测试库、临时实例及数据目录随后清理。开发库未执行迁移。`python manage.py check` 无问题，`python manage.py makemigrations --check --dry-run` 无差异。

PR #17 待合并，本轮更新待复核。C07/C09 的真实预约、开始使用及继续使用接入，以及与审计和通知的组合验收仍待开展。

## M2.P05 EQUIP 故障首报受限写

`feature/equipment-fault-intake` 的 `equipment.services.mark_equipment_suspected_fault` 本地 TESTED。对应 BR-FAULT-01/02/03/08/09、UC-18、SEC-REQ-21。独立 MySQL 8.0.46/InnoDB 运行 `manage.py test equipment.test_fault_intake_mysql equipment.test_equipment_mysql --noinput --verbosity 2`，18/18 通过（2.054 秒），含双连接验证未提交状态不可见及失败回滚。离线运行 `manage.py test equipment.tests org.tests -v 1`，20/20 通过。`makemigrations --check --dry-run` 无差异。C08 接入后验证首次报告、设备状态、使用异常、成功审计和必要通知的整体事务。

## B04/P04 C08 首报和设备故障异常审计

任务分支 `feature/audit-fault-usage` 基于 `main@d9fa639`，本地 TESTED。按 C 在本会话确认的接口，实现 `FAULT_REPORTED` 与 `USAGE_ANOMALY_MARKED` 两个 SUCCESS 动作，目标分别为实际故障报告和受影响使用记录。操作者为已重验的首报账号，范围为实际实验室和当地 MEMBER/LEADER。快照严格按接口第 8 节白名单校验，插入异常向调用方传播。关联 UC-18、BR-FAULT-08/10、BR-USAGE-31、BR-AUDIT-04/06/18、SEC-REQ-17/21。

独立 MySQL 8.0.46/InnoDB 执行 `python manage.py test audit.test_c08_mysql audit.test_org_mysql --noinput --verbosity 2`，14/14 通过（0.862 秒），包括 9 项新增 C08 审计测试及 5 项 ORG 回归。覆盖角色范围、目标类型/ID、精确快照、公共事务前置、审计外键插入失败以及设备变更与审计共同回滚。使用临时实例端口 51838、测试库 `authm2test7216cab1baaf5da5`，测试库及实例数据目录已清理。开发库未执行 migrate。

离线执行 `python manage.py test audit.tests audit.test_org accounts.tests accounts.test_inputs accounts.test_authentication accounts.test_transaction_outcome -v 1`，72/72 通过（1.578 秒）。迁移一致性检查无差异。

本批两个动作仅接受已确认的 SUCCESS 契约。真实 FaultReport/UsageRecord 绑定由 C08 负责，本轮审计测试使用调用方传入的多态目标 ID。C 的真实业务对象、各自 created 门控、重复报告跳过整组联动，以及首报/开放标记/停约/使用异常/审计/通知同保存点的组合验收仍待 C 接入。负责人代结束路径还需按 C 的约定在 ended_at 写入和 ActiveUsage 释放前处理使用期间故障异常。

## EQUIP 普通编辑及 QUAL 首次取得内部服务

本批分支 `feature/equipment-qualification-services` 基于已合并 PR #22 的 `main@c3518fc`。QUAL B10 内部服务本地 TESTED，包含本人首次申请、另一有效负责人批准或驳回、向他人直接授予，以及唯一正式且有效负责人直接自授。审批从存储申请取得真实受益人、培训确认、版本和期限。重新加入后的旧成员申请拒绝批准。既有资格历史由重新授予流程处理，待审申请一律保持人工交叉审批路径。培训日期按已完成培训校验，临时资格期限须晚于锁后当前时间。

EQUIP B06 仍为 IN_PROGRESS，普通信息编辑子批本地 TESTED。设备接口仅接受名称、位置、描述，类别接口仅接受名称、描述。重验当前当地负责人及同实验室目标，设备归档后拒绝编辑。类别/设备新增、特殊审批、B07/B11 真实 workflow、页面和剩余审计动作继续按 PLAN 交付。

独立临时 MySQL 8.0.46/InnoDB 使用两次定向回归。本轮未对开发库执行 migrate。测试库和临时实例均已清理。

| 命令 | 结果 |
| --- | --- |
| `python manage.py test qualification.test_services_mysql qualification.test_mysql audit.test_c08_mysql --noinput --verbosity 2` | 40/40 通过，7.531 秒；含新增资格服务 16 项、资格基础 15 项、C08 审计 9 项。 |
| `python manage.py test equipment.test_details_mysql equipment.test_equipment_mysql equipment.test_fault_intake_mysql audit.test_c08_mysql --noinput --verbosity 2` | 33/33 通过，3.897 秒；含普通编辑 6 项、设备基础 12 项、首报受限写 6 项、C08 审计 9 项。 |
| `python manage.py check` | 系统检查无问题。 |
| `python manage.py makemigrations --check --dry-run` | 无模型迁移差异。 |

两次回归均为 0 失败、0 错误、0 跳过，C08 9 项为两次均执行，不累计成新增用例。QUAL 使用端口 61573、测试库 `authm2testc1c37e36d3343f9f`，EQUIP 使用端口 53873、测试库 `authm2test89b8eec51434f41c`。复用既有隔离运行器强制验证实例 datadir、端口及新测试库。PR #22 的唯一 P3 已在同批补充实际落库 `log.action` 断言。

内部服务由调用方持有公共业务事务、必要 User/Session/业务记录锁，并在锁后重验身份。真实 Session、业务审计、通知与状态变化的原子性由后续 B07/B11 workflow 验收。本批代码及接口尚待评审。

### 2026-12-14 B06 类别、设备新增及特殊审批（本地 TESTED，待评审）

基于 PR #23 合并后的 main `fc05de5`，分支 `feature/equipment-creation-approvals`。UC-08、BR-EQUIP-01～15 中的新增及特殊审批范围，关联 SEC-REQ-03/07/21/24。普通编辑及 B10 首次取得已随 #23 合并。

新增 EquipmentPolicyRequest、迁移 0002 及创建、审批、驳回、撤权失效内部服务。复用 ORG 的唯一负责人例外与交叉审批。新增测试覆盖同实验室范围、精确资产编号及归档保留、失权、版本变化、字段白名单、禁止自批、终态、保存点及外层回滚。

- `python manage.py makemigrations equipment` 离线生成迁移。系统 Black 启动失败，未自动格式化。离线 `python manage.py check` 与 `python manage.py makemigrations --check --dry-run` 通过。
- 隔离运行器执行 `python manage.py test --noinput --verbosity 2`，MySQL 8.0.46/InnoDB，端口 65369，临时库 `authm2testf4ab62da9941e4ef`。空库应用含 equipment.0002 的迁移成功。648/648 通过，113.611 秒，0 失败、错误或跳过，含 EQUIP 55 项，其中本批新增 20 项。测试库及临时实例已清理。开发库未迁移。
- 待 B07 验证 Session 锁后重验、真实对象绑定和审计通知原子性。账号禁用、免职等流程需要在同事务接入失效接口，恢复后无法仅凭当前角色推断历史撤权。页面留 B08。

### 2026-12-14 B07 / P04 EQUIP（IN_PROGRESS，等待 NOTICE 正式联调）

B06 的 PR #26（95a5f66）已邀请 A、C 评审。其上另开 feature/equipment-workflows。对应 UC-08、UC-24、BR-EQUIP-01～15 新增与普通编辑部分、BR-AUDIT-01～06、SEC-REQ-03/07/17/21/24。实现 6 个前台写入口、8 个审计动作、锁后 Session 与当地角色重验、真实对象和结果核对、保存点内续期及成功审计、必要通知和独立失败审计。

隔离 MySQL 8.0.46/InnoDB 上首轮 `python manage.py test workflows.test_equipment_mysql audit equipment --noinput --verbosity 2` 96/96，34.234 秒。追加错误对象反例首次失败，补充落库字段与申请快照校验后最终 `python manage.py test --noinput --verbosity 2` 668/668，183.688 秒，含新增 20 项，0 失败、错误、跳过。端口 63854，临时库 authm2test283953cf81c1612f 已清理，未迁移开发库。离线 check、makemigrations --check --dry-run 通过。

未改 NOTICE。直接新增和编辑走真实模块。特殊审批使用测试内候选事件与真实通知写服务预验证；缺失模板、通知落库后异常及返回不完整均验证整笔回滚。A 注册四项事件及接收人规则后需移除候选模板并重跑正式集成。批量撤权失效由相应流程另验。

2026-12-14 收到 A 的 EQUIP NOTICE 补丁后，在独立快照将 notice/events.py、notice/services.py 和 notice/test_equipment_notifications_mysql.py 与 B07 工作区组合。测试快照中的 B07 候选事件表替换为空上下文，实际使用补丁中的事件和绑定校验。隔离 MySQL 8.0.46/InnoDB 执行 workflows.test_equipment_mysql、notice.test_equipment_notifications_mysql、notice.test_notifications_mysql、equipment.test_creation_mysql，68/68 通过，33.628 秒，无跳过。测试库和实例已清理，开发库未迁移。补丁尚未合入 B07 分支，待 #24、#26 合并及 A 的 NOTICE PR 交付后再次在正式基线上验收。

2026-12-14 B07 已同步 #24、#26 合并后的 main 7864b77，原有工作区改动已恢复。独立 MySQL 8.0.46/InnoDB 定向执行 workflows.test_equipment_mysql、notice.test_notification_pages_mysql、workflows.test_notice_mysql，39/39 通过，58.173 秒，0 失败、错误或跳过。测试库和实例已清理，开发库未迁移。系统检查、迁移一致性和 Git 空白检查通过。EQUIP NOTICE 正式 PR 尚未交付，B07 四事件仍待正式基线联调。

2026-12-14 基于包含 #24、#26 的 main 7864b77，在独立快照应用 A 提供的 NOTICE 补丁并加载未提交的 B07 代码。B07 测试不替换候选事件表，使用补丁实际事件及接收人校验。独立 MySQL 8.0.46/InnoDB 运行 workflows.test_equipment_mysql、notice.test_equipment_notifications_mysql、notice.test_notifications_mysql、equipment.test_creation_mysql、notice.test_notification_pages_mysql、workflows.test_notice_mysql，87/87 通过，62.587 秒，0 失败、错误或跳过。测试库和实例已清理，未迁移开发库。补丁非正式 PR，正式代码合入后仍需核对并复验。

2026-12-14 基于 main 7864b77 的独立快照，载入 PR #27 HEAD e5718c4 的 NOTICE 实际代码和 B07 工作区改动。B07 测试使用正式事件表，不再替换候选模板。独立 MySQL 8.0.46/InnoDB 定向回归 88/88 通过，77.779 秒，无失败、错误或跳过，含 B07、NOTICE 四事件及历史回归、设备创建审批、通知页面及模板契约。测试库及实例已清理，未对开发库迁移。PR #27 尚未合并，合并后仍需正式基线复验。

## 2026-12-14 M2.P07 EQUIP 通知增量（TESTED，待集成）

- BR-EQUIP-13/14、BR-NOTICE-11/24/26/27、UC-08、SEC-REQ-03/07/21/24。仅新增四个设备策略事件，约定见接口 §6。B07 的完整接收人、锁、Session、业务/审计/通知原子性及 B08 页面另验。
- A 的真实 MySQL 专项（原组合基线）：main fc05de5，#24 b810ed0 与 #26 95a5f66 核对时均 open。独立分支基于 #26，临时目录导出 #24 并加载 #26 equipment 和本增量，未合并。隔离 MySQL 8.0.46/InnoDB 下运行 `python manage.py test notice.test_equipment_notifications_mysql notice.test_notifications_mysql notice.tests.NotificationContractTests.test_all_templates_use_bounded_fixed_plain_text_and_no_data -v 1`，6+22+1 共 29 项通过，9.796 秒，无跳过。未跑全量，未验 B07 workflow。
- B 的联合预验证（据 B 反馈）：#24、#26 已合入 main `7864b77`。B 在该版本加载 A 的实际 NOTICE 补丁及 B07 改动，87/87 通过，62.587 秒，0 失败、错误或跳过。此结果独立于 A 的 29 项专项，未计入 NOTICE 分支单独回归。
- 最终定向回归（据 A 反馈）：NOTICE checkpoint `ef99e1e` 所在分支同步 main `7864b77` 后，测试 HEAD 为 `3506125546016b9c9faf9547b1844d7ec83d7ee3`。29/29 通过，7.742 秒，0 失败、0 错误、0 跳过。Django 系统检查通过，测试数据库正常创建及销毁。三份证据按各自版本独立记录，不累加。增量待人工评审及合入。B07 的正式 workflow 验收由 B 跟进。

2026-12-14 B07 合入 main 44e98e2（含 PR #27）后，独立 MySQL 8.0.46/InnoDB 执行 workflows.test_equipment_mysql、notice.test_equipment_notifications_mysql、notice.test_notifications_mysql、equipment.test_creation_mysql、notice.test_notification_pages_mysql、workflows.test_notice_mysql 与 notice.tests.NotificationContractTests.test_all_templates_use_bounded_fixed_plain_text_and_no_data，88/88 通过，110.016 秒，0 失败、错误或跳过。测试库 authm2test174c2a504122b771 与实例已清理；开发库未迁移。

2026-12-14 PR #28 评审整改：补充真实双连接 EQUIP workflow 等待账号锁期间会话版本撤销测试，验证锁后拒绝、无业务及通知副作用、Session 不续期且旧会话不可恢复；补充 INVALIDATED 实际通知目标、接收人及稳定键断言；移除无作用 preview_events。独立 MySQL 8.0.46/InnoDB 执行 python manage.py test workflows.test_equipment_mysql --noinput --verbosity 2，21/21 通过，56.397 秒，0 失败、错误或跳过。临时库 authm2test6e01ad7164c8f2a7 和实例已清理，开发库未迁移。生产代码未修改。

### 2026-12-14 M2.P04 / M3 ORG、LEAVE 生命周期审计（本地 TESTED）

基于 main 44e98e2，分支 feature/audit-org-leave-events。新增 ORG 5 个及 LEAVE 10 个动作，按角色、目标、状态与原因码限制成功快照。本人或审批授权、真实目标与跨实验室范围仍由 A 的 workflow 锁内绑定。审计不记录私人请假原因及自由文本。对应 BR-AUDIT-01～06/18/20、BR-LEAVE-34/39、SEC-REQ-17/21。

隔离 MySQL 8.0.46/InnoDB 测试 audit、workflows.test_org_mysql、leave，84/84 通过，40.083 秒，0 失败、错误及跳过。端口 61417，临时库 authm2test7f768785b370ead4 已销毁，临时实例已清理，开发库未迁移。A 的 PR #25 尚未合并，ORG/LEAVE M3 真实 workflow、通知及自然到期的联合事务仍待联调。PR #28 同时扩展 audit/services.py，汇合时需要核对两个动作批次。

2026-12-14 C 确认 RES 请假取消及自然到期审计契约后，本地新增 RESERVATION_CANCELLED 和 RESERVATION_EXPIRED 两个动作。真实触发 workflow 负责绑定预约、逐条写入及通知，尚待联调。独立 MySQL 8.0.46/InnoDB 测试 audit、reservation.test_reservation_mysql、reservation.test_slot_services_mysql，54/54 通过，9.083 秒，0 失败、错误及跳过。临时库 authm2test320919ef8a48c7fd 及实例已清理，未迁移开发库。等待 PR #28 合并后同步 main 并保留各动作再交叉回归。

2026-12-14 已同步 main 62bf933，含 #25、#28。解决 audit/services.py、PLAN、PROGRESS 和 interfaces 的合并冲突，保留 EQUIP、ORG、LEAVE、RES 及既有动作和白名单。新增两项使用真实 LEAVE 被动禁用服务和 AUDIT 写入的组合测试，验证自然到期与禁用取消分别归因、重复调用无变化，以及账号、请假和成功审计共同回滚。测试是受控组合调用，正式 AUTH workflow 和 NOTICE 仍待交付与联调。独立 MySQL 8.0.46/InnoDB 运行 audit、workflows.test_equipment_mysql、leave.test_services_mysql、reservation.test_reservation_mysql、reservation.test_slot_services_mysql，93/93 通过，27.311 秒，0 失败、错误及跳过。测试库 authm2test341fbda989dfae33 与实例已清理，开发库未迁移。

### M2.A9 非页面专项提前开发（2026-12-14）

A 线 `feature/org-security-tests` 基于 `c3518fc2914149b8510ec50d37b43340ad26871c`，以下证据来自未提交工作区。M2.A9 为 IN_PROGRESS，P09 状态不变。

- A9.1 C01～C06 共 7 项。真实登录、注销双向竞争、负责人降权及关系结束、申请行等锁跨空闲截止、改密与双负责人审批。分别验证连接 ID、持锁后提交屏障、竞争方锁请求及提交后重查。公共事务 1205 对照验证锁等待机制，未采集各场景的数据库等待图。C03 仅受控变更成员数据，C04 仅控制业务时钟。
- A9.2 R01～R04 共 4 项新增测试。创建批准在真实通知写入后注入异常，加入提交第二次插入触发 MySQL 3819（notice_target_pair_valid），真实写入后裁剪回执，创建提交失败核查隐私。R04 的成功、拒绝和安全日志复用既有测试。S01～S04 加强业务快照、通知完整增量与模板、Session 存续及数据和过期时间、故障命中与独立审计检查。
- 关联 UC-01/03/04、BR-AUTH-01/03、BR-ORG-02/03/04/05/08、BR-AUDIT-03～06/18～20、BR-NOTICE-24～26、SEC-REQ-03～06/15/17/19～21/24，覆盖 ST-02/03/11/12、CT-09/12/19 及 CT-14 失权边界。

Windows，Python 3.13.1、Django 5.2.20、mysqlclient 2.3.2，独立临时 MySQL 8.0.46/InnoDB，项目连接配置 READ COMMITTED。各轮结果有重叠，不累加。

| 命令 | 实际结果 |
| --- | --- |
| `python -B manage.py check` | 0 issues |
| `python -B manage.py test workflows.test_org workflows.test_org_context --noinput -v 1` | 普通测试 23/23，0.065 秒 |
| `python -B manage.py test --noinput -v 2 workflows.test_org_revocation_mysql` | 首轮 7/7，12.081 秒，随后加严审计增量检查 |
| `python -B manage.py test --noinput -v 2 workflows common.test_transactions_mysql` | 首轮 78 项中 R04 错把创建提交期望写成加入提交，修正测试后复跑 78/78，67.431 秒，0 失败、0 错误、0 跳过 |

未改生产代码。待 A8 集成后，在同一候选提交复验页面安全、模块及全量回归、静态分析、环境和独立人工复核，再向 C 交付 P09。真实网络提交回执丢失另验。

### M2.A9.3 集成交付准备（2026-12-14）

- 本次核对时，远端 main 为 `fc05de5b40cc695f21f83103a44238728b517354`，PR #24 HEAD 为 `b810ed008f7e0aa70f546e191ddd0696501857a6`，已包含该 main。按 A 反馈，#24 独立评审 APPROVE，尚未合入 main。A9 保持 IN_PROGRESS，P09 保持 TODO。
- #24 P3 更正。A 反馈的 678/678（349.771 秒）在合并提交生成前的集成工作区执行。`5874cb2` 固化集成结果，`b810ed0` 仅修改 PLAN 和 PROGRESS。两个提交均不另计一次回归。
- 在临时目录导出 #24，使用 Django DiscoverRunner.build_suite 离线发现 678 项。放入 A9 四个测试文件后发现 689 个不同测试 ID，含 A9.1 七项、A9.2 四项及已有 A8 页面用例。`python -B manage.py check` 无问题。仅核对发现与导入，未运行这 689 项，未重跑 78 项专项。
- 临时目录首次 Bandit 扫描无响应，已中止。仅对复跑进程设置 LOCALAPPDATA 为 TEMP 后，在 A9 执行 `python -B -m bandit workflows/test_org_mysql.py workflows/test_org_context_mysql.py workflows/test_org_revocation_mysql.py workflows/test_org_atomicity_mysql.py`，1022 行，H0/M0/L0，0 跳过文件。
- 待固定干净候选提交，记录 SHA、依赖、MySQL 版本、InnoDB 和实际隔离级别。执行 `python -B manage.py check --database default`、`python -B manage.py makemigrations --check --dry-run`、一次 `python -B manage.py test --noinput -v 2` 及项目 Bandit 扫描。复用全量输出核对 A8 授权、CSRF、GET 只读、历史通知与目标重授权、会话及异常响应和 A9 专项，记录实测数量、失败、错误、跳过和耗时。
- 本地候选结果单列。#24 正式合入后核对实际主线差异及证据适用范围，完成独立复验后交 C 统筹 P09。真实网络 COMMIT 回执丢失仍单独验收，M3 完整撤权联动不在本轮范围。

### M2.A9.3 本地集成候选技术验收（2026-12-14）

A 反馈本地技术验收通过。核对 `feature/org-security-tests` 的候选 HEAD 为 `d7f47761eb535761687590021bad2e612b6bc2b1`，父提交为 A9 checkpoint `13e80bd` 和 PR #24 HEAD `b810ed0`。相对 #24 仅变更四个 ORG workflow 测试文件及 PLAN、PROGRESS。以下结果由 A 提供，本次仅核对版本和更新记录。

| 证据 | 结果 |
| --- | --- |
| 候选全量回归 | 689/689 通过，281.308 秒，0 失败、0 错误、0 跳过。测试数据库正常创建及销毁。 |
| Django 系统及迁移一致性检查 | 系统检查通过，迁移检查返回 `No changes detected`。 |
| 全项目 Bandit | 在生成候选提交前的合并待提交工作区执行，扫描 16302 行，H0/M0/L11，0 跳过文件，0 行 nosec 抑制。 |
| Low 人工研判 | 9 项 AUTH 测试示例密码、1 项 AUDIT 测试数据、1 项 `AUTH_CHANGE_PASSWORD` 枚举误报。 |

此前 A9.1/A9.2 联合专项 78/78（67.431 秒）及 #24 的 678/678 均为独立历史证据，不与 689 项累加。A9 本地技术验收通过，整体 IN_PROGRESS。#24 尚未正式合入 main，待核对合并后主线差异、完成 A9 独立评审及正式交付。C 统筹的 P09 保持 TODO。真实网络 COMMIT 回执丢失仍需独立验证，M3 完整撤权联动未纳入本次验收。

### M2.A9 正式交付准备（2026-12-14）

- 交付基线 `62bf93317bf79fb1825e32002f492b409b7d0666` 已包含 #24（A8）、#26（EQUIP）、#27（EQUIP NOTICE）、#25（M3.A02）及 #28（B07 / P04 EQUIP AUDIT）。保留 #27 原有三组独立证据，EQUIP 四事件已随 `44e98e2` 合入，B07 与 EQUIP AUDIT 随 #28 合入。保留 B07 快照 88/88（77.779 秒）、同步含 #27 的主线后联合回归 88/88（110.016 秒）及 #28 整改验收 21/21（56.397 秒）。各轮按版本单列，不与 A9 结果累加。
- A9 记录提交 `7681b4a` 仅更新 PLAN 和 PROGRESS。此前 78/78、`d7f4776` 的 689/689 及其提交前的 Bandit 结果均保留为历史证据。
- 针对 #27 共享 NOTICE 和 #28 共享 AUDIT 的变化，沿用原七个模块共 78 项，核查 ORG 通知目标、接收人、审计身份及范围、拒绝与失败记录和事务回滚。此次仅更新集成准备，未重新发现或执行测试。待在同步后的 A9 候选上用既有 MySQL 测试环境执行一次定向回归，记录实际 SHA、命令、耗时、失败、错误及跳过。A9 IN_PROGRESS，待独立评审和交付，P09 TODO。真实网络 COMMIT 回执丢失与 M3 完整撤权联动另验。

### M2.A9 最新主线集成与最终定向回归（2026-12-14）

**M2.A9 TESTED，独立静态评审 APPROVE，待人工评审及合并。M2.P09 保持 TODO。**

测试 HEAD `8c79fca4493b6123aeb33cf0aee8c00fdd86c514`，父提交为 A9 工程记录 `7681b4a` 和主线 `62bf93317bf79fb1825e32002f492b409b7d0666`。测试时工作区干净。该提交相对主线仅涉及四个 workflow 测试文件及 PLAN、PROGRESS，共 6 个文件，新增 563 行、删除 24 行。

针对 #27 共享 NOTICE 和 #28 共享 AUDIT 的变化，复用原七个模块检查 ORG 锁后授权、审计身份与范围、通知接收人和事务回滚。以下为 A 提供的验收结果。复验命令为 `python -B manage.py test workflows.test_org workflows.test_org_context workflows.test_org_mysql workflows.test_org_context_mysql workflows.test_org_revocation_mysql workflows.test_org_atomicity_mysql common.test_transactions_mysql --noinput -v 2`。

| 版本与执行时点 | 验收范围 | 结果 |
| --- | --- | --- |
| `8c79fca`，已集成 `62bf933` | 最终定向回归 | 78/78 通过，其中普通测试 23 项、真实 MySQL 测试 55 项，耗时 63.855 秒，0 失败、0 错误、0 跳过。Django 系统检查通过，测试库正常创建及销毁。 |
| 基于 `c3518fc` 的 A9 提前开发工作区 | 历史联合专项 | 78/78 通过，67.431 秒，0 失败、0 错误、0 跳过。 |
| `d7f47761eb535761687590021bad2e612b6bc2b1` | 历史 A8 集成候选全量回归 | 689/689 通过，281.308 秒，0 失败、0 错误、0 跳过。系统检查通过，迁移检查无变化，测试库正常创建及销毁。 |
| 生成 `d7f4776` 前的合并待提交工作区 | 历史全项目 Bandit | 16302 行，H0/M0/L11，无跳过文件或 nosec 抑制。11 项 Low 已人工研判，包括 9 项 AUTH 测试示例密码、1 项 AUDIT 测试数据及 1 项 `AUTH_CHANGE_PASSWORD` 枚举误报。 |

以上证据按版本单列，不累加。最新提交仅报告定向回归及系统检查，未重跑全量或全项目 Bandit。

真实网络 COMMIT 回执丢失保留独立专项。C03 使用受控成员状态变化，完整撤权联动留待 M3 验收。

### M2.A9 独立静态评审与处理决定（2026-12-14）

独立静态评审结论为 **APPROVE**。10 个必做场景、11 项新增测试及 S01～S04 断言补强均通过评审。P0=0、P1=0、P2=2、P3=2，四项均不阻塞交付。

| 编号 | 事项 | 处理决定 |
| --- | --- | --- |
| P2-01 | 数据库侧锁等待证据 | 后续并发专项补强逐场景数据库等待证据。 |
| P2-02 | 全部失败审计增量 | 后续统一测试辅助方法，核对所有新增失败审计。 |
| P3-01 | 最终定向回归分类 | 本次已修正文档。`8c79fca` 共 78/78 通过，其中普通测试 23 项、真实 MySQL 测试 55 项，耗时 63.855 秒。 |
| P3-02 | Session 断言输出 | 留待后续测试维护时处理。 |

A9 保持 TESTED，待人工评审及合并。P09 保持 TODO。本次仅更新工程记录，未修改代码或重跑测试。

### 2026-12-15 M2.B08 EQUIP 页面（本地 TESTED，通知目标链接待联调）

基于 main 1c7b63f，分支 feature/equipment-pages。交付当前成员限定的类别、设备列表与详情，以及负责人新增、普通编辑、免资格新增申请及交叉审批页面。写入口调用 B07 workflow；分页及必要只读 selector 限定 lab、category 关系和字段投影。对应 UC-08、BR-EQUIP-01/04/05/10/13/14、SEC-REQ-03/05/07/13/14/15/20/21。

- 离线测试 equipment.test_page_forms、org.test_page_forms、org.test_page_urls、org.test_join_pages、notice.test_page_urls，58/58 通过，0.561 秒。
- 独立 MySQL 8.0.46/InnoDB 运行 equipment.test_pages_mysql、equipment.test_page_forms、workflows.test_equipment_mysql，34/34 通过，64.698 秒；随后收窄申请列表字段并增强 Session 检查，独立重跑 equipment.test_pages_mysql，9/9 通过，34.686 秒。两组测试范围重叠，不累计。无失败、错误或跳过。临时库 authm2testc310b05fb94a0eb7、authm2test3ef816c1a9380c85 已销毁，实例已清理，未迁移开发库。
- 系统检查、迁移一致性和 Git 检查通过。浏览器人工布局检查尚未完成。NOTICE 目标解析属于 A 负责的 notice.targets，四类设备策略通知仍沿用隐藏未实现目标链接的行为；需 A 接入 EQUIPMENT_POLICY_REQUEST 目标和各事件访问权限重验后做联调。申请人失去当地负责人权限后，本批无单独的有限历史入口。

### 2026-12-15 M2.B08 NOTICE 设备策略申请链接（TESTED）

- 基于 PR #31 合入后的 main `e47606c`。关联 UC-08/21、BR-ORG-10、BR-NOTICE-12/21/22/24/30、SEC-REQ-05/13/14/15。四类设备策略通知按当前负责人权限、申请所属实验室及实际申请人解析链接，历史状态变化不影响合法导航。B08 详情页独立授权，六类 ORG 链接保留。
- `python manage.py test notice.test_page_urls -v 1` 14/14 通过，0.213 秒，系统检查通过。
- 据 A 本地反馈，基于 `e47606c` 的未提交链接增量在现有真实 MySQL 环境执行 `python manage.py test notice.test_notification_pages_mysql equipment.test_pages_mysql -v 1`，20/20 通过（含新增 3 项），87.288 秒，0 失败、0 错误、0 跳过。Django 系统检查通过，测试数据库正常创建及销毁。未运行全量回归，待人工评审及合入。

### 2026-12-15 M2.B12 QUAL 资格管理页面（本地 TESTED，PR 待提交）

基于最新 `origin/main` `a664df8`（PR #30/#31/#32/#33 已合入），分支 `feature/qualification-pages`。对应 UC-11、BR-QUAL-01～04、BR-ORG-10、SEC-REQ-03/05/07/13/14/15/20/21。PR #34 的 NOTICE 服务端绑定校验未合入，本批不修改 `notice/targets.py`，目标链接交接写入 `docs/interfaces.md` §5。

- 新增本人当前资格列表/详情、账号级有限历史（仅 `list_own_qualification_history` 摘要）、首次申请页，负责人申请列表/详情、批准/驳回表单和首次直接授予页；新增 `qualification.urls`、`forms.py`、`views.py` 与 7 个模板，`config/urls.py` 挂载，公共侧栏增加“我的资格”入口。
- 四个写入口全部调用 `workflows.qualification`，页面层不重算事务、审批、审计、通知和 Session 续期；受益人/类别/申请单均由服务端选项与 B11 锁内校验绑定，`StrictForm` 拒绝额外字段，培训证明仅申请人本人、审批负责人和资格受益人本人页面可见，历史页不输出。
- 页面测试 `qualification.test_page_forms qualification.test_pages_mysql`：12/12 通过，28.930 秒（独立 MySQL 8.0.46/InnoDB、READ-COMMITTED），覆盖正常申请/批准/驳回/直接授予、单负责人自授例外、非法自批、成员越权、跨实验室 404、伪造类别/受益人/额外字段、非法培训日期、历史字段边界、CSRF/GET 只读/匿名跳转/Session 撤权。
- 受共享侧栏与路由挂载影响的定向回归 `equipment.test_pages_mysql notice.test_notification_pages_mysql org.test_lab_pages_mysql`：28/28 通过，52.823 秒。未重复运行 B11 已验收的 workflow/审计专项与全量测试。
- `manage.py check` 0 问题，`makemigrations --check --dry-run` 无模型变更，`git diff --check` 无空白问题。人工浏览器布局检查尚未执行，记为待办。
- 遗留：QUALIFICATION_REQUEST/QUALIFICATION 四类事件的 `notice.targets` 解析待 A 在 PR #34 之后按 interfaces §5 交接表接入；成员退出/移除、实验室归档及无历史申请列表期间按隐藏链接处理。B12 不含 M3 撤销、重新授予、续期、到期物化和跨模块失效。

### 2026-12-15 PR #37 评审 P2-01 整改（本地 TESTED）

按 A 的 CHANGES_REQUESTED 同步含 PR #34、#35 的最新 `main`（`f9c8919`），仅 `docs/PLAN.md` 表格冲突，已合并双方记录。

- `qualification/views.py`：`request_detail` 本人授权由“账号 ID + 实验室成员”改为申请单 `beneficiary_membership_id` 与当前有效 `LabMembership.pk` 严格相等；`_member_scope` 暴露当前 membership。退出后访问 404，退出再加入（同账号、新成员关系）不恢复旧申请详情；当前有效负责人保留本实验室含已处理申请在内的审批职责只读访问，降权后按受益人边界收敛。`is_applicant` 改按受益成员的 user 判定。
- `qualification/selectors.py`：负责人列表拆为最小投影（编号、受益人、类别、状态、时间及绑定 ID），不再加载培训证明、驳回原因等详情字段；详情字段集保持不变。
- `qualification/test_pages_mysql.py` 新增 2 个真实 MySQL 用例：退出→重入后旧 REJECTED 申请详情持续 404 且不泄露证明/驳回文本、新申请绑定新 membership 并可访问、负责人历史访问保留；负责人降权后失去他人（含已处理）申请访问但本人申请仍可见。
- 验证（独立 MySQL 8.0.46/InnoDB、READ-COMMITTED）：`qualification.test_pages_mysql qualification.test_page_forms` **14/14 通过，35.423 秒**；`notice.test_qualification_notifications_mysql` **8/8 通过，0.870 秒**（确认 #34 合入后 QUAL 通知绑定无回归）；`manage.py check` 0 问题，`makemigrations --check --dry-run` 无变更。未重复 B11 专项、C 线回归及全量测试。
- P3 非阻塞项：列表最小投影本次一并完成；interfaces §5 补充历史快照状态与当前资格有效性区别、负责人历史访问边界；人工浏览器布局检查仍为待办。

### 2026-12-15 B04/P04 C07/C09 RES 普通预约与 USAGE 审计增量（本地 TESTED）

基于最新 `origin/main` `baca22b`（含 PR #34），分支 `feature/audit-reservation-usage`。依据 C 的 PR #36 `feature/m2-c-res-usage-fault`（HEAD `7bc359e`）`docs/interfaces.md` §7 及 `workflows/reservation.py`、`workflows/usage.py` 真实调用实现；未合入 C 业务代码、未混入 B12（PR #37）页面。

- 新增七个动作：`RESERVATION_SUBMITTED/APPROVED/REJECTED`、`USAGE_STARTED/ENDED/ENDED_BY_LEADER/OVERDUE`；扩展既有 `RESERVATION_CANCELLED` 原因码 `OWNER_CANCELLED`（MEMBER/LEADER 本人）与 `LEADER_CANCELLED`（LEADER 代取消），完整保留 `LEAVE_APPROVED` 仅 LEADER 契约及 `RESERVATION_EXPIRED` SYSTEM 契约。
- 新增 `audit/usage_contract.py`，扩展 `audit/reservation_contract.py` 与 `audit/services.py` 枚举、目标映射、角色/范围/原因码/状态转换/字段白名单和 `record_event` 写入分支；USAGE_OVERDUE 强制 `actor_id=None` 的 SYSTEM 上下文。无模型与迁移变更，未改 NOTICE。
- 新增 `audit/test_reservation_usage_contract_mysql.py`，并运行整个 `audit` 应用定向回归：`python manage.py test audit --noinput -v 1`，**55/55 通过，3.381 秒**（独立 MySQL 8.0.46/InnoDB、READ-COMMITTED），覆盖七动作合法写入、本人/负责人取消、LEAVE 兼容、自动与单负责人审批组合、本人/代结束、SYSTEM 超时，以及非法角色/目标/范围/状态/审批方式/原因码/end_method/SYSTEM 身份/额外字段/敏感字段和审计写入失败传播回滚；AUTH、ORG、LEAVE、EQUIP、QUAL、RES 取消到期、FAULT/USAGE_ANOMALY 既有审计用例同批通过。
- `manage.py check` 0 问题，`makemigrations --check --dry-run` 无变更，`git diff --check` 通过。
- 遗留与联调：C07/C09 真实 workflow 已按本契约以 `require_audit_actions` 和固定快照调用，但端到端成功链、通知绑定及 C13 须待 PR #35、#36、本审计 PR 与 A 的 NOTICE 增量进入共同基线后由 C 集中验收；本批不宣称 C13 通过，未重复 B11/B12 专项、C 的 122 项回归及全量测试。

### 2026-12-15 PR #37 合并 main 增量验证

在 B12 HEAD c59afef 上合入 main 3a41d37，docs/PROGRESS.md 冲突按两侧原记录合并；保留 #34 QUAL NOTICE 绑定、#35 预约取消与到期及 #38 RES/USAGE 审计。B12 页面、selector 与修复 P2 的测试相对 c59afef 无生产或测试差异。

独立 MySQL 8.0.46/InnoDB 执行 qualification.test_pages_mysql、qualification.test_page_forms、notice.test_qualification_notifications_mysql，22/22 通过，35.896 秒，0 失败、错误或跳过；包含 P2 退出重入与负责人降权测试。测试库 authm2test172ee588f3d9591b 已销毁，临时实例已清理，开发库未迁移。未重复 B11 专项或全量。人工浏览器布局与 A 的 NOTICE 目标链接仍待跟进。

### 2026-12-15 M2.P08 配套 B12 的 QUAL 通知链接（A，TESTED）

- 独立分支 `feature/qualification-notice-links` 基于 `origin/main` `fe3c7c7`（含 #34、#37）。此处记录 NOTICE 查询侧配套，不改变 C 的 P08 公共能力验收状态。关联 UC-11/21、BR-ORG-10、BR-NOTICE-21/22/30、SEC-REQ-05/13/14/15。
- `notice/targets.py` 按 interfaces §5 接入提交、批准、驳回、直接授予。负责人可看自己的提交通知；结果绑定原成员关系；授予复用本人当前资格查询。未扩展 M3 事件。
- `notice/test_qualification_notification_links_mysql.py` 新增 9 项，通过 B12 页面调用 B11，覆盖实际跳转、自批限制、降权、退出重入、归档、资格失效、错误绑定、通知归属与正文及已读状态保留。
- 离线使用 Django 5.2.20 和进程内占位配置。`python -B manage.py check` 无问题，`python -B manage.py test notice.test_page_urls qualification.test_page_forms --noinput` 18/18 通过。临时替换查询与权限函数的导航断言 9/9 通过，仅验证分支与路由。
- 据本地执行人反馈，真实 MySQL 联合回归 38/38 通过，耗时 118.769 秒，失败、错误、跳过均为 0。Django 系统检查正常，测试库正常创建及销毁。四组分别为 QUAL 通知链接 9 项、通知页面 11 项、QUAL 通知绑定 8 项、QUAL 页面 10 项。待人工评审。

### 2026-12-15 M2.B13 最终归档核对（IN_PROGRESS，人工浏览器证据待补）

B 基于最新 `origin/main` `af97600` 重新核对 Git 历史、PLAN/PROGRESS/interfaces 与公共符号，未仅沿用旧 PLAN 状态。#39 RES/USAGE/FAULT NOTICE 服务端绑定合并为 `15e6f3e`，#40 QUAL NOTICE 目标链接合并为 `ec8b4af`，#41 C 业务拒绝与确认失败审计契约合并为 `af97600`。完整 B01～B12 矩阵、PR/SHA、历史测试口径、P03～P06 消费证据、遗留责任和 B08/B12 人工浏览器手册见 [B13_ACCEPTANCE.md](B13_ACCEPTANCE.md)。

本次为文档归档，未修改业务代码，未重复执行 B11、B12、audit 或 C 完整业务测试，未提前执行 P09。#41 最终分支提交 `3437c83` 的 B 侧定向结果为 `audit` 58/58、2.959 秒；该结果不冒充 `af97600` 合并后全组回归。C 分支 `feature/m2-c-res-usage-fault`（核对时远端 HEAD `8fe19dd`）记录的 18/18、201/201、30/30、34/34、5/5 等均为不同提交和合成范围的阶段性证据；#36 尚未合入 `af97600`，C 对 #41 的共同基线实际调用、独立落库、事务回执和失败回滚由 C13 最终发布。

B08/B12 人工浏览器走查尚无 B 实际回填的操作记录、截图或缺陷处理结果，因此 B13 不标记 `TESTED`。待人工证据回收、必要缺陷复验和 C13 共同基线证据归档后，再更新最终验收结论并提交正式收尾 PR。

P3 文档整改与本地环境准备：按 PR #43 评审拆分 EQUIP/QUAL NOTICE 契约、修正设备新增路由和 E10 负责人通知目标，并补充平台管理员审批实验室创建步骤；独立 MySQL 3400 库已迁移，五个 B13 测试账号已创建，`/login/` 与 `/platform/login/` 启动检查返回 200。该环境启动记录不代表人工业务走查完成。同步 `origin/main` `f3e193b`（PR #42）时仅解决本文件尾部记录并存冲突，保留 A 的 M3.A02 历史证据。

## 2026-12-15 M3.A02 第二阶段 · 请假申请、审批与联动（IN_PROGRESS）

- PR #25 最终独立评审 APPROVE，P0/P1/P2/P3 剩余 0/0/0/0，已合入。此前 49/49、14/14、16/16 均为第一阶段独立证据。本次工作树 lab-safety-m3，feature/leave-workflows，fetch 后 HEAD 与 origin/main 均为 `af976005fa85726988d3d04bf73c64ddd00b2e7e`。
- 第二阶段代码 IMPLEMENTED。UC-22/23、BR-LEAVE-01～39、L01～L08、SEC-REQ-04～07/10/12～15/17/20/21/24。复用 PR #25 的内部转换及 A3/A5，增加人工批准、唯一负责人免审、本人提交与生命周期操作、待审审批、本人历史和通知链接。只读到期游标包含历史成员和归档实验室，SYSTEM 显式批次接入独立审计通知。
- 复用 #30、#35、#38、#39、#41 所在基线。统一锁计划及授权时刻。独立到期先于用户保存点，批准调用 USAGE 检查与 RES 取消及释放时段。LEAVE 依据真实变化核对审计快照、原因及必要通知回执。沿用 A03 四个事件与规范键，兼容 M2 既有预约取消正文、时间及已读状态。无模型和迁移变更。
- 共享虚拟环境离线执行 `python manage.py test leave.tests leave.test_services leave.test_workflows notice.tests notice.test_page_urls -v 1 --noinput`，53/53 通过，0.244 秒，无失败、错误或跳过。`python manage.py check` 无问题。进程内 dummy 数据库配置执行 `makemigrations --check --dry-run` 无变化，仅验证模型与迁移文件一致性。`git diff --check` 通过。
- A 已执行 `python manage.py test leave notice.tests notice.test_page_urls notice.test_notifications_mysql notice.test_c_notifications_mysql notice.test_notification_pages_mysql -v 2`。第二阶段真实 MySQL 联合定向验收 TESTED，147/147 通过，耗时 74.429 秒，0 失败、0 错误、0 跳过。新增 15 项 MySQL workflow 测试全部通过。空库迁移 29/29 通过，Django System Check 正常，测试数据库正常创建及销毁。M3.A02 整体保持 IN_PROGRESS。
- #36 合入共同基线后联合验收预约提交、审批及开始使用与请假批准并发、到期边界和双方结果一致性。本次未复制 C 的 workflow，未实现统一调度、完整 AUTH/ORG 撤权流程，未进行全项目回归。

## 2026-12-15 M3.A02 第二阶段集中评审整改（IN_PROGRESS）

- 独立评审 REQUEST_CHANGES，P0/P1/P2/P3 为 0/1/3/2。六项整改定向验收 TESTED，增量复核 APPROVE（REVIEWED，P0/P1/P2 为 0/0/0）。上节离线 53/53 和真实 MySQL 147/147（74.429 秒）仅为本次整改前证据。
- P1-01 在原锁集合内对每轮独立到期重新采时，跨截止时在用户保存点外有界补处理。最终决定重验身份和角色，统一时间用于请假、RES、USAGE、审计、通知及续期。新增可控时钟场景，覆盖审批跨开始、提交、取消、提前结束、自然完成、预约多轮到期、使用超时及 Session 失效。
- P2-01 仅在 LEAVE 区分已提交的用户操作、用户拒绝后独立事实提交及结果未知。P2-02 沿用 EQUIP 的事务退出注入方式，真实 commit 返回后模拟确认丢失，并在 on_commit 模拟回调异常，分别检查成功与拒绝页面及数据库结果。受控注入不等同于真实网络故障实验。
- P2-03 双连接测试绑定审批人主键、SQL 参数和行锁查询，分别观察执行开始与返回，核对持锁期间未返回及释放后结果。证据范围限于驱动调用和事务结果，不直接观测 InnoDB 内部等待状态。
- P3-01 免审批与人工待审重新读库核对审批方式、执行人、创建和决定时间及人工待审空字段。P3-02 同步 PLAN、interfaces 与本记录，保留此前各轮独立验收结果。
- 本次离线执行 `python manage.py test leave.tests leave.test_services leave.test_workflows -v 1 --noinput`，26/26 通过，0.070 秒，无失败、错误、跳过。`python manage.py check` 正常，进程内 dummy 配置的 `makemigrations --check --dry-run` 无变化。`git diff --check` 通过。
- A 已执行 `python manage.py test leave.test_workflows_mysql -v 2`。整改后真实 MySQL 25/25 通过，耗时 14.480 秒，含原 15 项和新增 10 项，测试库正常销毁。共享 NOTICE、RES、USAGE、AUTH 及公共事务契约未改动。保留 #36 共同基线最终联合验收、完整 AUTH/ORG 撤权、统一调度及完整集成后全量回归待办。

### 2026-12-15 B13 人工验收口径调整与本地库重置（IN_PROGRESS）

- A 明确：B08/B12 不必按完整人工清单逐项重复测试；已有自动化测试覆盖的功能、权限、事务、撤权和通知反例继续引用 #31、#32、#37、#40 及 B07/B11 历史 MySQL 证据。当前仅在时间允许时打开 EQUIP、QUAL 核心页面做轻量显示冒烟，完整人工功能走查、截图和报告记录留到最终演示/写报告阶段。
- B13 文档、PLAN 同步改为“自动化证据已归档，完整人工演示证据延后”，不填写未实际执行的人工通过结果，也不将该事项作为 P09 的新增阻塞。B13 仍为 `IN_PROGRESS`，剩余 C13/#36 共同基线正式证据和最终人工演示记录。
- 应用户要求，本地独立 MySQL 验收库已清空实验室、成员、申请、设备、资格、通知、审计和会话等业务数据，并通过项目账号服务重建 `b13_l1`、`b13_l2`、`b13_m1`、`b13_x1`、`b13_admin`；重建后账号数为 5、业务表计数为 0。调试服务重新启动，`/login/` 与 `/platform/login/` 均返回 200。该操作只重置本机临时验收库，未修改业务代码或 Git 历史。

### 2026-12-15 B13 收口口径、C13 只读核对与页面路由预检

- 按 A 最新确认和 B 的收口要求，B08/B12 不再逐项执行完整 23 项人工清单；自动化已覆盖的功能、权限、并发、事务、撤权和安全反例继续引用 #31、#32、#37、#40 及 B07/B11 历史 MySQL 证据。完整人工功能走查、截图和课程报告材料保留到最终演示阶段，不阻塞 B13 收口及 P09；当前仅要求核心页面轻量浏览并按实际结果记录。
- 为页面浏览写入最小 ORM 展示数据：`B13页面浏览实验室`（ID 1）、L1/L2/M1 成员关系、两个需资格类别、一台设备、M1 已取得资格、一条待审批 QUAL 申请和一条待审批 EQUIP 类别申请。该数据不是 workflow 业务验收或审计/NOTICE 证据。
- 真实登录会话 GET 预检：`b13_l1` 13 个、`b13_l2` 3 个、`b13_m1` 5 个核心路由均返回 HTTP 200，共 21/21；仅证明路由、会话和服务端模板渲染可达，不替代人工视觉检查。
- 只读核对 PR #36：仍为 Draft、未合并，HEAD `8fe19dd`，base `ec8b4af`，PR 状态 dirty，无新增 PR 评论；C 分支 PROGRESS 与 PR 正文仍将 C13 标为 IN_PROGRESS。可引用的 C 正式发布阶段性/合成证据为：#39 合并后 `811ef06` C13 workflow 18/18（5.420s）；`f808cfd` C 分支 30/30（3.615s）；与 #39/#41 初版合成 34/34（3.795s）；使用 #41 `3437c83` 白名单的临时合成预验 5/5（0.222s）。#41 后共同基线最终 C13 落库、回执和回滚证据仍待 C 发布，B 未重跑 C 业务测试。
- B 按 L1/L2/M1 页面清单完成浏览器轻量浏览并反馈“全部正常”，未见明显布局、中文显示、表单/按钮缺失或导航异常。本次不强制截图，未执行批准、驳回、授予或新增提交等写操作；该记录只覆盖核心页面显示检查，完整功能走查和截图仍按 A 口径延至最终演示/课程报告。

## 2026-12-15 M3.B04 审计查询基础批（B，待 C 人工确认）

基于最新 `origin/main` `73ec421ec4892d0628463faa4c83818455eecfb6` 创建 `feature/audit-query`。M3.B01 基础批保留在独立本地分支 `feature/account-disable-restore`（`5cc695f`），未混入本分支；本批已推送并创建 PR [#44](https://github.com/AliceChennnn/lab-safety-management/pull/44)，初始实现提交 `ecabdeb`，PR 状态文档补充提交 `9bd30a6`。A 已完成首轮评审：权限范围、字段投影、`AUDIT_QUERIED` 留痕和负责人侧排除访问审计的总体设计通过，同时提出 P2-01、P2-02 和 P3-01 整改项。

关联 UC-24、BR-AUDIT-08～17、SEC-REQ-17/18/21。正式口径为：平台管理员全局查询；当地负责人仅查当前实验室授权业务日志，不查平台登录/账号/审计访问记录；普通成员无查询权；任何业务角色不能经应用接口修改、删除或导出日志；不返回 `detail` 自由文本等非必要字段；查询访问本身留痕且不递归。

### 实现内容

- `audit/selectors.py`（新）：校验时间区间、事件、结果、操作者和平台实验室筛选；纯数字操作者按 ID，否则按账号名模糊查询；平台查询不限 scope，实验室查询固定当前 `LAB` 并排除 `AUDIT_QUERIED`；按 `-occurred_at,-pk` 排序，字段投影不含 `detail`、`event_id`、`request_id` 或 Session 信息。
- `audit/access.py`（新）与 `audit/services.py`：新增 `AUDIT_QUERIED` 成功动作。平台事件为 `PLATFORM`/`PLATFORM_ADMIN`/无 lab，负责人事件为已验证 `LAB`/`LEADER`；无 target、无 reason，`after_data` 仅允许 `{"returned_count": 本页条数}`。
- `audit/views.py`、`audit/urls.py`（新）和 `audit/templates/audit/list.html`（新）：提供 `/platform/audit/` 与 `/labs/<lab_id>/audit/`，复用 `protected_page`、Session 锁内续期、`require_lab_leader`、20 条分页和现有分页组件；侧栏增加平台审计查询和负责人实验室审计查询入口。
- GET 查询在 `observed_outer_transaction` 读事务内追加访问审计；未使用要求全局写业务事务的 `business_savepoint()`。审计写入异常会使该次 GET 事务回滚并进入统一错误页，不返回未留痕结果。非法筛选、普通成员和跨实验室访问不产生 `AUDIT_QUERIED`，拒绝仍走统一 `PROTECTED_ACCESS` 审计。
- 未新增迁移：`Action` 为字符串枚举，`AuditLog` 现有字段和索引可支持本批查询。未实现日志删除、导出、统计或定时清理；按 BR-AUDIT-14，课程项目期间不主动清理，90 天保留由只追加和部署/数据库备份策略承接。

### 2026-12-15 首轮评审整改

针对 PR #44 的评审意见完成整改并推送，后经 A 增量复审。

- P2-01：前台文档 GET 继续复用 Session 锁后的 `observed_outer_transaction`；HEAD 和带后台请求标记的非前台 GET 不进入前台 Session 续期事务时，`AUDIT_QUERIED` 改由审计服务自己的 `observed_outer_transaction` 写入，不再因缺少调用方事务返回 500，也不漏记允许请求的访问事件。
- P2-02：分页查询先物化 `Paginator.count` 和当前页行，再写本次访问审计；首次查询生成并在分页链接保留 `as_of` 稳定时间快照，后续页不把翻页过程中新产生的 `AUDIT_QUERIED` 计入同一结果窗口，避免 offset 偏移、重复或遗漏。重新提交筛选表单会生成新快照。
- P3-01：同步更新本文件、`docs/PLAN.md` 和 `docs/interfaces.md` 中的 PR/评审状态、事务边界与分页快照契约。

整改后在同一独立 MySQL/InnoDB 环境执行：

| 命令范围 | 结果 |
| --- | --- |
| `audit.test_query_pages_mysql` | 6/6 通过，71.430s |
| `audit` 全应用 | 64/64 通过，87.103s |
| `manage.py check` | 无问题 |
| `git diff --check` | 无空白错误 |

新增用例覆盖 HEAD/后台 GET 的审计独立事务，以及平台连续分页时 21 条预置访问日志与翻页新增审计不重叠、不遗漏。

### 初始真实验收

独立 MySQL/InnoDB（`127.0.0.1:3400`，一次性测试库 `test_lab_safety_pr30`）执行：

| 命令范围 | 结果 |
| --- | --- |
| `audit.test_query_pages_mysql` | 4/4 通过，38.538s |
| `audit` 全应用 | 62/62 通过，49.377s |
| `manage.py check` | 无问题 |

新增 4 个页面用例覆盖：平台可见 PLATFORM/LAB 日志、按实验室筛选及来源 IP 字段；负责人仅见本实验室且第二页不出现 `AUDIT_QUERIED`；普通成员 403、跨实验室负责人 404、业务账号访问平台页 403；时间/事件/结果/操作者筛选、21 条分页、非法参数 400、自由文本 `detail` 不进入页面，以及成功查询次数与非法请求不新增访问事件。

### 未完成边界

- 本批只完成应用内只读查询、访问留痕、基础页面和评审整改；A 已于 2026-12-16 对 `ae71fdd` 增量 APPROVE，原 P2-01/P2-02/P3-01 关闭且确认无需重复测试。完整人工走查、截图和课程报告归档仍待最终演示阶段，当前不宣称已合并或最终验收通过。
- 90 天以前日志的归档/清理部署任务、数据库备份恢复和超级权限下防篡改不属于本应用接口范围，未在本批虚构实现；90 天保留策略继续留待 M4。
- B01 的预约/使用/设备策略/账号通知跨模块依赖仍按原交接清单等待 C/A/B 其他批次；B04 不阻塞这些接口协调。

### 2026-12-16 同步最新 main 与 PR 状态

- PR #44 原 HEAD `ae71fdd` 基于 `73ec421`，与已合入的 #45～#48 在 `audit/services.py`、`docs/PLAN.md`、`docs/PROGRESS.md` 存在合并冲突。本批将 `origin/main=5235ad8` 合并进 `feature/audit-query`，保留两侧能力：`AUDIT_QUERIED` 的独立事务写入与 QUAL 生命周期审计分发并存；文档合并 #45～#48 事实与 B04 证据，未改动公告审计或其他模块生产行为。
- 冲突解决不改业务逻辑，按授权未重复已有 64 项审计测试；提交后仅做 `git diff --check` 与 Django 系统检查，并转 Ready for review 请求 C 人工确认，不自行合并。

### 2026-12-16 再同步最新 main=be04823 与收尾

- #45～#50（含公告审计 #49、故障恢复 #50）已全部合入 main，最新基线 `be04823`；PR #44 已是正式 PR（非 Draft），A 已对 `ae71fdd` 增量 APPROVE，C 尚未确认。
- 本批将 `origin/main=be04823` 合入 `feature/audit-query`：`audit/services.py` 同时保留 `_QUERY_ACTIONS` 的字段校验与 `ANNOUNCEMENT_ACTIONS` 分发，公告重放及 QUAL 生命周期等分发来自 main 未改；`docs/PLAN.md` 合并 #49 已合入状态、C02 `#50` 进展与 B04 最新 PR 状态；未改动查询实现、权限隔离、字段投影、分页或原 P2/P3 整改。
- 仅针对受冲突整合影响的公共审计与查询入口做定向复验（见本轮命令与结果）；未重跑 #49/#50 或其他模块已通过测试，90 天保留策略仍留待 M4。

### 2026-12-16 C 评审 P2-01/P2-02/P3-01 整改

- P2-01 根因：`require_lab_leader` 对跨实验室或无有效成员关系抛 `ResourceNotFound`，`protected_page` 直接返回 404 而未写拒绝审计。整改仅在实验室审计查询入口启用 `not_found_denial=True`：404 语义不变，已回滚读事务后以已验证账号 ID、`BUSINESS_USER` 写一次 `AUTH_PROTECTED_ACCESS` / `DENIED`，`PERMISSION_DENIED`、`scope=PLATFORM`、`lab_id=None`、无目标、无快照；其他页面 `ResourceNotFound` 行为未改。
- P2-02 根因：`as_of` 只截止 `occurred_at`，无法解决首次查询后延迟提交的历史时间日志进入 OFFSET 分页。改按 `(occurred_at, pk)` 倒序的签名游标分页：游标绑定规范化筛选、平台/实验室范围并校验签名，伪造、篡改、跨筛选或跨范围复用返回 400；一页取游标后的 20 条并给出下一页，相同时间戳由 pk 全序稳定排序。一致性边界：既有记录不重复、不偏移；新提交且排序在游标之前的日志不进入后续页，延迟提交且排序在游标之后的日志按全序在后续页出现一次；本次 `AUDIT_QUERIED` 位于游标之前不扰动后续页。不提供跨请求数据库快照。
- P3-01 根因：`str.isdigit()` 接受 Unicode 数字（如全角数字、上标）并对超长数字转换失败导致 400/500 不一致。改为仅接受 ASCII 十进制正整数、长度与 BIGINT 边界校验；`actor` 仅对数字/带符号数字意图报 400，普通用户名继续模糊查询。
- 修改：`audit/selectors.py`、`audit/views.py`、`audit/templates/audit/list.html`、`common/page_responses.py`、`audit/test_query_pages_mysql.py`，同步 `docs/interfaces.md`、`docs/PLAN.md` 与本文件。
- 一次性独立 MySQL 8.0.46/InnoDB 仅运行 `audit.test_query_pages_mysql`：**9/9 通过，26.495 秒，0 失败/错误/跳过**；含真实第二数据库连接的延迟提交事务、同时间戳 25 条分页、游标篡改/跨范围拒绝、拒绝审计单次落库、非法数字 400 与字段投影。Django check、`git diff --check` 通过；未重复历史 64 项审计全量、公告业务、QUAL 全量、M2 全量或 P09。

### 2026-12-18 M3.B04 最终归档（MERGED）

- PR [#44](https://github.com/AliceChennnn/lab-safety-management/pull/44) 已合入 main，合并提交为 `95433cc`；平台管理员全局查询、当地负责人本实验室查询、普通成员拒绝、字段最小投影、`AUDIT_QUERIED` 不递归访问留痕、签名游标分页及跨实验室 404 拒绝审计均已完成。
- 保留最终评审 P2-01/P2-02/P3-01 整改与定向 MySQL 证据：`audit.test_query_pages_mysql` **9/9 通过，26.495 秒，0 失败/错误/跳过**；接口与安全边界见 `docs/interfaces.md`「审计查询与访问留痕（M3.B04）」。
- 边界保持不变：本应用不提供日志修改/删除/导出；90 天保留与归档清理留待 M4，本轮未实现；完整人工浏览器走查/截图按既定口径延至最终演示，不以自动化或轻量浏览替代。

### 2026-12-16 M3.A03 QUAL 被动变化通知（A）

- 分支 `feature/qualification-lifecycle-notice`，基于 `73ec421`。UC-12/21、BR-QUAL-14、BR-NOTICE-11/21/22/24、SEC-REQ-15/21/24。通知子能力 REVIEWED，四类绑定见 interfaces §6。未改账号通知、迁移或触发流程。
- `python manage.py check`、`python manage.py test notice.tests notice.test_page_urls`（30 项）、`git diff --check` 通过。无数据库检查使用临时占位环境。
- 据成员反馈，评审前 MySQL 定向验收 46/46 通过，耗时 40.348 秒。
- 据成员反馈，整改后 MySQL 定向复验 7/7 通过，耗时 3.639 秒。R01/R02 已关闭，增量复核 APPROVE。撤销仅保留同语义历史重放。本人退出的两类失效通知校验启用的 BUSINESS 操作者，移除与解散保留禁用当事人接收能力。
- #47 同步已合入主线的 #45、#46 后，离线检查 38/38 通过。据成员反馈，账号及 QUAL 通知 MySQL 定向复验 54/54 通过，耗时 40.230 秒，冲突解决增量复核 APPROVE。
- 定向测试构造成功审计记录，B03 实际写入与调用方事务联调仍待验。已核对远程 B03 `48721dad`，补齐解散时原成员和负责人两类失效通知及定向测试。`QUALIFICATION_REVOKED` 审计契约待 B 交付后联调。尚未合并。

### M3.B03 成员关系资格失效首批（IN_PROGRESS）

- 基于 main `73ec421ec4892d0628463faa4c83818455eecfb6`，开发分支 `feature/qualification-membership-invalidation`；测试时为本地未提交增量，不包含 B01/B04。新增成员退出/移除的受限资格失效和 SYSTEM 自然到期预处理，返回实际变化 ID，配套三项仅成功的审计白名单；触发方负责真实对象绑定、审计及通知。
- 独立 MySQL 8.0.46/InnoDB 运行 `qualification.test_membership_lifecycle_mysql qualification.test_services_mysql audit.test_qualification_contract`，27/27 通过、4.405 秒、0 跳过；测试库及临时实例已销毁，未连接开发库。执行方式 `.venv/Scripts/python.exe -B ../run_qual_membership_mysql.py`，脚本使用随机端口及一次性测试库。Django 系统检查随测试通过；未运行 M2 全量或 P09。
- 实验室解散时成员终止原因待 A 确认，因此本批尚不支持解散入口和管理员对应审计，不宣称解散验收。QUAL 通知目标绑定、申请失效通知、A01 事务联调与 C 的预约/使用协同待确认；现有结果通知模板不代表真实绑定已验收。账号禁用和负责人降职不触发资格失效。
- A 已确认 EQUIP 失权处理范围：免职为指定负责人和实验室，退出/移除按结束的具体成员关系，解散为指定实验室；均返回实际变化 ID，由触发方组合审计及必要通知。现有接口只返回数量，兼容扩展及调用方联调待后续独立批。

### M3.B03 实验室解散资格失效增量（IN_PROGRESS）

- A 已确认解散成员结束原因 `LAB_DISSOLVED` 及四类 QUAL NOTICE 事件、实际接收人和稳定键；本批扩展成员失效入口及 AUDIT 支持真实平台管理员、同一锁后时间归档的实验室，以及 MEMBER / LEADER 两种实际成员。历史上方“解散未支持”是前一提交的状态。
- 独立 MySQL 8.0.46/InnoDB 执行 `qualification.test_membership_lifecycle_mysql qualification.test_services_mysql audit.test_qualification_contract`，30/30 通过，5.657 秒，0 跳过；测试库及实例已清理，未连接开发库。Django 系统检查通过。前次 27/27 为上一提交历史证据，两轮不累加。
- 上述两批已随 PR #46 合入 `0bbdcba`。NOTICE 事件及对象绑定由 PR #47 交付，待合入后与 A01 真实 workflow 联合验收；主动撤销、重授、预约和使用联动仍待后续；不运行 M2 全量或 P09。

### M3.B02 成员、负责人及解散失权设备创建待办（IN_PROGRESS）

- 初版基于 main `73ec421ec4892d0628463faa4c83818455eecfb6` 完成；#45、#46 合入后变基到 `0bbdcba`。成员退出/移除依据具体成员终止事实；负责人免职依据 A01 同事务先写入且绑定操作者、范围、成员、时间、request_id 和角色快照的真实 `LAB_LEADER_REMOVED` 成功审计；实验室解散依据同一外层事务内锁后 `ARCHIVED` 且 `archived_at=ctx.now` 的真实实验室事实。
- 三个受限 lifecycle 入口均返回实际由 `PENDING` 转 `INVALIDATED` 的创建类申请 ID：`invalidate_ended_membership_requests`、`invalidate_demoted_leader_requests`、`invalidate_dissolved_lab_requests`。成员路径限制在实际成员关系区间和同一申请人内；解散路径处理该实验室全部待审创建申请，并隔离其他实验室、终态申请和重复调用。旧 `invalidate_creation_requests` 数量接口保持不变；B01 专用 `invalidate_disabled_user_creation_requests` 仍保留在 B01 分支，本批不合并 B01 workflow。
- 变基后在最新 `0bbdcba` 上复跑同一独立 MySQL 8.0.46/InnoDB 命令和三个测试模块，49/49 通过，24.466 秒，0 失败、0 错误；测试库、随机端口实例和数据目录由脚本自动销毁。`audit/services.py` 相对最新 main 仅保留 EQUIPMENT_POLICY_INVALIDATED 的 MEMBER/PLATFORM_ADMIN 身份分支，未改写 #45/#46 的 NOTICE/QUAL 逻辑；未重复运行 QUAL 30 项、M2 全量或 P09。
- 内部 lifecycle 服务不写审计或通知，A01 workflow 按返回 ID 逐条写 `EQUIPMENT_POLICY_INVALIDATED` 并发送既有设备申请失效通知；动作白名单支持实际 MEMBER、LEADER、PLATFORM_ADMIN 的 LAB 成功事件。A01 真实编排、NOTICE 失败回滚及 B01 合流仍待后续联合验收。
- 解散设备入口与 LEAVE/QUAL 及 PR #47 的 NOTICE 绑定一致，只要求同事务归档和成员终止事实，不要求预先存在 `LAB_DISSOLVED` 审计行；`LAB_DISSOLVED` ORG 审计由 A01 按正式 ORG workflow 编排。若 A01 最终另行规定该审计必须先于各模块撤权写入，再补显式绑定校验和测试。

### M3.B03 主动资格撤销内部服务与审计契约（IN_PROGRESS）

- #51 C 评审范围锁 P2：负责人授权后先无锁 LAB 范围预检，再以重复的范围谓词及 `FOR UPDATE OF` 仅锁目标资格，锁后仍校验成员和类别范围。双连接测试确认外实验室资格被持锁时越权调用及时返回 `ResourceNotFound`，不等待对方释放；同实验室及历史回归保留。
- 首轮仅在锁定 SQL 中加范围条件仍等待外实验室行锁，6 项中 1 项失败；增加无锁预检后，在独立 MySQL 8.0.46/InnoDB 运行 `qualification.test_revocation_review_mysql`，6/6 通过、0.475 秒、0 跳过，测试库及实例已清理，系统检查通过。原 12/12、5/5 及 C 17/17 均为历史证据，不累加；未执行全量或 P09。

- 基于最新 main `be04823517afde3c729d9d718723520de560ef1e`（#50 已合入）创建独立分支 `feature/qualification-revocation`。新增 `qualification.revocation.revoke_qualification(*, ctx, qualification_id) -> QualificationRevocationResult`：要求公共业务事务、必要 User 锁与 Session 重验由调用方持有；服务内锁目标资格并再次通过 `require_lab_leader` 校验启用的 BUSINESS 实际当地负责人，核验目标资格的原成员关系与类别均属于 `ctx.lab_id`。合法未到期 ACTIVE 资格转 REVOKED、清除 `active_marker`、记录 `invalidated_at=ctx.now` 与 `invalidated_reason="REVOKED"`，保留历史与授权信息；永久资格可撤销。已到期 ACTIVE 优先分流为自然到期 EXPIRED（`invalidated_at=expires_at`、原因 `EXPIRED`），不伪造主动撤销；尚未生效或终态不覆盖；重复撤销返回 `changed=False` 与首次事实。正式规则未要求撤销交叉审批或禁止负责人撤销本人资格，未机械套用首次授予/重授限制。
- 新增 `Action.QUALIFICATION_REVOKED` 与 QUAL 生命周期白名单校验：仅接受实际 LEADER、`LAB`、目标 `QUALIFICATION`、`SUCCESS`、`reason_code` 为空；`before_data={"status":"ACTIVE"}`，`after_data={"status":"REVOKED","invalidated_reason":"REVOKED"}`；额外字段、培训证明/私人信息/自由文本及其他角色范围拒绝。自然到期仍为 `QUALIFICATION_EXPIRED`/SYSTEM，既有 `QUALIFICATION_INVALIDATED`、`QUALIFICATION_REQUEST_INVALIDATED` 契约保持兼容。服务本身不写审计或通知，调用方按 `changed=True` 与结果状态分流；`QUALIFICATION_REVOKED` 的 A 侧 NOTICE 首次投递绑定所需事实与审计快照契约已写入 interfaces §5/§6，NOTICE 生产代码由 A 后续接入。
- 定向验收使用一次性独立 MySQL 8.0.46/InnoDB 执行 `qualification.test_revocation_mysql`，12/12 通过，1.511 秒，0 失败/错误/跳过；覆盖永久/临时撤销、自然到期分流、无权限/跨实验室拒绝、原成员关系与类别绑定、负责人本人撤销边界、重复调用与终态隔离、`active_marker` 清除与历史保留、审计角色/范围/快照及额外字段拒绝、外层事务回滚、既有到期/失效接口与审计兼容。测试库已销毁、临时实例与目录已清理，开发库未迁移；未运行 #45～#50 或历史全量测试、M2 全量、QUAL 全量及 P09。
- C 侧预约取消原因码尚无资格撤销专用值，使用异常联动尚无编排入口，因此本批只交付可独立验收的 QUAL 内部服务及 AUDIT，不开放缺少预约/使用联动的完整撤销 workflow，不改 C 代码，不宣称完整主动撤销 workflow 已验收；M3.B03 保持 IN_PROGRESS。

### M3.B03 主动资格撤销 A 侧评审整改（PR #51，IN_PROGRESS）

- 整改基线为 `feature/qualification-revocation@161f6b8da736d55af90f5c9cd7ee65c05e084109`，保留原 12/12、1.511 秒的历史验收证据；不创建新 PR，不合并 #51，不扩大主动撤销或 RES/USAGE 范围。
- **P2-01**：更新 `qualification/revocation.py` docstring 与 `docs/interfaces.md`，按 SDD §4.2 明确未来主动撤销 workflow 六步顺序：公共事务及必要锁 → Session/权限/归属重验 → 可拒绝用户保存点之前独立调用 `expire_membership_qualifications` → 按实际到期 ID 写 SYSTEM/LAB `QUALIFICATION_EXPIRED` 审计及通知 → 进入用户保存点主动撤销及联动 → 用户拒绝仅回滚保存点、独立到期按外层提交结果处理。明确服务内已到期 ACTIVE 分支仅为防御性兜底，不得替代调用方保存点前独立到期，不得将自然到期记作 `QUALIFICATION_REVOKED`；调用方仅在实际变化且结果状态为 `REVOKED` 时写撤销审计。完整 workflow、RES/USAGE 联动及联合事务测试仍留后续。
- **P3-01**：`revoke_qualification` 在终态隔离后新增强制校验，要求目标资格的原 `LabMembership` 为 `ACTIVE` 且 `active_marker=1`；原关系已结束时遗留 ACTIVE 资格抛 `StateConflict` 且不覆盖历史，同一账号重新加入的新 membership 不得替代旧关系，新关系下合法资格仍可撤销；目标账号禁用不等于关系结束，仍可撤销；负责人本人撤销能力及 `QUALIFICATION_REVOKED` 审计白名单保持不变；合法 `REVOKED` 幂等回执在关系后续结束时仍保留首次事实且不产生新成功变化/审计。
- 本轮新增 `qualification/test_revocation_review_mysql.py` 5 项真实 MySQL 测试，一次性独立 MySQL 8.0.46/InnoDB 仅运行 `qualification.test_revocation_review_mysql`：**5/5 通过，0.448 秒，0 失败、0 错误、0 跳过**；测试库 `authm2testc905eddacb16baac` 已确认删除，临时数据目录已清理。`manage.py check` 与 `git diff --check` 通过；未重跑原 12 项或 QUAL/AUDIT/M2 全量，未运行 P09。M3.B03 保持 IN_PROGRESS。

## 2026-12-14 M3.A03 整改前记录 · 公告内部服务（A，IN_PROGRESS）

- 基于 `origin/main fc05de5`，独立分支 `feature/announcement-services`。关联 UC-20、BR-NOTICE-01～10/19～20/31、BR-FAULT-24～27、SEC-REQ-05/06/12/13/14/17/20/24。未接入正式审计、业务 workflow 或页面，不涉及 PR #24 的个人通知增量。
- NOTICE 新增 Announcement、AnnouncementRevision 和增量迁移 0002。手动公告按平台 ADMIN、本地 LEADER 分权。发布写首版，编辑按父锁顺序追加，撤回保留历史。旧页面并发提交暂按锁顺序保留两次修订，冲突提示待确认。普通查询按有效 Session、当前范围及发布状态过滤。管理查询暂仅返回可管理的已发布手动公告，历史及已撤回内容不开放。
- 历史候选接入点 `notice.announcements.publish_system_announcement`（已由 #55 正式 workflow 契约取代）。触发方锁内重验当地负责人及 Session，写入故障、设备及开放标记事实后以同一时刻的 LAB/LEADER OperationContext 调用。候选事件 FAULT_CONFIRMED、REPAIR_COMPLETED（尚未开放）、BOOKING_REOPENED（维修同时开放），data 仅 fault_id，键 `fault:<故障主键>:1:<小写事件名>` 与 ctx.event_key 一致。模板、键、来源绑定和审计去重待 A/B/C 确认。分步恢复缺少独立恢复事实。公告失败须由 C 回滚外层事务，个人预约取消通知单独处理。
- 共享虚拟环境离线执行 `python manage.py test notice.tests notice.test_announcements -v 1`，19/19 通过，System Check 通过。Django 离线生成 notice 迁移并以 makemigrations --check --dry-run 核对，无待生成变更。A 随后在本工作树执行 `python manage.py test notice -v 2`，真实 MySQL 52/52 通过，9.365 秒，失败、错误、跳过均为 0。原 NOTICE 37 项、新公告规则 4 项、新 MySQL 公告 11 项。notice.0002_announcement_and_revision 迁移成功，系统检查通过，测试库创建、迁移和销毁正常。第一阶段核心服务 TESTED，M3.A03 整体 IN_PROGRESS。

## 2026-12-14 M3.A03 集中整改（IN_PROGRESS）

- 上节为整改前 TESTED 证据，历史暂行口径以本节及 interfaces.md 为准。N01～N05、N07～N08 已落实内部逻辑，旧版拒绝，已撤回手动公告仅当前管理者可查，设备改名保留原修订。N06 缺独立恢复事实。NOTICE 增加 4 个固定事件及请假对象校验，任免、解散和账号变化事件待真实绑定。
- 共享虚拟环境、离线占位配置执行 `python manage.py test notice.test_announcements notice.tests.NotificationContractTests -v 1`，16/16，补充版本校验后单跑 notice.test_announcements 5/5（最终 5 项公告、12 项通知契约），Django System Check 通过。整改后 11 项公告及 3 项 MySQL 通知测试已导入发现，未运行。A 独占测试库时执行 `python manage.py test notice.test_announcements_mysql notice.test_m3_notifications_mysql notice.test_notifications_mysql.NotificationMySQLTests -v 2`。未执行全量、开发库迁移或外部业务接入。


- A 已执行上述整改后真实 MySQL 定向验收，33/33，11.186 秒。测试库创建、迁移及销毁正常。核心服务整改后定向验收 TESTED，M3.A03 整体 IN_PROGRESS。覆盖公告、M3 通知绑定及受影响的原通知服务。分步恢复事实及系统公告跨模块绑定仍待 C 确认。
- 通知决策按 A 确认的编号记录。T01 单负责人免审批成功仅页面提示。T02 普通主动成功仅页面提示。T03 账号禁用及实际被动业务变化分别通知。T04 实验室解散及实际被动业务变化分别通知。其他通知规则见 interfaces.md。

## 2026-12-16 M3.A03 主线整合（IN_PROGRESS）

- feature/announcement-services 从 fc05de5 快进至 89da0c6。原有 14 个文件已逐项核验备份。恢复公告模型、0002 迁移、内部服务、查询和专项测试。公共通知实现及契约测试沿用 #42、#45、#47 合入后的主线。上节为同步前历史记录。
- 离线执行 `python manage.py test notice.test_announcements notice.tests notice.test_page_urls --noinput -v 1`，38/38 通过，0.278 秒。Django System Check 无问题，离线 dummy 配置下 makemigrations --check --dry-run 无变化。公告与 M3 通知 MySQL 专项仅收集 14 项，未执行。公告审计、C02 事件契约、ORG 治理通知、公告 workflow 及页面仍待后续处理。

## 2026-12-16 M3.A03 公告浏览和管理页面（IN_PROGRESS）

- 基于 89da0c6，关联 UC-20、BR-NOTICE-01～10/19/20/31、SEC-REQ-04～06/13/15/20。平台与实验室列表分页展示，详情按当前权限读取。管理仅限对应 ADMIN 或当地有效负责人，只展示手动公告，已撤回内容只读。工作台按范围提供入口。
- 发布、编辑、撤回表单校验字段白名单、纯文本长度、重复字段、版本号与明确确认。编辑预检旧版本，最终冲突仍由已有服务在父行锁内判断。页面仅开放 GET/HEAD，表单禁用，不调用写服务。公告 AUDIT 与正式 workflow、ORG 治理通知、REPAIR_AND_REOPEN 待契约后接入。
- 离线执行 `python manage.py test notice.test_announcement_pages notice.test_announcements notice.test_page_urls --noinput -v 1`，25/25 通过，0.142 秒。Django System Check 和 git diff --check 通过。notice.test_announcements_mysql 收集 14 项（含新增页面测试 3 项），未执行，待 A03 集中验收。

### 2026-12-16 M3.A03 公告审计协调与治理通知（IN_PROGRESS）

- UC-20/21、BR-NOTICE。workflows.announcements 在锁后重验手动操作的 Session、角色和范围，按持久化修订构造审计前后值。系统公告沿用 C02 事务，仅首次创建记账。表单已适配 workflow，正式 HTTP 写入口仍关闭。B 已确认四项动作但尚未注册，未注册时拒绝写入。真实成功路径待注册后联调。
- NOTICE 已实现任免和解散通知。首次投递绑定成功审计与实际终态，任免按审计 ID 区分，解散核对本次结束关系的接收人全集，含禁用账号。重放保留原回执。成员移除沿用 #42。待 ORG 协调层接入，REPAIR_AND_REOPEN 待 C 确认。
- 离线 python manage.py test notice.tests notice.test_announcement_workflows notice.test_announcements notice.test_announcement_pages notice.test_page_urls -v 1 --noinput 通过 48/48（0.221 秒）。python manage.py check、git diff --check 通过。notice.test_announcements_mysql、notice.test_governance_notifications_mysql、notice.test_m3_notifications_mysql 共 24 项仅收集，未运行 MySQL，留待集中验收。

### 2026-12-16 M3.A03 系统公告契约补齐（IN_PROGRESS）

- UC-20、BR-NOTICE-28/29、BR-FAULT-24～27。按 C 确认的事件字段、固定文案及稳定键区分维修、分步恢复和同时恢复。合并公告与分步公告互斥，保留故障确认及维修公告的历史重放和审计幂等规则。
- 两种恢复公告待 C02 首批提供真实对象绑定，当前拒绝首次发布及无法验证 recovery_id 的重放。B 注册公告审计和集中 MySQL 验收仍待办。
- python manage.py test notice.test_announcements notice.test_announcement_workflows -v 1 --noinput 离线 10/10 通过（0.009 秒）。python manage.py check 和 git diff --check 通过。调整旧 MySQL 用例以覆盖恢复证据缺失时拒绝和维修写入回滚，仅做语法检查，未运行 MySQL。

### 2026-12-16 M3.A03 接入 #49、#50 与正式手动写入口（IN_PROGRESS）

- feature/announcement-services 从 89da0c6 快进至 be04823。外部备份 27 个文件逐件通过 SHA-256，另保留独立 stash。选择性恢复 24 个无重叠文件并校验哈希，合并 PLAN、PROGRESS、interfaces，保留各阶段验收证据。
- UC-20、BR-NOTICE-01～10/19～20/28～29/31、BR-FAULT-24～27。平台 ADMIN 和当地 LEADER 的发布、编辑、撤回均已通过受保护 POST 接入真实 workflow。锁后重验 Session、权限、对象及适用版本，按实际修订同步写 #49 审计，审计不含标题和正文。系统公告无人工入口。
- #50 恢复记录通过 get_booking_recovery_in_lab 绑定，区分单独维修、分步恢复和同次合并。首次发布核验真实状态，重放验证历史修订及原审计。C02 仍负责触发流程、恢复记录创建、故障业务审计及外层事务。ORG 治理通知由对应 workflow 后续接入。
- 离线执行 `python manage.py test notice.tests notice.test_announcement_workflows notice.test_announcements notice.test_announcement_pages notice.test_page_urls audit.test_announcement_contract -v 1 --noinput`，60/60 通过（0.221 秒）。python manage.py check、git diff --check 通过。MigrationLoader(None) 与 MigrationAutodetector 离线比对无模型差异、无迁移冲突，包含 notice.0002 和 fault.0003，未连接数据库。
- 集中 MySQL 命令为 `python manage.py test notice audit.test_announcement_contract_mysql fault.test_booking_recovery_mysql --pattern="test*_mysql.py" -v 2`。初次仅收集 132 项（NOTICE 116、公告审计 9、恢复记录 7）。A 随后执行真实 MySQL 集中验收，132/132 通过（100.157 秒，TESTED）。

### M3.A03 独立评审整改（IN_PROGRESS）

P2-01、P3-01 均已关闭。整改后表单及页面专项测试 8/8 通过（0.077 秒）。已核对安全控制与已有测试证据，完整独立安全审查尚未完成。A03 保持 IN_PROGRESS，待 A01、C02 联验。

- P2-01：公告发布和编辑表单在长度校验前将 CRLF、CR 统一为 LF，正文上限仍为 4000 字符。新增多行正文 4000/4001 字符边界测试。离线执行 `python manage.py test notice.test_announcement_pages -v 1 --noinput`，8/8 通过（0.077 秒），Django check 通过。
- P3-01：同步 PLAN 与验收证据。132/132 为本次表单整改前的独立记录，本轮未重跑 MySQL。A01 治理通知触发与 C02 完整故障事务仍待联验。

### M3.A03 PR #55 远程评审 P2 整改（IN_PROGRESS）

- 依据 BR-FAULT-20/21/26 对齐 #53。仅 BOOKING_REOPENED 增加 DISMISSED 关闭后的独立恢复路径，核验报告、关闭和恢复时间、关闭人、实际恢复人及 with_repair=False。保留实验室范围、权限、首次开放检查和历史重放规则，禁止误报触发故障确认、维修完成或合并公告。
- 离线执行 `python manage.py test notice.test_announcements notice.test_announcement_workflows -v 1 --noinput`，13/13 通过（0.020 秒），系统检查通过。未重跑历史 132 项。
- A 随后完成真实 MySQL 单项复验，notice.test_announcements_mysql.AnnouncementMySQLTests.test_dismissed_reopening_reuses_original_revision_and_audit 通过 1/1（0.327 秒）。Django 系统检查通过，全部空库迁移成功。

### M3.A03 PR #55 C 侧评审 P2 调用契约整改（IN_PROGRESS）

- 统一接口总表、A03 调用表和 C02 接入说明。系统公告唯一正式入口为 `workflows.announcements.publish_system_announcement`，业务协调方不得直调 NOTICE 底层同名函数跳过审计。
- C 侧独立 MySQL 复跑 40/40 通过。本次仅修正文档，未重复运行测试。

## 2026-12-16 M3.C03 有界到期调度（C，LEAVE 首批 TESTED）

- 基于 `main` `95433cce5f4a66c6eb365546342c7514014a2301`，交付一次性 `python manage.py process_due_events`。命令固定发现时间，按主键游标分批及实验室分组，调用真实 LEAVE 到期 workflow 进行锁后复验、状态变化、成功审计和必要通知。未知提交结果或提交后异常传递给调用方。
- macOS arm64、Python 3.13.12、Django 5.2.20、独立 MySQL 8.0.46/InnoDB 执行 `python manage.py test --noinput --verbosity 2 common.test_due_events_mysql`，**4/4 通过，0.196 秒，0 失败、0 错误、0 跳过**。覆盖多实验室的实际状态及事件归因、分页边界和重复运行、锁后重新取时，以及异常传播。Django check 和空库迁移 **30/30** 通过，临时实例及测试库已清理。
- LEAVE 首批需由部署方触发命令。后续整合及实际定向证据见本页末尾 M3.C01/C03 记录。

### M3.C01/C03 统一到期调度与使用超时（IN_PROGRESS）

- 以合入 #36 的 `52414ea` 为基线整合 #57 与 #58。单次调度对 LEAVE、RES、USAGE 分别限页并按实验室分批，各批重新取锁后时间。超时协调由调度和前台工作流复用，发生时间为预约实际截止，较早的授权终止、实际占用、预约时段均保留。必要审计及通知失败时回滚当前批。
- GIT 基线对应真实 MySQL 8.0.46 / Python 3.13.12。`python manage.py test common.test_due_events_mysql workflows.test_usage_overdue_mysql workflows.test_usage_c13_mysql --noinput -v 2` 通过 15/15（0 跳过，2.213 秒），包含双连接重试去重和通知插入失败回滚。数据库系统检查通过，模型无迁移差异，空库 32 条迁移、32 张 InnoDB 表，临时测试库已清理。本轮未执行历史全量或 M4。
- QUAL 调度等待 #59 确认依赖预约取消和实际使用失权的成功审计、必要通知与相应业务联动。现有自然到期资格仍按真实截止判定授权有效性，统一调度未写入资格状态。

- B01/B02/B03 联动接口增量提供按实验室分页的原预约区间及实际使用范围查询，以及绑定真实已禁用账号的预约取消。独立 MySQL 定向 **4/4 通过，0.190 秒，0 跳过**，覆盖跨实验室和混合预约批次拒绝、实际占用范围、仍在使用的历史成员关系和原超时查询。

- C 的 QUAL 批处理已完成内部编排。预约自身到期优先；剩余实际受影响预约复核完整区间；实际使用失权保留占用及最早授权终止时间。C 专项及直接影响用例 4/4，另验历史异常开始时间等于或晚于资格截止的两个子例 1/1，均为真实 MySQL、0 跳过。本地使用隔离 A/B 候选契约的联验 4/4 通过，试验白名单与调度调用保留在独立补丁。

- 同步 #60 合并提交 `13c7ada`，保留通知和页面授权选择器，以及到期和失权范围查询。补齐资格撤销和设备策略触发的预约取消角色复核。独立 MySQL 相关定向 **7/7 通过，0.439 秒，0 跳过**，包含资格到期原子回滚、当前当地负责人及原通知链接。

### M3.C01 B01/B02/B03 使用异常联动入口（C，定向 TESTED）

- 基于 C 资格到期 `2e3a3e3` 和 #57 范围查询 `9e7e4c7`。在调用方的公共事务及必要锁内重验管理员、真实禁用账号或当地负责人，以及实际使用范围和占用。账号禁用、策略变更、资格丧失复用同一审计与通知实现。成员退出或移除待单独确认关系绑定和操作者。
- macOS arm64、Python 3.13.12、Django 5.2.20、独立 MySQL 8.0.46/InnoDB。本批运行 `workflows.test_usage_overdue_mysql.UsageOverdueMySQLTests` 中新增的 4 项定向测试，**4/4 通过，0.194 秒，零跳过、零失败**。覆盖角色和禁用账号绑定、真实范围与占用、无效审计回执后的原子回滚。
- 另用未提交的严格审计和通知契约预览运行 `workflows.test_eligibility_contract_preview_mysql.EligibilityProviderPreviewMySQLTests` 的 3 项实际联动用例，**3/3 通过，0.176 秒，零跳过、零失败**。覆盖账号禁用本人通知与重复调用、真实负责人审计和首次终止授权保留、第二条负责人通知触发实库约束后整批回滚。两次 Django check、迁移一致性与 32/32 空库迁移通过，测试库和临时实例已清理。正式 A/B 实现合入后复验。

### M3.B01 完整账号禁用恢复业务（本地分支完成，正式公共依赖待合入）

- `feature/account-disable-restore` 已同步 `origin/main` `13c7ada`、#62 审计契约与 #57 联动接口；保留 `f15ce0d` 的账号、会话、请假、设备申请及通知基础。
- workflow 按真实账号枚举所有实验室与成员关系并锁用户（操作者、目标、有效负责人）、实验室、成员关系、未执行预约、实际使用及占用；锁后重验 Session 与实际管理员权限；在用户保存点前以 SYSTEM/LAB 独立处理自然到期预约并写审计通知；账号保存点内更新账号/会话版本、写账号审计通知、失效设备申请与待审请假、按实验室及原成员关系分组调用 #57 `cancel_unstarted_reservations(reason_code="ACCOUNT_DISABLED", affected_user_id=...)` 写 `RESERVATION_CANCELLED` 审计通知、调用 #57 `mark_usage_anomalies_with_events(anomaly_type=ACCOUNT_DISABLED)` 标记使用异常并保留 `ActiveUsage` 与 `IN_USE` 预约；恢复只切回账号启用，不清会话版本、不复活旧预约/待办/终止授权。
- 正式平台账号管理页面已恢复并接入实际 workflow；模板文案同步完整禁用后果。未修改 C 的预约/使用/机构生产代码。
- 本分支真实 MySQL 8.0.46/InnoDB 运行 `workflows.test_account_disable_mysql accounts.test_account_pages_mysql`，**20/20 通过，37.824 秒，0 跳过**。覆盖跨实验室取消仅影响目标账号、同成员关系批量、自然到期先于拒绝保存点、保留其他成员预约、恢复不复活旧会话、账号/请假/预约/使用通知失败整批回滚、权限/自禁用/最后管理员/并发会话、正式页面权限。
- 使用异常成功直通仅发生在临时集成分支 `temp/b01-notice-integration`（本地提交 `1e122d6`，未推送、不并入生产分支）：仅在临时分支扩展 NOTICE 异常白名单后，`test_disable_marks_active_usage_anomaly_and_keeps_occupation` 与迟到通知失败回滚用例 2/2 通过。当前共同 main 的 NOTICE 仍拒绝新失权异常键，故正式 B01 PR 待 A 正式 NOTICE 契约合入后复验；`#57` 尚未合入 main，也未将临时契约作为正式生产实现。
- #61/#62 正式 PR 当前无评审意见；#56 已由 B APPROVE；#57 取消原因列表仍缺 `QUALIFICATION_LOST`，已在 #59 请求 C 增补。

- 2026-12-17，#57 同步 `c0c0b2b`，补齐 `QUALIFICATION_LOST → LEADER/LAB`。资格重授调用维持既有签名，按真实当前当地负责人、预约成员关系、设备及类别共同核验范围，拒绝混入越界 ID 的整批请求。独立 MySQL 8.0.46/InnoDB 相关 **3/3 通过，0.144 秒，0 跳过**，覆盖跨范围、幂等、占用保留及既有账号禁用和策略原因。Django check、迁移一致性、空库迁移 32/32 通过，测试库和实例已清理。

- 2026-12-17，#57 同步含 #61、#62 的 `dfb303f`，实现 `EQUIPMENT_ARCHIVED → LEADER/LAB` 且维持取消签名。RES 将显式 ID 绑定同一台已归档设备，重验当地负责人、同事务的设备归档审计、实际使用及开放故障门禁。自然到期仍优先。独立 MySQL 8.0.46/InnoDB 运行 `reservation.test_reservation_lifecycle_mysql.ReservationLifecycleMySQLTests` 中新增三项归档专项，**3/3 通过，0.150 秒，0 跳过**。系统检查、迁移一致性及空库迁移 32/32 通过。验证使用真实库中的设备和审计夹具。B02 workflow 与正式 NOTICE 留共同基线增量联验。

- 2026-12-17，基于最新 main `e1daa50` 创建独立最小前置分支 `feature/m3-qualification-policy-contract`，用于解除 #64 NOTICE 与 B02 循环依赖：新增 `QualificationRequest.invalidated_reason` 字段及既有迁移 `qualification/migrations/0002_qualificationrequest_invalidated_reason.py`；成员关系失效服务将申请原因持久化为 `MEMBER_EXIT`、`MEMBER_REMOVED` 或 `LAB_DISSOLVED`；`QUALIFICATION_INVALIDATED` 与 `QUALIFICATION_REQUEST_INVALIDATED` 审计契约补充 `POLICY_CHANGED`（仅 LEADER/LAB、合法正数 actor/lab/target ID、空原因码、精确快照）。未带入 B02 策略服务、设备迁移、workflow、页面或普通归档代码，不代表 B02 完整业务已交付。
- 验证证据：真实 MySQL 8.0/InnoDB 运行 `qualification.test_policy_contract_mysql qualification.test_membership_lifecycle_mysql` **16/16 通过（1.978 秒，0 跳过）**，覆盖字段默认值与持久化、已有申请记录 `0001 → 0002` 增量迁移保留状态且新字段为空、两类 `POLICY_CHANGED` 合法写入与角色/范围/目标/快照拒绝、既有退出/移除/解散/自然到期/主动撤销审计兼容、成员关系失效申请原因持久化及审计保存点回滚。测试运行于全新临时 MySQL 库，全部迁移从空库成功应用并经迁移测试验证增量升级；Django check、`makemigrations --check --dry-run`（No changes detected）及 `git diff --check` 通过，临时实例与测试库已清理。

- 2026-12-17，B03 同步正式 main `9fe69b1`（含 #57/#59/#61/#62/#65/#66/#64 正式公共契约），移除成功路径临时 NOTICE 替身与缩短旧阻塞断言，正式成功与失败注入均使用 #64 通知实现。运行真实 MySQL 8.0/InnoDB 专项 `workflows.test_qualification_regrant_mysql qualification.test_regrant_pages_mysql qualification.test_regrant_mysql`，**21/21 通过，17.672 秒，0 失败，0 跳过**。覆盖主动撤销及正式通知、重授、旧资格 `SUPERSEDED`、永久/临时转换、延长保留合法预约、缩短仅取消失去完整区间覆盖预约、`QUALIFICATION_REVOKED`/`QUALIFICATION_LOST`、实际使用异常及占用保留、预约自然到期优先、用户操作拒绝后独立到期事实保留、正式通知失败整体回滚（撤销失败与缩短/预约取消通知故障注入）、负责人列表/详情/重授/撤销页面成功路径及权限、CSRF、跨实验室和降职负责人拒绝。

- 2026-12-17，B03 PR #69 正式评审整改（基线 `b8fe206`，分支 `feature/qualification-regrant`）：修复 P2-01 资格自身自然到期事务边界与 P2-02 重要拒绝/确定回滚独立审计。`workflows.qualification_regrant` 撤销与重授合并为单一外层公共事务：先规划并一次性获取必要 User 锁（当前有效负责人、操作者、目标账号），再锁定 Session、实验室、成员关系与实际目标，锁后统一采样 `now` 并重验 Session、启用 BUSINESS 实际负责人、目标归属及锁计划；在用户可拒绝保存点之前按 `now` 完整分页调用新增 `workflows.qualification_expiry.expire_qualifications_with_events` 及既有 `expire_reservations_with_events`，以 SYSTEM/LAB 物化自然到期资格、预约及正式审计/通知；用户操作被预期业务拒绝时保留独立到期事实，已到期资格进入重授保留 `EXPIRED` 历史而非 `SUPERSEDED`，预约自然到期优先、实际占用及使用异常联动不变。补齐撤销/重授委托后重要拒绝、确认回滚独立审计：复用 `record_denial`、`DeniedAuditContext` PLATFORM 无目标边界；`QUALIFICATION_REVOKED` 成功契约不变并开放受限拒绝/失败元数据校验，`QUALIFICATION_GRANTED` 使用既有拒绝契约；`CommitOutcomeUnknown`、已提交结果及 `PostCommitError` 不补写失败/拒绝，独立审计失败不改变真实业务结果或原始异常。真实 MySQL 8.0/InnoDB 定向：`workflows.test_qualification_regrant_mysql` **19/19 通过（41.777 秒，0 失败，0 跳过）**；直接受影响专项 `qualification.test_regrant_pages_mysql qualification.test_revocation_mysql qualification.test_revocation_review_mysql workflows.test_qualification_expiry_mysql workflows.test_reservation_expiry_mysql audit.test_loss_audit_contract_mysql` **37/37 通过（34.153 秒，0 失败，0 跳过）**，新增拒绝契约测试后复验 `qualification.test_revocation_mysql` **13/13 通过（5.973 秒）**。保留此前正式基线 21/21（17.672 秒）历史证据；Django `check`、`makemigrations --check --dry-run`（No changes detected）及 `git diff --check` 通过。

- 2026-12-17，B02 同步正式 main `9fe69b1`（含 #57/#59/#61/#62/#65/#66/#64 正式公共契约），复用已合入的 `QualificationRequest.invalidated_reason`、`qualification/migrations/0002` 及 `POLICY_CHANGED` 审计契约，未重复创建字段或迁移。同步后于正式基线运行真实 MySQL 8.0/InnoDB 专项 `workflows.test_equipment_policy_mysql equipment.test_policy_pages_mysql equipment.test_policy_changes_mysql equipment.test_policy_foundation_mysql equipment.test_authority_invalidation_mysql`，**31/31 通过，29.888 秒，0 失败，0 跳过**。覆盖五类策略申请及审批/生效、唯一负责人直接生效与多负责人交叉审批、策略与培训版本及失权失效、资格与待审资格申请 `POLICY_CHANGED`、正式预约取消与使用异常、普通归档 `EQUIPMENT_ARCHIVED`、自然到期优先、完整分页、实际占用及开放故障门禁、正式通知成功及失败整体回滚、A01 成员退出/移除/免职/解散联动及策略页面权限。此前旧基线出现的两项普通归档失败已在正式 main 同步后复验通过，并以独立 MySQL 证据确认，未依赖静态合并推断。

- 2026-12-17，B02 PR #68 正式评审整改（基线 `d4fa3ee`，分支 `feature/b02-equipment-policy`）：修复 P2-01 唯一负责人直接生效缺理由校验与持久化、`EQUIPMENT_POLICY_CHANGED` 审计缺少必要安全属性前后值与审批方式；修复 P2-02 独立到期预处理与最终业务事务间时间间隙；补齐 P2-03 委托后重要拒绝与确定回滚独立审计。唯一负责人和多负责人审批均校验并持久化理由至目标记录 `last_policy_change_reason`（新增 `equipment/migrations/0004_policy_change_reason.py`）；`EQUIPMENT_POLICY_CHANGED` 按五类策略采用严格最小白名单并记录 `approval_method`（`SOLE_LEADER` / `MANUAL`），理由不进入审计快照；最终外层事务锁后取统一 `now`，在用户保存点前以 SYSTEM/LAB 物化资格及预约自然到期；拒绝保留独立到期，UNKNOWN/已提交/提交后异常不补写失败审计。真实 MySQL 8.0/InnoDB 定向：`workflows.test_equipment_policy_mysql` **24/24 通过（56.000 秒，0 失败，0 跳过）**；直接受影响专项 `workflows.test_qualification_expiry_mysql workflows.test_reservation_expiry_mysql audit.test_loss_audit_contract_mysql equipment.test_policy_changes_mysql equipment.test_policy_foundation_mysql equipment.test_policy_pages_mysql equipment.test_authority_invalidation_mysql` **35/35 通过（33.564 秒，0 失败，0 跳过）**。保留此前正式基线 31/31（29.888 秒）历史证据；Django `check`、`makemigrations --check --dry-run`（No changes detected）及 `git diff --check` 通过。

- 2026-12-17，B01 同步正式 main `9fe69b1`（含 #57/#59/#61/#62/#65/#66/#64 正式公共契约），解决文档冲突并保留最新公共接口。于同步后的正式基线运行真实 MySQL 8.0/InnoDB 专项 `workflows.test_account_disable_mysql accounts.test_account_pages_mysql`，**20/20 通过，58.175 秒，0 失败，0 跳过**。覆盖账号禁用及恢复、全部待审设备策略申请失效、跨实验室未开始预约取消、`ACCOUNT_DISABLED` 正式审计及通知、实际使用异常和实际占用保留、旧 Session 失效、恢复不复活历史申请/预约、正式通知失败整体回滚、平台账号管理页面与权限校验。

- 2026-12-17，B01 按 #67 P2-01 评审整改 `workflows/accounts.py` 公共锁序：禁用前先只读规划并一次按 User 主键升序锁定操作者、目标账号及目标所属启用实验室的全部有效负责人；随后依序锁 Session、Lab、Membership、预约和使用占用，全部锁齐后再采时并重验 Session、平台管理员权限、目标账号及业务事实。锁后发现实验室或有效负责人集合超出计划时以 `StateConflict` 拒绝并回滚，不逆序补取 User 锁；自然到期仍以锁后时间在用户保存点前按 SYSTEM/LAB 独立物化。定向真实 MySQL 运行 `workflows.test_account_disable_mysql`，**20/20 通过，39.695 秒，0 失败，0 跳过**，包含新增锁计划顺序、范围漂移拒绝及锁后取时驱动自然到期测试；此前 `20/20` 正式专项证据保留。

- 2026-12-18，B02 PR #68 合并已合入的 `origin/main` `aa11463`（含 #67 B01 账号禁用与恢复），保留 B01/B02 两侧 `audit/services.py`、`equipment/services.py` 与文档契约，并补齐 #67 合流后 P3-01 真实联动定向：通过五类新增策略申请的真实 workflow 创建待审申请后禁用申请人，验证五类申请均转为 `INVALIDATED`、逐条写入 `EQUIPMENT_POLICY_INVALIDATED` 审计与通知且恢复不复活，并复验 #68 原策略变更/归档及页面原版本、审批人展示。真实 MySQL 8.0/InnoDB 运行 `workflows.test_account_disable_mysql accounts.test_account_pages_mysql workflows.test_equipment_policy_mysql equipment.test_policy_pages_mysql`，**51/51 通过（79.201 秒，0 失败，0 跳过）**。


## 2026-12-20 M4.B01 PR #82 A 侧静态评审定向整改（IN_PROGRESS，待复核）

- 基于 `feature/m4-b01-deployment-prep` 原 HEAD `4ecfabcb4d677321d36326eae64c47f249cc5472`，完成五项 P1 整改：新增 `common/client_ip.py` 可信单层代理解析并接入审计来源 IP 中间件，生产以 `DJANGO_TRUSTED_PROXY_IPS` 显式声明代理，Nginx 以 `$remote_addr` 覆盖 `X-Lab-Safety-Client-IP`/`X-Forwarded-For` 且不再透传链；新增 `deploy/scripts/stop-services-safe.sh` 维护静默顺序（停 Web→停 timer→等待 oneshot→复核无 active/activating→无残留业务进程，超时停止发布）；`restore-verify.sh` 将校验文件严格绑定到实际恢复文件（单记录、basename 一致、SHA-256 复算、拒绝符号链接/组写、失败不建库不导入、导入前复核）；静态资源版本化为 `<release>/staticfiles` 并随 `current` 与代码/独立 venv 同步切换，Nginx 读取 `current/staticfiles`，回滚恢复旧静态资源；新增 `config/restore_validation_settings.py` 与只读账号 `lab_safety_restore_verify`，仅允许 `lab_safety_restore_YYYYMMDD(_HHMM)` 库并拒绝生产/Lab4 库与生产账号，恢复文档改用独立验证配置核验 `showmigrations`。
- 本轮本地验证：`deploy/tests/test_deployment_config.py` 23/23 通过（含生产配置拒绝、恢复验证配置隔离、可信代理安全用例、路径/静态/静默契约与 LF/敏感信息检查）；`deploy/tests/test_deployment_scripts.sh` 全部模拟场景通过（含 checksum 绑定、校验失败无创建/导入、静默等待/超时/残留进程）；真实 MySQL 8.0/InnoDB 隔离库运行新增 `accounts.test_proxy_ip_mysql` 5/5 通过（实际 AUTH_LOGIN 审计来源 IP、IPv4/IPv6、非可信伪造头、缺失/非法/多值回退、默认不信任）；`manage.py check --deploy --settings=config.production_settings` 仅剩已接受 W004 时区配置提示（输出见下）。
- 待执行（不得标记通过）：真实 Linux/systemd/Nginx 环境验证、HTTPS/HSTS 实测、真实云端预检、真实 MySQL 备份及隔离恢复演练（含恢复验证账号 showmigrations）、实际 Linux 权限位与 Nginx 反代审计来源 IP 验证。未连接或修改华为云/Lab4，未合并 PR，等待 A/C 复核。

## 2026-12-20 M4.B01 PR #81 A 侧静态评审定向整改（IN_PROGRESS，待复核）

- 基于 `feature/reservation-week-view` 原 HEAD `4ba2c9742657c2bea32a134bbe12eb974ca847ed`，仅定向整改不扩大 M4 范围。统一 `reservation/time_input.py` 解析非法/不存在日期时间及超范围转换，避免 HTTP 500 而不捕获所有 Exception；`slot_starts` 严格升序/去重/连续/首尾一致，普通预约页移除失效选段；查询页“下一步：确认预约”、确认页“正式提交预约”文案区分；推荐展示审批方式并区分无推荐与查询不可用；新增周视图失败后手动改时重新提交与开始受阻推荐预填回归。
- 本轮真实 MySQL 8.0/InnoDB 定向（隔离临时库，自动迁移并销毁）：既有回归 `reservation.test_merge_prefill_mysql reservation.test_week_pages_mysql reservation.test_m2_pages_mysql reservation.test_recommendations_mysql` 39/39 通过（6.113 秒，历史证据）；本轮新增 `reservation.test_review_remediation_mysql` 5/5 通过（1.348 秒），覆盖格式错误与不存在日期/非法月日时、slot 乱序/重复/非连续/非法、周视图失败后手改重置、推荐审批方式/空结果/不可用、开始受阻推荐进入预填确认页并提交。
- 当前限制：C 侧 `usage` 页面尚无开始受阻推荐入口及联调测试数据，实际页面联调待 C 配合；本轮未新增浏览器截图证据（历史 #80/#81 走查证据保留，本轮浏览器走查待执行）；未连接或修改华为云/Lab4，未合并 PR，等待 A/C 复核。

### 2026-12-20 M4.B01 PR #81 本轮补充浏览器回归与缺陷整改（IN_PROGRESS）

- 基线为 `feature/reservation-week-view@f91562fab4f614a9460c2e0cde409d1fad597f62`；使用 PR #81 worktree runserver + 一次性本地 MySQL 8.0/InnoDB、内置 Chromium 493×644 完成实际浏览器走查。本轮证据单独归档于 `docs/verification/m4-b/review-remediation/`（`walkthrough.json`、`README.md` 及 20 张实际截图），与历史 `docs/verification/m4-b/merge-walkthrough.json`、`week-merge-mobile.png` 等明确区分，未复用历史截图。
- 浏览器实际验证通过：格式非法与格式正确但不存在日期均进入安全“访问提示”且无 HTTP 500；周视图选 2026-12-22 14:00/14:30 后注入占用再提交，落入普通预约页并保留时段、提示冲突、无 `slot_starts`；手改 16:00-17:00 后经查询/确认页重新提交成功（详情 `/labs/1/my-reservations/6/`，已批准）；查询页“下一步：确认预约”、确认页/周视图“正式提交预约”文案正确；自动/人工审批同类设备推荐分别显示“审批方式：自动审批/人工审批”；无推荐结果与临时真实数据库异常模拟的“推荐查询暂时不可用”提示正确（表名随后恢复）；周视图正常选 2026-12-23 10:00/10:30、自动填入与带时区 ISO 预填链接、确认页预填并提交成功（详情 `/labs/1/my-reservations/7/`，已批准）。
- 走查发现实际缺陷：`reservation/templates/reservation/availability.html` 在时段冲突且无同类设备推荐时缺少空结果提示；已补充仅在无推荐且非查询不可用时显示“当前没有符合条件的同类设备，可修改时段或返回设备列表查看其他设备。”，并在 `reservation/test_review_remediation_mysql.py` 补充 availability 空推荐/不可用断言。整改后真实 MySQL 定向 `reservation.test_review_remediation_mysql` 5/5 通过（1.392 秒，0 失败/错误/跳过）。
- C 侧联调依赖已整理至 `docs/verification/m4-b/c-blocked-start-integration.md`：需 C 提供实际页面入口/路由、推荐列表渲染方式、统一 `create_prefill_url` 接入、测试账号/设备/业务状态及资格不足/设备占用/故障/查询不可用等预期反馈；C 未提供入口前保持联调未完成，不修改 C 分支、不虚构联调结果。一次性 runserver/MySQL 已停止清理，未合并 PR，未连接或修改华为云/Lab4，M4.B01 保持 IN_PROGRESS。

### 2026-12-20 M4.B01 PR #81 最终定向整改（IN_PROGRESS，申请 A 最终复核）

- 基线 `feature/reservation-week-view@ff3c37ab62c1f12ba04d93314a3c4b69c580b46f`。`reservation/page_forms.py` 的 `ReservationForm.clean()` 移除直接 `astimezone(UTC)`，对起止时间统一复用 `reservation/time_input.py` 的 `aware_local_datetime` 安全转换；转换失败为对应字段添加“预约时间无效。”错误并返回安全表单反馈，不捕获所有 Exception，合法输入转换结果、预约状态机、事务边界、资格及权限校验不变。新增专项覆盖开始时间极端转换、结束时间极端转换及正常时间带 `slot_starts` 提交无回归。
- `reservation/templates/reservation/availability.html` 冲突且无推荐设备的提示统一为与创建页相同的“当前没有符合条件的同类设备，可返回设备列表查看其他设备或稍后再试。”，继续与推荐查询不可用提示明确区分；未新增推荐规则。
- 真实 MySQL 8.0/InnoDB 定向 `reservation.test_review_remediation_mysql` **6/6 通过（1.716 秒，0 失败/错误/跳过）**（日志 `work/pr81-final-review-out.txt`，隔离临时库自动迁移并销毁）。
- 最终版实际浏览器回归（PR #81 worktree + 一次性本地 MySQL，内置 Chromium 493×644，环境已清理）全部通过并独立归档于 `docs/verification/m4-b/final-review-remediation/`（`walkthrough.json`、`README.md`、21 张本轮新截图），与 `review-remediation/` 及历史合流证据明确区分：非法/不存在日期与预填极端时间进入安全访问提示，实际 POST 起止极端时间分别显示“预约时间无效。”且无 500；周视图选 2026-12-22 14:00/14:30 后注入占用提交失败落入普通页并保留时段、无 `slot_starts`；手改 16:00-17:00 经查询/确认页重新提交成功（详情 `/labs/1/my-reservations/6/`，已批准）；周视图正常选 2026-12-23 10:00/10:30、自动填入与带时区 ISO 预填链接、确认页预填并提交成功（详情 `/labs/1/my-reservations/7/`，已批准）；查询/确认/正式提交文案、自动/人工审批方式、空推荐与真实数据库异常模拟的“推荐查询暂时不可用”均正确。
- 合并口径按 A 确认更新：B 侧统一预填接口 `reservation.prefill.create_prefill_url` 已完成并通过验收；C 侧实际推荐页面联调仍待后续完成，不再作为 #81 合并前置条件，统一预填接口保留供 C 在 #81 合入 main 后继续接入。已更新 `docs/PLAN.md`、本文件、`docs/verification/m4-b/c-blocked-start-integration.md` 与 PR 描述，申请 A 最终复核及批准，不自行合并；未修改 C 分支，未连接或修改华为云/Lab4，M4.B01 保持 IN_PROGRESS。
