# 威胁建模与实现验证报告（M4 发布版）

依据正式发布 SHA `2ee8d02b046a26c7cae873c3d11bb9f010035cce`，保留 D76–D82、D93–D110 与 SRS MU-01～12 / SEC-REQ-01～24 追溯。风险场景为可能发生的攻击或失效条件。历史 H 证据按原版本列示，冻结版本实际 Ubuntu 回归及 #88 专项见 [证据索引](verification/evidence-index.md) EV-21～23，正式云端首次发布及隔离恢复见 EV-24～31，正式HSTS及自动备份补充验收见EV-33/34。

## 1 范围和资产

建模范围涵盖浏览器、Nginx、Gunicorn/Django 模块化单体、MySQL、站内公告与通知、内部到期与提醒命令、systemd、部署维护与隔离恢复。应用使用十个业务 App；common 提供公共事务、workflows 协调跨模块事务。框架 Session 表与25个自定义模型位于同一数据库。工作台、设备发现、周视图、推荐、操作回执均为原业务模块的读取或交互能力，纳入原有授权和事务边界。

| 保护资产 | 安全目标 | 主要存储 |
|---|---|---|
| 账号、密码哈希、服务器 Session、版本和活动时间 | 身份真实性、凭证机密性、撤权及时性 | DS1 |
| 实验室、成员关系、负责人及组织申请 | 角色与范围完整性、治理可用性 | DS2 |
| 设备安全策略、资格期限及比较快照 | 安全条件完整性、历史信息机密性 | DS3 |
| 预约时段、实际占用、使用授权、故障及恢复历史 | 防止重叠、保持物理安全记录和真实状态 | DS4 |
| 请假原因、审批及联动取消关联 | 私人信息最小披露、历史可核查 | DS5 |
| 公告版本、个人通知及提醒事件键 | 接收范围正确、事件一致且可用 | DS6 |
| 审计事件、来源 IP、运行结果、公共写锁 | 责任追溯、提交真实性、事务互斥 | DS7、DS8、DS9 |
| 密钥、环境配置、发布目录、数据库凭证及备份 | 隔离、最小权限、恢复完整性 | DS8 |

平台依赖工作人员真实报告设备状态和实际停止。签字确认不能通过软件证明物理设备已停止。主机或数据库高权限人员、自然人多账号串通、密码共享属于外部信任限制，纳入剩余风险。

## 2 DFD 与信任边界

[完整一层 DFD 权威源码](threat/dfd-level1.puml) · [完整 SVG](threat/dfd-level1.svg)。DFD-01、DFD-02 是同一编号体系的辅助投影。

![DFD-01 浏览器、运维与公共事务](img/dfd.svg)

DFD-01 展示外部角色经 HTTPS/SSH 进入系统、账号会话、跨模块事务、系统任务及受控运维流。

![DFD-02 服务端处理与逻辑数据存储](img/dfd-detail.svg)

DFD-02 展示认证、组织、设备资格、预约使用故障、请假、通知、审计与公共事务的数据交换。完整故障、撤权、通知、审计及备份恢复流见权威图和 [数据流说明](dfd-flow-notes.md)。

| 编号 | 元素及责任 |
|---|---|
| E1–E6 | E1 访客，E2 普通 BUSINESS 账号，E3 ADMIN 平台管理员，E4 运维人员，E5 当前当地成员，E6 当前当地负责人。E2/E5/E6 为同一账号在不同业务范围的身份。 |
| P1、P2 | Web 请求入口与安全渲染（含工作台与查询辅助），认证与 Session |
| P3–P6 | 组织、设备资格、预约使用故障、请假 |
| P7、P8 | 公告通知、安全审计 |
| P9 | systemd 调度的 process_due_events 与 send_business_reminders |
| P10、P11 | 跨模块协调及最终授权、公共事务锁与上下文 |
| P12 | SSH、发布迁移、备份恢复等受控维护 |
| DS1–DS3 | 用户与 DB Session、组织、设备资格（含比较快照） |
| DS4、DS5 | 预约/使用/故障（含 FaultBookingRecovery）、请假（含 LeaveReservationCancellation） |
| DS6、DS7 | 公告/修订/通知、AuditLog |
| DS8、DS9 | 受限配置/运行日志/备份、SystemWriteLock |

原 F1～F114 正反向及协调流保留，M4 新增 F115/F116 表达独立提醒任务的调用及回执。F6～F11 及对应返回流承载工作台与查询辅助；F27/F28 承载经授权的写入和真实操作结果。新增历史模型归原 DS4/DS5，策略快照归 DS3。P10 调用 P3～P6、P7/P8 业务服务，P11 判定事务结果。必要通知与成功审计和业务写入共同提交。

| 边界 | 信任与验证责任 |
|---|---|
| TB1 服务端部署与外部访问（物理/网络） | 课堂浏览器经仅本机监听的18443及SSH转发至ECS回环443，公网仅开放受控SSH；Nginx仅监听回环80/443，80返回301、443终止HTTPS并覆盖转发头并转发至 Gunicorn 127.0.0.1:8001，WSGI 不对公网开放。HTTPS、CSRF、输入校验、限流及响应保护。 |
| TB2 身份与角色（逻辑） | ADMIN/BUSINESS 隔离；账号有效、Session 合法、当前角色及审批主体分别重验。 |
| TB3 实验室、对象及本人范围（逻辑） | 当前成员关系限定查询与写入；本人有限历史使用明确例外，链接和预填每次访问仍需授权。 |
| TB4 应用与同机 MySQL（物理/数据访问） | DS1～DS7、DS9 是同一实例的逻辑分类；ORM、最小权限及 InnoDB 约束，应用 DML 与迁移 DDL 账号分离，备份和恢复账号独立。 |
| TB5 运维与资产（物理/主机权限） | E4 经 SSH 进入 P12；systemd 服务为 lab-safety 非 root，独立 release/venv/current、受限环境文件、日志及备份。内部 P9 使用 SYSTEM 上下文，不由 Web 参数指定。 |

M1 辅助档案 `threat/decisions.json`、`threat/threat-register.json`、`threat/threats-candidates.csv`、`threat/threats-triage.csv` 和原 PNG 保留历史分诊时点（6 实体、12 过程、9 存储、114 流，453 个候选、21 个威胁）。F115/F116 的 STRIDE 适用性按系统调用来源、数据完整性、重复发送与可用性检查，归入 T-13/T-14/T-19。历史档案的编号、候选来源行与哈希不变；本报告和三张 SVG 是 M4 分析依据。完整图现含116条流，辅助投影沿用相同图元和标签。

## 3 评级方法与攻击者模型

| 攻击者/失效来源 | 前提和能力 |
|---|---|
| 未认证网络访问者 | 可采集公开入口、提交任意 HTTP 字段、猜测口令及消耗资源 |
| 被盗 Session 的外部主体 | 可在凭证撤销或空闲超时前冒充账号，尝试并发复用请求 |
| 合法业务用户/失权用户 | 知道对象 ID，可篡改 URL、查询时间、预填参数、隐藏表单字段和旧页面请求；已有个人历史不等于当前当地权限 |
| 当地负责人或平台管理员 | 在授权范围内能发起实际业务变更；存在自批、串通、失权或滥用故障处置能力 |
| 运维人员、被攻陷的主机/服务账号 | 能触及配置、日志、运行服务或备份；权限过大可能绕过应用防护 |
| 系统故障与竞争 | 并发、锁等待、断线、提交回执丢失、任务迟到及恢复旧快照可能破坏安全事实 |

影响 I：1 局部易恢复，2 部分业务或有限数据，3 核心授权、隐私、关键一致性或全站可用性。可能性 L：1 需要较苛刻条件，2 需一定权限或条件，3 网络或合法账号易触发。分数 I×L，1–2 低、3–4 中、6–9 高。

工作表保留未实施对应防御时的固有风险。剩余风险按现有源码可见的防御与未消除前提作定性、暂定估计（I×L），供人工复评；分数下降须有攻击条件收窄的理由。高影响安全路径即使有历史测试，仍可能因并发场景未覆盖、外部配置或物理确认失败造成高风险。部署未验证的条目维持保守等级。

## 4 STRIDE 场景与对策

S 仿冒、T 篡改、R 抵赖、I 信息泄露、D 拒绝服务、E 权限提升。教师附录 B.3 工作表如下。SEC 指 SEC-REQ；测试编号保持原语义，具体映射见第5节。“实现”表示基线存在对策，“部分”表示仍有需部署、人工或补充测试的措施；“历史 H”指第5节明确的历史执行记录，分别对应原历史版本，冻结版完整应用回归见 EV-23。固有和剩余风险列分别给出评级。

