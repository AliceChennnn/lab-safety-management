# 校园科研实验室安全与设备预约管理平台

NIS3368 安全开发模型及安全编程 · 小组项目

多实验室组织、认证、设备与资格、预约、实际使用、故障、请假、公告通知及审计是项目的业务范围。当前 M1，`feature/project-bootstrap` 已有 Django 骨架、公共事务与上下文、共享模板。项目自定义账号、认证、授权及各业务服务仍待实现，URL 配置暂无业务路由。已冻结需求基线为 v1.2-MVP（PR #1），v1.3-MVP 为候选。

## 技术路线

Django 单体、MySQL 8.0/InnoDB、Django Templates + HTML/CSS/JS。开发使用 Python 3.13.x，依赖版本以 [requirements.txt](requirements.txt) 为准。macOS 依赖安装及数据库连接、部署环境仍待验证。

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

在同一终端安装并检查依赖。macOS 上若 `mysqlclient` 需要从源码构建，需准备同架构的 Python、MySQL 客户端开发库，以及编译工具和 `pkg-config`。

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

当前可运行以下两条命令。它们会加载 Django 配置和 MySQL 驱动，默认无需连接数据库。

```sh
python manage.py check
python manage.py test common.tests common.test_context
```

首次迁移须在相关设计及公共接口通过评审后，由 A/B/C 对齐迁移顺序，确认 B 的自定义 `User` 已进入账号 App 的初始迁移、`AUTH_USER_MODEL` 已指向该模型，并核对目标为空的独立开发库。当前仍缺自定义 `User` 和 `AUTH_USER_MODEL`，先保留数据库未初始化。`common` 已有建表和初始化锁记录的迁移，会随首次迁移应用。

满足前置条件后，在开发库执行迁移并启动本地服务器。

```sh
python manage.py migrate
python manage.py runserver 127.0.0.1:8000
```

真实 MySQL 测试也会在测试库应用迁移，受同一前置条件约束。满足条件后可用 `python manage.py test common.test_transactions_mysql` 单跑事务集成测试，或用 `python manage.py test` 跑全套。Django 默认使用 `test_<MYSQL_DATABASE>`，须提前确认这是可创建、迁移、清空及销毁的独立测试库，账号的测试库权限按该库授予。

## 分工

A：ORG/NOTICE/LEAVE、common 与协调；B：AUTH/EQUIP/QUAL/AUDIT、安全编码；C：RES/USAGE/FAULT、集成测试。各自实现、测试、交叉评审。跨模块写入由触发业务负责人组织 workflows；不直接修改 main，不自动提交、推送或合并。

## 文档索引

- [项目章程](docs/charter.md)
- [业务规则](docs/business-rules.md)：258原编号及24安全需求
- [SRS](docs/SRS.md)：24正常用例、12滥用用例、24安全需求
- [SDD](docs/SDD.md)：设计、事务及安全机制
- [数据字典](docs/data-dictionary.md)：23个暂定模型
- [接口约定](docs/interfaces.md)：公共接口候选
- [威胁模型](docs/threat-model.md)：DFD 源、20条候选威胁与验证索引
- [22 份 PlantUML 源文件](docs/uml/)及[对应的 22 张 SVG](docs/img/)。本轮修订的三张活动图和两张时序图已重新渲染，待成员核对。
- [开发规范](AGENTS.md)；[进度](docs/PROGRESS.md)
- [工程开发指南](docs/development-guide.md)

首版不包含物理设备控制、活动考勤、在线培训考试、维修工单、实时通信；计划策略变更、线上管理员密码重置、可视化预约日历延后。验收目标为10模块、24安全需求可追踪、STRIDE 六类、≥20功能测试及≥5安全测试、Bandit 高危整改和部署检查；均待实施。
