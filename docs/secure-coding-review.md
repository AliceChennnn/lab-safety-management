# 安全编码检查与代码评审记录

## 1. 审查范围与结果

审查以 A 确认的正式发布 SHA `2ee8d02b046a26c7cae873c3d11bb9f010035cce`（#88合并）为当前版本；#86的01875bb为历史候选，以 M2、M3、M4 各次 PR 的整改记录和复测证据说明整改过程。沿用 SEC-REQ-01～24、T、ST、CT 原编号。证据批次、版本与环境统一见[验证证据索引](verification/evidence-index.md)。历史记录保持原样。

安全检查结果包括代码静态核对、自动化断言、人工页面反馈和实际环境验证。历史01875bb候选 macOS 实库全量1633/1633通过；同版本Bandit High 0（EV-17），冻结版未重新扫描。Windows 全量首轮1632/1633，原失败单项1/1、模块3/3复测通过，保留偶发记录，作为非独立发布阻断项。冻结版 Ubuntu 1637/1637、206.170秒、零失败错误跳过，SQLI-01～04及Windows历史偶发项通过。正式云端首次发布及91/91 HTTPS黑盒、10组浏览器自动化、生产备份与隔离恢复已完成（EV-24～31）；EV-33/34记录正式HSTS无警告及首次自动备份。A于2026-12-23进行四类本地人工安全操作，记录及截图见[EV-37 本地人工安全验证](verification/m4-manual-local/README.md)。

## 2. 安全编码检查表

| 检查项 | 需求 / 设计依据 | 代码核对及控制措施 | 验证与结论 |
|---|---|---|---|
| 密码与认证 | SEC-REQ-01/02，T-01/17 | accounts/validators.py、accounts/services.py，Django 哈希、统一错误、失败计数账号锁 | EV-01、EV-11 实测；真实网关限流及网络侧枚举未取得直接证据 |
| 会话和撤权 | SEC-REQ-03/04/19，T-02 | accounts/permissions.py、middleware.py、workflows/accounts.py；版本、空闲截止、当前 Session 与账号锁内重验 | EV-01/04/11；改密、禁用、注销与失权回归有证据 |
| 授权范围与职责分离 | SEC-REQ-05/06/07/15/20，T-03～05/13/20 | org/permissions.py、各 selectors、workflows，正式/有效人数分离，Lab/成员/对象绑定，当前授权与历史投影区分 | EV-03/04/08/11；跨实验室和垂直越权直接拒绝测试 |
| 资格、时间与状态约束 | SEC-REQ-08/09/10/11/23，T-06～08/15 | qualification/selectors.py、reservation/services.py、usage/services.py、workflows/fault.py；完整区间、真实占用、故障暂停及状态转换 | EV-04/05/09/11；真实 MySQL 多连接及非法状态测试支持控制 |
| 输入校验与 SQL | SEC-REQ-12/13/20，T-09/10 | equipment/views.py ORM 参数搜索，reservation/page_forms.py、prefill.py、org/forms.py 白名单及格式校验 | EV-07/08/11；搜索/范围/非法日期和字段已测，SQLI-01～04专项及冻结版Ubuntu复验通过（EV-21～23），限设备搜索入口 |
| 输出转义与 CSRF | SEC-REQ-13/14，T-10/11 | Django 模板默认转义，common/page_responses.py、config/settings.py 的请求安全中间件和受保护方法 | EV-08/11；真实 DOM 自动走查及转义、CSRF 断言。本地测试范围明确，EV-27/28真实HTTPS与安全Cookie，EV-33隧道复验 |
| 凭据与部署最小权限 | SEC-REQ-16/22，T-16/21 | .gitignore、config/production_settings.py、deploy/mysql/、systemd 模板；回环、环境变量校验、非 root 运行、应用/迁移/备份账号隔离 | EV-24～26/29/31、EV-33/34；五类真实grants、权限拒绝、回环监听、配置与凭据文件元数据、隔离恢复验证；长期权限与凭据管理仍需持续执行 |
| 日志与保留 | SEC-REQ-17/18，T-12/13 | audit/services.py、audit/selectors.py、common/client_ip.py；字段白名单、范围查询、访问审计、应用只追加 | EV-03/11；拒绝和范围实测，90天实际留存和高权限篡改边界单列 |
| 事务、并发及事件一致性 | SEC-REQ-09/10/11/21/24，T-07/08/14/19 | common/transactions.py、workflows/c_context.py、notice/services.py、notice/models.py；锁序、唯一约束、保存点、独立到期、事务结果、通知去重 | EV-02/04/05/09/11；故障注入和真实多连接有证据，未把注入模拟为真实网络故障 |
| 恢复、回滚及依赖 | SEC-REQ-22，T-16/21 | deploy/requirements-production.txt Gunicorn 27.0.1，deploy/scripts/lib/backup-verify.sh、rollback-release.sh、capture-incident-config.sh | EV-10/16；独立 Linux 实际请求链与脚本模拟结果分开记录，EV-31云端隔离恢复及配置快照、EV-34首次自动备份已验证；生产跨版本回滚仍未执行 |
| 静态分析 | SEC-REQ-12/13/16/22，T-09/10/16 | Bandit 1.9.4 全仓扫描与告警分类复核 | EV-17；High 0，Medium 1（测试负面输入），Low 29，详细说明见第5节 |