| 编号 | DFD 元素/数据流 | STRIDE | 威胁前提、场景与影响 | 固有风险 | 安全对策及 SEC/MU | 实际代码或配置 | ST/CT | 状态与暂定剩余风险 |
|---|---|---|---|---|---|---|---|---|
| T-01 | E1/P2/DS1/F1/F5/F12/F60–61/TB1 | S,D | 未认证者猜测密码或枚举有效账号，夺取身份或触发锁定 | 3×3 高 | PBKDF2、ASCII 字母数字及长度校验、统一登录失败、未知账号模拟哈希、User 行锁计数、5次锁10分钟；SEC 01/02，MU-01 | accounts/validators.py、services.py（authenticate_login）、models.py、forms.py | ST-01 | 实现，历史 H1/H2；口令共享、分布式尝试及时间侧信道仍存在，3×2 高 |
| T-02 | P2/DS1/F5/F12/F16/F33–36/F60–61/TB1/TB2 | S,E | 固定或窃取 Session、禁用/注销/密码改后复用、等锁旧请求继续 | 3×3 高 | 登录轮换 ID、数据库 Session、版本、30分钟空闲、锁内 revalidate_session；会话响应不复活，Cookie 安全属性；SEC 03/04/19，MU-02/03 | accounts/services.py、permissions.py、middleware.py，config/production_settings.py | ST-02；CT-18/19/28 | 实现；EV-23轮换/撤权等代表测试通过，EV-27实际HTTPS登录、Cookie属性、退出和禁用拒绝；窃取有效会话在撤权前仍可能被使用，3×2 高 |
| T-03 | P1/P3–P7/P10/F6–10/F17–21/F23–28/F37–44/TB3 | I,E | 合法成员或失权者篡改 lab/对象ID、工作台筛选、推荐、预填及历史链接，读取他人数据或写入越界对象 | 3×3 高 | 当前成员 scoped selectors、404 对象隐藏/403 功能限制、本人有限历史、链接再授权、写入锁内复核、角色限定统计；SEC 04/05/15，MU-03 | common/page_responses.py、common/workbench.py、org/permissions.py、reservation/views.py、qualification/selectors.py、leave/selectors.py、notice/targets.py | ST-03；CT-27 | 实现；EV-23 S01a/b通过，EV-27/28云端跨实验室列表、详情、拒绝POST及独立通知归属验证；EV-37本地预约详情GET返回404；完整角色×对象×会话矩阵仍有缺口，3×2 高 |
| T-04 | P1/P2/P3/P10/F1/F3/F5/F25/F27/F35–38/TB2 | E,T | 注册、表单或简介编辑篡改角色、归属、状态，ADMIN 借内部身份或普通成员越级 | 3×3 高 | 固定账号类型、权限取当前成员、严格字段白名单（简介仅 description），锁后重验；SEC 06/20，MU-04 | accounts/forms.py、accounts/services.py、org/forms.py、org/services.py、workflows/org.py、org/permissions.py | ST-04；CT-16/17 | 实现；EV-23垂直权限与字段约束，EV-27云端业务账号访问平台拒绝；EV-37本地加入申请详情GET返回403；跨模块恶意字段组合和合法高权限滥用仍有风险，3×2 高 |
| T-05 | P3/P4/P5/P6/P10/F17/F37–44/F45/F48/F82–85/TB2/TB3 | E,T | 多负责人自批、禁用其他负责人冒用免审、列表与指标不一致、重任后审批失效策略或借快照过时状态 | 3×3 高 | 正式数与有效数分别判断；共同 _effective_lab_leaders（ACTIVE Lab、ACTIVE/LEADER、启用 BUSINESS）；交叉审批、真实版本、失权主动 INVALIDATED；SEC 07/20/04，MU-04/03 | org/selectors.py、org/permissions.py、org/governance_views.py、equipment/policy.py、equipment/lifecycle.py、workflows/equipment_policy.py | ST-05；CT-24 | 实现，历史 H2/H5/H6；显示统计是读时事实，串通、紧急禁用仍需治理且审批必须复核，3×2 高 |
| T-06 | P4/P5/P6/P10/DS3–5/F7–9/F39–44/F51–52 | E,T | 利用旧页面、过期资格、请假或预填绕过完整预约区间及当前开始授权 | 3×3 高 | 提交/审批/正常开始分别校验区间、资格版本、当地身份、请假、设备与时限；推荐只读；SEC 08/11，MU-05/06 | qualification/selectors.py、leave/selectors.py、reservation/validation.py、reservation/services.py、reservation/recommendations.py、usage/services.py | ST-06；CT-20/23 | 实现，历史 H3/H4；EV-23冻结版全量通过，更多并发失权及时间边界组合仍缺单独验证，3×2 高 |
| T-07 | P5/P10/P11/DS4/DS9/F29–34/F41–42/F66–67/TB4 | T | 同时批准重叠时段、重复开始或前次尚未实际停止即再次开始，导致冲突和安全事故 | 3×3 高 | 全局写锁、唯一 equipment/slot_start、UsageRecord 和 ActiveUsage OneToOne、服务端原子分配及实际停止门禁；SEC 09/10，MU-06 | common/transactions.py、reservation/models.py、reservation/services.py、usage/models.py、usage/services.py、workflows/reservation.py、workflows/usage.py | CT-01～04/10 | 实现，历史 H3/H4；约束及多连接已有证据，部分 workflow 竞态待组合验证，错误现场确认仍有风险，3×2 高 |
| T-08 | P3–P6/P9/P10/P11/DS9/F35–59/F87 | T,E | 撤权、请假、禁用、解散或到期与审批/开始交错，非法授权或独立到期事实丢失 | 3×3 高 | 全局锁→必要 User→Session/业务锁，锁后取时，外层处理独立到期，保存点处理用户命令；联动取消不释放实际占用、不恢复终止授权；SEC 04/08/10/11/21，MU-03/05/06/11 | workflows/c_context.py、org_context.py、accounts.py、governance.py、leave.py、qualification_regrant.py、common/transactions.py | CT-06～15/21 | 实现，历史 H2/H3/H4；多事件并发组合、实际外层DB故障及到期延迟仍缺专项验证，3×2 高 |
| T-09 | P1/P3–P8/DS2–7/F6–11/F62–73/TB4 | T,I,E | 客户端提供搜索、排序、ID 或日期，使 SQL 查询语义被改变并越权读写 | 3×3 高 | ORM 参数传递、格式及筛选白名单、签名分页游标；SEC 12，MU-07 | audit/selectors.py、equipment/views.py、equipment/selectors.py、reservation/validation.py、org/governance_views.py | ST-07 | 实现；SQLI-01～04覆盖设备搜索字面匹配、绑定、筛选交集、外实验室隔离，冻结版Ubuntu均为ok（EV-21～23）；EV-27/28实际HTTPS搜索反例和授权对照。EV-37本地设备搜索注入样式输入返回空列表；其他查询入口缺专项，剩余3×2 高 |
| T-10 | P1/P3/P5/P7/F6/F17/F19/F21/F25/F26/TB1 | T,I,S | 简介、公告、故障、备注或搜索文本被当成 HTML/脚本执行，盗用会话或伪造操作 | 3×3 高 | 字段长度/类型验证、模板默认转义、DOM 安全文本、结果文本转义；SEC 13，MU-08 | org/forms.py、org/services.py、templates、static、common/safety_results.py、notice/announcement_forms.py | ST-08 | 实现；EV-23 S04、EV-27搜索脚本字面转义，EV-28实际浏览器渲染；EV-37本地简介显示脚本文字且记录未触发弹窗；其他字段及DOM组合缺少直接验证证据，3×2 高 |
| T-11 | TB1/P1/F1–3/F23/F25/F27 | T,E | 攻击者诱导带 Cookie 的跨站请求，或借 GET/恶意跳转改变业务 | 3×3 高 | CsrfViewMiddleware、POST、严格方法和字段约束、服务端生成受控返回链接、同站 Cookie；SEC 14/20，MU-09/04 | config/settings.py、config/production_settings.py、common/page_responses.py、各 views.py、reservation/prefill.py | ST-09 | 实现；EV-23 S10、EV-27实际HTTPS缺token拒绝、Cookie属性及合法token拒绝探测；完整业务写入/跨站组合仍有缺口，3×2 高 |
| T-12 | P8/DS7/F11/F22/F72–73/F81–89/F114/TB4/TB5 | R,T | 否认实际审批或报告、伪造操作人或来源 IP、经应用修改删除审计 | 3×2 高 | 结构化可信上下文、动作/前后值白名单、应用追加接口、访问审计，代理来源核验；保留≥90天为要求；SEC 17/18，MU-11 | audit/services.py、audit/access.py、audit/selectors.py、audit/urls.py、common/client_ip.py | ST-10 | 部分，历史 H2/H10；DBA/主机及应用 DB 凭证泄露后可篡改，90天实际保留策略待验收，3×2 高 |
| T-13 | P1/P3–P8/DS2–7/F13–22/F38/F40/F42/F44/F70–73/F79–80 | I | 历史关联、工作台计数、预约人、设备对比、提醒或审计暴露私人正文、凭证与当前无权对象 | 3×2 高 | 最小投影、当前权限重验、本人历史范围、快照与当前权限分离、事件键及安全内容白名单；SEC 05/15/17/18/24，MU-03/11 | common/workbench.py、reservation/weekly.py、leave/selectors.py、equipment/selectors.py、notice/targets.py、notice/reminder_sources.py、audit/services.py、audit/selectors.py | ST-11；CT-27 | 实现；EV-23 S01a/b、EV-27通知归属反例及访问范围；历史快照、统计与隐私组合仍需验证，3×2 高 |
| T-14 | P10/P11/P7/P8/DS6–7/F28–30/F79–80/F87–88/F95/F114–116 | R,T | 数据库写失败或 COMMIT 回执丢失时误报成功/失败、重放提交；重复或已失效提醒造成错误操作判断 | 3×2 高 | 明确 COMMITTED/ROLLED_BACK/UNKNOWN、丢弃不确定连接、独立失败审计、事务内成功审计/必要通知、稳定键唯一去重、固定事实回执及再查询；SEC 21/24，MU-11 | common/transactions.py、common/safety_results.py、common/exceptions.py、workflows/c_context.py、workflows/reminders.py、notice/services.py、notice/models.py、audit/services.py | ST-12；CT-12/13/28 | 实现，历史 H3/H4/H7；提交未知与站内未读仍不可消除，人工核对和线下处置，3×2 高 |
| T-15 | P4/P5/P10/DS3–4/F39–42/F53–54/F66–67 | T,D | 合法或恶意成员重复首报、在实际仍占用时恢复预约、旧故障记录或失效授权复活 | 3×3 高 | ActiveFault 唯一、首报同事务疑似停约/异常/通知/审计；确认才取消未执行预约；无开放故障、健康、确认无占用才恢复，历史 recovery 唯一；SEC 10/23，MU-06/12 | fault/services.py、fault/models.py、workflows/fault.py、workflows/fault_lifecycle.py、equipment/services.py、usage/selectors.py | CT-05/25/26；ST-15 | 实现；EV-23 S08/S09及首报、维修、恢复代表测试通过。必要通知失败使首报整体回滚，设备可能仍正常/开放；须现场停用隔离并核对结果，物理状态依赖人员确认，3×2 高 |
| T-16 | E4/P12/DS8/F4/F15/F90–93/F98–113/TB1/TB4/TB5 | I,E | 密钥泄露、DEBUG、代理头伪造、数据库公网暴露、过宽数据库/备份权限或演示初始化误用 | 3×2 高 | 生产配置 fail closed、独立密钥/账号/回环、HTTPS、非 root、受限备份、可信代理覆盖头、初始化显式 guard；课堂SSH隧道与CurrentUser CA，公网仅SSH；SEC 16/22/17，MU-10/11 | .gitignore、config/production_settings.py、config/restore_validation_settings.py、common/client_ip.py、deploy/nginx/lab-safety.conf、deploy/systemd/、deploy/mysql/create-database-and-users.sql.example、common/management/commands/seed_acceptance_data.py | ST-13 | 部分缓解；EV-24～26/29/31真实权限、证书、监听、凭据文件权限、配置快照及隔离恢复已验证；EV-33正式HSTS生效、零警告；课堂共享凭据、密钥轮换及长期主机保护仍有风险，3×2 高 |
| T-17 | E1/P1/P2/F1/F5/F60–61/TB1 | D | 攻击者连续故意失败使合法账号锁定，或大量哈希请求耗尽 worker | 2×3 高 | 5次锁10分钟、不延长锁定、既有会话不失效；Nginx 登录20r/m burst=10、429；SEC 02/22，MU-01/10 | accounts/services.py、deploy/nginx/lab-safety.conf、deploy/systemd/lab-safety-web.service | ST-14 | 部分缓解；EV-26实测回环监听、TLS和短期资源，EV-27禁用/匿名拒绝；共享IP误伤与分布式锁号仍可发生，真实Nginx 429及峰值资源未专项验证，2×3 高 |
| T-18 | E5/P5/DS4/F23/F41–42/F54/F84/TB3 | D | 有效当地成员反复虚报故障暂停预约，影响实验室活动 | 2×3 高 | 当地有效身份、合法报告范围、开放事件唯一及原事件保留；负责人误报处置/审计；SEC 17/23，MU-11/12 | fault/services.py、workflows/fault.py、workflows/fault_lifecycle.py、audit/services.py | ST-15；CT-05 | 实现，历史 H4/H5；有效成员仍可虚报，人工治理及线下核实，2×3 高 |
| T-19 | P1/P9/P11/DS9/F27–34/F55–59/F115–116/TB4 | D | 查询/锁竞争、长业务事务、到期积压及提醒扫描占用 worker 和公共写锁 | 3×2 高 | 锁内避免外部 IO，有限到期批次、提醒按主键分页且逐目标短事务、请求体与服务资源限制，缺锁 fail closed；SEC 09/21/22，MU-06/10/11 | common/transactions.py、common/management/commands/process_due_events.py、workflows/reminders.py、deploy/nginx/lab-safety.conf、deploy/systemd/ | ST-16 | 部分缓解；EV-30两个timer实际自动触发成功，计数均0；EV-26短时资源正常，单锁、非零积压、锁等待与负载未压测，3×2 高 |
| T-20 | P2/P3/P10/F3/F35–38/F81–82/TB2 | D,E | 管理员自禁用或多个管理员互相禁用导致平台失去治理能力 | 3×2 高 | 禁止自禁用与最后有效管理员停用，锁内重验；受控命令创建管理员；SEC 06，MU-04 | workflows/accounts.py、accounts/services.py、accounts/management/commands/create_platform_admin.py | ST-17 | 实现，历史 H4；合谋、账号凭证丢失、双连接最后管理员竞争及实际恢复演练待核实，3×2 高 |
| T-21 | E4/P12/DS8/DS9/F90–91/F98–113/TB4/TB5 | T,E,R | 恢复旧快照或部分库导致已撤销权限/Session 复活、安全状态倒退、占用或审计丢失，无法安全复服 | 3×1 中 | 事务一致性导出、受限保存与 SHA-256严格绑定、独立恢复库/账号、release受管配置快照校验、事故现场分离及安全回滚；恢复前停业务和任务，清除旧 Session、核实权限、设备与实际占用、约束和审计缺口再复服为运维要求；SEC 04/10/17/21/22，MU-02/06/10/11 | deploy/scripts/backup-mysql.sh、restore-verify.sh、stop-services-safe.sh、rollback-release.sh、snapshot-deployment-config.sh、lib/backup-verify.sh、capture-incident-config.sh、config/restore_validation_settings.py、deploy/mysql/、deployment-guide.md | ST-13 | 部分缓解；EV-31生产备份SHA256/gzip、隔离恢复及快照校验通过，EV-34首次自动备份通过，EV-29模拟回滚；无旧正式release，未执行生产跨版本回滚或恢复后真实复服安全检查，3×1 中（暂定） |

