# 校园科研实验室安全与设备预约管理平台

NIS3368 安全开发模型及安全编程 · 小组项目

面向高校科研实验室成员、实验室负责人及平台管理员，提供从成员关系、设备资格、设备预约、实际使用到故障处置的完整业务流程，并支持请假、公告、站内通知和审计。通过角色工作台和统一的安全约束，帮助实验室合理分配设备、跟踪使用状态及处置安全事件。

**M4 正式发布代码**为 `2ee8d02b046a26c7cae873c3d11bb9f010035cce`（PR #88 合并），已完成冻结版应用测试及首次正式云端部署。最终课程交付包含九份正式 PDF，详见下方文档索引。应用发布版本与文档归档版本分别管理。

## 核心功能与产品特色

| 功能 | 主要能力 |
| --- | --- |
| 认证与实验室管理 | 注册、登录、账号管理、实验室创建与加入、负责人治理、成员与负责人角色工作台。 |
| 设备与资格 | 设备和类别管理、开放及预约策略、资格申请与审批；按实验室、类别、设备健康及开放状态查询。 |
| 预约与实际使用 | 单设备周视图、连续时段选择、自动或人工审批、冲突提示、同类设备推荐、实际开始与停止确认。 |
| 故障与维修恢复 | 快速故障报告、安全停约、故障确认、维修与关闭、受控恢复预约。 |
| 日常事务与审计 | 请假审批及预约联动、公告、站内通知、主动提醒、安全操作回执及审计查询。 |

- **安全联动闭环**。故障首报即停止新预约，确认故障后按规则取消未执行预约；正在使用的实际占用保留到确认实际停止。故障关闭后，恢复预约仍须满足独立的安全门禁，已终止的继续使用授权不会自动恢复。
- **预约与实际占用分离**。有效预约时段互斥，实际占用独立受约束；设备尚未实际停止时，新的使用请求由服务端拒绝。设备发现、周视图和推荐辅助用户选择，最终提交、审批及开始使用均重新校验当前授权和业务条件。
- **多角色工作台与主动提醒**。业务账号可加入多个实验室，成员与负责人按当前授权使用相应工作台，独立平台管理员负责治理。定时任务处理自然到期和站内主动提醒，无需持续访问页面。

系统边界包括对人工确认的实际停止进行记录。物理设备控制、活动考勤、在线培训考试、维修工单、实时通信、跨实验室设备搜索、自动改约或候补排队、计划策略变更、线上管理员密码重置、多设备单日视图及外部消息推送均不在功能范围内。

## 安全设计

- 服务端校验账号、会话、实验室范围、当前角色、对象归属和业务状态。独立 BUSINESS/ADMIN 账号及职责分离机制约束授权；未授权对象隐藏和功能权限拒绝分别按规则返回 404 与 403。
- MySQL/InnoDB 事务、全局写锁、必要行锁及唯一约束保障关键写操作的一致性。关键业务、成功审计及必要通知原子提交，异常回滚和未知事务结果采用明确反馈。
- 使用 Django ORM 参数绑定、表单字段白名单、模板自动转义和 CSRF 校验。审计记录按字段范围控制，密码、会话凭证及真实密钥不得进入日志。
- 正式部署采用 HTTPS、Gunicorn、Nginx 和 systemd，应用及数据库最小权限、生产配置隔离、版本化发布、备份校验及隔离恢复。

设计依据与验证见[安全需求追溯矩阵](deliverables/pdf/08-安全需求追溯矩阵.pdf)、[威胁建模报告](deliverables/pdf/04-威胁建模报告.pdf)及[安全编码检查与代码评审记录](deliverables/pdf/05-安全编码检查与代码评审记录.pdf)。

## 技术栈

Django 5.2.20 单体 Web 应用、Python 3.13.x、MySQL 8.0/InnoDB、mysqlclient 2.3.2、Django Templates + HTML/CSS/JavaScript。安全编码检查使用 Bandit 1.9.4，具体依赖以 [requirements.txt](requirements.txt) 为准。项目使用 Git/GitHub 管理版本。

## 本地运行

### 创建虚拟环境并安装依赖

在仓库根目录执行。为本项目创建独立的 `.venv`。

