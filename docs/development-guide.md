# 工程接入与公共基础使用说明

本指南面向 A/B/C 的 M1 汇合与 M2 并行开发，本地安装、环境变量和启动命令见 [README](../README.md)。实现任务开始前核对当前分支、工作区、关联 BR / UC / SEC-REQ 和验收条件。规则冲突或安全接口不明确时，由主责成员确认后再继续受影响的实现。 [AGENTS.md](../AGENTS.md) · [SRS](SRS.md) · [业务规则](business-rules.md) · [系统设计](SDD.md) · [数据字典](data-dictionary.md)

## 目录与开发边界

| 目录 | 当前内容与协作责任 |
| --- | --- |
| `config/`、`manage.py`、`requirements.txt` | Django 配置与入口。A 统筹设置、全局路由和依赖。 |
| `common/` | A 统筹。已有全局锁及初始化迁移、公共异常、事务、保存点、事务回执、上下文、账号行锁和公共测试。 |
| `org/`、`notice/`、`leave/` | A 主责 ORG（组织与成员）、NOTICE（公告与通知）、LEAVE（请假）。 |
| `accounts/`、`equipment/`、`qualification/`、`audit/` | B 主责 AUTH（账号与认证）、EQUIP（设备）、QUAL（资格）、AUDIT（审计），负责授权基础及安全配置。`accounts/` 已有自定义 `User`、初始迁移及模型测试。 |
| `reservation/`、`usage/`、`fault/` | C 主责 RES（预约）、USAGE（实际使用与占用）、FAULT（故障）。 |
| `workflows/` | 目前仅有包入口。A 统筹，触发业务的负责人按流程组织跨模块写入。 |
| `templates/`、`static/` | A 统筹共享布局、模板组件、CSS 与 JS。 |
| `tests/` | 共享 MySQL 测试基类及跨模块集成测试目录。C 统筹集成测试，各成员负责本模块测试。公共事务用例位于 `common/`。 |

10 个业务 App 已注册。账号模型已随骨架通过基础验收，业务服务与跨模块流程待实现。各 App 按实际职责增加 `models`、`services`、`selectors`、`forms`、`views`、`urls`。查询保持只读，写入通过主责模块的服务完成。跨模块流程调用双方确认的接口，底层服务沿用调用方的事务。公共模型、迁移、设置、依赖、接口及状态枚举变更提前协调。

## Git 与迁移协作