T-21 已由 M1 决策 D106/D107/D110 与旧登记表分配，补入报告正文。恢复威胁具有独立的整库时间倒退和安全复服条件，与 T-16 的静态泄密、生产权限不同。M4 未另分配新编号。

### 4.1 SEC-REQ / MU 追溯矩阵

| SEC-REQ | SRS MU | 威胁 | 对策摘要 / 验证 |
|---|---|---|---|
| 01 | MU-01 | T-01 | 密码策略、哈希；ST-01 |
| 02 | MU-01 | T-01/17 | 失败行锁及限流；ST-01/14 |
| 03 | MU-02 | T-02 | ID、Session 有效及锁内重验；ST-02/CT-19 |
| 04 | MU-03 | T-02/03/05/08/21 | 当前权限及撤销联动；ST-02/03、CT-14/19/24/27 |
| 05 | MU-03 | T-03/13 | 查询与对象范围；ST-03/11 |
| 06 | MU-04 | T-04/20 | 账号、角色及治理保护；ST-04/17 |
| 07 | MU-04 | T-05 | 交叉审批与正式负责人计数；ST-05 |
| 08 | MU-05 | T-06/08 | 当前资格、完整时段及锁后时间；ST-06、CT-20/23 |
| 09 | MU-06 | T-07/19 | 时段唯一和互斥；CT-01/02/10、ST-16 |
| 10 | MU-06 | T-07/08/15/21 | 实际停止、唯一占用及不复活；CT-03/04/25/26 |
| 11 | MU-06 | T-06/08 | 请假联动；CT-07/21、ST-06 |
| 12 | MU-07 | T-09 | ORM 与筛选；ST-07 |
| 13 | MU-08 | T-10 | 输入及输出安全；ST-08 |
| 14 | MU-09 | T-11 | CSRF 与方法约束；ST-09 |
| 15 | MU-03 | T-03/13 | 私人信息白名单与历史；ST-03/11、CT-27 |
| 16 | MU-10 | T-16 | 凭证隔离；ST-13 |
| 17 | MU-11 | T-12/13/16/18/21 | 可信审计及保护；ST-10/11/13/15 |
| 18 | MU-11 | T-12/13 | 日志只追加和范围查询；ST-10/11 |
| 19 | MU-02 | T-02 | 修改密码撤会话；ST-02/CT-19 |
| 20 | MU-04 | T-04/05/11 | 白名单、状态与审批；ST-04/05/09 |
| 21 | MU-11 | T-08/14/19/21 | 事务与事实一致；CT-12/13/21/28、ST-12/16 |
| 22 | MU-10 | T-16/17/19/21 | HTTPS、最小权限、备份恢复；ST-13/14/16 |
| 23 | MU-12 | T-15/18 | 故障、停约及恢复；CT-05/25/26、ST-15 |
| 24 | MU-11 | T-13/14 | 必要通知和提醒去重及重验；ST-12、CT-13 |

