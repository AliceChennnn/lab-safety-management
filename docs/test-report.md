# 测试报告

## 1. 测试概述与结论

本报告记录已执行结果，测试场景采用[测试计划](test-plan.md)的 F01～F20、S01～S10 编号，执行证据引用[验证证据索引](verification/evidence-index.md)。历史 macOS、Windows 测试代码为 `01875bb37cecc5b9229310067d3cd274be440fcf`；macOS + MySQL 全量1633/1633通过。Windows 同版本首轮1632/1633，原失败单项1/1、模块3/3均通过，偶发根因尚无定论，按发布口径不单独作为发布准备阻断项。C 线 ceaf810 专项20/20、B/C #88 初始与评审专项27/27、B最终增量2/2通过，均属于各自版本。A 已确认正式冻结 2ee8d02b046a26c7cae873c3d11bb9f010035cce，C 在该版本 Ubuntu 独立 VM 上1637/1637通过，SQLI-01～04及Windows历史偶发项均为ok。

不同证据版本及执行环境的结果分别列示。正式发布 SHA 的 Ubuntu 应用集成已验收，目标 ECS 已完成首次正式发布、真实 HTTPS 只读与拒绝探测、备份及隔离恢复（EV-24～31）。独立本地人工安全验证见EV-37，业务写入与联动的执行证据见EV-23。PR #87 已合并（head d5105df14921e2c3c0f3786397661a24b9d4501d，merge 3ebced1528e5daff047567edd83e973b00ff8fe9），原始执行记录已归档。后续纯文档提交不改变发布SHA。

## 2. 单元、集成及环境验证结果

| 范围/版本 | 执行性质与环境 | 实际结果 | 证据 |
|---|---|---|---|
| M2 #8 AUTH | 普通测试及真实 MySQL | 333/333（普通215、实库118） | EV-01 |
| M2 f7768cf | macOS及Windows MySQL集成 | 各1166/1166，均零跳过；Windows为A反馈 | EV-02 |
| M3 #72各自版本 | MySQL历史全量及整改定向 | 整改前1405/1405，整改后142/142定向 | EV-05 |
| M4 #83、#85 | 离线、真实MySQL及人工反馈 | 简介210/210离线、130/130实库；治理44/44离线、36/36实库 | EV-08 |
| M4 #84及合流 | 真实MySQL、Chrome自动化 | 1588/1588及合流109/109；负责人24项、合流8项断言 | EV-09 |
| 01875bb | macOS 27.0.1 arm64，Python3.13.12、Django5.2.20、MySQL8.0.46/InnoDB，REPEATABLE-READ | 全量1633/1633，159.311秒，0失败、错误、跳过 | EV-11 |
| 01875bb | Windows + MySQL，执行方反馈 | 首轮1632/1633，设备使用提醒授权详情链接1项失败 | EV-12 |
| 01875bb | Windows原失败单项 | 1/1通过 | EV-13 |
| 01875bb | Windows所在模块 | 3/3通过 | EV-13 |
| 01875bb | 空库/旧库迁移及依赖检查 | 38项迁移，无模型漂移，可信两笔回填、未知保留；pip check无依赖破损 | EV-14 |
| 01875bb | Chrome真实HTTP双角色自动化 | 8/8项断言通过 | EV-15 |
| 01875bb | 配置契约及生产设置合成环境 | 29/29，3.300秒；check --deploy记录security.W004 | EV-16 |
| #86独立Linux | Python3.13.18；真实 Nginx/Gunicorn/Django HTTPS 定向及模拟分别记录 | 配置29/29、Shell模拟21组通过，跨版本回滚定向验证 | EV-10 |
| ceaf810 | MySQL8.0.46/InnoDB专项，C执行 | 20/20通过，0跳过，12.285秒，新增2项；历史独立提交，后由 #88 合并 | EV-21 |
| #88专项历史 | B/C 独立MySQL8.0.46/InnoDB | B初始27/27（73.797秒），C评审27/27（13.574秒），B最终增量2/2（6.383秒） | EV-22 |
| 2ee8d02b046a26c7cae873c3d11bb9f010035cce | Ubuntu 24.04.5 LTS aarch64 VM，Python3.13.18、MySQL8.0.46/InnoDB，环境 REPEATABLE-READ | 1637/1637，206.170秒，0失败/错误/跳过；空库38项迁移及一致性通过 | EV-23 |
| 2ee8d02 目标ECS | Ubuntu22.04.5 x86_64，真实部署/迁移/初始化 | 38迁移、33表均InnoDB，五类账号隔离，pip check通过 | EV-24/25 |
| 2ee8d02 目标ECS | 真实HTTPS黑盒自动化 | 91/91断言；登录/退出及读取、拒绝探测；无成功新业务写入 | EV-27 |
| 2ee8d02 Windows课堂隧道 | Chromium真实浏览器自动化 | 10组场景、9张截图；无成功新业务写入 | EV-28 |
| 2ee8d02 冻结部署副本 | 配置自动化、Shell模拟 | 29/29（5.692秒），21组模拟；与应用测试分别统计 | EV-29 |
| 2ee8d02 目标ECS | 真实服务、调度、备份与隔离恢复 | verify-deployment rc=0，首次check --deploy记录W004；两个每分钟timer成功（业务0）；手动备份与恢复通过 | EV-26/30/31 |
| 2ee8d02 目标ECS补充验收 | 正式HSTS、生产配置与Windows隧道 | check --deploy 无警告、rc=0；HSTS响应头与登录、CSS、CSRF退出、权限跳转复验通过 | EV-33 |
| 2ee8d02 目标ECS补充验收 | 真实backup timer | 03:30:00自动触发，03:30:01完成；Result=success，ExecMainStatus=0，权限、SHA256、gzip通过 | EV-34 |
| #89 最终测试维护提交 ad95215 | 独立配置契约测试 | 同一最终测试在冻结版、a7a6296文档版及PR最终HEAD分别29/29（33.247、33.828、33.545秒）；正反例20/20、历史16/16与18/18，渲染对照18/18 | EV-35 |
| ④-C文档集成工作区 | Windows Python3.13.1，#89最终测试文件 | 29/29，24.076秒，0失败/错误/跳过，rc=0 | EV-36 |