- 骨架已于 2026-12-11 通过 PR #5 合入 `main`。后续使用 `feature/<module>-<task>`、`fix/<module>-<task>` 或 `docs/<topic>`，通过 PR 汇入 `main`。提交前用 `git status`、`git diff` 和 `git diff --cached` 核对范围及暂存内容。PR 写明修改范围、关联 BR / UC / SEC-REQ、实际执行的检查、跳过项和风险，经其他成员人工评审后合并。
- 各 App 主责生成、测试并提交本 App 的迁移。跨 App 外键和依赖顺序先协调，合并前按首次迁移条件在空的独立数据库验证完整迁移链。保留已合并的迁移，避免用 `--fake` 掩盖错误。[首次迁移条件](../README.md#检查首次迁移与启动)

## macOS arm64 构建 mysqlclient

C 已在 macOS arm64、Python 3.13.12 和 MySQL 8.0.46 上验证 mysqlclient 安装、Django 连接、首次迁移及全量测试。源码构建时，`MYSQLCLIENT_CFLAGS` 提供客户端头文件的编译参数，`MYSQLCLIENT_LDFLAGS` 提供库路径和链接参数。若扩展依赖使用 `@rpath` 定位的 `libmysqlclient`，在链接参数中加入客户端库目录作为运行时搜索路径。C 的本机绝对路径未记录。[macOS 验收](PROGRESS.md#7-m1-骨架验收证据) · [mysqlclient 2.3.2 构建文档](https://pypi.org/project/mysqlclient/2.3.2/) · [Apple 运行时搜索路径说明](https://developer.apple.com/library/archive/documentation/DeveloperTools/Conceptual/DynamicLibraries/100-Articles/RunpathDependentLibraries.html)

下面以已安装的 Homebrew `mysql-client` 为例，在已激活的 arm64 `.venv` 中运行。版本化公式用实际公式名替换 `mysql-client`。例如 `/opt/homebrew/opt/mysql-client` 是示例前缀，由 `brew --prefix` 获取本机路径。

```sh
mysql_client_prefix="$(brew --prefix mysql-client)"
export PKG_CONFIG_PATH="$mysql_client_prefix/lib/pkgconfig${PKG_CONFIG_PATH:+:$PKG_CONFIG_PATH}"
mysql_client_libdir="$(pkg-config --variable=libdir mysqlclient)"
export MYSQLCLIENT_CFLAGS="$(pkg-config --cflags mysqlclient)"
export MYSQLCLIENT_LDFLAGS="$(pkg-config --libs mysqlclient) -Wl,-rpath,$mysql_client_libdir"
python -m pip install --no-binary=mysqlclient -r requirements.txt
python -c 'import MySQLdb._mysql; print(MySQLdb._mysql.__file__)'
```

导入失败时可用 `otool -L` 检查虚拟环境中 `_mysql` 扩展文件引用的动态库，用 `otool -l` 检查其 `LC_RPATH`，并核对客户端库路径及架构。最后用 Django 的实际数据库连接验证运行时环境。

## 迁移前后检查 MySQL

在已配置专用账号及独立开发库的终端中运行 `python manage.py shell`，输入以下 Python 代码，读取 Django 默认连接的会话值。

```python
from django.db import connection

with connection.cursor() as cursor:
    cursor.execute(
        "SELECT @@SESSION.default_storage_engine AS default_storage_engine, "
        "@@SESSION.sql_mode AS sql_mode, "
        "@@SESSION.transaction_isolation AS transaction_isolation"
    )
    print(dict(zip((column[0] for column in cursor.description), cursor.fetchone())))
```

确认 `default_storage_engine` 为 `InnoDB`，`sql_mode` 包含 `STRICT_TRANS_TABLES` 或 `STRICT_ALL_TABLES`，`transaction_isolation` 为 `READ-COMMITTED`。退出 shell 后用 `python manage.py showmigrations --plan` 核对迁移顺序。发现差异时先协调本项目环境，保持 MySQL 全局配置原样。[Django 的 MySQL 配置说明](https://docs.djangoproject.com/en/5.2/ref/databases/#mysql-notes)

首次迁移完成后，在同一终端运行 `python manage.py check --database default`，再进入 `python manage.py shell` 查询当前库实际建出的表引擎。

```python
from django.db import connection

with connection.cursor() as cursor:
    cursor.execute(
        "SELECT TABLE_NAME, ENGINE FROM information_schema.TABLES "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_TYPE = 'BASE TABLE' "
        "ORDER BY TABLE_NAME"
    )
    for table, engine in cursor.fetchall():
        print(table, engine)
```

逐表核对实际引擎均为 `InnoDB`。M1 的空库迁移应得到 10 张表，后续按已应用的迁移核对表清单。

## 公共事务

`common.transactions.business_transaction(*, lab_ids=(), request_id=None)` 用于同步 Django/MySQL 关键写入，要求默认库开启 autocommit，由流程入口独占最外层事务。保持 `ATOMIC_REQUESTS=False`，入口外不要包 `atomic()`，内部服务也不要再次开启 `business_transaction()`。入口先对 `SystemWriteLock(pk=1)` 加行锁，记录缺失时拒绝执行。`lab_ids` 为预留参数，当前所有调用共享同一把锁。`request_id` 由可信服务端入口生成，用于关联运行日志。

流程先检查输入、CSRF、初步身份和范围。进入事务后按全局锁 → 必要 `User` 行锁（按主键升序）→ Session 等必要记录的顺序取锁，再采样服务端时间、重验会话、账号、范围及对象权限。遇到额外锁等待或可能跨过截止时间，在决策前重新取时并重验。仅用账号锁的认证流程禁止反向获取全局锁。持锁期间避免外部网络 I/O 和等待人工操作。这些认证、授权和业务步骤由后续流程实现，公共事务提供锁与事务边界。

`common.transactions.lock_users(*, user_ids)` 在已取得全局锁的公共事务中使用。一次传入本次操作所需的全部账号 ID，包括适用的操作者账号。函数对正整数 ID 去重后按主键升序逐个加行锁，返回以主键为键的字典，包含禁用账号。空集合返回 `{}`。无效 ID 抛出 `InvalidInput`，缺少任一账号抛出 `ResourceNotFound`，事务边界不符抛出 `TransactionManagementError`。行锁由外层事务持有，调用方负责后续认证和授权。

`business_savepoint()` 仅用于公共事务内部。确认身份与范围后，若有独立到期事实，先在外层写入到期状态、相应成功审计和必要通知。再进入保存点执行用户操作，将其业务修改、成功审计和必要通知一起写入。下面是调用结构，注释处由各业务流程实现。

```python
from common.exceptions import ExpectedBusinessError
from common.transactions import business_savepoint, business_transaction

rejection = None
with business_transaction(request_id=request_id) as receipt:
    # 锁定必要记录，取时并重验身份和范围，处理独立到期事实。
    try:
        with business_savepoint():
            # 执行业务校验、写入、成功审计和必要通知。
            ...
    except ExpectedBusinessError as error:
        rejection = error

# 外层正常结束后，结合 receipt.outcome 和 rejection 形成响应。
```

让预期拒绝先退出保存点，在回滚完成后于保存点外捕获，这样外层仍可提交独立到期事实。数据库错误、`ServiceUnavailable`、成功审计或必要通知的写入异常，以及其他非预期异常均应退出外层事务。必要审计和通知不得放到 `on_commit()`。在事务结束后，独立尽力记录已确认的失败或拒绝。

### 读取事务结果

`receipt.outcome` 在外层 `with` 退出前为 `None`。外层异常应在 `with` 外处理。若进入失败且未取得回执，本次未提交业务写入。事务结果只描述本次数据库事务，业务结果由流程决定。

| 结果 | 处理方式 |
| --- | --- |
| `COMMITTED` | 按真实业务分支响应。外层可能只提交了独立到期事实，此时仍应返回用户操作被拒绝。 |
| `ROLLED_BACK` | 本次未提交，按已证实的失败处理。到期事实可由后续合法流程重新处理。 |
| `UNKNOWN` / `CommitOutcomeUnknown` | 公共入口丢弃原连接并记录 `COMMIT_OUTCOME_UNKNOWN`，日志只附符合格式的服务端 `request_id`。可用新连接在当前授权范围内，以业务记录、稳定事件键或成功审计唯一关联本次操作。无法唯一核实时保持未知，提示先查询状态，禁止自动重放或补记推测的成功、失败和回滚审计。 |
| `PostCommitError` | 已确认提交，后续处理失败，回执仍为 `COMMITTED`。保留已提交的业务、审计和通知事实，按原业务分支处理，禁止重试原写入或记作业务回滚。 |

## 上下文与安全边界

`common.context` 中的类型是不可变的元数据对象，只检查各自约定的字段一致性。身份、Session、角色、范围及对象权限必须由服务端验证。业务表单和请求参数不得指定操作者、角色、审计身份、事件键或锁后时间。来源 IP 取自可信入口，经过代理时只使用可信代理校验的值。

| 类型 | 用途 |
| --- | --- |
| `RequestContext` | 可信入口携带 `actor_id`、`session_key`、`request_id` 和来源 IP，供后续 Session 重验。`session_key` 隐藏于 `repr`，整个上下文及其凭证均不得序列化到审计、日志或响应。 |
| `OperationContext` | 已验证流程或内部系统事件的操作元数据。`Scope.LAB` 带已验证的 `lab_id`，`Scope.PLATFORM` 无 `lab_id`。使用带时区的锁后时间，`event_key` 由服务端生成并稳定标识一次事件。 |
| `system_context(...)` | 仅供内部系统事件。自动生成 `request_id`，固定 `SYSTEM`、无账号和来源 IP，调用方提供合法范围、时间和事件键。 |
| `AnonymousAuditContext` | 认证身份建立前的失败审计，固定匿名、平台范围、无操作者 ID。候选账号仅在服务端核实且白名单允许时作为审计目标。 |
| `DeniedAuditContext` | 受保护请求取得完整操作上下文前被拒绝，记录已核实的事实。默认用平台范围，只有实验室范围独立核实且事件允许当地审计访问时才用 `LAB`。无法证实身份时用匿名平台范围。 |

两种审计上下文仅用于失败或拒绝审计。审计数据按字段白名单选取，排除密码、哈希、Session、CSRF Token、凭证及不必要的私人正文。

## 共享模板与样式

页面清单、M2/M3 接入顺序和角色导航见 [页面信息架构与公共导航](page-navigation.md)。

- 已登录业务页面继承 `workspace.html` 复用角色导航；登录与独立结果页使用 `base.html`。用 `title` 设置页面标题，`content` 放主内容，`extra_head` 加载页面专用样式。当前导航项用 `aria-current="page"`。
- 以设备详情为例，设备名称和面包屑保留文字链接，“申请资格”“报告故障”使用按钮样式的链接，实际变更用带 CSRF 的 POST 按钮。相关操作放进 `.form-actions`；筛选使用 GET 和 `.filter-bar`。同一路由在侧栏、工作台与详情中沿用相同功能名称。
- 宽表在有可读名称、`tabindex="0"` 的 `.table-wrap` 内独立滚动，列头用 `th scope="col"`。详情按对象组织卡片，操作结果复用 `components/operation_result.html`，只呈现服务端已确认的事实。按钮和状态文字在窄屏可以换行。新页面可对照设备详情、预约详情及审计查询，复验键盘操作与窄屏布局。
- 卡片用 `.card`，按钮用 `.button` 并按需加 `.button--secondary` 或 `.button--danger`。表单用 `.form-field`、`.form-help`、`.errorlist` 和 `.form-actions`，无效控件标记 `aria-invalid="true"`。数据表用 `.table-wrap` 包裹 `.data-table`。状态用 `.status` 叠加 `.status--info`、`.status--success`、`.status--warning` 或 `.status--danger`，并保留状态文字。
- 分页用 `{% include "components/pagination.html" %}`。传入 Django 的 `page_obj`，通过带 `request` 的模板上下文保留筛选参数。保持模板自动转义，写操作使用 POST 表单并加入 `{% csrf_token %}`。导航显示在服务端授权之后决定，每个请求仍须检查对象权限。

## 测试与当前可用范围

| 层级 | 运行方式与验证范围 |
| --- | --- |
| 普通单元测试 | `python manage.py test common.tests common.test_context accounts.tests`。用 `SimpleTestCase` 验证账号模型及初始迁移定义、上下文、异常、锁模型及事务分支，事务测试用替身模拟驱动和查询，无需建库。 |
| 真实 MySQL 测试 | 用独立测试库运行 `python manage.py test common.test_transactions_mysql`。验证迁移初始化、MySQL CHECK、缺锁拒绝、`flush` 后重新初始化锁、保存点与整体回滚、提交、账号行锁的查询顺序，以及不同连接间全局锁和账号行锁的等待与释放。实际行锁、唯一约束和并发一致性需要 MySQL/InnoDB 证据。 |
| 当前全量测试 | `python manage.py test`。包括普通单元测试和真实 MySQL 测试，运行前确认测试库权限。 |

从 `tests.mysql` 导入基类。普通的 MySQL 事务、迁移播种和缺锁拒绝用例继承 `MySQLTransactionTestCase`。它继承 `TransactionTestCase`，检查 MySQL 并排除 MariaDB，按需调用 `self.assert_innodb_tables(Model, ...)` 检查实际表引擎。

运行 `business_transaction()` 的常规用例继承 `BusinessMySQLTestCase`。它在每个 `setUp()` 中检查锁表为 InnoDB，并通过 Django 默认测试库连接补齐 `SystemWriteLock(pk=1)`，以便在 `flush` 后继续执行真实事务。子类覆盖 `setUp()` 时必须调用 `super().setUp()`，再准备依赖全局锁的业务数据。

2026-12-11，A 和 C 分别在 Windows 与 macOS arm64 环境通过 M1 的空库迁移和全量测试。[M1 骨架验收证据](PROGRESS.md#7-m1-骨架验收证据) · [M2.A0 验证记录](PROGRESS.md#9-m2a0-验证记录)

真实 MySQL 提交回执丢失场景仍待专项验证。完整认证授权、Session 重验、`prepare_operation_context` 联调、业务服务与跨模块流程待开展。[接口约定](interfaces.md) · [遗留事项](PROGRESS.md#8-遗留事项)