24/24 均建立威胁及安全对策关联；SRS 的主 MU 对应保持原定义。附加关联体现风险交叉影响。STRIDE 六类均覆盖，评级及测试缺口不因映射完整而自动关闭。

## 5 验证索引

保留 ST-01～17、CT-01～28 原语义。以下以 `文件::类.方法` 标明真实测试定义（同一文件的后续方法可省写文件）。直对应指测试的输入和断言覆盖所述性质；部分对应指只覆盖约束、顺序或相邻场景。H 为历史证据来源，仅对记录中的测试批次负责；未标 H 的方法静态确认存在，需核实实际运行记录。标注 MySQL 的方法使用真实数据库测试类，涉及多连接的场景须核实 InnoDB、事务隔离和连接独立性。

### 5.1 历史执行证据定位

| 证据 | PROGRESS 记录与环境 | 实际记录及边界 |
|---|---|---|
| H1 | 2026-12-12 B 的 AUTH 事务适配及 Cookie 决议，Windows、独立 MySQL 8.0.46/InnoDB | 离线205/205、accounts.test_authentication_mysql 14/14；复跑分别1.597秒、14.614秒；提交阶段部分故障为驱动注入。 |
| H2 | 2026-12-21 #81/#82/#83 主线集成，Windows、独立 MySQL 8.0.46 | 离线210/210、真实 MySQL 130/130（含简介、ORG、账户页面、代理 IP、审计等），0失败/错误/跳过；未含 #84 后全量。 |
| H3 | 2026-12-21 PR #84 周视图入口与数据库迁移复验 | 109/109（23.976秒），独立 MySQL；week、recommendations、merge_prefill、m2_pages、leave、discovery、lab_description 模块；旧结构迁移及真实 HTTP 重新预约走查。 |
| H4 | M2.C13 真实 workflow 定向回归，2026-12-15；M4 §09，2026-12-20 | C13 定向18/18、合成 NOTICE 回归201/201；后续 M4 故障首报/确认、停用、独立审计、事务回执、使用与集成157/157（29.002秒）。均为独立 MySQL；M4 §09 记录的隔离级别为 REPEATABLE-READ，生产预期 READ COMMITTED 仍需同基线复测。 |
| H5 | 2026-12-20 负责人流程走查整改（基于 #80 的 37d6597） | 独立 MySQL 全量1588/1588（150.892秒），负责人故障/请假/设备策略/通知4条流程浏览器24项断言通过；旧结构迁移保留未知。覆盖当时工作树，不能推出后来新增的方法已执行。 |
| H6 | 2026-12-21 A-3 平台治理指标与筛选列表（#85 合并前） | 离线44/44、A 报告 MySQL common.test_workbench_mysql 与 org.test_governance_mysql 36/36（29.344秒），网页人工验收；SQLite 只读聚合验证不证明行锁。 |
| H7 | 2026-12-20 M4 §06 主动提醒（#75） | 独立 MySQL 132/132（10.957秒），含 proactive_reminders、reminder_contract、notifications、due_events 等；双连接去重、等锁取消/过期、回滚重试，0失败/错误/跳过；未实际云端调度。 |
| H8 | 2026-12-21 PR #82 主线集成复验 | 部署配置28/28（10.823秒），Git Bash 脚本语法和本地模拟通过；Windows 跳过 Linux 权限位断言；真实部署、HTTPS、备份恢复、回滚待执行。 |
| H9 | 2026-12-21 M4.A01 验收数据初始化 | common.test_acceptance_seed 与 common.test_acceptance_seed_mysql 4/4（15.703秒），隔离 MySQL；另实测生产 settings 默认拒绝、明确 cloud-demo 授权后独立 DML 账号成功及重复无新增；未连接真实云主机。 |
| H10 | 2026-12-16 M3.B04 最终定向整改 / 12-18 归档 | audit.test_query_pages_mysql 独立 MySQL 9/9（26.495秒），游标篡改、跨范围、授权及非法数字过滤；90天保留策略未在该批实现。 |
| H11 | 2026-12-17 B03 同步正式 main | qualification_regrant workflow、页面及服务21/21（17.672秒），撤销/缩短、审计及通知回滚、实际占用保留。 |

完整历史命令与基线差异见 [PROGRESS.md](PROGRESS.md)，上述编号为本报告证据定位。正式发布 SHA 的 Ubuntu 全量1637/1637、38项迁移及SQLI-01～04和Windows偶发项ok见 EV-23；历史 macOS/Windows 数据仍属01875bb。

### 5.2 安全测试 ST

