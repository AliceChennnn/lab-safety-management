# 校园科研实验室安全与设备预约管理平台

NIS3368 安全开发模型及安全编程 · 小组项目

平台支持多实验室组织管理、认证、设备与资格、预约、实际使用、故障、请假、公告通知及审计。

**M4 发布版本已冻结**为 `2ee8d02b046a26c7cae873c3d11bb9f010035cce`（#88合并）。Ubuntu 应用集成1637/1637通过，B 已完成正式云端首次发布、91/91 HTTPS黑盒、10组浏览器自动化、生产备份与隔离恢复；HSTS无警告及首次自动备份复验通过（EV-33/34）；人工业务写入及生产跨版本回滚仍有验收缺口。[证据索引](docs/verification/evidence-index.md)。详见[实施计划](docs/PLAN.md)和[进度记录](docs/PROGRESS.md)。

需求历史基线为 v1.2-MVP（PR #1），M4 产品与部署清单 V1.2 及评审结果体现在当前 SRS 和业务规则。正式发布 SHA 与文档归档提交分别管理。

## 技术路线

Django 单体、MySQL 8.0/InnoDB、Django Templates + HTML/CSS/JS。开发使用 Python 3.13.x，依赖版本以 `requirements.txt` 为准。C 已完成冻结版Ubuntu独立VM/MySQL全量，正式部署证据见 EV-24～31、EV-33/34。[依赖清单](requirements.txt) · [M1 验收证据](docs/PROGRESS.md#7-m1-骨架验收证据)

## 本地开发

### 创建虚拟环境并安装依赖

在仓库根目录执行。每位成员在自己的系统上创建 `.venv`。

Windows PowerShell

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
```

如果本机策略拦截激活脚本，后续命令可直接用 `& .\.venv\Scripts\python.exe` 代替 `python`。

macOS（zsh 或 Bash）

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

为每位成员准备独立的本项目 MySQL 8.0 数据库（InnoDB、`utf8mb4`）和非 root 专用账号，按开发库及独立测试库分别授权。保留 Lab3、Lab4 和他人的数据库。项目连接已配置 `READ COMMITTED`，保持 MySQL 服务端全局配置原样。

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

macOS（zsh 或 Bash）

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

项目已配置 `AUTH_USER_MODEL = "accounts.User"`，账号初始迁移和全局锁初始化迁移均已入库。A 和 C 已分别在独立开发库完成首次迁移。新环境按工程约定协调首次迁移，确认目标是空的独立开发库，并使用专用账号。迁移前通过 Django 实际连接检查 `default_storage_engine`、`sql_mode` 和 `transaction_isolation`，并核对迁移顺序。[工程约定](AGENTS.md) · [数据库检查步骤](docs/development-guide.md#迁移前后检查-mysql)

满足首次迁移条件后，在新开发库迁移并执行数据库系统检查。

```sh
python manage.py migrate
python manage.py check --database default
```

迁移后通过 Django 查询实际表引擎，确认项目表均为 InnoDB，再启动服务器。[表引擎检查](docs/development-guide.md#迁移前后检查-mysql)

```sh
python manage.py runserver 127.0.0.1:8000
```

需要检查模型与迁移是否同步时，使用 `python manage.py makemigrations --check --dry-run`。准备好独立测试库的权限后，可用 `python manage.py test common.test_transactions_mysql` 单跑真实 MySQL 事务测试，或用 `python manage.py test` 跑全套。Django 默认使用 `test_<MYSQL_DATABASE>`，运行前确认该库允许自动创建、迁移、清空和销毁。[公共测试基类](docs/development-guide.md#测试与当前可用范围)

### 主动提醒调度（M4）

用项目的 Python、工作目录和服务环境运行一次：

```sh
python manage.py send_business_reminders
```

B 部署时将这条命令设为**每分钟**运行一次。它独立于 Web 请求和 `process_due_events`，后者仍负责业务自然到期。可用 `--batch-size 25` 控制每页候选数（默认 100），每次按四个提醒节点输出本次新增站内通知数。正常重复运行返回零新增。命令失败须保留非零退出状态供调度器记录；恢复后再执行会核对已提交记录，只补仍处于提醒窗口的消息。验收时可停止访问网页，跨过提醒阈值后核对命令输出和收件箱，再次执行并检查原记录及已读状态。

## 分工

A：ORG/NOTICE/LEAVE、common 与协调；B：AUTH/EQUIP/QUAL/AUDIT、安全编码；C：RES/USAGE/FAULT、集成测试。各自实现、测试、交叉评审。跨模块写入由触发业务负责人组织 workflows；不直接修改 main，不自动提交、推送或合并。

M4 专项分工由 A 负责公共界面、工作台及验收汇总，B 负责设备发现、预约页面与部署，C 负责推荐、提醒、使用与安全联动、全量回归。三人分别验收所属模块并共同走查跨模块流程。

## 文档索引

- [正式交付稿导航](deliverables/README.md)

- [测试计划](docs/test-plan.md)及[测试报告](docs/test-report.md)
- [安全编码审查](docs/secure-coding-review.md)与[安全需求追溯](docs/security-traceability.md)
- [部署手册](docs/deployment-guide.md)与[证据索引](docs/verification/evidence-index.md)

- [项目章程](docs/charter.md)
- [业务规则](docs/business-rules.md)：258原编号及24安全需求
- [SRS](docs/SRS.md)：24正常用例、12滥用用例、24安全需求
- [SDD](docs/SDD.md)：设计、事务及安全机制
- [数据字典](docs/data-dictionary.md)：25个自定义模型
- [接口约定](docs/interfaces.md)：公共接口约定
- [威胁模型](docs/threat-model.md)：DFD 源、21条威胁与验证索引
- [22 份 PlantUML 源文件](docs/uml/)及[对应的 22 张 SVG](docs/img/)。图源及对应图片按文档引用管理。
- [共享开发计划](docs/PLAN.md)：任务、依赖与验收门槛；[进度与验收证据](docs/PROGRESS.md)
- [开发规范](AGENTS.md)
- [工程开发指南](docs/development-guide.md)

本系统不包含物理设备控制、活动考勤、在线培训考试、维修工单、实时通信。计划策略变更、线上管理员密码重置和多设备单日视图不在本系统功能范围。最终验收目标包括 10 个模块、24 项安全需求可追踪、STRIDE 六类覆盖、至少 20 项功能测试及 5 项安全测试、Bandit 高危整改和部署检查。
