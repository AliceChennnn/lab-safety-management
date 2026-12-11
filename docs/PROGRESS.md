# 项目进度与任务跟踪

更新于 2026-12-11。当前处于 M1。v1.2-MVP 为已冻结需求基线。PR #2 的 v1.3-MVP 候选与设计材料已合并至 `main`，仍待全组正式评审。

本文为内部工程进度记录。讨论确认表示组长已确认技术讨论方案。全组评审、正式文档和代码验收按各自证据记录，已整理的课程材料仍须按教师要求核对。

## 1. 里程碑（相对排期）

| 阶段 | 时间 | 验收目标 | 状态 |
| --- | --- | --- | --- |
| M1 | 第1–4天 | 需求、设计、接口、骨架及基础认证/成员关系 | 进行中 |
| M2 | 第5–10天 | 加入、资格、预约、开始/结束使用、通知审计闭环 | 未开始 |
| M3 | 第11–16天 | 完成10个 MVP 模块及安全联动，第16天功能冻结 | 未开始 |
| M4 | 第17–21天 | 回归、静态分析整改、部署检查、文档与汇报 | 未开始 |

以项目章程为准；正式提交日期及实际日历排期仍待确认。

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
| M1.11 | Git 仓库与项目骨架 | A/B/C | Django 骨架、公共前端模板和工程接入指南已完成。B 的自定义 `User` 及初始迁移已汇入 `feature/project-bootstrap`。骨架 PR 待评审合并。 |
| M1.12 | 公共基础实现与验收 | A/B/C | 公共锁、异常、事务、保存点、事务回执、上下文及账号行锁已实现。A 的 Windows 独立库首次迁移及真实 MySQL 基础测试已通过。 |
| M1.14 | 工程进度与验收证据收尾 | A/B/C | Windows 阶段验收结果已记录，待全组复核。 |

上述编号为组内任务管理编号；分工和验收范围以章程及全组决议为准。

## 3. 仓库状态

- [x] 创建 Private 仓库 `AliceChennnn/lab-safety-management`。
- [x] A 完成本地 Clone、仓库级代理配置。
- [x] 建立 `docs/requirements`，导入需求材料。
- [x] GitHub 连接器实际读取仓库成功。
- [x] PR #1 已合并至 main；合并提交 `ba5ca30`（A 提供的本地 Git 输出）。
- [x] PR #2 已合并至 `main`，合并提交 `4c67492`。
- [x] `feature/project-bootstrap` 已初始化 Django 工程，骨架提交 `c72d155`。
- [x] PR #4 已将 `accounts.User`、`AUTH_USER_MODEL` 及账号初始迁移汇入骨架分支，合并提交 `37955e6`。账号行锁随后在 `f4f93cf` 实现。
- [ ] 确认 B/C 已接受协作邀请。
- [ ] 确认需求的人工交叉评审情况（PR #1 查询时无正式 Review 记录）。
- [ ] 按教师规定核对课程交付材料并处理不符合要求的内容。
- [ ] 全组正式评审设计与需求变更，确认 v1.3-MVP 候选后再决定是否冻结。
- [ ] 完成 M1 骨架 PR 的人工评审与合并。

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
| 测试数据库 | `test_lab_safety_dev`，本次全量测试自动创建和销毁成功 |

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

- [ ] B/C 的操作系统、CPU 架构、Python、MySQL 与编译依赖兼容性检查。
- [ ] 验证 macOS 上 Python 3.13.x、项目依赖安装和导入、独立库连接及基础测试。
- [ ] 核对跨平台依赖清单及数据库配置。

## 6. 模块跟踪

| 成员 | 模块 | 需求/设计 | 实现/测试 |
| --- | --- | --- | --- |
| A | ORG、NOTICE、LEAVE | 已讨论，待同步及评审 | 未开始 |
| B | AUTH、EQUIP、QUAL、AUDIT | 已讨论，待同步及评审 | 自定义 `User` 和初始迁移已汇入骨架并通过基础测试。注册、登录、Session 重验、授权及其他业务实现待开展。 |
| C | RES、USAGE、FAULT | 已讨论，待同步及评审 | 未开始 |

各自负责模块测试，C 统筹集成；跨模块联动由触发业务主责成员组织。

## 7. M1 骨架验收证据

### Windows 本机验收（2026-12-11）

以下结果由组长在 Windows 本机实测并提供，运行环境和库名见[第 5 节](#5-开发环境与初始化状态)。

| 检查 | 实测结果 |
| --- | --- |
| `python manage.py check` | 0 issues |
| `python manage.py makemigrations --check --dry-run` | `No changes detected` |
| 首次 MySQL 迁移 | 18 项全部成功，共创建 10 张表。`accounts_user` 存在，`auth_user` 不存在。 |
| 迁移后初始数据 | `SystemWriteLock` 的初始主键为 `[1]`，初始 `User` 数量为 0。 |
| Django 全量测试 | 83 项全部通过，耗时 7.417 秒，含 72 项普通测试和 11 项真实 MySQL 测试。测试库自动创建和销毁成功，测试后开发库状态复核正常。 |
| `python -m pip check` 与 Git 差异检查 | 均通过。 |

### Bandit 扫描与人工研判

组长在同次验收中运行了以下命令。

```sh
python -m bandit -r accounts org equipment qualification reservation usage fault leave notice audit common config workflows
```

扫描 1521 行，High 0、Medium 0、Low 1，跳过文件 0 个，`nosec` 跳过 0 行。唯一告警为 B105，指向 `accounts/tests.py` 第 72 行的固定测试字符串。人工研判确认为密码哈希单元测试的合成输入，保留原测试并让 Bandit 继续报告该告警。[测试代码](../accounts/tests.py#L72)

### PR #5 P2 保存点回归（2026-12-11）

`business_savepoint()` 与 `lock_users()` 共用事务边界检查，确认当前连接仍处于已取得 `SystemWriteLock` 的业务事务主体。新增用例在修复前复现问题，修复后验证 `on_commit` 回调中的普通 `atomic()` 会收到 `TransactionManagementError`，外层回执仍为 `COMMITTED`。当前共发现 84 项测试，含 73 项普通测试和 11 项 MySQL 集成测试。[回归用例](../common/tests.py#L311)

| 检查 | 本轮结果 |
| --- | --- |
| `python manage.py test common.tests common.test_context accounts.tests --verbosity 2` | 73 项全部通过，耗时 2.633 秒。覆盖合法保存点、保存点回滚及提交后异常处理。 |
| `python manage.py test --noinput --verbosity 2` | 调整为人工回归前，临时独立 MySQL 8.0.46 实例上的 Django 测试命令返回 0，并复核测试库已销毁。临时实例已清理。组长在已配置环境中的手动回归结果待记录。 |
| Bandit 同范围复扫 | 扫描 1531 行，High 0、Medium 0、Low 1，跳过文件 0 个，`nosec` 跳过 0 行。退出码为 1，唯一告警仍为 `accounts/tests.py` 第 72 行的 B105。扫描进程内关闭插件磁盘缓存。 |

## 8. 遗留事项

- [ ] macOS 环境接入验证。
- [ ] 完整注册、登录、Session 重验及认证授权。
- [ ] `prepare_operation_context` 完整联调。
- [ ] ORG、NOTICE、LEAVE 及其他业务模块实现与联动。
- [ ] 真实 MySQL 提交回执丢失场景验证。
- [ ] 全组正式评审及 M1 骨架 PR 合并。v1.3-MVP 候选的正式评审与冻结确认仍待完成。
- [ ] 最终业务功能测试、安全测试、ZAP 扫描及生产部署。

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