| ST | 原验证场景 | 实际测试文件、类及方法 | 静态匹配及待验证 |
|---|---|---|---|
| ST-01 | 弱密码、锁定、枚举 | accounts/test_inputs.py::PasswordPolicyTests.test_rejects_values_outside_length_bounds；accounts/tests.py::UserModelTests.test_password_uses_django_hashing；accounts/test_authentication.py::LoginPolicyTests.test_fifth_failure_locks_without_extending_and_expiry_restarts_count，AuthenticationEndpointTests.test_login_endpoints_use_fixed_account_types_and_same_error；accounts/test_authentication_mysql.py::AuthenticationMySQLTests.test_parallel_failed_logins_do_not_lose_a_failure_count | 直对应，H1/H2；统一错误有证据，枚举响应时延侧信道及真实限流待测 |
| ST-02 | ID轮换、注销、超时、旧版本 | accounts/test_authentication_mysql.py::AuthenticationMySQLTests.test_login_rotates_persisted_key_and_audits_each_success、test_log_out_only_deletes_current_session_and_refresh_cannot_recreate_it、test_changed_password_invalidates_both_sessions、test_expired_session_cannot_be_refreshed；accounts/test_authentication.py::SessionPolicyTests.test_idle_boundary_is_half_open | 直对应，H1；锁内等待见CT-19 |
| ST-03 | 对象级 IDOR | qualification/test_pages_mysql.py::QualificationPagesMySQLTests.test_applicant_isolation_and_cross_lab_returns_404；org/test_lab_description_mysql.py::LabDescriptionMySQLTests.test_role_and_cross_lab_denials；reservation/test_week_pages_mysql.py::ReservationWeekPagesMySQLTests.test_conflict_recommendation_prefills_create_and_invalid_or_foreign_params_are_rejected；usage/test_start_pages_mysql.py::StartUsagePagesMySQLTests.test_cross_lab_start_url_cannot_report_through_a_foreign_reservation | 直对应，H2/H3/H4 覆盖后3个模块；全对象组合待冻结回归 |
| ST-04 | mass assignment、入口隔离 | accounts/test_inputs.py::BusinessRegistrationFormTests.test_excludes_client_supplied_privileged_fields；accounts/test_authentication_mysql.py::AuthenticationMySQLTests.test_platform_account_uses_separate_entry_without_django_admin_privileges；org/test_lab_description_mysql.py::LabDescriptionMySQLTests.test_input_validation_and_whitelist；reservation/test_m2_pages_mysql.py::ReservationUsagePagesMySQLTests.test_reservation_and_usage_posts_reject_unknown_fields | 直对应，H1/H2/H3 |
| ST-05 | 自批、正式计数 | org/test_approvals_mysql.py::ApprovalMySQLTests.test_disabled_second_leader_prevents_exception_and_cannot_review、test_abnormal_admin_leadership_grants_no_authority_and_blocks_exception；common/test_workbench_mysql.py::WorkbenchMySQLTests.test_governance_filter_matches_platform_counts_and_permissions；workflows/test_reservation_m2_mysql.py::ReservationM2Tests.test_sole_leader_can_submit_new_manual_booking_but_cannot_review_own_pending | 直对应，治理列表 H6；审批实库历史见 PROGRESS M2 ORG 与 C13，冻结回归待做 |
| ST-06 | 资格、请假、时间 | reservation/test_week_pages_mysql.py::ReservationWeekPagesMySQLTests.test_submission_rechecks_qualification_leave_fault_and_open_changes；workflows/test_reservation_c13_approval_mysql.py::ReservationC13FollowupTests.test_real_submission_requires_qualification_through_the_complete_window；usage/test_usage_lifecycle_mysql.py::UsageLifecycleMySQLTests.test_start_uses_full_qualification_and_only_remaining_approved_leave | 直对应，H3/H4，开始锁后跨截止见CT-20 |
| ST-07 | SQL 注入 | audit/test_query_pages_mysql.py::AuditQueryPageMySQLTests.test_invalid_numeric_filters_return_400_and_username_search_is_preserved、test_cursor_validation_prevents_tampering_filter_swap_or_scope_bypass；equipment/test_discovery_mysql.py::EquipmentDiscoveryMySQLTests.test_search_filter_and_archived_detail、test_search_treats_sql_special_characters_as_literal_text_within_lab、test_search_passes_quoted_term_to_mysql_as_a_bound_parameter、test_sqli_03_special_search_intersects_all_equipment_filters、test_sqli_04_cross_lab_direct_list_access_denied_with_matching_search | 设备搜索直接验证，#88四项（SQLI-01～04）在冻结版Ubuntu均为ok（EV-23）；EV-27/28云端搜索行为亦通过；UC-13/MU-07/SEC-REQ-12/T-09，SDD §4.1.2/5.3，其他搜索入口仍仅有原过滤与静态证据（H10/H3） |
| ST-08 | XSS | notice/test_announcement_pages.py::AnnouncementPageTests.test_global_render_escapes_text_and_uses_protected_forms；org/test_lab_description_mysql.py::LabDescriptionMySQLTests.test_edit_display_save_cancel_and_audit；common/test_safety_results.py::SafetyResultTests.test_committed_facts_are_escaped_and_have_no_resubmit_form；leave/test_workflows_mysql.py::LeaveWorkflowTests.test_pages_csrf_strict_fields_escaped_reason_and_target_revocation | 直对应，H2/H3/H4（H2 简介浏览器脚本文字安全显示）；扩展到新动态 DOM |
| ST-09 | CSRF、GET、跳转 | accounts/test_authentication.py::AuthenticationEndpointTests.test_post_requires_csrf_and_logout_get_is_disallowed、test_platform_logout_redirects_to_platform_login；notice/test_announcement_pages.py::AnnouncementPageTests.test_manual_post_routes_reject_get_head_and_missing_csrf；org/test_lab_description_mysql.py::LabDescriptionMySQLTests.test_unauthenticated_and_csrf；reservation/test_week_pages_mysql.py::ReservationWeekPagesMySQLTests.test_conflict_recommendation_prefills_create_and_invalid_or_foreign_params_are_rejected | CSRF/方法直对应，H1/H2/H3；固定跳转及参数测试存在，恶意外部跳转载荷和部署同源需专项复验 |
| ST-10 | 审计只读 | audit/test_query_pages_mysql.py::AuditQueryPageMySQLTests.test_platform_admin_sees_all_scopes_and_records_query_access、test_lab_leader_is_scoped_to_current_lab、test_denied_queries_return_expected_status_and_record_one_safe_denial；workflows/test_org_mysql.py::OrgWorkflowMySQLTests.test_duplicate_approval_preserves_first_success_and_records_verified_denial | 部分对应，H10/H2；应用 URL 无改删导出端点且重复操作不改旧记录；直接对假设改删路径的专项断言及90天保留无专项执行记录 |
| ST-11 | 隐私白名单 | notice/test_inbox_selectors_mysql.py::InboxMySQLTests.test_platform_role_never_grants_foreign_content；reservation/test_week_pages_mysql.py::ReservationWeekPagesMySQLTests.test_week_matches_real_reservations_boundaries_and_keeps_booker_private；leave/test_workflows_mysql.py::LeaveWorkflowTests.test_approval_receipt_and_owner_history_show_only_actual_cancelled_bookings；audit/test_query_pages_mysql.py::AuditQueryPageMySQLTests.test_filters_cursor_pagination_and_safe_output | 直对应，H3/H10；完整数据投影与快照组合缺少专项执行证据 |
| ST-12 | 通知去重、回滚 | notice/test_notifications_mysql.py::NotificationMySQLConstraintsTests.test_unique_constraint_rejects_concurrent_insert_on_second_connection；workflows/test_reservation_c13_mysql.py::ReservationC13AuditTests.test_failed_required_notice_rolls_back_actual_approval_slots_and_success_audit；workflows/test_proactive_reminders_mysql.py::ProactiveReminderMySQLTests.test_two_worker_connections_send_only_one_notification、test_failure_after_inbox_insert_rolls_back_and_next_run_sends_once；common/test_safety_results.py::SafetyResultTests.test_only_confirmed_outcomes_get_a_definitive_heading | 直对应，H4/H7；故障和提交未知见CT-12/28 |
| ST-13 | 部署基线、密钥、恢复 | deploy/tests/test_deployment_config.py::ProductionSettingsTests.test_rejects_any_enabled_debug_value、test_rejects_weak_or_placeholder_secret、test_restore_validation_settings_are_isolated；DeploymentTemplateTests.test_mysql_templates_follow_least_privilege、test_systemd_services_are_non_root_hardened_and_use_real_commands；deploy/tests/test_deployment_scripts.sh；accounts/test_proxy_ip_mysql.py::TrustedProxyAuditSourceIpTests.test_untrusted_peer_cannot_spoof_audit_source_ip；common/test_acceptance_seed.py::AcceptanceSeedGuardTests.test_default_production_rejected_before_connection | 模板/代理应用测试及脚本模拟，H2/H8/H9；EV-25/26/29/31云端权限、实际配置和隔离恢复已验证；EV-33/34正式HSTS及自动备份通过，生产跨版本回滚未执行 |
| ST-14 | 登录限流 | deploy/tests/test_deployment_config.py::DeploymentTemplateTests.test_nginx_has_isolated_server_security_headers_and_login_limits；accounts/test_authentication.py::LoginPolicyTests.test_fifth_failure_locks_without_extending_and_expiry_restarts_count | 部分对应，H1/H8；真实 Nginx HTTP 429、共享 IP、分布式源与资源压测待执行 |
| ST-15 | 误报处理 | workflows/test_fault_lifecycle_mysql.py::FaultDecisionTests.test_dismissal_preserves_bookings_and_notifies_exact_subjects、test_dismissal_separate_reopening_and_replay；fault/test_repair_lifecycle_mysql.py::FaultRepairLifecycleMySQLTests.test_reopening_after_dismissal_creates_only_a_separate_recovery | 直对应，H4；对虚假物理报告仅人工治理 |
| ST-16 | 锁超时、批次 | accounts/test_authentication_mysql.py::AuthenticationMySQLTests.test_logout_contends_on_same_user_lock_as_business_write；common/test_transactions_mysql.py::BusinessTransactionMySQLTests.test_concurrent_transaction_waits_for_global_lock；common/test_due_events_mysql.py::DueLeaveCommandMySQLTests.test_page_limit_leaves_remaining_candidates_for_a_later_run、test_all_work_types_have_separate_bounds_and_preserve_actual_occupation；workflows/test_proactive_reminders_mysql.py::ProactiveReminderMySQLTests.test_candidate_cancelled_while_waiting_for_business_lock_is_not_sent | 部分对应，H1/H4/H7；测试设置会话锁等待超时，生产实际值和高负载队列延迟待实测 |
| ST-17 | 最后管理员保护 | workflows/test_account_disable_mysql.py::AccountDisableWorkflowMySQLTests.test_permission_self_last_admin_and_repeated_transitions_are_denied；accounts/test_account_pages_mysql.py::AccountManagementPageMySQLTests.test_self_disable_denied_and_no_success_audit | 顺序/页面直对应，H4；两个管理员同时互相禁用及真实恢复演练未定位直接测试 |

