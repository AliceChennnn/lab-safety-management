# 项目进度与任务跟踪

更新于 2026-12-11。M1 工程骨架已验收并合入 `main`，M2 从公共测试基础任务 A0 开始。v1.2-MVP 为已冻结需求基线。PR #2 的 v1.3-MVP 候选与设计材料已合并至 `main`，全组正式需求与设计评审仍待完成。

本文为内部工程进度记录。讨论确认表示组长已确认技术讨论方案。全组评审、正式文档和代码验收按各自证据记录，已整理的课程材料仍须按教师要求核对。

## 1. 里程碑（相对排期）

| 阶段 | 时间 | 验收目标 | 状态 |
| --- | --- | --- | --- |
| M1 | 第1–4天 | 需求、设计、接口、骨架及基础认证/成员关系 | 工程骨架 `MERGED`。候选需求和设计仍待正式评审，认证服务与成员关系实现待办。 |
| M2 | 第5–10天 | 加入、资格、预约、开始/结束使用、通知审计闭环 | `IN_PROGRESS`，从 A0 公共 MySQL 测试基础开始 |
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
| M1.11 | Git 仓库与项目骨架 | A/B/C | `MERGED`。Django 骨架、自定义 `User`、初始迁移、公共前端模板和接入指南随 PR #5 合入 `main`。 |
| M1.12 | 公共基础实现与验收 | A/B/C | `TESTED`、`REVIEWED`、`MERGED`。A 和 C 验证首次迁移及完整回归，B 独立验证普通测试并批准修复。 |
| M1.14 | 工程进度与验收证据收尾 | A/B/C | `IMPLEMENTED`。已归档 Windows、macOS arm64 和 PR #5 的最终验收及评审证据。 |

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
- [x] PR #5 于 2026-12-11 合并至 `main`，合并提交 `25fdee3`，最终评审代码为 `24fe092`。[PR #5](https://github.com/AliceChennnn/lab-safety-management/pull/5)
- [ ] 确认 B/C 已接受协作邀请。
- [ ] 确认需求的人工交叉评审情况（PR #1 查询时无正式 Review 记录）。
- [ ] 按教师规定核对课程交付材料并处理不符合要求的内容。
- [ ] 全组正式评审设计与需求变更，确认 v1.3-MVP 候选后再决定是否冻结。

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

## 6. 模块跟踪

| 成员 | 模块 | 需求/设计 | 实现/测试 |
| --- | --- | --- | --- |
| A | ORG、NOTICE、LEAVE | 已讨论，待同步及评审 | 未开始 |
| B | AUTH、EQUIP、QUAL、AUDIT | 已讨论，待同步及评审 | 自定义 `User` 和初始迁移已汇入骨架并通过基础测试。注册、登录、Session 重验、授权及其他业务实现待开展。 |
| C | RES、USAGE、FAULT | 已讨论，待同步及评审 | 未开始 |

各自负责模块测试，C 统筹集成；跨模块联动由触发业务主责成员组织。

### M2 公共准备任务

| 编号 | 任务 | 主责 | 状态 |
| --- | --- | --- | --- |
| M2.A0 | 公共 MySQL 测试基础及 M1 工程记录收尾 | A | `TESTED`。A 在 Windows 上完成真实 MySQL 验收，86/86 通过。人工代码评审与合并待完成。 |

本轮验证见[第 9 节](#9-m2a0-验证记录)。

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

## 8. 遗留事项

- [ ] 完成 M2.A0 的人工代码评审与合并。
- [ ] 完整注册、登录、Session 重验及认证授权。
- [ ] `prepare_operation_context` 完整联调。
- [ ] ORG、NOTICE、LEAVE 及其他业务模块实现与联动。
- [ ] 真实 MySQL 提交回执丢失场景验证。
- [ ] 全组正式评审 v1.3-MVP 候选需求及设计，再决定是否冻结。
- [ ] 最终业务功能测试、安全测试、ZAP 扫描及生产部署。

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