## 3. ABC 交叉评审与分工

| PR | 实现与评审人员 | 评审内容及处置 | 复测或审核证据 |
|---|---|---|---|
| [#44](https://github.com/AliceChennnn/lab-safety-management/pull/44) | B 实现；A 初评，C 提出定向整改 | 审计查询范围、后台/HEAD访问留痕、跨实验室404拒绝审计、数字过滤及游标边界，按 P2/P3 记录修正 | 9/9 MySQL，EV-03。[PROGRESS](PROGRESS.md) M3.B04 A批准、C评审整改和最终归档 |
| [#80](https://github.com/AliceChennnn/lab-safety-management/pull/80) | C 实现；B 进行预填接口评审，A 静态评审 | 请假纠错、预填、重复报障与资格进度；A 建议确认页入口文字、推荐审批方式及无结果提示 | EV-06，155/155及Chrome五流程19断言由C执行；[A评审记录](https://github.com/AliceChennnn/lab-safety-management/pull/80#pullrequestreview-6430525781) 明确为静态审核 |
| [#81](https://github.com/AliceChennnn/lab-safety-management/pull/81) | B 实现，A 评审，C 预约/开始受阻接口联调 | 日期与预填边界、冲突降级、推荐文字，维护最终服务授权；预填接口合流 | EV-07，最终定向6/6及真实浏览器自动走查；[PROGRESS](PROGRESS.md) PR #81 评审整改 |
| [#82](https://github.com/AliceChennnn/lab-safety-management/pull/82) | B 实现，A 评审 | 隔离恢复设置及临时密钥、可信代理、后台任务停止、备份绑定及版本化静态资源 | [A 最终增量批准](https://github.com/AliceChennnn/lab-safety-management/pull/82#pullrequestreview-6431314271)，评审核对历史28/28及脚本/隔离迁移记录 |
| [#83](https://github.com/AliceChennnn/lab-safety-management/pull/83) | A 实现，B 评审整改 | 简介编辑幂等及成功审计契约收紧；当前授权和字段白名单保留 | EV-08，合流后210/210离线、130/130实库；[PROGRESS](PROGRESS.md) #83 B侧评审整改 |
| [#86](https://github.com/AliceChennnn/lab-safety-management/pull/86) | B 负责部署及独立 Linux 回滚核验，C 在候选集成回归 | Gunicorn 升级、跨版本配置恢复、严格备份绑定与失败停损；已合并 | EV-10、EV-16，真实运行及模拟范围见下 |

以上人员归属按已具名的评审记录及交接材料列示。没有单独记录的人工作业或批准不归入具名评审成果。合并记录本身只证明代码集成状态。

## 4. 代表性问题及整改复测

| 问题与影响 | 整改措施及代码落点 | PR / 复测 | 闭环范围 |
|---|---|---|---|
| 旧成员关系申请在退出重入后仍可能被访问或批准 | qualification/views.py、notice/targets.py，绑定申请与原成员关系、当前授权重验 | [#37](https://github.com/AliceChennnn/lab-safety-management/pull/37) fe3c7c7；合流定向22/22，35.896秒，[PROGRESS](PROGRESS.md) PR #37 合并 main 增量验证；EV-11候选抽核 | 已合并；实库定向及候选回归 |
| 禁用账号的关联锁计划存在范围漂移风险 | workflows/accounts.py，先规划并升序锁定必要User，锁后重验，不逆序补锁 | [#67](https://github.com/AliceChennnn/lab-safety-management/pull/67)，20/20，EV-04 | 已合并及复测 |
| 策略直接生效缺理由、必要审计快照及独立到期时序存在整改需求 | equipment/policy.py、workflows/equipment_policy.py，理由持久化、白名单前后值，锁后时刻与独立到期保存 | [#68](https://github.com/AliceChennnn/lab-safety-management/pull/68)，24/24及受影响35/35，EV-04 | 已合并及复测 |
| 资格撤销/重授可能将自然到期混入用户操作，导致拒绝影响独立安全事实 | workflows/qualification_regrant.py、qualification_expiry.py，外层先物化到期，保存点处理用户操作，明确失败审计 | [#69](https://github.com/AliceChennnn/lab-safety-management/pull/69)，19/19、相关37/37，EV-04 | 已合并及复测 |
| 使用先结束可能遗漏资格到期异常；故障决策失败审计不完整 | workflows/usage.py、workflows/fault_lifecycle.py，截止联动及重要拒绝/确定回滚独立审计 | #72，整改后142/142定向，EV-05 | 已合并及复测；此前1405/1405为更早版本 |
| 预约预填丢失及重复报障提示使用户误读业务状态 | reservation/views.py、prefill.py、故障页面及回执；保留合法选段、明确重复报告实际结果 | #80，155/155及19项自动浏览器断言，EV-06 | 流程整改及复测完成 |
| 简介重复保存产生不必要成功审计，失权旧表单仍需复核 | workflows/org.py、org/services.py，锁内当前授权、仅 description 白名单，实际变更才记录审计 | #83，合流130/130，EV-08 | 已合并及复测 |
| 请假取消影响不可核实、故障占用阻断恢复时定位困难 | leave/models.py、selectors.py、故障详情/恢复入口，历史关联和真实回执，不补造NULL旧值，提供受权使用入口 | #84，1588/1588及同步后109/109，EV-09 | 已合并，真实流程自动验证 |
| 生产依赖升级、备份内容与校验清单绑定及回滚配置存在风险 | deploy/requirements-production.txt 固定 Gunicorn 27.0.1，deploy/scripts/lib/backup-verify.sh、rollback-release.sh、capture-incident-config.sh，严格绑定、显式 reload、独立事故现场 | #86，Linux配置29/29、模拟21组以及真实 Nginx/Gunicorn/Django HTTPS 定向回滚，EV-10 | 工程整改已合并；EV-31实际备份、隔离恢复及配置快照通过，首次发布无旧正式release，生产跨版本回滚未执行 |

[PR #88](https://github.com/AliceChennnn/lab-safety-management/pull/88) 补齐设备搜索SQLI-01～04：C实现01/02，B实现03/04并按评审强化交集和解码断言，C独立复跑27/27，B最终增量2/2通过；冻结版Ubuntu四项ok（EV-21～23）。

上述为真实评审中发现的问题、流程边界或预防性加固。安全影响从当前授权、事务与实际执行条件分析，未将每个评审整改假定为已发生的可利用漏洞。

## 5. 静态扫描及依赖安全分析

EV-17 在候选代码干净导出副本执行 Bandit 1.9.4，扫描55,550行，0文件错误，退出码1。

| 级别 | 数量 | 复核说明 |
|---|---:|---|
| High | 0 | 历史候选扫描未发现High级别问题 |
| Medium | 1 | B104 位于 deploy/tests/test_deployment_config.py:222，字符串用于验证生产设置拒绝非回环数据库地址，非实际生产监听配置 |
| Low | 29 | B105 21项、B106 5项、B404 1项、B603 2项，主要涉及测试合成常量及部署测试子进程。audit/services.py:41 的 AUTH_CHANGE_PASSWORD 为审计动作枚举。按原CSV逐项定位，类别表保留，不能据级别自动排除风险 |

Gunicorn 的 #86 安全版本升级、固定依赖及兼容性测试有实际证据；EV-14 记录 pip check 依赖一致性结果。独立 pip-audit 原始扫描输出未随当前交接包提供，因此未记载漏洞数量或声称软件成分扫描全部通过。原始 CSV 和复核分类见 [#87 Bandit 附件](verification/m4-c01/01875bb/bandit.csv) 和 B 包04。

## 6. 课程表1-4合格标准核对

依据《小组作业考核内容及文档模板》表1-4及附录B.4，编码测试阶段包括可运行系统、安全编码检查与整改、测试计划及报告。证据覆盖如下。

| 合格标准 | 现有证据 | 覆盖结论 |
|---|---|---|
| 可运行系统覆盖认证、权限、组织、公告、请假五模块、可演示 | EV-02/08/09/11/15，候选全量及真实 HTTP 自动化链路；EV-20具名人工反馈 | 本地可运行与核心功能有实际证据；正式课堂演示尚无记录 |
| 安全编码检查表问题整改闭环 | 第2～4节，PR #37/#44/#67～69/#72/#80～86，以及 EV-01～11 | 代表整改有代码落点、评审或复测证据；部署环境验证与偶发失败见独立缺口 |
| Bandit 高危清零或书面说明 | EV-17实际 High 0、Medium负面输入及Low分类 | 历史候选高危清零有证据；冻结版未重新扫描，保留告警复核说明 |
| 功能用例 ≥20、测试计划与报告完整 | EV-11/23全量及20条明确功能用例定位，EV-15真实浏览器8项；EV-27/28云端自动化；C交接F01～F06代表结果 | 证据索引逐项定位20条历史及冻结版用例；[测试计划](test-plan.md)与[测试报告](test-report.md)已按B.4组织20条功能及10条安全场景 |
| 安全用例 ≥5，包含水平越权、注入与XSS回归，结论明确 | EV-11/23、SEC-REQ-01～24抽核；EV-27/28真实云端 | 水平/垂直越权、转义、非法状态迁移、通知回滚已有直接结果；设备搜索SQLI-01～04已合并且冻结版Ubuntu复验通过 |
| 测试报告 B.4：单元、功能、安全扫描及人工验证，缺陷统计、遗留风险 | EV-11～17、EV-23～31、EV-33～35，跨平台及云端记录、问题及复测；EV-20人工反馈 | 已建立证据索引，报告及人工验证归档仍有以下证据缺口 |

### 五类安全效果证据定位

| 类型 | 代表方法/实现 | 证据与结论 |
|---|---|---|
| 水平越权 | fault/test_report_fault_mysql.py 中 test_rejects_cross_lab_target_and_inactive_membership；notice/test_notification_pages_mysql.py 本人通知归属 | EV-23 S01a/b及EV-27独立通知归属、跨实验室反例；EV-37本地预约详情GET 404（03/04），具体账号身份未记录 |
| 垂直越权 | workflows/test_account_disable_mysql.py，test_permission_self_last_admin_and_repeated_transitions_are_denied | EV-11目标未被非法禁用及管理员保护；EV-37本地加入申请详情GET 403（01/02） |
| SQL 注入 | equipment/views.py ORM 搜索，equipment/test_discovery_mysql.py test_search_filter_and_archived_detail | EV-11 搜索及范围测试，静态实现核对；EV-21～23直接验证字面匹配、参数绑定、组合筛选与越权隔离，EV-27/28真实HTTPS搜索行为通过；EV-37本地搜索200且无匹配设备（05/06） |
| XSS | notice/test_notification_pages_mysql.py 转义断言、简介页面实际DOM | EV-11/23、EV-08及EV-27搜索转义，特定字段和渲染位置有直接自动化证据；EV-37本地简介显示脚本文字，未触发弹窗（07） |
| 非法状态迁移 | usage/test_usage_lifecycle_mysql.py test_start_window_is_half_open_and_single_use | EV-11，窗外拒绝、窗内首次成功，重复开始保留唯一占用 |

## 7. 验证范围与局限

- Windows 偶发失败保留，单项和模块复测均通过，根因未明确。按发布口径不单独阻断准备，Ubuntu冻结版全量已通过，A已确认发布SHA。
- 设备搜索专项已验证。EV-37补充本地水平越权（预约详情GET 404）、垂直越权（加入申请详情GET 403）、设备搜索注入样式输入（200且无匹配设备）及简介XSS文本显示（未触发弹窗）的四项人工记录。非法状态迁移由EV-23 S05验证。其他查询入口及完整对象、角色、写入组合缺专项证据。
- 审计90天留存及独立 pip-audit 原始结果无独立执行证据；云端自动化截图见EV-28，本地执行人为A，截图及日志见EV-37。
- 目标云端已完成实际 systemd、MySQL迁移与五类权限、HTTPS/CSRF/Cookie、timer零事件、资源采样、配置快照、生产备份与隔离恢复（EV-24～31）。HSTS与03:30首次自动备份由EV-33/34完成；云端非零业务事件、成功业务写入、真实生产跨版本回滚及长期运行缺直接执行证据。业务写入及联动结论依据EV-23实际测试。

## 8. 文档交付分支配置契约检查（EV-32）

2026-12-22，Windows 当前项目独立 `.venv`，以 `unittest.defaultTestLoader` 加载 `deploy.tests.test_deployment_config` 并运行完整29个独立配置契约测试。文档基点 `e0e299a` 及本地修订，业务及部署代码仍为冻结版本。运行10.037秒，26个方法通过、3个方法未通过（6个断言/子测试失败、1个错误、0跳过）。B 在冻结代码副本29/29的原始证据（EV-29）仍有效。文档分支这3个未通过的方法均为历史文字或段落位置断言，随后由B在PR #89中独立维护，最终证据见下。

| 测试方法（DeploymentTemplateTests） | 对应手册位置及冲突 | 整改方向 |
|---|---|---|
| `test_versioned_static_and_background_quiesce_contract`（819～821行） | §2.4、§10、§11；旧Demo未确定状态、PR #82评审文字、历史验收标题 | 检查版本化静态资源、隔离规则、后台静默及验收项结构；允许已停用事实，移除对过时PR表述的断言 |
| `test_guide_contains_pending_deployment_acceptance_checklist`（828、863～864行） | §11标题及六列17项已填写实际证据；固定旧章名及“待执行”“待填写”断言 | 按章节编号识别表格；检查必要验收项、合法状态及证据字段；允许通过、部分通过、未执行及未达标 |
| `test_deployment_config_version_binding_and_rollback_contract`（1011～1031行） | §9.3/9.4与附录A；Gunicorn升级、CVE、pip-audit及独立验收证据已移至附录A | 继续核对实际回滚脚本安全顺序、版本配置绑定及强制校验；依赖证据检查范围扩至附录A，避免固定历史标题和措辞 |

首次与升级发布顺序测试以及LF/敏感信息契约测试均通过。独立配置测试不连接真实MySQL、不启动服务器；结果只适用于文档交付分支当前内容。

### PR #89 测试维护及最终复测（EV-35）

B在 a7a6296 文档分支独立复现原始测试，29项中3个方法未通过（6个断言/子测试失败、1个错误，11.839秒）。问题集中在旧应用保护的固定括注、验收标题及待填写状态、回滚章节中的依赖证据位置和Markdown加粗形式。PR仅修改 deploy/tests/test_deployment_config.py，在C提出的边界问题基础上经过四轮整改，最终 HEAD 为 `ad95215dfb443e3a0fd549d971a535a9f6491687`，合并 SHA 为 `d2a8ec33db40790b8c3f2da368a308972b0d0353`。

- 旧应用保护与实际回滚安全断言保留。验收清单严格要求六列、编号1～17完整、唯一且有序，合法状态及非空证据，完成项不可遗留占位证据。
- 根据评审问题完善非法行检测、Markdown外层格式归一化、可省略表格外围竖线及转义竖线的处理，并按连续表体边界拒绝额外单列和缺列行。无空行相邻的新表头仍属于原表，遇到合法块级边界才结束。第四轮变异20/20符合预期，历史16/16（按修正后的GFM预期）及18/18通过，渲染对照18/18一致。
- 最终同一测试文件 Git blob `f7c3873f8206a8baa53d505bcd91b225baa1a520`，SHA256 `84332c11a7f824c030b63a72d305f06283cf7292610cf58a360081aa97dd493d`。B 在冻结版、a7a6296文档版及最终PR提交分别复测29/29、rc=0，耗时33.247、33.828、33.545秒。
- 合并记录及B对C评审问题的最终回应见 [PR #89](https://github.com/AliceChennnn/lab-safety-management/pull/89) 与[第四轮整改和复测](https://github.com/AliceChennnn/lab-safety-management/pull/89#issuecomment-7946478368)。此前候选补丁结果作为过程记录保留。

### ④-C 文档集成分支独立复测（EV-36）

2026-12-22在Windows Python3.13.1项目独立venv，以最终#89测试文件与合并后修订的文档执行 `python -m unittest -v deploy.tests.test_deployment_config`，共29项，全部通过，耗时24.076秒，退出码0，无失败、错误和跳过。[实际终端输出](verification/m4-final-revision/deployment-config.txt)。本次只运行配置契约测试，无MySQL或生产服务器操作。