### 5.3 并发与一致性测试 CT

| CT | 原验证场景及预期 | 实际文件::类.方法 | 匹配与待补 |
|---|---|---|---|
| CT-01 | 两个自动预约并发，同设备同一时段仅一个批准 | workflows/test_reservation_c13_parallel_mysql.py::ConcurrentAuditedReservationTests.test_conflicting_real_sessions_only_commit_one_booking_and_one_audit | 直对应，多连接，H4 |
| CT-02 | 两个待审并发批准重叠时段仅一个批准 | workflows/test_reservation_c13_approval_mysql.py::ReservationC13FollowupTests.test_two_real_leader_sessions_compete_for_one_manual_approval；reservation/test_reservation_mysql.py::ReservationMySQLTests.test_same_equipment_slot_is_unique_against_a_waiting_second_connection | 部分，H4 同一待审单竞争及唯一约束；不同待审单同一时段双审批场景待补 |
| CT-03 | 同预约重复开始仅一条实际使用 | usage/test_usage_lifecycle_mysql.py::UsageLifecycleMySQLTests.test_start_window_is_half_open_and_single_use；usage/test_usage_mysql.py::UsageMySQLTests.test_reservation_and_both_marker_relations_are_unique | 部分，顺序重复与关系唯一；两个会话并发开始同一预约待补 |
| CT-04 | 不同预约并发开始同设备仅一个实际占用 | usage/test_usage_mysql.py::UsageMySQLTests.test_same_equipment_occupation_is_unique_across_connections；usage/test_usage_lifecycle_mysql.py::UsageLifecycleMySQLTests.test_prior_use_blocks_next_start_even_after_its_reservation_ends | 多连接约束及顺序使用，完整双业务 workflow 竞争待补 |
| CT-05 | 两个合法首次故障上报仅一开放事件 | fault/test_report_fault_mysql.py::FaultReportServiceMySQLTests.test_two_connections_report_the_same_open_event；workflows/test_fault_mysql.py::FirstFaultWorkflowMySQLTests.test_first_report_closes_booking_and_repeat_preserves_all_first_writes | 多连接首报及正式 workflow 去重，H4 其中 workflow；完整两入口首报必要通知/审计并发后果待组合复验 |
| CT-06 | 撤资格 vs 预约；无非法授权 | workflows/test_qualification_regrant_mysql.py::QualificationRegrantWorkflowTests.test_revoke_workflow_cancels_unstarted_reservations_and_writes_audit；reservation/test_week_pages_mysql.py::ReservationWeekPagesMySQLTests.test_submission_rechecks_qualification_leave_fault_and_open_changes | 部分，H3/H11；双连接撤销与提交/审批交错待补 |
| CT-07 | 请假批准 vs 开始；不得形成非法授权 | leave/test_workflows_mysql.py::LeaveWorkflowTests.test_usage_denial_commits_independent_expiries_only、test_approval_rechecks_leave_overlap_and_exact_recipient_set；workflows/test_reservation_m2_mysql.py::ReservationM2Tests.test_leave_and_current_qualification_block_reservation_allocation | 部分，H3；使用冲突及请假限制已有，双连接批准与开始竞态待补 |
| CT-08 | 禁用 vs 预约；不出现非法授权 | workflows/test_account_disable_mysql.py::AccountDisableWorkflowMySQLTests.test_cross_lab_disable_cancels_target_bookings_only_and_restore_keeps_history；workflows/test_c13_session_qualification_mysql.py::C13SessionQualificationMySQLTests.test_session_version_revoked_while_reservation_waits_for_user_lock | 部分，H4；禁用取消与等锁版本撤销已测，禁用完整 workflow vs 预约待补 |
| CT-09 | 重复审批，终态唯一 | workflows/test_reservation_c13_approval_mysql.py::ReservationC13FollowupTests.test_two_real_leader_sessions_compete_for_one_manual_approval；leave/test_workflows_mysql.py::LeaveWorkflowTests.test_two_connections_cannot_approve_twice；workflows/test_qualification_mysql.py::QualificationWorkflowTests.test_duplicate_approval_on_two_connections_produces_one_grant | 直对应，多连接，H3/H4 含前两者 |
| CT-10 | 提前结束 vs 再预约，当前有效时段不重叠 | reservation/test_slot_services_mysql.py::ReservationSlotServiceMySQLTests.test_completion_releases_only_whole_slots_after_the_actual_stop；reservation/test_reservation_mysql.py::ReservationMySQLTests.test_same_equipment_slot_is_unique_against_a_waiting_second_connection | 部分，释放边界与唯一性已覆盖；并发两业务入口待补 |
| CT-11 | 过时策略申请，严格版本拒绝 | equipment/test_policy_changes_mysql.py::PolicyChangeTests.test_stale_version_invalidates_request_and_sole_leader_direct_change；workflows/test_equipment_policy_mysql.py::EquipmentPolicyWorkflowTests.test_stale_policy_approval_by_leader_invalidates_request_and_writes_leader_audit | 直对应过时状态；版本交错及历史单全覆盖待冻结复验 |
| CT-12 | 成功审计失败回滚；必要通知同事务 | workflows/test_reservation_c13_mysql.py::ReservationC13AuditTests.test_failed_real_audit_insert_rolls_back_auto_reservation_and_allocated_slots、test_failed_required_notice_rolls_back_actual_approval_slots_and_success_audit；workflows/test_c_operation_audit_mysql.py::CIndependentAuditTests.test_unknown_commit_keeps_the_real_success_audit_without_replay_or_failed_audit、test_post_commit_exception_is_not_a_failed_business_operation；workflows/test_fault_mysql.py::FirstFaultWorkflowMySQLTests.test_failure_of_required_notice_rolls_back_entire_report | 直对应，H4；提交未知为注入，真实网络断线与现场处置无实际执行记录 |
| CT-13 | 重复到期处理无重复事件 | workflows/test_usage_overdue_mysql.py::UsageOverdueMySQLTests.test_two_worker_connections_write_one_event；common/test_due_events_mysql.py::DueLeaveCommandMySQLTests.test_pages_group_actual_labs_and_deliver_each_change_once；workflows/test_proactive_reminders_mysql.py::ProactiveReminderMySQLTests.test_command_without_requests_delivers_pages_once_and_preserves_read_receipts | 直对应，H7 含后两者；提醒是独立增量验证 |
| CT-14 | 退出 vs 预约，失权无非法预约 | org/test_governance_mysql.py::GovernanceMySQLTests.test_workflow_exit_invalidates_only_this_membership_and_uses_one_time、test_waiting_removal_rechecks_actor_role_and_account；workflows/test_c13_session_qualification_mysql.py::C13SessionQualificationMySQLTests.test_session_version_revoked_while_reservation_waits_for_user_lock | 部分，H2/H4/H6；真正退出请求与预约提交双连接顺序待补 |
| CT-15 | 解散 vs 开始，保护实际占用 | org/test_governance_mysql.py::GovernanceMySQLTests.test_archive_scope_time_occupation_and_no_partial_dissolution；usage/test_usage_lifecycle_mysql.py::UsageLifecycleMySQLTests.test_prior_use_blocks_next_start_even_after_its_reservation_ends | 部分，H2/H6 涵盖解散门禁；双连接解散 vs 开始待补 |
| CT-16 | ADMIN 申请加入拒绝 | org/test_lab_join_services_mysql.py::LabJoinServiceMySQLTests.test_admin_disabled_and_missing_accounts_cannot_submit、test_persisted_admin_applicant_cannot_be_approved | 直对应真实 MySQL；静态定位 |
| CT-17 | 注册伪造 ADMIN 不升权 | accounts/test_inputs.py::BusinessRegistrationFormTests.test_excludes_client_supplied_privileged_fields；accounts/tests.py::UserModelTests.test_new_user_has_business_defaults | 直对应表单/模型，H1/H2；注册页面完整篡改断言待冻结复验 |
| CT-18 | 登录 vs 禁用，失效会话不能新授权 | accounts/test_authentication_mysql.py::AuthenticationMySQLTests.test_locked_recheck_does_not_use_cached_identity；workflows/test_account_disable_mysql.py::AccountDisableWorkflowMySQLTests.test_disable_revokes_old_session_and_restore_does_not_revive_it、test_waiting_admin_session_is_revoked_after_concurrent_disable_commits | 部分，H1/H4；两个事务登录与禁用交错待补 |
| CT-19 | 注销 vs 等锁写入，撤销后拒绝 | workflows/test_org_revocation_mysql.py::OrgRevocationTests.test_c01_logout_commits_before_waiting_join_approval、test_c02_join_approval_commits_before_waiting_logout、test_c05_password_change_revokes_waiting_session；accounts/test_authentication_mysql.py::AuthenticationMySQLTests.test_logout_contends_on_same_user_lock_as_business_write | 直对应多连接，H1 含 AUTH 方法；ORG 记录见 PROGRESS 撤权专项 |
| CT-20 | 等锁后越过宽限，拒绝开始 | usage/test_usage_lifecycle_mysql.py::UsageLifecycleMySQLTests.test_start_window_is_half_open_and_single_use；usage/test_start_pages_mysql.py::StartUsagePagesMySQLTests.test_at_start_deadline_get_is_read_only_and_direct_post_rechecks；workflows/test_org_revocation_mysql.py::OrgRevocationTests.test_c04_idle_deadline_while_waiting_for_request_lock | 部分，H4 开始截止页面；开始请求在等待锁期间越过15分钟宽限的双连接测试待补 |
| CT-21 | 独立到期不随用户业务拒绝回滚 | workflows/test_c_independent_audit_contract_mysql.py::CRealIndependentAuditContractTests.test_expiry_is_committed_before_real_independent_approval_denial；workflows/test_c_expiry_receipts_mysql.py::ExpiryReceiptMySQLTests.test_real_receipts_commit_expiry_before_user_savepoint_refusal；leave/test_workflows_mysql.py::LeaveWorkflowTests.test_approval_crosses_start_during_independent_expiry | 直对应，H3/H4；锁等待跨预约开始的具体审批路径再核对 |
| CT-22 | ACTIVE marker NULL 非法组合真 MySQL 拒绝 | org/test_models_mysql.py::OrgModelMySQLTests.test_invalid_status_marker_pairs_are_rejected_by_mysql；qualification/test_mysql.py::QualificationMySQLTests.test_database_checks_status_marker_and_grant_period | 直对应数据库 CHECK，H7 含资格测试；实际库迁移后重验 |
| CT-23 | 缩短资格只取消不再覆盖的预约 | workflows/test_qualification_regrant_mysql.py::QualificationRegrantWorkflowTests.test_shortening_cancels_only_bookings_without_full_coverage、test_revoke_marks_actual_usage_anomaly_and_preserves_occupation | 直对应，H11 |
| CT-24 | 失权后重任不能审批旧策略 | org/test_governance_mysql.py::GovernanceMySQLTests.test_five_policy_kinds_follow_demotion_reappointment_and_dissolution；equipment/test_authority_invalidation_mysql.py::EquipmentAuthorityInvalidationTests.test_demotion_requires_matching_real_audit_and_never_restores | 直对应，H2/H6 含前者 |
| CT-25 | 开始发现故障，报告保留且不开始 | fault/test_first_report_results_mysql.py::FirstReportResultsMySQLTests.test_before_use_report_keeps_approved_booking_without_starting；usage/test_usage_lifecycle_mysql.py::UsageLifecycleMySQLTests.test_start_fault_can_report_even_when_a_previous_users_occupation_is_overdue；usage/test_start_pages_mysql.py::StartUsagePagesMySQLTests.test_start_form_preserves_fault_reporting_when_qualification_is_missing | 直对应，H4 含首报结果和开始页面 |
| CT-26 | 维修完成但仍占用，不开放预约 | fault/test_repair_lifecycle_mysql.py::FaultRepairLifecycleMySQLTests.test_confirmed_safe_stop_is_required_to_reopen_after_repair；equipment/test_fault_lifecycle_mysql.py::EquipmentFaultLifecycleMySQLTests.test_repair_keeps_active_usage_and_does_not_revive_reservation_or_authorization | 直对应，H4 含第一项；保留实际确认 |
| CT-27 | 退出后历史不能泄露当前对象 | leave/test_services_mysql.py::LeaveWrites.test_history_across_exit_without_leaking_other_applications；notice/test_notification_pages_mysql.py::NotificationPagesMySQLTests.test_join_targets_then_loss_of_authority；leave/test_workflows_mysql.py::LeaveWorkflowTests.test_rejoin_between_page_scope_and_rebooking_read_cannot_expose_a_live_link；reservation/test_m2_pages_mysql.py::ReservationUsagePagesMySQLTests.test_scope_and_escaping_and_historical_projection | 直对应，H3 含后两者；各模块历史组合待复验 |
| CT-28 | Session 持久化失败不虚报登录成功 | accounts/test_authentication.py::AuthenticationEndpointTests.test_unknown_commit_does_not_send_session_cookie、test_post_commit_error_reports_confirmed_commit；accounts/test_authentication_mysql.py::AuthenticationMySQLTests.test_success_audit_failure_rolls_back_session_rotation_and_counter_reset、test_failed_login_count_commits_when_failure_audit_cannot_be_written | 直对应，H1，提交故障注入与实库回滚分开 |