文档分支曾出现26/29方法通过（6断言/子测试失败、1错误，EV-32）。#89已解除固定标题、章节与临时验收状态的耦合，保留1～17编号、状态和证据字段及安全契约强断言（EV-35）；冻结版 EV-29 的29/29仍按原版本记录。历史数据按各版本和范围列示，普通、全量和定向结果不相加。EV-23 migration.txt 的 REPEATABLE-READ 是 MySQL 环境检查值，Django 配置 OPTIONS.isolation_level 为 read committed；无应用连接实际隔离级别独立测量日志。EV-11 的普通单元、业务及真实MySQL用例包含于全量1633内，报告未另行推算候选单元测试子集数量。

## 3. 功能测试执行统计

以下20条均在 EV-11 历史全量及 EV-23 冻结版 Ubuntu 原始日志逐项定位；冻结版每个方法均为 ok。完整测试 ID 见[证据索引功能用例定位](verification/evidence-index.md#功能用例执行定位表1-4)。显示的实际结果为对应测试断言通过的业务事实。执行时间为整批时间，未给单项虚构耗时。

| 编号 | 测试目标 | 实际结果 | 结论及证据 |
|---|---|---|---|
| F01 | 登录轮换会话 | 新会话可认证，旧会话删除，成功登录审计2条 | 通过，EV-11 日志第87行；[EV-23 L86](verification/m4-c01/2ee8d02/full.txt#L86)（ok） |
| F02 | 修改密码撤销会话 | 旧会话均拒绝，版本升至2 | 通过，EV-11 日志第81行；[EV-23 L80](verification/m4-c01/2ee8d02/full.txt#L80)（ok） |
| F03 | 创建实验室 | 申请和批准的审计及通知范围正确 | 通过，EV-11 日志第1519行；[EV-23 L1527](verification/m4-c01/2ee8d02/full.txt#L1527)（ok） |
| F04 | 加入实验室 | 通知接收者及批准归属正确 | 通过，EV-11 日志第1526行；[EV-23 L1534](verification/m4-c01/2ee8d02/full.txt#L1534)（ok） |
| F05 | 编辑实验室简介 | 编辑、取消、保存及审计断言通过 | 通过，EV-11 日志第975行；[EV-23 L981](verification/m4-c01/2ee8d02/full.txt#L981)（ok） |
| F06 | 治理筛选及统计 | 筛选、数量和权限断言通过 | 通过，EV-11 日志第284行；[EV-23 L283](verification/m4-c01/2ee8d02/full.txt#L283)（ok） |
| F07 | 设备策略申请与审批 | 策略申请、审批、历史和页面权限通过 | 通过，EV-11 日志第477行；[EV-23 L482](verification/m4-c01/2ee8d02/full.txt#L482)（ok） |
| F08 | 资格申请及授予 | 申请及授予数据合法，可预约 | 通过，EV-11 日志第1192行；[EV-23 L1199](verification/m4-c01/2ee8d02/full.txt#L1199)（ok） |
| F09 | 自动预约 | APPROVED/AUTO，两时段，重复申请冲突 | 通过，EV-11 日志第1634行；[EV-23 L1642](verification/m4-c01/2ee8d02/full.txt#L1642)（ok） |
| F10 | 人工预约审批 | 人工审批、时段及审计通知范围正确 | 通过，EV-11 日志第1620行；[EV-23 L1628](verification/m4-c01/2ee8d02/full.txt#L1628)（ok） |
| F11 | 取消预约 | 本人和代取消原因、时段释放及审计正确 | 通过，EV-11 日志第1622行；[EV-23 L1630](verification/m4-c01/2ee8d02/full.txt#L1630)（ok） |
| F12 | 使用开始与结束 | IN_USE及结束状态、时段截止和审计正确 | 通过，EV-11 日志第1647行；[EV-23 L1655](verification/m4-c01/2ee8d02/full.txt#L1655)（ok） |
| F13 | 故障首报及重复报告 | 同一开放故障，原报告及首次事件保持 | 通过，EV-11 日志第1448行；[EV-23 L1456](verification/m4-c01/2ee8d02/full.txt#L1456)（ok） |
| F14 | 分步维修及恢复 | 维修后未立即开放，两阶段操作者正确 | 通过，EV-11 日志第549行；[EV-23 L555](verification/m4-c01/2ee8d02/full.txt#L555)（ok） |
| F15 | 请假批准与取消关联 | 范围、快照、真实取消影响及不恢复断言通过 | 通过，EV-11 日志第608行；[EV-23 L614](verification/m4-c01/2ee8d02/full.txt#L614)（ok） |
| F16 | 请假取消及提前结束 | 截止时间及终止时点正确 | 通过，EV-11 日志第611行；[EV-23 L617](verification/m4-c01/2ee8d02/full.txt#L617)（ok） |
| F17 | 公告管理及范围 | 角色/范围拒绝及合法公告管理断言通过 | 通过，EV-11 日志第691行；[EV-23 L697](verification/m4-c01/2ee8d02/full.txt#L697)（ok） |
| F18 | 个人通知及已读 | 本人已读、归属及CSRF断言通过 | 通过，EV-11 日志第753行；[EV-23 L759](verification/m4-c01/2ee8d02/full.txt#L759)（ok） |
| F19 | 平台审计查询 | 三个范围记录可见并有访问留痕 | 通过，EV-11 日志第209行；[EV-23 L208](verification/m4-c01/2ee8d02/full.txt#L208)（ok） |
| F20 | 主动提醒与去重 | 三类业务提醒、四个提醒节点与分页重复执行断言通过 | 通过，EV-11 日志第1546行；[EV-23 L1554](verification/m4-c01/2ee8d02/full.txt#L1554)（ok） |

功能代表场景20/20在两个版本的全量中逐项通过，属于各次全量的子集。此外 EV-15 的真实HTTP自动走查验证两笔设备预约成功、负责人请假批准实际取消2笔、成员核对原设备与时段并重新预约等8项断言。

## 4. 安全测试专节

### 4.1 安全用例执行结果

| 编号 | 测试目标 | 实际结果 | 结论及证据 |
|---|---|---|---|
| S01a | 水平越权：跨账号通知 | 本人可读；另一账号访问及代读404，未改变他人已读状态 | 通过，EV-11、EV-23 L759、EV-27 NOTIFICATION-INDEPENDENT-AUTHZ |
| S01b | 水平越权：跨实验室对象归属 | GET/POST均404，无故障或使用记录新增 | 通过，EV-11、EV-23 L1315 |
| S02 | 垂直越权 | 权限、自禁用及最后管理员保护断言通过 | 通过，EV-11；EV-23 [L1363](verification/m4-c01/2ee8d02/full.txt#L1363)（ok） |
| S03 | SQL 注入防护 | ceaf810 两项新增断言通过，专项20/20、0跳过；#88 扩展为四项，冻结版Ubuntu四项均ok；限设备搜索入口 | 通过，EV-21/22/23；EV-23 [L413](verification/m4-c01/2ee8d02/full.txt#L413)、[L414](verification/m4-c01/2ee8d02/full.txt#L414)、[L418](verification/m4-c01/2ee8d02/full.txt#L418)–419、[L420](verification/m4-c01/2ee8d02/full.txt#L420)–421（ok）；EV-37补充本地设备搜索 |
| S04 | XSS 输出转义 | 请假页面安全转义及字段校验通过；简介浏览器自动走查有独立历史证据 | 通过，EV-11、EV-08；EV-23 [L626](verification/m4-c01/2ee8d02/full.txt#L626)（ok）；EV-37本地简介输出 |
| S05 | 非法状态迁移 | 窗外拒绝，重复开始失败且占用指向原记录 | 通过，EV-11；EV-23 [L1327](verification/m4-c01/2ee8d02/full.txt#L1327)（ok） |
| S06 | 预约并发一致性 | 仅一笔提交成功及一条相应成功审计 | 通过，EV-11；EV-23 [L1631](verification/m4-c01/2ee8d02/full.txt#L1631)（ok） |
| S07 | 实际占用并发约束 | 同设备占用唯一约束跨连接通过 | 通过，EV-11；EV-23 [L1339](verification/m4-c01/2ee8d02/full.txt#L1339)（ok） |
| S08 | 故障安全联动与恢复门禁 | 首报并发唯一及仍占用恢复拒绝断言通过 | 通过，EV-11；EV-23 [L549](verification/m4-c01/2ee8d02/full.txt#L549)、[L561](verification/m4-c01/2ee8d02/full.txt#L561)（ok） |
| S09 | 故障首报事务原子性 | 必要通知故障注入触发回滚断言通过 | 通过，EV-11；EV-23 [L1455](verification/m4-c01/2ee8d02/full.txt#L1455)（ok） |
| S10 | CSRF 状态变更防护 | 四路缺失CSRF拒绝测试通过 | 通过，EV-11；EV-23 [L264](verification/m4-c01/2ee8d02/full.txt#L264)（ok） |

S01拆为两个子场景，仍计一条安全用例。S01～S10所列代表方法均在冻结版 EV-23 原始日志逐项定位为 ok；S03经历史专项和增量验证。S03现包含4个测试方法，S08由首报并发与恢复门禁两个方法组成。场景统计不作为同一版本完整回归通过的替代指标。

### 4.2 代表性断言定位

EV-23 指 [full.txt](verification/m4-c01/2ee8d02/full.txt) 的原始1基行号，SQLI-03/04 的描述及 ok 在紧邻下一行；S01a/b 分别见 [L759](verification/m4-c01/2ee8d02/full.txt#L759)、[L1315](verification/m4-c01/2ee8d02/full.txt#L1315)。Windows原失败同方法 `notice.test_reminder_contract_mysql.ReminderNotificationMySQLTests.test_each_reminder_links_only_to_the_owners_current_authorized_detail` 在 [L829](verification/m4-c01/2ee8d02/full.txt#L829) 为 ok。

| 编号 | 原始测试方法（类和方法名） |
|---|---|
| S01a | notice.test_notification_pages_mysql.NotificationPagesMySQLTests.test_ownership_csrf_and_first_read |
| S01b | usage.test_start_pages_mysql.StartUsagePagesMySQLTests.test_cross_lab_start_url_cannot_report_through_a_foreign_reservation |
| S02 | workflows.test_account_disable_mysql.AccountDisableWorkflowMySQLTests.test_permission_self_last_admin_and_repeated_transitions_are_denied |
| S03 | equipment.test_discovery_mysql.EquipmentDiscoveryMySQLTests.test_search_treats_sql_special_characters_as_literal_text_within_lab；test_search_passes_quoted_term_to_mysql_as_a_bound_parameter；test_sqli_03_special_search_intersects_all_equipment_filters；test_sqli_04_cross_lab_direct_list_access_denied_with_matching_search |
| S04 | leave.test_workflows_mysql.LeaveWorkflowTests.test_pages_csrf_strict_fields_escaped_reason_and_target_revocation |
| S05 | usage.test_usage_lifecycle_mysql.UsageLifecycleMySQLTests.test_start_window_is_half_open_and_single_use |
| S06 | workflows.test_reservation_c13_parallel_mysql.ConcurrentAuditedReservationTests.test_conflicting_real_sessions_only_commit_one_booking_and_one_audit |
| S07 | usage.test_usage_mysql.UsageMySQLTests.test_same_equipment_occupation_is_unique_across_connections |
| S08 | fault.test_report_fault_mysql.FaultReportServiceMySQLTests.test_two_connections_report_the_same_open_event；fault.test_repair_lifecycle_mysql.FaultRepairLifecycleMySQLTests.test_confirmed_safe_stop_is_required_to_reopen_after_repair |
| S09 | workflows.test_fault_mysql.FirstFaultWorkflowMySQLTests.test_failure_of_required_notice_rolls_back_entire_report |
| S10 | common.test_ui_components.AccountTemplateTests.test_missing_csrf_rejected_on_all_four_routes |


SQL 注入专项源码定位为 [ceaf810d00e9c51e8a0557678542e69cc1373a7e](https://github.com/AliceChennnn/lab-safety-management/commit/ceaf810d00e9c51e8a0557678542e69cc1373a7e) 的 equipment/test_discovery_mysql.py。新增测试检查引号及通配符样式字符按字面匹配、分页及实验室范围一致，并通过 execute_wrapper 观察查询参数绑定。20/20的执行结果来自C线交接；B 扩展 SQLI-03 组合筛选精确交集与 SQLI-04 跨实验室直接访问及HTML解码正负对照；#88已合并，冻结版本四项逐条ok。追溯为 UC-13 → MU-07 → SEC-REQ-12 → T-09 → SDD §4.1.1/4.1.2/5.3 → equipment/views.py equipment_list（ORM Q + 参数绑定）→ ST-07/S03 → SQLI-01～04 → EV-22/23；EV-27/28进一步证明实际课堂入口的字面搜索、健康/开放筛选及跨实验室隔离。结论限设备搜索入口，其他查询入口及云端实际参数绑定未由黑盒验证。

### 4.3 静态扫描与人工验证

Bandit 1.9.4 对01875bb扫描55,550行，0文件错误，退出码1，High 0、Medium 1、Low 29（EV-17）。唯一Medium B104为生产设置拒绝非回环地址的测试输入。Low分类及复核详见 [安全编码审查](secure-coding-review.md) 第5节。Gunicorn 27.0.1 升级及兼容性验证见EV-10，pip check结果见EV-14。

| 安全类别 | 现有验证性质及结论 |
|---|---|
| 水平/垂直越权 | S01跨账号通知与跨实验室对象归属、S02垂直越权均为真实MySQL自动化反例，EV-27亦有通知归属、跨实验室及角色拒绝；EV-11通知归属用例中两个账号角色不同；EV-37补充本地预约详情404及加入申请详情403 |
| SQL注入 | S03 为设备搜索直接专项，#88合并及冻结版Ubuntu四项均通过；EV-37补充本地异常搜索输入观察 |
| XSS | S04 转义及字段检查；简介实际DOM走查为浏览器自动化；EV-37补充本地简介脚本文字显示及未触发弹窗记录 |
| 非法状态迁移及安全联动 | S05～S09 为真实数据库及故障注入；S07 验证持久化唯一约束，S08 验证开放故障唯一和恢复门禁 |

已有A确认简介与治理页面效果、B报告设备列表和占用详情的桌面与窄屏检查（EV-20）；C的Chrome真实HTTP走查、截图和自动化模拟独立归档。云端91项黑盒、10组浏览器自动化见EV-27/28。EV-37为A本地四项人工安全操作，详细证据见第7节；非法状态迁移及核心业务流程采用EV-23执行记录。

## 5. 代表性缺陷及整改复测

| 问题 | 整改PR及措施 | 复测结果 |
|---|---|---|
| 旧成员关系可能影响资格申请权限 | #37 绑定原成员关系并重新校验当前权限 | 22/22历史定向 |
| 结束使用时自然到期联动、故障拒绝审计边界 | #72 补充到期或失败审计及时序 | 整改后142/142（EV-05） |
| 时段预填丢失、重复报障提示不准确 | #80 保留合法选段并按真实事件反馈 | 155/155，Chrome五流程19项断言（EV-06） |
| 请假取消事实及故障恢复时的占用定位 | #84 记录真实取消关联与回执，提供有权使用入口 | 1588/1588；合流109/109及8项断言（EV-09） |
| 旧配置恢复后运行态 Nginx 切换及备份绑定 | #86 显式reload、严格备份校验及故障停损 | Linux配置29/29、Shell21组、真实 HTTP 定向（EV-10）；生产备份与隔离恢复已执行（EV-31），跨版本回滚未执行 |
| 设备使用提醒授权详情链接偶发失败 | 01875bb 首轮发现，代码版本不变；单项及模块复测 | 原1632/1633保留；1/1、3/3通过（EV-12/13），根因无定论 |

代表性整改统计：表中5项问题已通过相应PR整改并取得各自版本复测证据；另1项为 Windows 历史偶发失败，同版本定向复测及冻结版Ubuntu同方法均通过，根因未定，未列入已修复缺陷。此统计只对应本表6项记录，不作为全仓缺陷总数。代码安全整改详情及交叉评审出处集中于 [安全编码审查](secure-coding-review.md)，历史记录按原样保留。

## 6. 参与人员与交叉评审

A 负责组织、公告、请假、公共工作台等测试及人工验收，承担对B部署准备、C用户流程的静态评审；B 负责认证、设备、资格、审计及部署测试，负责C预填接口联调评审与A简介编辑整改评审；C 负责预约、使用、故障及发布候选自动化集成、Bandit与设备搜索专项。#44 的A初评和C定向整改、#80 的A静态评审、#82 的A增量批准及#83 的B评审均有工程记录（EV-03/06/08及安全编码审查第3节）。Windows结果采用执行方反馈及C归档，未将B对候选测试附件的静态核对记作B重复执行。审批或静态评审不替代执行结果。

## 7. 遗留风险与建议

候选 macOS 实库和部分跨平台证据支持所测范围内功能、安全条件及跨模块一致性；Windows 偶发失败原始记录保留，该用例在冻结版Ubuntu已通过；SQL 注入四项亦在冻结版Ubuntu通过。实际设备安全停止依靠使用者或负责人确认；必要通知失败可导致故障首报事务整体回滚，设备可能继续显示正常且预约仍开放，故障尚未形成有效记录；必须提示失败、现场停用及隔离设备，核对当前状态后再提交，未知结果不得直接重放。系统依靠人员执行实际安全停止。保留单全局写锁竞争、真实网络故障、审计留存、管理员串通及运维高权限风险。

冻结版应用回归及首次正式云端发布已完成（EV-23～31）。HSTS零警告与首次自动备份已补充验收（EV-33/34），证书有效期至2026-12-28 16:27:51（UTC+8），满足当日上午课堂汇报。本地人工安全验证覆盖四项操作（EV-37）；核心业务写入按EV-23测试证据评价。云端成功新业务写入、应用实际连接隔离级别独立测量、非零到期/提醒、生产跨版本回滚、长期留存及负载未取得完整直接运行证据。

### 本地人工安全验收记录（EV-37）

A在本地浏览器进行四项人工安全验证，服务器日志日期为2026-12-23，环境为127.0.0.1:8000。原记录时间栏、运行SHA和具体操作账号未注明，具体时间以对应截图日志为据。

| 操作 | 实际结果 | 截图 |
|---|---|---|
| 水平越权（预约详情GET，00:32:21） | 请求资源不存在，404 | 03、04 |
| 垂直越权（加入申请详情GET，00:27:30） | 没有执行此操作的权限，403 | 01、02 |
| SQL注入样式设备搜索（00:33:05、00:33:07） | HTTP 200，列表无匹配设备 | 05、06 |
| XSS实验室简介输出（时间未记录） | 页面显示脚本文字，执行记录注明未触发弹窗 | 07 |

[四项操作及原始截图](verification/m4-manual-local/README.md)。本批未执行预约使用、故障恢复、审计展示或非法状态迁移的人工操作。非法状态迁移采用EV-23 S05，其他核心业务沿用全量及相应专项执行记录。云端证据为EV-24～31、EV-33/34对应的实测范围。