Windows PowerShell

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
```

如果本机策略拦截激活脚本，后续命令可直接用 `& .\.venv\Scripts\python.exe` 代替 `python`。

macOS / Linux（zsh 或 Bash）

```sh
python3.13 -m venv .venv
source .venv/bin/activate
```

在同一终端安装并检查依赖。macOS arm64 从源码构建 `mysqlclient` 时，准备同架构的 Python、MySQL 客户端开发库、编译工具和 `pkg-config`，并参考指南设置构建参数与运行时库搜索路径。[macOS arm64 构建说明](docs/development-guide.md#macos-arm64-构建-mysqlclient)

```sh
python --version
python -m pip install -r requirements.txt
python -m pip check
```

### 准备数据库与环境变量

准备本项目独立的 MySQL 8.0 数据库（InnoDB、`utf8mb4`）和非 root 专用账号；如需运行测试，另行授予独立测试库所需权限。项目连接已配置 `READ COMMITTED`，保持 MySQL 服务端全局配置原样。

Django 直接读取进程环境变量，`.env` 文件不会自动加载。以下数据库名、账号、主机和端口对应 [.env.example](.env.example)，按本机配置调整。务必在设置变量的同一终端运行 Django。

Windows PowerShell

```powershell
$env:DJANGO_SECRET_KEY = python -c 'import secrets; print(secrets.token_urlsafe(48))'
$env:DJANGO_DEBUG = '1'
$env:DJANGO_ALLOWED_HOSTS = 'localhost,127.0.0.1'
$env:MYSQL_DATABASE = 'lab_safety_dev'
$env:MYSQL_USER = 'lab_safety_dev_user'
$env:MYSQL_PASSWORD = python -c 'from getpass import getpass; print(getpass())'
$env:MYSQL_HOST = '127.0.0.1'
$env:MYSQL_PORT = '3306'
```

macOS / Linux（zsh 或 Bash）

```sh
export DJANGO_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
export DJANGO_DEBUG=1
export DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1
export MYSQL_DATABASE=lab_safety_dev
export MYSQL_USER=lab_safety_dev_user
export MYSQL_PASSWORD="$(python -c 'from getpass import getpass; print(getpass())')"
export MYSQL_HOST=127.0.0.1
export MYSQL_PORT=3306
```

为同一本地环境保留稳定的随机 `DJANGO_SECRET_KEY`。`DJANGO_DEBUG` 仅在值为 `1` 时开启，只用于本机开发。正式部署须关闭 DEBUG、使用 HTTPS 并明确配置允许访问的主机。真实凭据、生产配置、数据库导出、`.env` 和 `.venv/` 均不得提交。输入密码时使用交互提示，避免凭据进入命令历史、日志或 PR。

### 检查、首次迁移与启动

加载项目配置后，可运行以下无需连接数据库的检查和单元测试。

```sh
python manage.py check
python manage.py test common.tests common.test_context accounts.tests
```

项目已配置 `AUTH_USER_MODEL = "accounts.User"`，账号及全局锁初始化迁移均已入库。首次运行前确认目标为空的独立本地数据库，使用专用账号，通过 Django 实际连接检查 `default_storage_engine`、`sql_mode` 和 `transaction_isolation`。[数据库检查步骤](docs/development-guide.md#迁移前后检查-mysql)

在新的本地数据库执行迁移及数据库系统检查。

```sh
python manage.py migrate
python manage.py check --database default
```

迁移后通过 Django 查询实际表引擎，确认项目表均为 InnoDB。[表引擎检查](docs/development-guide.md#迁移前后检查-mysql)

首次使用空库时，可通过项目管理命令创建独立平台管理账号，按交互提示设置个人口令。随后启动服务器。

```sh
python manage.py create_platform_admin local_admin
```

```sh
python manage.py runserver 127.0.0.1:8000
```

浏览器访问 [http://127.0.0.1:8000/](http://127.0.0.1:8000/)。业务账号通过注册入口创建，实验室及业务数据可按页面流程建立。独立验收环境的数据初始化要求见[验收数据初始化指南](docs/acceptance-guide.md)。正式部署步骤见[部署手册](docs/deployment-guide.md)。

需要检查模型与迁移是否同步时，使用 `python manage.py makemigrations --check --dry-run`。准备好独立测试库的权限后，可用 `python manage.py test common.test_transactions_mysql` 单跑真实 MySQL 事务测试，或用 `python manage.py test` 跑全套。Django 默认使用 `test_<MYSQL_DATABASE>`，运行前确认该库允许自动创建、迁移、清空和销毁。[公共测试基类](docs/development-guide.md#测试与当前可用范围)

### 到期与主动提醒调度

本地环境可在同一项目环境中按需执行：

```sh
python manage.py process_due_events
python manage.py send_business_reminders
```

正式部署通过两个独立 systemd timer 每分钟执行，分别处理业务自然到期和主动提醒。任务按当前状态判断是否需处理，并通过事务及去重机制维护记录一致性。部署配置和已执行的调度证据见[部署手册](docs/deployment-guide.md)。

## 测试与验收结果

| 验证范围 | 实际结果 | 证据 |
| --- | --- | --- |
| 冻结版 Ubuntu / MySQL 全量应用测试 | 1637/1637 通过，206.170 秒，零失败、错误及跳过；覆盖业务流程、权限、并发与事务等 | [EV-23 原始日志](docs/verification/m4-c01/2ee8d02/full.txt) |
| 候选版安全编码静态扫描 | Bandit High 0、Medium 1、Low 29；冻结版未再次独立扫描 | EV-17 |
| 正式云端部署验收 | 91/91 HTTPS 黑盒断言，10组浏览器自动化，备份及隔离恢复，HSTS 检查无警告、首次自动备份成功 | EV-24～31、EV-33/34 |
| 最终文档集成配置契约测试 | 29/29 通过，零失败、错误及跳过 | EV-36 |
| 本地人工安全验证 | 预约详情越权404、加入申请详情越权403、设备注入样式搜索无匹配记录、简介脚本文字显示且未触发弹窗 | [EV-37](docs/verification/m4-manual-local/README.md) |

本地人工操作与云端自动化记录分别归档。详细验证范围见[测试报告](docs/test-report.md)及[证据索引](docs/verification/evidence-index.md)。

## 小组分工

为表述方便，后续文档采用ABC作为代号。

A 陈依宁负责 ORG/NOTICE/LEAVE、common 与协调；B 李梓涵负责 AUTH/EQUIP/QUAL/AUDIT、安全编码及部署；C 张梦溪负责 RES/USAGE/FAULT、集成测试及全量回归。成员分别完成主责模块实现与测试，并开展交叉评审与跨模块联动验证。

## 正式交付文档

Markdown 源稿为最新正式版本，包含最新的 AI 使用披露及来源标注。现有 PDF 保留为此前的排版归档版本，技术正文未发生变化。如 Markdown 与 PDF 存在差异，以最新 Markdown 源稿为准。

| 编号 | PDF | 页数 |
| --- | --- | ---: |
| 01 | [项目章程](deliverables/pdf/01-项目章程.pdf) | 1 |
| 02 | [需求规格说明书](deliverables/pdf/02-需求规格说明书.pdf) | 28 |
| 03 | [设计说明书](deliverables/pdf/03-设计说明书.pdf) | 24 |
| 04 | [威胁建模报告](deliverables/pdf/04-威胁建模报告.pdf) | 24 |
| 05 | [安全编码检查与代码评审记录](deliverables/pdf/05-安全编码检查与代码评审记录.pdf) | 7 |
| 06 | [测试计划与测试报告](deliverables/pdf/06-测试计划与测试报告.pdf) | 14 |
| 07 | [部署手册](deliverables/pdf/07-部署手册.pdf) | 18 |
| 08 | [安全需求追溯矩阵](deliverables/pdf/08-安全需求追溯矩阵.pdf) | 13 |
| 09 | [AI工具使用说明](deliverables/pdf/09-AI工具使用说明.pdf) | 1 |

[正式交付稿导航及 Markdown 源文档](deliverables/README.md)

## 工程文档与证据

- [项目章程](docs/charter.md)、[业务规则](docs/business-rules.md)、[需求规格说明书](docs/SRS.md)（24个正常用例、12个滥用用例、24项安全需求）。
- [设计说明书](docs/SDD.md)、[数据字典](docs/data-dictionary.md)、[公共接口约定](docs/interfaces.md)。
- [威胁模型](docs/threat-model.md)（21条威胁）、[安全编码审查](docs/secure-coding-review.md)、[安全需求追溯](docs/security-traceability.md)。
- [测试计划](docs/test-plan.md)、[测试报告](docs/test-report.md)、[部署手册](docs/deployment-guide.md)、[验证证据索引](docs/verification/evidence-index.md)。
- [22份 PlantUML 源文件](docs/uml/)及[对应22张 SVG](docs/img/)。
- [工程开发指南](docs/development-guide.md)、[历史实施计划](docs/PLAN.md)、[工程进度记录](docs/PROGRESS.md)。