全部45个 ST/CT 编号均有关联的实际测试定义，但场景覆盖程度不同。没有定位到完整直接断言的项目集中在 ST-07 其他查询入口专项、ST-09 外部跳转、ST-10 应用改删接口与留存、ST-13/14/16 目标环境验收、ST-17 最后管理员并发，以及 CT-02/03/04/05/06/07/08/10/14/15/18/20 的完整并发组合。CT-21 现有独立到期和锁后时间证据仍需按原预约审批跨截止场景复核。上述部分对应不计作完整验证。历史进度提及的更早 T/CT 或 C01～C06 编号只按对应测试语义核对，不重分配本报告 CT 编号。

### 5.4 定向回归场景

| 关联验证 | 条件与预期 |
|---|---|
| CT-21 | 审批请求在预约开始前到达，等锁期间到期。审批拒绝，外层保留 EXPIRED、到期通知与 SYSTEM 审计，事务结束后记录拒绝。 |
| ST-03、CT-14 | 等锁期间失去成员权限，Session 仍有效。拒绝日志使用真实账号、基础角色和 PLATFORM，无该实验室到期写入。 |
| ST-02、CT-19/20 | 同请求 Session 被注销或锁后达到30分钟截止；拒绝，无旧成员身份、凭据或未核实目标，注销失效时匿名审计。 |
| CT-12、ST-12 | 必要通知写失败且回滚确认，无部分业务、成功审计或通知；后续合法任务可处理到期。 |
| CT-12、CT-28 | COMMIT 已执行但应用丢回执，丢弃连接，无自动重放或虚构失败；无法核实时 503 / COMMIT_OUTCOME_UNKNOWN。登录未知时无新 Cookie，不重加失败计数。 |
| CT-05、CT-25 | 两个合法报告仅一次首次停约及通知/审计；故障重复保留原记录，异常独立去重，实际占用保留，确认前不批量取消。 |

## 6 M4 增量威胁分析

