# 项目验证证据索引

## 1. 版本与来源

本索引汇集截至 2026-12-22 的分阶段证据。第一轮文档提交 b519d95，历史测试基线为 #85、#86 等各自提交。A 确认正式发布 SHA 为 `2ee8d02b046a26c7cae873c3d11bb9f010035cce`（#88 合并）；文档交付基点 e0e299a。A 已批准合并 #87，实际查询时仍为开放草稿，head `d5105df14921e2c3c0f3786397661a24b9d4501d`，证据归档提交独立于正式发布版本。后续纯文档提交不改变发布 SHA。正式云端首次发布于 2026-12-22 完成，见 EV-24～31。

- [B13 模块验收记录](../B13_ACCEPTANCE.md)、[项目进度](../PROGRESS.md)、[计划](../PLAN.md)、[部署手册](../deployment-guide.md)为入库历史记录。
- B 线交付包采用《00-B线技术材料总索引》《01-功能测试安全测试及验收记录》《02-安全编码检查与代码评审整改》《03-关键安全机制及代码落点》《04-静态分析与依赖安全检查》《05-部署技术材料及当前进度》材料07（云端验收证据清单）。下表中的 B 包路径以该包根目录为基准，脱敏附件保留在交接包中。
- C 线交接采用《M4-C线第二轮测试与安全证据交接》及 [#87 固定证据目录](https://github.com/AliceChennnn/lab-safety-management/tree/cd3f717168ef44fcc13705abc921935a41b7229d/docs/verification/m4-c01/01875bb)。B 包的 evidence/01-repo-pr87 是其导出副本。未合并的 PR 证据仍按固定来源引用。
- A 负责组织、公告、请假及总体协调，B（coisini612）负责认证、设备、资格、审计与部署，C 负责预约、使用、故障及集成测试。表中参与角色依执行记录列明；引用他人记录不计为重复执行。

证据编号 EV 用于引用证据批次，原 UC、SEC-REQ、MU、T、ST、CT 及历史 H1–H11 编号保持原含义。测试批次之间不累加人数、用例数与覆盖结论。

## 2. 证据批次

| 证据编号 | 版本/阶段 | 性质与环境 | 执行结果及覆盖边界 | 执行或参与人员 | 原始来源 |
|---|---|---|---|---|---|
| EV-01 | M2 AUTH #8（11ff53c）历史验收 | 自动化，普通及真实 MySQL/InnoDB | 333/333（普通215、实库118），55.684秒 | B 负责 AUTH；A/B 共享接口协调 | B 包01，B13 第1节，[PR #8](https://github.com/AliceChennnn/lab-safety-management/pull/8) |
| EV-02 | M2 完整链，f7768cf | 自动化，macOS/Windows + MySQL | 各1166/1166、零跳过；Windows 为 A 反馈，原始日志未随本包提供 | C 执行 macOS，A 报告 Windows | C 交接§1，[P09 归档](https://github.com/AliceChennnn/lab-safety-management/blob/01875bb/docs/PROGRESS.md#L409) |
| EV-03 | M3 #44（95433cc） | 自动化，独立 MySQL 8.0.46/InnoDB | 9/9，26.495秒；含跨范围、游标、拒绝审计 | B 实现及复测，A/C 评审 | [PROGRESS：M3.B04 最终归档](../PROGRESS.md)，[PR #44](https://github.com/AliceChennnn/lab-safety-management/pull/44) |
| EV-04 | M3 #67/#68/#69 各自整改版本 | 自动化，MySQL 8.0/InnoDB | 禁用20/20、策略24/24及直接受影响35/35、资格重授19/19及相关37/37；分批结果 | B 实现及复测，跨模块由 A/C 配合 | B 包01/02，[PROGRESS](../PROGRESS.md) 2026-12-17 B01/B02/B03 整改 |
| EV-05 | M3 #72 前后版本 | 自动化，MySQL | 整改前1405/1405；同步及故障失败审计、结束时资格到期联动整改后142/142定向 | C | C 交接§1/5，[PR #72](https://github.com/AliceChennnn/lab-safety-management/pull/72) |
| EV-06 | M4 #80 | 自动化，MySQL 及真实 Chrome HTTP | 155/155；五条浏览器流程、19项断言通过 | C 执行，A 静态评审，B 接口评审 | C 交接§1/5，[PR #80 与评审](https://github.com/AliceChennnn/lab-safety-management/pull/80#pullrequestreview-6430525781) |
| EV-07 | M4 #81 周视图评审整改 | 自动化，Windows 本机项目 Python/MySQL、Chromium | 最终定向6/6；最终独立浏览器走查21张截图所示流程；非法/极端时间、冲突降级与正常提交 | B 执行，A 评审，C 联调 | [最终截图及走查](m4-b/final-review-remediation/README.md)，[PROGRESS](../PROGRESS.md) PR #81 最终定向整改 |
| EV-08 | M4 #83 同步 #81/#82 后、#85 治理 | 自动化及人工反馈分别归档 | 简介离线210/210、MySQL 130/130；治理离线44/44、A 报告 MySQL 36/36；人工简介及治理页面验收按 A 记录 | A 执行及人工验收，B 评审简介 | [PROGRESS](../PROGRESS.md) 2026-12-21 #83/#85 记录，[PR #83](https://github.com/AliceChennnn/lab-safety-management/pull/83) |
| EV-09 | M4 #84 负责人流程及后续同步版本 | 自动化，真实 MySQL及Chrome | 全量1588/1588；4流程24项断言，25次观察；同步后定向109/109、8项断言通过 | C | [PROGRESS](../PROGRESS.md) 负责人流程走查整改、PR #84 复验，[PR #84](https://github.com/AliceChennnn/lab-safety-management/pull/84) |
| EV-10 | #86 独立 Linux 验收（合并01875bb） | 自动化/实际运行/模拟分别记录，Python 3.13.18 | 部署配置29/29，Shell模拟21组；真实 Nginx、Gunicorn 23.0.0/27.0.1、Django WSGI、HTTPS 响应头的 NEW→OLD 定向；systemd 等由 harness 模拟 | B 执行 | B 包04，[PR #86](https://github.com/AliceChennnn/lab-safety-management/pull/86)，[部署手册](../deployment-guide.md) |
| EV-11 | 01875bb macOS 全量 | 自动化，macOS 27.0.1 arm64，Python 3.13.12、Django 5.2.20、MySQL 8.0.46/InnoDB、REPEATABLE-READ，本地临时实例 | 1633/1633，159.311秒，0失败/错误/跳过 | C 执行，B 引用 | [mysql-suite.txt](https://github.com/AliceChennnn/lab-safety-management/blob/cd3f717/docs/verification/m4-c01/01875bb/mysql-suite.txt)，B 包 evidence/01-repo-pr87 |
| EV-12 | 01875bb Windows 首轮 | 自动化执行方反馈，Windows + MySQL | 1632/1633；设备使用提醒授权详情链接1项失败，偶发根因未明确 | Windows 执行方反馈，C 归档 | [#87 README](https://github.com/AliceChennnn/lab-safety-management/blob/cd3f717/docs/verification/m4-c01/01875bb/README.md)，C 交接§6 |
| EV-13 | 01875bb Windows 复测 | 自动化执行方反馈 | 原失败单项1/1、所在模块3/3，分别执行；首轮记录仍有效，偶发失败不单独阻断发布准备 | Windows 执行方反馈，C 归档 | 同 EV-12；未提供 Windows 全量原始日志 |
| EV-14 | 01875bb 数据库与依赖 | 自动化，EV-11 同环境 | 空库38项迁移，无模型漂移/遗留迁移，旧库回填可信两笔、未知保持未知；pip check 无依赖破损 | C | [upgrade.txt](https://github.com/AliceChennnn/lab-safety-management/blob/cd3f717/docs/verification/m4-c01/01875bb/upgrade.txt)，mysql-suite.txt |
| EV-15 | 01875bb Chrome | 真实 HTTP 自动化，成员/负责人双角色 | 8/8项断言，预约、请假取消关联、重新预约 | C | [chrome.txt](https://github.com/AliceChennnn/lab-safety-management/blob/cd3f717/docs/verification/m4-c01/01875bb/chrome.txt) |
| EV-16 | 01875bb 部署配置和生产设置 | 自动化契约/合成环境 | 29/29（3.300秒）；check --deploy 记录 security.W004（HSTS阶段启用） | C 执行，B 负责配置 | [deploy.txt](https://github.com/AliceChennnn/lab-safety-management/blob/cd3f717/docs/verification/m4-c01/01875bb/deploy.txt)，[prod-check.txt](https://github.com/AliceChennnn/lab-safety-management/blob/cd3f717/docs/verification/m4-c01/01875bb/prod-check.txt) |
| EV-17 | 01875bb Bandit 1.9.4 | 静态分析，干净候选导出副本 | 55,550行、0文件错误、退出码1、High 0/Medium 1/Low 29；唯一Medium B104是非回环拒绝的测试输入，Low分类复核见安全编码审查 | C 扫描，B 核查 CSV/代码 | [bandit.csv](https://github.com/AliceChennnn/lab-safety-management/blob/cd3f717/docs/verification/m4-c01/01875bb/bandit.csv)，B 包04 |
| EV-18 | 2026-12-21 目标 ECS 准备，候选01875bb | 实际服务器环境操作与核验 | 重启、内核、swap、本机 MySQL、SSH/Nginx 基础和 Python 3.13.18 候选 venv 导入；服务器准备完成，正式 release 未创建 | B | B 包05、evidence/03-cloud-redacted/logs/52-post-reboot-audit.txt |
| EV-19 | 2026-12-21 课堂访问准备 | 实际机制验证及离线配置检验 | 安全组与 SSH 加固、Windows hosts/CurrentUser CA/SSH 隧道验证；临时站点机制及配置快照、systemd drop-in 检查通过，正式业务 HTTPS 未运行 | B | B 包05、evidence/03-cloud-redacted/logs/60-security-group-change.txt、63-windows-tunnel-18443-verification.txt、70-ssh-post-reload-verification.txt、73-release-config-snapshot-validation.txt、74-systemd-dropin-rendered-verify.txt；脱敏截图 |
| EV-20 | M4 人工页面反馈 | 人工验收/视觉检查 | A 确认简介效果及治理列表，B 报告设备列表、占用详情桌面及窄屏；C 的独立人工操作签字单未提供 | A、B 各自反馈 | [PROGRESS](../PROGRESS.md) 相关记录，C 交接§4，B 包01 |
| EV-21 | ceaf810d00e9c51e8a0557678542e69cc1373a7e，历史专项（后由 #88 合并） | C 线专项自动化，MySQL 8.0.46/InnoDB | 20/20通过，0跳过，12.285秒；新增2项设备搜索测试，验证特殊字符按字面处理、SQL 参数绑定及实验室结果隔离。结果来自C执行方交接；提交差异有静态核对证据 | C | 用户提供的C线专项结果，[提交 ceaf810](https://github.com/AliceChennnn/lab-safety-management/commit/ceaf810d00e9c51e8a0557678542e69cc1373a7e)，equipment/test_discovery_mysql.py |
| EV-22 | #88 历史专项 afdbc4c、98b161c、f213fde | B/C 独立真实 MySQL8.0.46/InnoDB | B 初始集成27/27（73.797秒），C 评审基线27/27（13.574秒），B 最终增量2/2（6.383秒），均按各自版本；SQLI-03变异验证预期失败，恢复原运行代码后通过；4项测试已合入冻结版 | C 实现SQLI-01/02、B实现SQLI-03/04，C评审 | [#88](https://github.com/AliceChennnn/lab-safety-management/pull/88)，[原始专项记录](m4-b/sql-injection-regression/README.md) |
| EV-23 | 正式发布 2ee8d02b046a26c7cae873c3d11bb9f010035cce | C 在本机独立 Ubuntu 24.04.5 LTS aarch64 VM，Python3.13.18，Django5.2.20，MySQL8.0.46/InnoDB，REPEATABLE-READ | 全量1637/1637，206.170秒，0失败/错误/跳过；空库38项迁移及一致性通过；SQLI-01～04与Windows历史偶发项逐条ok | C 执行，A确认验收并冻结 | [固定归档](https://github.com/AliceChennnn/lab-safety-management/tree/d5105df14921e2c3c0f3786397661a24b9d4501d/docs/verification/m4-c01/2ee8d02)，#87 head d5105df |
| EV-24 | 2ee8d02，2026-12-22 云端发布 | B，ECS Ubuntu 22.04.5 LTS x86_64，真实发布/依赖安装 | 本地干净 HEAD、发布 tar SHA256 匹配、current 指向冻结 SHA；Python3.13.18、Django5.2.20、mysqlclient2.3.2、Gunicorn27.0.1，pip check 无破损；证据清单186/186匹配 | B执行，A批准发布 | 云端包 local-verification/00、04、07；state/current-readlink.txt、current-realpath.txt；logs/05～10 |
| EV-25 | 2ee8d02 云端数据库与初始化 | 真实 MySQL8.0.46/InnoDB | 五类专用账号 grants；应用DDL拒绝、恢复/只读恢复验证账号访问生产及旧库拒绝；38迁移、33表非InnoDB为0；12用户、4实验室、16设备、7预约；受控seed一次完成，无运行时seed变量 | B执行、A授权初始化 | logs/11～22、24～37；state/post-migration-count.txt、post-migration-table-count.txt、non-innodb-table-count.txt；12-demo-user-active-states.txt |
| EV-26 | 2ee8d02 云端运行与课堂访问 | 实际 systemd、Nginx1.18.0、Gunicorn、Windows SSH/TLS | Web/Nginx/MySQL正常；回环80/443、8001、3306/33060；HTTP301、HTTPS登录及静态200；CA限定验证进程后 verify-deployment rc=0，首次系统CA失败保留；check --deploy 1条W004；00:32–00:33采样内存1.7GiB（733MiB使用、848MiB可用）、swap 2GiB使用0、40G磁盘使用25%，无失败单元/5xx/OOM，证书至12-28 16:27:51 UTC+8 | B | logs/23、40～47、53～61、74～77、93～95；local-verification/06-windows-ssh-tunnel-https.txt；server-config-snapshot/ |
| EV-27 | 2ee8d02 云端HTTPS黑盒 | 真 Nginx→Gunicorn→MySQL，自动化 | 91/91 断言通过；角色、禁用、跨范围404、CSRF、Cookie、SQLI搜索、XSS搜索、退出；登录/退出及拒绝探测，无成功新业务写入 | B | logs/92-http-functional-security.txt；state/http-acceptance-rc.txt |
| EV-28 | 2ee8d02 Windows课堂隧道浏览器 | Chromium自动化，522×668 | 10组场景通过，9张截图；登录/退出、页面、只读筛选及越权反例，无成功新业务写入；非人工验收 | B | browser-automation/10-browser-e2e-summary.md；browser-screenshots/01～09 |
| EV-29 | 2ee8d02 冻结发布副本 | 独立部署配置测试与Shell模拟 | 配置29/29，5.692秒；Shell模拟21组通过，含回滚与撤回停损；不代表文档交付分支通过 | B | logs/90-deployment-config-tests.log、91-deployment-scripts-tests.log；state/deployment-config-tests-rc.txt、deployment-scripts-tests-rc.txt |
| EV-30 | 2ee8d02 云端调度 | 真实 systemd timers/oneshot | 到期、提醒每分钟自动触发成功，业务计数均为0；手动systemd备份成功，03:30 timer尚未观察首次自动触发 | B | logs/62～70、76、94～95 |
| EV-31 | 2ee8d02 云端备份、恢复与配置快照 | 实际生产备份及独立恢复库 | SHA256绑定、gzip通过（备份摘要见logs/95及state/production-backup-sha256.txt）；恢复33表均InnoDB、38迁移、关键计数匹配、生产库计数不变、恢复库清理、HTTPS200；配置快照10文件校验通过；首次发布无旧正式release，未真实跨版本回滚 | B | logs/43～44、71～73、80～89、95；server-config-snapshot/SHA256SUMS；state/restore-db-cleaned.txt |
| EV-32 | e0e299a + 文档工作区修订，2026-12-22 | Windows本地项目venv，独立部署配置契约测试 | 26/29方法通过，3方法未通过（6断言/子测试失败、1错误，0跳过），10.037秒；历史文字、章节位置及验收占位符断言冲突，不影响EV-29冻结副本结果 | 本地文档检查执行；B负责测试契约整改 | [安全编码检查§8](../secure-coding-review.md#8-文档交付分支配置契约检查ev-32) |

EV-11 至 EV-17 均对应同一候选代码，EV-12/13 为执行方反馈；不能将自动浏览器断言数量作为人工验收人数。Ubuntu正式发布 SHA 全量见 EV-23，目标 ECS 正式部署证据见 EV-24～31。

### 功能用例执行定位（表1-4）

在 EV-11 全量日志中逐项定位以下20个实际执行的功能及集成用例。各方法均属于整体 OK 的同次运行，包含正向业务和相关状态断言；冻结版 EV-23 同一测试ID及实际 ok 状态见 [测试报告](../test-report.md) 第3、4节。两批均为自动化测试。

| 功能场景 | 测试方法（唯一定位） | mysql-suite.txt 行 | EV-23 full.txt 行（ok） |
|---|---|---:|---:|
| 登录轮换会话 | AuthenticationMySQLTests.test_login_rotates_persisted_key_and_audits_each_success | 87 | [L86](https://github.com/AliceChennnn/lab-safety-management/blob/d5105df14921e2c3c0f3786397661a24b9d4501d/docs/verification/m4-c01/2ee8d02/full.txt#L86) |
| 修改密码撤销旧会话 | AuthenticationMySQLTests.test_changed_password_invalidates_both_sessions | 81 | [L80](https://github.com/AliceChennnn/lab-safety-management/blob/d5105df14921e2c3c0f3786397661a24b9d4501d/docs/verification/m4-c01/2ee8d02/full.txt#L80) |
| 创建实验室并审批 | OrgWorkflowMySQLTests.test_creation_submit_and_approve_have_distinct_audit_and_notice_scopes | 1519 | [L1527](https://github.com/AliceChennnn/lab-safety-management/blob/d5105df14921e2c3c0f3786397661a24b9d4501d/docs/verification/m4-c01/2ee8d02/full.txt#L1527) |
| 加入申请与审批通知 | OrgWorkflowMySQLTests.test_join_submit_notifies_exact_local_leaders_then_approval_targets_applicant | 1526 | [L1534](https://github.com/AliceChennnn/lab-safety-management/blob/d5105df14921e2c3c0f3786397661a24b9d4501d/docs/verification/m4-c01/2ee8d02/full.txt#L1534) |
| 实验室简介保存 | LabDescriptionMySQLTests.test_edit_display_save_cancel_and_audit | 975 | [L981](https://github.com/AliceChennnn/lab-safety-management/blob/d5105df14921e2c3c0f3786397661a24b9d4501d/docs/verification/m4-c01/2ee8d02/full.txt#L981) |
| 平台治理筛选与统计 | WorkbenchMySQLTests.test_governance_filter_matches_platform_counts_and_permissions | 284 | [L283](https://github.com/AliceChennnn/lab-safety-management/blob/d5105df14921e2c3c0f3786397661a24b9d4501d/docs/verification/m4-c01/2ee8d02/full.txt#L283) |
| 设备策略申请及审批 | PolicyPagesMySQLTests.test_policy_create_approve_history_and_permissions | 477 | [L482](https://github.com/AliceChennnn/lab-safety-management/blob/d5105df14921e2c3c0f3786397661a24b9d4501d/docs/verification/m4-c01/2ee8d02/full.txt#L482) |
| 资格申请与批准 | QualificationServiceMySQLTests.test_application_and_approval_persist_trusted_metadata_and_enable_booking | 1192 | [L1199](https://github.com/AliceChennnn/lab-safety-management/blob/d5105df14921e2c3c0f3786397661a24b9d4501d/docs/verification/m4-c01/2ee8d02/full.txt#L1199) |
| 自动批准预约及分配时段 | ReservationM2Tests.test_automatic_approval_atomically_allocates_two_slots_and_refuses_overlap | 1634 | [L1642](https://github.com/AliceChennnn/lab-safety-management/blob/d5105df14921e2c3c0f3786397661a24b9d4501d/docs/verification/m4-c01/2ee8d02/full.txt#L1642) |
| 人工预约交叉审批 | ReservationC13AuditTests.test_manual_cross_approval_uses_peer_and_actual_reservation_scope | 1620 | [L1628](https://github.com/AliceChennnn/lab-safety-management/blob/d5105df14921e2c3c0f3786397661a24b9d4501d/docs/verification/m4-c01/2ee8d02/full.txt#L1628) |
| 本人及负责人取消预约 | ReservationC13AuditTests.test_owner_and_leader_cancel_release_slots_with_distinct_real_reasons | 1622 | [L1630](https://github.com/AliceChennnn/lab-safety-management/blob/d5105df14921e2c3c0f3786397661a24b9d4501d/docs/verification/m4-c01/2ee8d02/full.txt#L1630) |
| 开始与结束使用 | C13UsageAuditMySQLTests.test_real_session_start_and_owner_finish_are_audited_with_slot_cutoff | 1647 | [L1655](https://github.com/AliceChennnn/lab-safety-management/blob/d5105df14921e2c3c0f3786397661a24b9d4501d/docs/verification/m4-c01/2ee8d02/full.txt#L1655) |
| 故障首报与重复报告 | FirstFaultWorkflowMySQLTests.test_first_report_closes_booking_and_repeat_preserves_all_first_writes | 1448 | [L1456](https://github.com/AliceChennnn/lab-safety-management/blob/d5105df14921e2c3c0f3786397661a24b9d4501d/docs/verification/m4-c01/2ee8d02/full.txt#L1456) |
| 分步维修和恢复预约 | FaultRepairLifecycleMySQLTests.test_separate_repair_and_reopening_preserve_each_operator | 549 | [L555](https://github.com/AliceChennnn/lab-safety-management/blob/d5105df14921e2c3c0f3786397661a24b9d4501d/docs/verification/m4-c01/2ee8d02/full.txt#L555) |
| 请假审批及取消预约 | LeaveWorkflowTests.test_approve_scoped_reservations_snapshots_and_no_restoration | 608 | [L614](https://github.com/AliceChennnn/lab-safety-management/blob/d5105df14921e2c3c0f3786397661a24b9d4501d/docs/verification/m4-c01/2ee8d02/full.txt#L614) |
| 请假取消或提前结束 | LeaveWorkflowTests.test_cancel_and_early_end_use_decision_time | 611 | [L617](https://github.com/AliceChennnn/lab-safety-management/blob/d5105df14921e2c3c0f3786397661a24b9d4501d/docs/verification/m4-c01/2ee8d02/full.txt#L617) |
| 公告管理及范围 | AnnouncementMySQLTests.test_scope_session_and_management | 691 | [L697](https://github.com/AliceChennnn/lab-safety-management/blob/d5105df14921e2c3c0f3786397661a24b9d4501d/docs/verification/m4-c01/2ee8d02/full.txt#L697) |
| 通知读取与已读 | NotificationPagesMySQLTests.test_ownership_csrf_and_first_read | 753 | [L759](https://github.com/AliceChennnn/lab-safety-management/blob/d5105df14921e2c3c0f3786397661a24b9d4501d/docs/verification/m4-c01/2ee8d02/full.txt#L759) |
| 平台审计查询与访问留痕 | AuditQueryPageMySQLTests.test_platform_admin_sees_all_scopes_and_records_query_access | 209 | [L208](https://github.com/AliceChennnn/lab-safety-management/blob/d5105df14921e2c3c0f3786397661a24b9d4501d/docs/verification/m4-c01/2ee8d02/full.txt#L208) |
| 系统主动提醒 | ProactiveReminderMySQLTests.test_command_without_requests_delivers_pages_once_and_preserves_read_receipts | 1546 | [L1554](https://github.com/AliceChennnn/lab-safety-management/blob/d5105df14921e2c3c0f3786397661a24b9d4501d/docs/verification/m4-c01/2ee8d02/full.txt#L1554) |

原始完整测试 ID 与运行结果见 [EV-11 mysql-suite.txt](https://github.com/AliceChennnn/lab-safety-management/blob/cd3f717/docs/verification/m4-c01/01875bb/mysql-suite.txt)。

## 3. 证据完整性与考核边界

安全需求的原编号及代表测试对应见 [安全需求追溯](../security-traceability.md)；候选版24条应用层抽核见 EV-11 的 #87 README。原追溯文档的第一轮历史版本保持。EV-21～23形成 SEC-REQ-12、ST-07 的设备搜索专项、评审增量与冻结版本复验链，结论限设备搜索入口。课程表1-4的历史核对见[安全编码审查](../secure-coding-review.md)，当前测试矩阵和执行结论见[测试计划](../test-plan.md)及[测试报告](../test-report.md)。证据包脱敏附件通过其 evidence/05-manifests 哈希清单和 redaction-scan 追溯；原始材料独立归档，文档引用其相对路径及编号。

独立证据缺口：Windows 原始执行日志、偶发失败根因、其他查询入口专项、具名人工业务写入验收、90天审计留存、独立 pip-audit 原始报告、生产连接实际隔离级别、HSTS无警告检查、03:30自动备份、实际到期/提醒非零事件、高负载及真实生产跨版本回滚。课堂证书有效期至2026-12-28 16:27:51（UTC+8），跨有效期演示须更新证书并重新验证。

### 正式云端证据归档说明

EV-24～31 统一来源为课程交付材料 `M4-B01-cloud-deploy-evidence-20261222/`（提供的解包目录），`logs/` 和 `state/` 分别指该包 `server-logs/logs/` 和 `server-logs/state/`。报告与课堂交接说明辅助解释，实际结果以日志、配置快照和状态文件为准。对 `SHA256SUMS.txt` 列出的186项重新计算 SHA256，186项匹配、无缺失；归档中的额外复验记录独立保留。B 的发布 tar 哈希为 `615ad83a50103f091901fa9406c82f4f985a52873440a31c8d299eeee02b0`，C 的独立源码包哈希见 EV-23 README，两种归档格式/生成环境分别记录，不以哈希相同作为同一代码 SHA 的条件。配置快照、备份校验值和日志由 B 归档，真实数据库备份、密码、生产环境文件、私钥及原始 Session/CSRF token 不纳入公开交付材料。账密和真实主机连接参数通过维护人员受控交付；证据包截图与脚本保持受限分发，PDF只引用脱敏后的必要结果。对证据目录175个文本文件执行常见私钥正文、原始Session/CSRF Cookie及访问令牌模式核对，未匹配；目录中无SQL备份或私钥文件扩展名。该检查覆盖所列模式及文件名，截图与真实主机连接参数仍按受限材料管理。

EV-23 的 `migration.txt` 中 REPEATABLE-READ 是 MySQL 环境检查值；冻结代码 `config/settings.py` 的 `OPTIONS.isolation_level` 为 `read committed`，尚无针对 Django 实际连接执行 `SELECT @@session.transaction_isolation` 的独立日志。正式云端生产连接亦需同样区分。