| 变更与数据流 | 类型及威胁关联 | 基线安全机制与新增核查 |
|---|---|---|
| 工作台聚合 F2/3、F6–11、F13/14、F17–22 | 新查询攻击面，扩展 T-03/T-13 | common/workbench.py 的 business_home/platform_home，选定当地有效成员后读个人信息；负责人额外 require_lab_leader，平台 require_platform_admin。统计及链接保持同范围，特别核查计数/详情一致与查询量。WorkbenchMySQLTests.test_local_announcements_and_immediate_loss_of_management、test_grants_notifications_and_archived_scope（H6）。 |
| 有效负责人列表及计数 F6/F17/F37–38/F62–63 | 扩展 T-05/T-03，现有治理边界 | PR #85 的 org/selectors.py active_labs_with_leader_counts 复用 _effective_lab_leaders，active_lab_counts 共享子查询，治理列表筛选用同一注解；正式人数仍含被禁用/异常 ADMIN ACTIVE LEADER 记录，临时登录锁不影响有效数。治理列表筛选与权限代表测试为 test_governance_filter_matches_platform_counts_and_permissions（H6）；计数到审批间变化的专项执行证据不足。 |
| 实验室简介 F25/F27–28/F37–38/F62–63/F82 | 新可写字段入口，扩展 T-04/T-10/T-11/T-14 | org/services.py edit_lab_description 与 workflows/org.py 仅写 description，当前 LAB/LEADER、ACTIVE 实验室锁内复核，拒绝 NUL/超长；模板转义，实际修改才写字段名审计，原值幂等。LabDescriptionMySQLTests.test_workflow_revalidates_after_global_lock_wait、test_idempotent_save_updates_only_actual_changes（H2）。 |
| 设备发现、周视图、推荐及预填 F7/8/F18/19/F27 | 新查询/参数入口，扩展 T-03/T-06/T-07/T-09/T-13 | equipment/selectors.py、reservation/weekly.py 仅投影时段格，无无权预约人；查询错误显示不可确认，recommendations.py 同类、同 lab、资格、请假及冲突过滤，开始受阻推荐要求实际空闲，prefill.py 严格解析。最终正常 POST 在 workflows/reservation.py、reservation/services.py 再授权并分配；test_continuous_slot_form_fills_interval_and_rejects_tampering、test_page_available_then_concurrent_submission_is_rejected_by_server（H3）。 |
| 请假取消历史 F9/F20/F43–44/F52/F68–69 | 新历史数据面，扩展 T-03/T-13/T-14 | LeaveReservationCancellation 的 reservation OneToOne 主键、审批原子记录实际取消数量；leave/selectors.py approval_impact 和 cancelling_leave_id 受当前/本人历史范围限制，NULL 不代表0；重新预约仍走周视图及正常提交。LeaveWorkflowTests.test_approval_receipt_and_owner_history_show_only_actual_cancelled_bookings、test_backfill_requires_matching_success_audits_and_ignores_unverified_legacy_approvals（H3）。 |
| 策略对比快照 F7/F18/F39–40/F64–65 | 新历史数据面，扩展 T-05/T-13 | equipment/policy.py _make_request 固定提交原值与变更，selectors.py 限定可见字段，旧快照 NULL 保留未知；review_policy_change 对当前版本与资格重新校验。PolicyPagesMySQLTests.test_scoped_approval_choice_and_comparison_survive_changes_and_legacy_rows（H5 的同类流程证据，当前方法静态定位）。 |
| 故障恢复 F41–42/F53–54/F66–67/F84 | 新历史记录及安全反馈，扩展 T-15/T-14 | workflows/fault_lifecycle.py apply_fault_decision、equipment/services.py reopen_equipment_booking 在当前权限和设备状态下验证实际无占用；FaultBookingRecovery 唯一，既往记录与当前开放状态分离。FaultRepairLifecycleMySQLTests.test_confirmed_safe_stop_is_required_to_reopen_after_repair、test_downstream_failure_rolls_back_recovery_revision_audit_and_device（H4）。 |
| 通知链接与摘要 F10/F21/F70–71/F79–80 | 扩展 T-03/T-13，原所有者边界 | notice/targets.py resolve_notification_target 核对接收者及当前业务权限，失权后隐藏当前链接，本人历史仅获准字段；链接缺失不能据此访问对象。NotificationPagesMySQLTests.test_equipment_submission_after_approval_and_result_after_loss_of_access、test_equipment_target_checks_applicant_scope_and_object（存在测试，H5 记录流程走查）。 |
| 主动提醒 F115–116/F38/F40/F42/F44/F79–80 | 新内部调度入口，扩展 T-13/T-14/T-19 | notice/reminder_sources.py 按有效成员、业务事实与期限筛选，资格(1,7]天或(0,1]天、预约(0,30]分钟、使用(0,15]分钟；workflows/reminders.py send_business_reminders / deliver_reminder 锁外分页，锁内重读资格与截止，SYSTEM 上下文、entity:id:1:purpose 和 recipient/event_key 唯一。没有新增公网命令入口或授权；未授权/过期/重复/竞争及任务积压见 ProactiveReminderMySQLTests.test_effective_member_qualification_and_leave_revalidated_before_sending、test_start_deadline_passed_while_waiting_for_recipient_lock_is_not_sent、test_two_worker_connections_send_only_one_notification（H7）。 |
| 安全操作结果 F27–30/F95/F114 | 扩展 T-14，原事务边界 | common/transactions.py observed_outer_transaction 与 common/safety_results.py render_safety_result；确认提交返回服务端事实，已确认回滚与 UNKNOWN 区分，未确认不得推断结果，提交后异常不生成失败审计；已写站内通知不推断已读。SafetyResultTests.test_unverified_failure_or_receipt_from_another_request_does_not_imply_rollback、CIndependentAuditTests.test_unknown_commit_keeps_the_real_success_audit_without_replay_or_failed_audit（H4）。 |
| 生产运行与备份 F4/F15/F90–113 | 部署信任面细化，扩展 T-16/T-17/T-19/T-21 | Nginx HTTPS/头清洗、Gunicorn 27.0.1 回环（--no-control-socket）、lab-safety systemd 服务、独立 release/venv/current、应用/迁移/备份/恢复库账号；HSTS 分阶段。#86 的独立Linux真实Nginx/Gunicorn/HTTPS回滚与模拟systemd分别见 EV-10，#86配置快照、SHA256备份绑定、显式reload和失败停损已实现。ECS正式发布权限、HTTPS、实际调度（零业务事件）、隔离恢复与配置快照已验证（EV-24～31）；EV-33/34正式HSTS及首次自动备份通过；真实生产回滚和非零事件缺证。 |
| 验收数据初始化 F4/F15/F96–97/F27–44 | 运维入口风险，扩展 T-04/T-16/T-20 | common/management/commands/seed_acceptance_data.py 显式 guard、回环、专用库账号和空库/完整已初始化事实检查，通过正常业务服务生成数据；默认生产拒绝、cloud-demo 明确授权；不得将演示账号作为正式运营权限。AcceptanceSeedGuardTests.test_cloud_requires_explicit_separate_authorization_and_identity、AcceptanceSeedMySQLTests.test_nonempty_database_is_refused（H9）。 |

M4 各项均能沿用现有攻击者、保护资产与缓解机制。新页面与内部提醒入口扩大输入、投影、历史及调度攻击面，已有授权和事务信任边界适用。没有新增独立编号；T-21 是 M1 已编号的恢复风险补记。F115/F116 的调用来源由内部调度及受控配置限定（S/E），状态、事件和回执完整性（T/R）归 T-14，收件人范围（I）归 T-13，任务竞争及积压（D）归 T-19。

## 7 剩余风险与验证边界

| 事项 | 尚需确认或验证 | 关联 |
|---|---|---|
| 真实身份与物理安全 | 自报现场状态、代结束理由、恶意误报、串通及账号共享具有软件无法证明的事实；故障首报必要通知失败使业务整体回滚，设备可能仍显示预约开放，须线下停止并联系负责人；UNKNOWN 时先核对当前状态 | T-01/05/15/18 |
| 当前权限与历史 | 冻结版全量通过；角色、对象及历史跳转的更多组合和实际课堂访问环境仍有验证边界 | T-02/03/04/05/06/13 |
| 一致性与事务 | 补齐第5节部分覆盖的双连接交错场景，使用真实 MySQL/InnoDB 与生产 READ COMMITTED，核对锁序、唯一约束、事务回滚、到期语义；实际通讯故障与注入结果区分 | T-07/08/14/15/19/20 |
| 输入和浏览器 | 其他查询入口SQL注入专项、外部跳转、DOM XSS、CSRF、缓存/响应与新旧会话组合 | T-09/10/11 |
| 审计与运行日志 | 90天保留、访问监控、日志轮转、运行账号权限与备份保护；当前应用追加约束无法防御高权限数据库写入。失败审计独立尽力写，整体 DB 不可用时可能缺失 | T-12/13/14/16 |
| 云端与可用性 | EV-24～31已核验实际HTTPS、监听、真实grants、服务和调度；EV-33/34已核验HSTS和首次自动备份；代理来源伪造专项、Nginx429与共享IP、锁等待、高负载与非零事件仍缺直接云端证据 | T-16/17/19 |
| 恢复与安全复服 | 隔离恢复和首次自动备份已验证（EV-31/34）；真实生产复服须确认备份来源、时间、校验与权限，暂停 Web/任务；清 Session，核对迁移、锁表、当前授权、设备、实际占用和审计缺口。恢复脚本只构建隔离库及初步完整性检查；正式复服须人工确认，防止旧状态复活 | T-21 |
| 版本与验收边界 | #86/#88 已纳入正式发布SHA，#87归档提交独立于发布版本。目标ECS首次正式部署、HTTPS黑盒及隔离恢复已完成，真实生产跨版本回滚未执行；具体人工业务验收见测试报告 | 全部 |
