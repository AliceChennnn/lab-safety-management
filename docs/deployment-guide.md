# M4 华为云部署与运维手册

正式发布 SHA：`2ee8d02b046a26c7cae873c3d11bb9f010035cce`。Ubuntu 独立VM全量1637/1637通过（EV-23）。2026-12-22完成首次正式发布，38项迁移、真实课堂HTTPS、安全黑盒、备份和隔离恢复、HSTS及首次自动备份均有记录（EV-24～31、EV-33/34）。本手册规定维护窗口操作与验收方法，发布执行须按授权窗口开展。

[验证证据索引](verification/evidence-index.md) · [历史部署工程记录（#86固定版本）](https://github.com/AliceChennnn/lab-safety-management/blob/01875bb37cecc5b9229310067d3cd274be440fcf/docs/deployment-guide.md)

## 0. 最终架构、访问方式及环境

![SD-08 部署架构与课堂访问](img/deployment.svg)

课堂浏览器使用 `https://lab-safety.classroom.local:18443`，Windows hosts 将课堂域名解析至127.0.0.1；本机SSH本地转发仅监听127.0.0.1:18443，经受控SSH到ECS回环443。Nginx 终止TLS，代理至回环8001的Gunicorn/Django WSGI，MySQL仅本机连接。实际 Nginx 仅监听 127.0.0.1:80/443，回环80返回301至HTTPS。课堂公网仅开放受控SSH，不开放80/443/18443/8001/3306/33060。Windows隧道实测TLS1.3、登录页200（EV-26）。

| 环境 | 配置与验证范围 |
|---|---|
| 目标ECS | 华为云 Ubuntu 22.04.5 LTS x86_64，约1.7GiB内存、40GB ext4、2GiB swap；重启及MySQL/SSH/Nginx基础服务已核验 |
| 实际运行时 | Python3.13.18、Django5.2.20、mysqlclient2.3.2、Gunicorn27.0.1已安装在发布独立venv，pip check通过（EV-24） |
| 数据库 | MySQL8.0.46/InnoDB，Django配置READ COMMITTED；独立Ubuntu 24.04.5 LTS aarch64 的MySQL环境检查值 REPEATABLE-READ，应用连接隔离级别无独立实测日志 |
| 课堂配置 | 实际使用1 sync worker、1 thread的受管drop-in；通用仓库模板2 worker，保留--no-control-socket |
| 客户端 | Windows hosts受管块、CurrentUser根证书存储安装课堂CA，本机SSH隧道访问；临时证书有效期至北京时间2026-12-28 16:27:51，覆盖2026-12-28上午课堂汇报，逾期前更换并重新核验 |

证书私钥、密码、生产密钥及真实服务器标识均由受控渠道管理。B 线材料05、EV-18/19保留环境准备及访问验证证据。实际首发及补充验收证据 EV-24～31、EV-33/34；EV-10/16/23 分别对应独立Linux、历史候选配置检查及冻结版Ubuntu集成。

## 1. 部署目标、路径契约与隔离边界

| 项目 | 本项目（lab-safety-management） | 隔离要求 |
| --- | --- | --- |
| 发布根目录 | `/opt/lab-safety/releases/<SHA>` | 每个固定 SHA 独立目录，不覆盖旧版本 |
| 代码目录 | `/opt/lab-safety/releases/<SHA>/app/`，应用入口统一为 `/opt/lab-safety/current/app/` | 不复用既有应用/旧 Demo 目录，不覆盖其代码 |
| 当前版本软链接 | `/opt/lab-safety/current` → `/opt/lab-safety/releases/<SHA>`（不包含末尾 `/app`） | 原子切换；回滚只切回旧 release 目录 |
| Python 虚拟环境 | `/opt/lab-safety/releases/<SHA>/venv/`，运行时统一使用 `/opt/lab-safety/current/venv/bin/` | 每个版本独立 Python 3.13 环境，保留旧 venv 以便回滚 |
| 运行身份 | 系统用户/组 `lab-safety`，禁止登录 | 非 root，Web、调度器、备份任务均使用该用户 |
| WSGI | `/opt/lab-safety/current/venv/bin/gunicorn` 启动 `config.wsgi:application`，绑定 `127.0.0.1:8001` | 只监听回环，不公网暴露；启用前确认端口空闲 |
| systemd | `lab-safety-web`、`lab-safety-due-events`、`lab-safety-reminders`、`lab-safety-backup` 及各自 timer | 单元名独立，不改动既有应用/旧 Demo 单元 |
| Nginx | 独立 `sites-available/lab-safety.conf`，独立 `server_name` 和证书 | 不改默认站点/既有应用站点；HTTPS 使用独立 `server_name` |
| MySQL | 独立数据库 `lab_safety_prod`，InnoDB/utf8mb4 | 不复用既有应用/旧 Demo 数据库；不改变 MySQL 全局配置 |
| MySQL 账号 | `lab_safety_app`（DML）、`lab_safety_migrator`（DDL）、`lab_safety_backup`（只读备份）、`lab_safety_restore`（仅 `lab_safety_restore_*` 临时库） | 均为本机 `127.0.0.1` 最小权限账号，不使用 root |
| 静态文件 | `/opt/lab-safety/releases/<SHA>/staticfiles/`，Nginx 读取 `/opt/lab-safety/current/staticfiles/` | 随 release 版本化的独立静态资源目录，`lab-safety:www-data 2750`；切换/回滚 `current` 时代码、venv 与静态资源同步切换；不影响既有应用静态目录 |
| 备份 | `/var/backups/lab-safety`，权限 0700 | 属主/组 `lab-safety:lab-safety`；备份与校验文件 0600，仅服务账号可读，不提交仓库 |

**路径契约（全手册、systemd 和脚本共用）：**

```text
/opt/lab-safety/releases/<SHA>/app/manage.py
    == /opt/lab-safety/current/app/manage.py
/opt/lab-safety/releases/<SHA>/venv/bin/python
    == /opt/lab-safety/current/venv/bin/python
/opt/lab-safety/releases/<SHA>/staticfiles/
    == /opt/lab-safety/current/staticfiles/
```

每个 release 的 `app/`、`venv/` 与 `staticfiles/` 一起保留；`current` 是唯一原子切换点，不得只替换 `app` 或单独覆盖共享静态目录。Nginx 只被允许穿过 `/opt/lab-safety`、`/opt/lab-safety/releases`、release 根目录和 `staticfiles/` 读取静态文件；`app/` 和 `venv/` 仍为 `root:lab-safety 0750`，Nginx 不可读取。

禁止将 `/opt/lab-safety/current` 指向 `releases/<SHA>/app`，否则会重复拼接 `app` 路径。

## 2. 发布前置条件

### 2.1 发布条件

固定发布 SHA 已由 A 确认。目标 ECS 已完成首次发布；启动正式部署前核验证书有效期、维护权限、授权窗口、真实路径及端口，确保应用与已有服务隔离。原有旧实验项目已按 B 线记录备份、验证并停用，保留记录和数据。正式发布命令与实际结果由维护人员记录。

### 2.2 课堂配置条件

采用 B 线脱敏包中的课堂站点 profile、systemd 资源 drop-in 与 Windows 访问辅助脚本。具体配置由维护人员在正式窗口安装与校验，避免将环境文件、CA私钥或登录凭据提交仓库。正式 Django 业务站点已通过真实HTTPS黑盒及浏览器自动化（EV-27/28）。

### 2.3 维护窗口停损与人工确认点

以下任一情况出现时必须停止，不得跳过后继续发布：

- 固定 SHA 与评审通过版本不一致、工作区有未评审改动、只读预检发现端口/服务/既有应用归属不明，或 8001/443/证书存在未处理冲突。
- `pip check`、`manage.py check`、迁移、`nginx -t`、服务启动或只读核验任一步骤失败；迁移前发现破坏性或不可逆变更且未获 A/C 书面确认。
- 发布前备份未生成、校验失败或无法读取；升级时旧服务未停止或旧版本 release/venv 未保留。
- 环境变量缺失、数据库不是 `lab_safety_prod`、连接非本机数据库或使用未授权数据库账号。
- 发布后出现持续 5xx、权限/静态资源错误、调度器异常，或既有应用只读探针/原有服务状态相比基线异常。

人工确认点（每点由维护负责人确认后才进入下一步，不引入自动生产切换）：

1. 只读预检输出已保存，既有应用（若存在；可能为旧 Demo）单元/端口/探针/数据库基线和回滚路径已记录。
2. 固定 SHA 已核对，release 目录和独立 venv 创建完成，`pip check` 通过，旧版本 release/venv 保留。
3. 生产环境文件、systemd 配置和数据库权限已核对；数据库迁移账号与应用账号分离。
4. 迁移前备份已生成并校验通过（首次部署确认目标库为空并留存空库基线备份；升级必须留存生产库备份）。
5. 迁移、`check --database default`、静态资源收集成功；`check --deploy` 的 W004 已记录，正式环境后续复验须达到无错误、无警告，EV-33已通过。
6. 首次发布在生产配置检查后、迁移前建立 `current`，保持 Web/timer 停止；升级在迁移和静态资源完成后切换旧 `current`，先确认回滚目标及数据库兼容性。Web 启动后完成 Nginx/HTTPS 冒烟。
7. Nginx 验证通过后才启用定时任务；发布后只读核验、调度幂等性检查和既有应用复测通过。
8. 备份/隔离恢复演练输出已脱敏保存；任何失败记录在证据表并保留现场。

发布记录必须保存 `git rev-parse HEAD` 的完整固定 SHA、上一版 SHA、备份文件路径与校验值、迁移前后 `django_migrations` 数量和实际命令输出摘要（脱敏）。

### 2.4 既有应用处置决策流程（只读预检后执行）

旧实验项目已按维护记录停用，旧应用文件、lab4 数据库及退役备份保持隔离（EV-18/25）。以下流程适用于未来再次遇到既有应用时。发现既有应用或既有数据库时，严格按以下顺序决策，不得先操作后补确认：

1. **只读核查既有应用及数据库**：记录 systemd 单元、进程/PID/用户、目录、虚拟环境、监听端口/Unix socket、Nginx server 块与证书、数据库名/大小/表数量、访问 URL/探针及资源占用；只读保存输出，不启动、停止、修改或删除任何对象。
2. **确认是否仍在使用**：结合进程/服务活动、日志、端口流量、数据库连接、课程/团队负责人说明，确认它是仍在使用的应用、仅保留但未运行，还是确认已废弃的旧 Demo；无法确认时按“仍在使用/归属不明”处理并停止发布。
3. **如果仍在使用，制定隔离共存方案**：确认新站点 `server_name`/端口/目录/用户/数据库/账号与既有应用无冲突，必要时调整本方案端口或上线窗口，经 A/C 及维护负责人确认后才能继续；不得复用其目录、端口、数据库名、账号或 Nginx 配置数据。
4. **如果确认不再使用，经 B 及团队确认并完成必要备份后，可以停用**：必须取得明确书面确认（含具体对象与范围），先完成应用目录/配置/数据库的必要备份并验证可恢复条件；不得仅凭本次部署预检自动判定可停用。
5. **未经明确确认不得覆盖、删除、卸载既有应用或数据库**；不得修改既有 Nginx 站点、systemd 单元、MySQL 全局配置、账号或数据目录。
6. **停用不等于删除，优先保留可恢复条件**：停用仅可停止对应服务/禁用自启或隔离入口，保留应用文件、配置、备份、数据库与日志；未经单独确认不得执行卸载、删库、删目录或清理备份。

## 3. 只读复核（维护窗口第一步）

先只读执行并保存输出，**不要**直接复制模板覆盖任何现有配置：

```bash
# 在仓库工作副本中
bash deploy/scripts/preflight-readonly.sh | tee /tmp/lab-safety-preflight-$(date +%Y%m%d-%H%M%S).txt
```

另外人工记录：

```bash
sudo systemctl status nginx --no-pager
sudo systemctl status mysql --no-pager
sudo nginx -T
ss -ltnp
ps -eo user,pid,ppid,cmd | grep -Ei 'nginx|mysql|uwsgi|gunicorn|python'
```

确认并记录：

1. 只读核查并记录目标服务器上是否存在既有应用或旧课程 Demo；若存在，记录其服务、进程、监听端口/Unix socket、应用目录、虚拟环境、Nginx 配置、数据库、账号和访问 URL，把只读探针 URL 保存下来作为部署后复测基准；若不存在或未运行，也记录核查结论。不得猜测或沿用此前 Lab4 本地课程实验环境的服务名、目录、端口、数据库名、资源占用及 Nginx 配置数据。
2. 8001 未被占用，443 未被其他站点占用或已明确共存方案；新 `server_name` 不与现有站点冲突。
3. `/opt/lab-safety`、`/etc/lab-safety`、`/var/lib/lab-safety`、`/var/backups/lab-safety` 不存在（或已确认是旧的本项目实例）；首次部署时记录 `current` 尚不存在。
4. MySQL 版本、`@@default_storage_engine`、`@@global.transaction_isolation`；不修改全局配置。Django 连接已配置 `READ COMMITTED`。
5. 现有 Nginx 配置备份位置与回滚路径（只读检查后，在修改前由 root 保存时间戳副本，例如 `/root/nginx-backup-YYYYMMDD.tgz`，不要写入仓库）。

## 4. 准备固定 SHA 发布版本与运行环境（不切换 current）

以下命令在确认维护窗口后以 root 执行；若路径已存在须先确认归属，不能直接覆盖。**先导出固定 SHA 代码，再创建独立 venv 并从显式 release 路径安装依赖**，不能在 `current` 尚未建立时引用 `current/app`。

```bash
# 先由维护负责人确认评审通过并已合并的固定 SHA
release_sha=2ee8d02b046a26c7cae873c3d11bb9f010035cce
release_root="/opt/lab-safety/releases/${release_sha}"
```

### 4.1 创建非 root 服务用户和隔离目录

```bash
getent group lab-safety >/dev/null || groupadd --system lab-safety
id -u lab-safety >/dev/null 2>&1 || useradd --system \
  --gid lab-safety --home-dir /opt/lab-safety --shell /usr/sbin/nologin lab-safety

install -d -o root -g lab-safety -m 0755 /opt/lab-safety /opt/lab-safety/releases
install -d -o root -g lab-safety -m 0750 /etc/lab-safety
install -d -o lab-safety -g lab-safety -m 0700 /var/backups/lab-safety
install -d -o root -g root -m 0700 /var/lib/lab-safety /var/lib/lab-safety/deploy-configs
```

`/var/lib/lab-safety/deploy-configs/<完整release SHA>/` 只保存随 release 回滚的部署配置快照（systemd 单元/drop-in、Nginx 站点配置与启用状态、元数据及 SHA256 清单），不保存 `/etc/lab-safety/` 下任何环境文件、数据库凭据或 TLS 私钥；不得把其中内容上传到 GitHub 或公开位置。

### 4.2 导出固定 SHA 并创建该版本独立虚拟环境

```bash
# 从已评审合并的固定 SHA 导出；必须使用完整 SHA，不使用未提交工作区
test -n "${release_sha}"
test ! -e "${release_root}"
install -d -o root -g lab-safety -m 0755 "${release_root}"
git archive --prefix=app/ "${release_sha}" | tar -x -C "${release_root}"
test -f "${release_root}/app/manage.py"
test -f "${release_root}/app/deploy/requirements-production.txt"

chown -R root:lab-safety "${release_root}/app"
chmod -R g+rX,o-rwx "${release_root}/app"
install -d -o lab-safety -g www-data -m 2750 "${release_root}/staticfiles"
```

系统 Python 3.10 若被既有应用或旧 Demo 使用则保留，**不要**修改 `/usr/bin/python3`、alternatives 或既有应用 venv（未确认归属前不得替换）。先检查是否已有 `python3.13`：

```bash
python3.13 --version
python3.10 --version
```

若尚无 Python 3.13，经确认后二选一：

- **deadsnakes PPA（需要网络及软件源审批）**：安装 `python3.13`、`python3.13-venv`、`python3.13-dev`、`build-essential`、`pkg-config`、`default-libmysqlclient-dev`；不更改系统默认 `python3`。
- **源码安装到独立前缀**（如 `/opt/python3.13`）：使用 `./configure --prefix=/opt/python3.13 --enable-optimizations` 和 `make altinstall`，不覆盖 `/usr/bin`；同样准备 mysqlclient 构建依赖。

**导出代码之后**，在该固定 SHA 的 release 目录内创建独立 venv，并从显式 release 路径安装生产依赖（不经过 `current`）：

```bash
python3.13 -m venv "${release_root}/venv"
"${release_root}/venv/bin/python" -m pip install --upgrade pip
"${release_root}/venv/bin/python" -m pip install \
  -r "${release_root}/app/deploy/requirements-production.txt"
"${release_root}/venv/bin/python" -m pip check
"${release_root}/venv/bin/python" --version
"${release_root}/venv/bin/python" -m pip freeze | sudo tee /root/lab-safety-requirements-${release_sha}.txt >/dev/null
chown -R root:lab-safety "${release_root}/venv"
chmod -R g+rX,o-rwx "${release_root}/venv"
```

记录 `pip freeze` 输出（不含凭据）作为发布证据；不要执行在仓库 `.venv` 中。每个 release 保留自己的 `venv`，后续升级不会覆盖旧版本依赖，回滚时旧 release 目录和旧 venv 均保持可用。

### 4.3 环境文件与数据库客户端配置（在任何迁移/备份前创建）

```bash
install -o root -g lab-safety -m 0640 /dev/null /etc/lab-safety/lab-safety.env
install -o root -g lab-safety -m 0640 /dev/null /etc/lab-safety/backup-my.cnf
install -o root -g root -m 0600 /dev/null /etc/lab-safety/migrator-my.cnf
install -o root -g root -m 0600 /dev/null /etc/lab-safety/restore-admin-my.cnf
# 分别按 deploy/env/lab-safety.env.example、deploy/mysql/backup-my.cnf.example、
# deploy/mysql/migrator-my.cnf.example、deploy/mysql/restore-admin-my.cnf.example 填写。
```

现场生成 `DJANGO_SECRET_KEY` 和数据库密码；建议使用 `python3.13 -c "import secrets; print(secrets.token_urlsafe(32))"` 生成仅含 URL-safe 字符的随机值。**环境文件必须同时兼容 systemd `EnvironmentFile` 和 POSIX shell `.` 解析**：

- 每行仅使用 `KEY=value`，不写 `export`，不使用引号、空格、反引号、`${}`/`$(...)` 或行尾 `#` 注释。
- 值优先使用字母、数字、`-`、`_`、`.`、`:`、`/`；不要包含空白或 shell 特殊字符。
- 文件权限为 `0640 root:lab-safety`，普通用户和 Web 进程不可写。
- 真实密码、密钥不进命令行参数、聊天记录、仓库或日志；检查时只输出变量名/状态，不输出值。

`DJANGO_ALLOWED_HOSTS` 只填实际域名；`DJANGO_CSRF_TRUSTED_ORIGINS` 必须是 `https://域名`（不带末尾 `/`、路径或通配符）。`DJANGO_TRUSTED_PROXY_IPS=127.0.0.1,::1` 显式声明单层本机 Nginx 代理地址；默认空列表时不信任任何转发客户端 IP 头，非可信直连请求即使伪造 `X-Lab-Safety-Client-IP` 也只按 `REMOTE_ADDR` 记录审计来源 IP。`DJANGO_STATIC_ROOT=/opt/lab-safety/current/staticfiles` 仅作为共享环境文件的默认值；所有 `collectstatic` 命令必须在进程中显式覆盖为 `DJANGO_STATIC_ROOT="${release_root}/staticfiles"`，让静态资源在切换 `current` 前生成到目标 release 目录。首次证书验证前 `DJANGO_SECURE_HSTS_SECONDS=0`。`config/production_settings.py` 会拒绝：

- `DEBUG=1/true/yes/on` 等任意启用写法、过短或占位 `DJANGO_SECRET_KEY`；
- 空/通配 `ALLOWED_HOSTS`、不安全或非精确的 `CSRF_TRUSTED_ORIGINS`、关闭 HTTPS 重定向、非法 HSTS 组合；
- 相对路径、根目录、`..` 或项目源码树内的 `DJANGO_STATIC_ROOT`；
- 缺失或不安全的数据库配置：`MYSQL_DATABASE` 必须为 `lab_safety_prod`，`MYSQL_USER` 仅允许 `lab_safety_app`（迁移时显式覆盖为 `lab_safety_migrator`），`MYSQL_HOST` 必须是本机回环地址，端口必须合法，密码必须达到最小长度且不能是占位值；`DJANGO_TRUSTED_PROXY_IPS` 中任一项不是合法 IPv4/IPv6 地址也会明确拒绝。任何缺失或错误配置都会在执行命令前以 `ImproperlyConfigured` 明确失败，不会静默回退到开发配置。

环境文件可在不输出值的条件下做 shell/systemd 解析预检：

```bash
sudo -u lab-safety bash -n /etc/lab-safety/lab-safety.env
```

**所有 Django 管理命令必须显式加载 `/etc/lab-safety/lab-safety.env` 且使用 `--settings=config.production_settings`**。systemd 单元通过 `EnvironmentFile=/etc/lab-safety/lab-safety.env` 和 `Environment=DJANGO_SETTINGS_MODULE=config.production_settings` 加载；手工命令使用下一节的显式 `env -i` + `. /etc/lab-safety/lab-safety.env` 形式，避免继承开发 shell 的环境变量。

## 5. 数据库初始化、发布前备份与迁移

### 5.1 创建独立数据库和最小权限账号

以本机 MySQL 管理入口创建独立数据库和四个最小权限账号（应用、迁移、备份、隔离恢复）；将模板中的占位密码替换为维护窗口现场生成的值，执行后不要把填好密码的 SQL 保存到仓库。`CREATE USER IF NOT EXISTS` 不会自动轮换已有账号密码，重复执行前按 `ALTER USER` 单独处理：

```bash
# 在交互式 mysql 会话中按 deploy/mysql/create-database-and-users.sql.example 执行。
```

核对（`lab_safety_restore` 只应看到 `lab_safety_restore_*` 数据库范围，不能访问 `lab_safety_prod` 或既有应用/旧 Demo 数据库）：

```sql
SHOW GRANTS FOR 'lab_safety_app'@'127.0.0.1';
SHOW GRANTS FOR 'lab_safety_migrator'@'127.0.0.1';
SHOW GRANTS FOR 'lab_safety_backup'@'127.0.0.1';
SHOW GRANTS FOR 'lab_safety_restore'@'127.0.0.1';
SHOW CREATE DATABASE lab_safety_prod;
```

### 5.2 迁移前备份与数据库基线

无论首次部署还是升级，迁移前都必须完成备份或空库基线记录；升级时的生产备份是强制停损点。

- **首次部署（数据库为空）**：在迁移前记录空库状态并执行一次基线逻辑备份，验证备份脚本、备份账号与 `/var/backups/lab-safety` 可用；备份成功后记录文件路径与 `.sha256` 校验结果。
- **后续升级（数据库已有业务数据）**：在停止 Web 与定时任务后、执行迁移前，必须使用**旧版本仍在使用的 release 脚本**完成逻辑备份并校验 `.sha256`；备份失败或校验失败不得继续迁移。

```bash
# 使用显式 release 路径执行脚本（当前可能尚未切换到新版本）；不要输出配置密码。
sudo runuser -u lab-safety -- env \
  BACKUP_MY_CNF=/etc/lab-safety/backup-my.cnf \
  BACKUP_DIR=/var/backups/lab-safety \
  MYSQL_DATABASE=lab_safety_prod \
  RETENTION_DAYS=14 \
  /bin/bash "${release_root}/app/deploy/scripts/backup-mysql.sh"
sudo ls -l /var/backups/lab-safety
```

升级时若 `current` 仍指向旧版本，将上面脚本路径替换为 `/opt/lab-safety/current/app/deploy/scripts/backup-mysql.sh`，并保留旧版本 `.sql.gz` 与 `.sha256` 作为回滚依据。

### 5.3 首次部署操作顺序

首次部署没有旧 `current`，本项目 Web 与三个 timer 均保持停止。按实际首次发布顺序，先以显式 release 路径检查生产设置，再原子建立 `current`，随后空库备份、迁移、静态资源、受控初始化及启动。升级时不得提前切换已运行版本的 `current`，见 5.4。

1. 完成第 4 节的固定 SHA release、该版本 venv、环境文件和数据库账号准备。
2. 使用**显式 release 路径**做生产配置检查（尚不依赖 `current`）：

```bash
sudo env RELEASE_ROOT="${release_root}" bash -c '
  set -euo pipefail
  set -a; . /etc/lab-safety/lab-safety.env; set +a
  exec "$RELEASE_ROOT/venv/bin/python" "$RELEASE_ROOT/app/manage.py" \
    check --deploy --settings=config.production_settings
'
```

3. 配置检查完成并记录 W004 后，原子建立 `current` 软链接，使其指向**release 根目录**而非 `/app`；确认 `/opt/lab-safety/current/app/manage.py` 与 `/opt/lab-safety/current/venv/bin/python` 均存在：

```bash
ln -sfn "${release_root}" /opt/lab-safety/current.new
mv -Tf /opt/lab-safety/current.new /opt/lab-safety/current
readlink -f /opt/lab-safety/current
test -f /opt/lab-safety/current/app/manage.py
test -x /opt/lab-safety/current/venv/bin/python
```

4. 执行5.2的迁移前基线备份（`backup-mysql.sh`），从 `lab-safety` 可进入的目录（如 `/tmp`）调用脚本，确认备份文件和 `.sha256` 存在且校验通过。正式发布的空库备份在移至 `/tmp` 后重新核验成功（EV-25）。
5. 以**迁移账号**执行迁移（显式加载生产环境文件、显式 settings 模块；`current` 此时已指向本版本）：

```bash
sudo bash -c '
  set -euo pipefail
  set -a; . /etc/lab-safety/lab-safety.env; set +a
  export MYSQL_USER=lab_safety_migrator
  MYSQL_PASSWORD="$(sed -n "s/^password=//p" /etc/lab-safety/migrator-my.cnf)"
  export MYSQL_PASSWORD
  exec runuser -u lab-safety --preserve-environment -- \
    /opt/lab-safety/current/venv/bin/python \
    /opt/lab-safety/current/app/manage.py migrate --noinput \
    --settings=config.production_settings
'
```

6. 使用**应用账号**做数据库检查（从环境文件加载 `MYSQL_USER=lab_safety_app`，不覆盖为迁移账号）；同时用 `information_schema` 核对业务表均为 InnoDB，记录迁移前后 `django_migrations` 数量。日常 Web 服务环境中的 `MYSQL_USER` 必须保持 `lab_safety_app`：

```bash
sudo -u lab-safety env -i \
  PATH=/opt/lab-safety/current/venv/bin:/usr/local/bin:/usr/bin:/bin \
  HOME=/tmp LANG=C.UTF-8 \
  bash -c '
    set -euo pipefail
    set -a; . /etc/lab-safety/lab-safety.env; set +a
    exec /opt/lab-safety/current/venv/bin/python \
      /opt/lab-safety/current/app/manage.py check --database default \
      --settings=config.production_settings
  '
```

7. 迁移与检查通过后收集静态资源到**当前 release 自己的 `staticfiles/`**（显式覆盖 `DJANGO_STATIC_ROOT`，不写入代码目录或共享目录）：

```bash
sudo -u lab-safety env -i \
  RELEASE_ROOT="${release_root}" \
  PATH=/opt/lab-safety/current/venv/bin:/usr/local/bin:/usr/bin:/bin \
  HOME=/tmp LANG=C.UTF-8 \
  bash -c '
    set -euo pipefail
    set -a; . /etc/lab-safety/lab-safety.env; set +a
    export DJANGO_STATIC_ROOT="${RELEASE_ROOT}/staticfiles"
    exec /opt/lab-safety/current/venv/bin/python \
      /opt/lab-safety/current/app/manage.py collectstatic --noinput --clear \
      --settings=config.production_settings
  '
sudo chgrp -R www-data "${release_root}/staticfiles"
sudo chmod -R g+rX,o-rwx "${release_root}/staticfiles"
sudo find "${release_root}/staticfiles" -type d -exec chmod 2750 {} +
sudo find "${release_root}/staticfiles" -type f -exec chmod 0640 {} +
```

确认 `${release_root}/staticfiles` 属主 `lab-safety:www-data`、目录 `2750`（setgid 便于新文件归组）、文件 `0640`（允许 www-data 读取）且无目录列表；首次发布 `collectstatic` 失败必须保持 Web/timer 停止，不得启用服务。确认 `/opt/lab-safety/current/staticfiles/` 与 Nginx 读取路径一致，完成第5.6节初始化后再进入第 6 节启动 Web，Nginx 验证通过后才启用定时任务。

### 5.4 后续升级操作顺序

升级时 `current` 仍指向旧版本，旧版本继续提供服务直到维护窗口停止点；**不要先切 `current` 再迁移**。

1. 按 4.2 导出新固定 SHA 到新 release 目录并创建独立 venv，完成 `pip check`；此时不改变 `current`。
2. 使用**新 release 显式路径**做配置检查（不读 `current`）：

```bash
sudo env RELEASE_ROOT="${release_root}" bash -c '
  set -euo pipefail
  set -a; . /etc/lab-safety/lab-safety.env; set +a
  exec "$RELEASE_ROOT/venv/bin/python" "$RELEASE_ROOT/app/manage.py" \
    check --deploy --settings=config.production_settings
'
```

3. 进入维护静默状态：先停止 Web 接收新写入，再停止三个 timer，并等待已启动的 due-events/reminders/backup oneshot 自然结束；确认无 active/activating 状态且无残留业务进程后才进入备份。必须使用静默脚本并设置等待超时（默认 90s）：若后台任务超时未结束，脚本非零退出并停止发布，由维护负责人人工处理，**不得继续备份或迁移**（保留旧版本 release 和 venv）：

```bash
sudo bash "${release_root}/app/deploy/scripts/stop-services-safe.sh"
```

4. 按 5.2 使用**旧版本 `current/app/deploy/scripts/backup-mysql.sh`**完成生产库备份并校验 `.sha256`；失败立即停止并恢复旧服务。
5. 使用**新 release 显式路径**和迁移账号执行迁移，随后使用**新 release 显式路径**和应用账号执行 `check --database default`，核对 InnoDB 与迁移数量；任一步失败停止，不切换 `current`，按 9.3 评估回滚：

```bash
sudo env RELEASE_ROOT="${release_root}" bash -c '
  set -euo pipefail
  set -a; . /etc/lab-safety/lab-safety.env; set +a
  export MYSQL_USER=lab_safety_migrator
  MYSQL_PASSWORD="$(sed -n "s/^password=//p" /etc/lab-safety/migrator-my.cnf)"
  export MYSQL_PASSWORD
  exec runuser -u lab-safety --preserve-environment -- \
    "$RELEASE_ROOT/venv/bin/python" "$RELEASE_ROOT/app/manage.py" migrate --noinput \
    --settings=config.production_settings
'
sudo -u lab-safety env -i \
  RELEASE_ROOT="${release_root}" \
  PATH="${release_root}/venv/bin:/usr/local/bin:/usr/bin:/bin" \
  HOME=/tmp LANG=C.UTF-8 \
  bash -c '
    set -euo pipefail
    set -a; . /etc/lab-safety/lab-safety.env; set +a
    exec "$RELEASE_ROOT/venv/bin/python" "$RELEASE_ROOT/app/manage.py" \
      check --database default --settings=config.production_settings
  '
```

6. 使用**新 release 显式路径**收集版本化静态资源到 `${release_root}/staticfiles/`（进程环境覆盖 `DJANGO_STATIC_ROOT`，先不切 `current`，不写共享/旧版本静态目录）；确认权限后，再原子切换 `current` 到新 release 根目录（`readlink -f` 验证指向 `/opt/lab-safety/releases/<SHA>`），并保留旧 release 目录、旧 venv 与旧 `staticfiles/`：

```bash
sudo -u lab-safety env -i \
  RELEASE_ROOT="${release_root}" \
  PATH="${release_root}/venv/bin:/usr/local/bin:/usr/bin:/bin" \
  HOME=/tmp LANG=C.UTF-8 \
  bash -c '
    set -euo pipefail
    set -a; . /etc/lab-safety/lab-safety.env; set +a
    export DJANGO_STATIC_ROOT="${RELEASE_ROOT}/staticfiles"
    exec "$RELEASE_ROOT/venv/bin/python" "$RELEASE_ROOT/app/manage.py" \
      collectstatic --noinput --clear --settings=config.production_settings
  '
sudo chgrp -R www-data "${release_root}/staticfiles"
sudo chmod -R g+rX,o-rwx "${release_root}/staticfiles"
sudo find "${release_root}/staticfiles" -type d -exec chmod 2750 {} +
sudo find "${release_root}/staticfiles" -type f -exec chmod 0640 {} +
# 静态资源收集/权限任一步失败：停止发布，不切换 current，保留旧版本继续服务。

# 升级前先确认旧 release 的配置快照仍可校验；若旧快照缺失/损坏，不得继续覆盖配置。
sudo bash "${release_root}/app/deploy/scripts/verify-config-snapshot.sh" "${previous_release_sha}"

# 使用新 release 的模板更新本项目 systemd 单元、timer 与 Nginx 站点配置（不触碰无关服务）。
sudo install -o root -g root -m 0644 \
  "${release_root}"/app/deploy/systemd/lab-safety-*.service \
  "${release_root}"/app/deploy/systemd/lab-safety-*.timer /etc/systemd/system/
sudo install -o root -g root -m 0644 \
  "${release_root}/app/deploy/nginx/lab-safety.conf" \
  /etc/nginx/sites-available/lab-safety.conf
sudo systemd-analyze verify \
  /etc/systemd/system/lab-safety-web.service \
  /etc/systemd/system/lab-safety-due-events.service \
  /etc/systemd/system/lab-safety-reminders.service \
  /etc/systemd/system/lab-safety-backup.service
sudo nginx -t

# 绑定新 release SHA 的配置快照：必须早于切换 current 和启动新服务，失败则停止发布。
sudo bash "${release_root}/app/deploy/scripts/snapshot-deployment-config.sh" "${release_sha}"
sudo bash "${release_root}/app/deploy/scripts/verify-config-snapshot.sh" "${release_sha}"

ln -sfn "${release_root}" /opt/lab-safety/current.new
mv -Tf /opt/lab-safety/current.new /opt/lab-safety/current
readlink -f /opt/lab-safety/current

# 使新 release 的 systemd 配置生效；Nginx 配置有变化时按第 7 节验证后 reload。
sudo systemctl daemon-reload
```

7. 按第 6、7、8 节启动新 Web（`systemctl start lab-safety-web.service`）、验证 Nginx/HTTPS（含新版本静态资源）后再启用定时任务。`current` 原子切换同时切换 `app`、`venv` 与 `staticfiles`；需要回滚时按 9.3 使用 `rollback-release.sh` 按顺序恢复旧 release 代码、依赖、静态资源及与旧 SHA 绑定的 systemd/Nginx 配置，无需重新安装旧版依赖或重新生成静态资源。若旧版本静态资源或配置快照恢复验证失败，保持 Web 与定时器停止，不得继续强推。

### 5.5 环境变量加载与 settings 约定

- `migrate`：**必须**显式加载 `/etc/lab-safety/lab-safety.env`、`DJANGO_SETTINGS_MODULE=config.production_settings`、显式 `--settings=config.production_settings`，并仅在该进程将 `MYSQL_USER` 覆盖为 `lab_safety_migrator`；密码从 `root:root 0600` 的 `/etc/lab-safety/migrator-my.cnf` 在 root shell 内读取，不打印、不导出到持久环境。
- `check --database default`：加载生产环境文件和 `--settings=config.production_settings`，使用环境文件中的 `MYSQL_USER=lab_safety_app`。
- `collectstatic`：加载生产环境文件和 `--settings=config.production_settings`，不连接数据库写入。
- `check --deploy`：加载生产环境文件和 `--settings=config.production_settings`；首轮 HSTS=0 的 `security.W004` 按计划记录，不能据此宣称 HTTPS/HSTS 验收通过。
- `process_due_events`、`send_business_reminders`：systemd 单元明确设置 `EnvironmentFile=/etc/lab-safety/lab-safety.env`、`Environment=DJANGO_SETTINGS_MODULE=config.production_settings`，并在 `manage.py ... --settings=config.production_settings` 中再次显式指定；禁用时不得手工裸跑无生产设置的命令。
- 任何命令不得使用 `config.settings` 或开发 `.env` 作为生产入口；生产设置会拒绝非 `lab_safety_prod` 数据库、非回环数据库地址和未授权数据库账号。

### 5.6 应用账号与演示数据首次初始化

完成迁移后、启动 Web 和 timers 前创建应用层初始管理账号。正常空库使用 `create_platform_admin <用户名> --settings=config.production_settings`，在生产环境文件已加载、以 `lab-safety` 身份运行的安全交互终端中执行，命令通过 `getpass` 两次输入并验证口令，由 `accounts.services.create_platform_admin` 创建 ADMIN 账号、记录审计。使用8～128字符、至少含字母和数字的独立随机口令；管理账号和 BUSINESS 账号分离。Django `createsuperuser` 已被禁止，勿直接改数据库角色或哈希。

课堂首次发布采用经 A 授权的 `seed_acceptance_data --cloud-demo` 作为替代初始化路径（先不要单独创建管理员，以免非空库拒绝）。命令要求生产设置、专用生产库、完整迁移及显式一次性 `LAB_SAFETY_ACCEPTANCE_SEED=cloud-demo` guard；经受限一次性环境文件注入 `LAB_SAFETY_ACCEPTANCE_PASSWORD`，保持 Web/timers 停止，命令使用应用账号及业务服务生成账号和演示事实。完成标志和既有业务数据检查防止重复初始化。若失败须保留现场并检查，禁止覆盖非空库。实际生成12用户、4实验室、16设备、7预约；管理员由seed创建，1个演示账号禁用、11个启用（EV-25）。一次性环境文件已删除且运行时环境无seed变量。

演示账号依用途由 B 通过受控渠道交付 A/C；共享演示口令只适用于受控课堂数据，服务器凭据副本 root:root 0600，Windows副本限制ACL。不在命令行、日志、截图、文档或聊天中记录密码、Session或CSRF值；课堂结束按授权管理演示账号及凭据，关闭隧道。使用受控SSH别名启动 `ssh -N -L 127.0.0.1:18443:127.0.0.1:443 -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -o ServerAliveCountMax=3 lab-safety-cloud`，Windows hosts 和 CurrentUser CA 由维护人员核验后配置，登录页正常方可演示。证书有效期至2026-12-28 16:27:51（UTC+8），满足2026-12-28上午课堂汇报；后续使用须在到期前续签并重新核验信任链。

## 6. systemd 与 Gunicorn（先启动 Web，不同时启用定时器）

从 `deploy/systemd/` 复制以下模板到 `/etc/systemd/system/`，按实际路径/端口核对后再启用：

- `lab-safety-web.service`：以 `lab-safety` 非 root 运行；`WorkingDirectory=/opt/lab-safety/current/app`；Gunicorn 路径 `/opt/lab-safety/current/venv/bin/gunicorn`；通用模板2个 sync worker；课堂使用受管 drop-in 覆盖为1个 worker、1 thread，保留完整 ExecStart 参数及 --no-control-socket；绑定 `127.0.0.1:8001`；超时 30s；日志写入 journal；`ProtectSystem=strict`、`PrivateTmp`、内存限制 512M。生产固定 **Gunicorn 27.0.1**（包含 27.0.0 的 HTTP 协议解析/请求边界修复与 27.0.1 的 keep-alive/ASGI 修复；27.0.0 完整修复记录、CVE 与独立兼容性证据见附录 A）。27.x 默认启用本地控制 socket，而服务以只读的 `/opt/lab-safety` 为家目录并启用 `ProtectSystem=strict`，因此显式添加 `--no-control-socket`，避免控制 socket 不可写并减少本地管理面；**该参数在旧版 Gunicorn 23.0.0 中不存在，必须与 systemd 配置快照一起按 release 回滚，不能只切 `current` 软链接**（详见 9.3）。
- `lab-safety-due-events.service` + `.timer`：每分钟执行 `/opt/lab-safety/current/venv/bin/python /opt/lab-safety/current/app/manage.py process_due_events --batch-size 25 --max-batches 10 --settings=config.production_settings`，负责业务自然到期；单次超时 50s；服务为 oneshot。
- `lab-safety-reminders.service` + `.timer`：每分钟执行 `/opt/lab-safety/current/venv/bin/python /opt/lab-safety/current/app/manage.py send_business_reminders --batch-size 25 --settings=config.production_settings`，独立于 Web 请求和自然到期任务；单次超时 50s；服务为 oneshot。
- `lab-safety-backup.service` + `.timer`：以 `lab-safety` 非 root 身份每日 03:30 执行 `/opt/lab-safety/current/app/deploy/scripts/backup-mysql.sh`，写入 `/var/backups/lab-safety`；只读取 `/etc/lab-safety/backup-my.cnf`；不加载 Web 环境变量文件。

验证并仅启动 Web（**定时任务延后到第 8 节 Nginx 验证通过后启用**）：

```bash
sudo cp deploy/systemd/lab-safety-*.service deploy/systemd/lab-safety-*.timer /etc/systemd/system/
sudo chmod 0644 /etc/systemd/system/lab-safety-*.service /etc/systemd/system/lab-safety-*.timer
# 此处安装 B 线课堂受管 drop-in，再验证实际生效的 ExecStart。
sudo systemd-analyze verify /etc/systemd/system/lab-safety-web.service \
  /etc/systemd/system/lab-safety-due-events.service \
  /etc/systemd/system/lab-safety-reminders.service \
  /etc/systemd/system/lab-safety-backup.service
sudo systemctl daemon-reload
sudo systemctl enable --now lab-safety-web.service
sudo systemctl status lab-safety-web.service --no-pager
sudo journalctl -u lab-safety-web.service -n 50 --no-pager
```

核对：`ss -ltnp` 中 8001 只绑定 `127.0.0.1`；`readlink -f /opt/lab-safety/current` 指向本次固定 SHA 的 release 根目录；`/opt/lab-safety/current/app/manage.py` 存在；不要启动、停止或改动既有应用及无关服务。若 `systemd-analyze verify` 因环境差异给出警告，须逐条记录并在维护窗口确认，不能静默忽略关键失败。

## 7. Nginx 反向代理与 HTTPS（Web 启动后、定时任务前）

课堂 profile 取 B 线受管站点配置，server_name 为 lab-safety.classroom.local；生产 ALLOWED_HOSTS 仅该域名，CSRF_TRUSTED_ORIGINS 为 https://lab-safety.classroom.local:18443，可信代理仅实际回环地址。Windows 端使用 B 线 hosts、CurrentUser CA 及本地SSH隧道脚本，连接参数由维护人员通过受控渠道提供；验证本地18443仅回环、证书有效、隧道关闭后监听停止。受管 systemd drop-in 须随 release 配置快照一起保存。

通用模板 `deploy/nginx/lab-safety.conf` 包含独立80→443跳转、443 TLS；课堂实际使用 B 线受管站点配置，仅回环80和443并保留原安全机制、`/static/` 别名、登录端点限流（`20r/m`、`burst=10`）和回环代理头。操作前先备份现有配置，替换 `server_name` 与证书路径后再启用：

```bash
# 仅作为维护窗口参考；先确认 sites-enabled 中没有同名站点或冲突的 default_server。
sudo install -o root -g root -m 0644 /opt/lab-safety/current/app/deploy/nginx/lab-safety.conf /etc/nginx/sites-available/lab-safety.conf
# 编辑 /etc/nginx/sites-available/lab-safety.conf：
#   server_name lab-safety.classroom.local;
#   按课堂受管配置将监听限定为 127.0.0.1:80 和 127.0.0.1:443，80返回301至HTTPS
#   ssl_certificate /etc/nginx/ssl/lab-safety/classroom-fullchain.pem;
#   ssl_certificate_key /etc/nginx/ssl/lab-safety/classroom-privkey.pem;
sudo ln -sfn /etc/nginx/sites-available/lab-safety.conf /etc/nginx/sites-enabled/lab-safety.conf
sudo nginx -t
sudo systemctl reload nginx
```

首次部署在 `/etc/systemd/system/` 与 Nginx 配置均安装且 `nginx -t` 通过后、启用定时任务前，必须保存并校验与固定 release SHA 绑定的配置快照（升级流程见 5.4）：

```bash
sudo bash /opt/lab-safety/current/app/deploy/scripts/snapshot-deployment-config.sh "${release_sha}"
sudo bash /opt/lab-safety/current/app/deploy/scripts/verify-config-snapshot.sh "${release_sha}"
```

快照只包含本项目 systemd service/timer/drop-in、Nginx 站点配置/启用状态和校验清单；不包含 `/etc/lab-safety/` 环境文件、数据库凭据或 TLS 私钥。Nginx 站点继续按“先备份原有配置、只新增独立 `lab-safety.conf`、不覆盖默认站点”的方式管理；停用旧实验项目时也只移除其独立 Nginx 启用链接，不删除原配置、目录或数据库。

Nginx 初步验证（在启用定时任务之前）：

```bash
site_host=lab-safety.classroom.local
# 先按受控渠道取得课堂 CA 公共证书，配置本机信任或使用 --cacert 指定。
curl -sS -D - -o /dev/null --resolve "${site_host}:443:127.0.0.1" "https://${site_host}/login/"
curl -sS -o /dev/null -w 'http_status=%{http_code} redirect=%{redirect_url}\n' \
  --resolve "${site_host}:80:127.0.0.1" "http://${site_host}/"
```

上述命令在 ECS 上检查回环服务；另在 Windows 客户端通过 https://lab-safety.classroom.local:18443/login/ 检查完整隧道链路。确认课堂隧道 HTTPS 登录页返回200、Host 和 HTTPS 重定向保留 :18443、响应头含安全项；ECS回环HTTP返回301至HTTPS；公网HTTP仍关闭。失败则停止，不启用定时任务。注意：

- 不编辑或删除现有既有应用/默认站点配置；如 80/443 已有 `default_server`，只新增独立 `server_name` 的 server 块。模板默认只监听 IPv4；若主机启用 IPv6 且确认需要，再补充 `listen [::]:80;` / `listen [::]:443 ssl http2;` 并用 `nginx -t` 验证，不得盲目 reload。
- `X-Forwarded-Proto` 与 `X-Lab-Safety-Client-IP` 均由 Nginx 用 `$scheme`/`$remote_addr` 覆盖，不能透传客户端伪造值；Nginx 不再使用 `$proxy_add_x_forwarded_for` 透传用户提供的链。Django 仅在直接连接来源 `REMOTE_ADDR` 属于 `DJANGO_TRUSTED_PROXY_IPS` 时解析单值合法 IPv4/IPv6 的 `X-Lab-Safety-Client-IP`；非可信来源或缺失/非法/多值头部时回退为经过校验的 `REMOTE_ADDR`（非法则 `None`），伪造头不能改变审计来源 IP。Gunicorn 仅绑定回环，`config.production_settings` 才信任代理头。
- 静态资源通过 `/opt/lab-safety/current/staticfiles/` 读取，代码、独立 venv 与静态资源随同一个 `current` 软链接同步切换；回滚切回旧 release 即恢复旧静态资源。旧版本静态资源保留策略：保留旧 release 目录（含 `staticfiles/`）直至确认不再需要回滚；回滚后若静态资源 404、权限异常或与新版本不兼容，立即停止 Web/定时任务并保留现场，不得以新版本静态目录临时拼凑。
- 证书 `server_name` 与 `ALLOWED_HOSTS`、`CSRF_TRUSTED_ORIGINS` 三者一致；先确认 HTTPS 证书链有效，再分阶段启用 HSTS：初始保持 `DJANGO_SECURE_HSTS_SECONDS=0`，经发布评审确认后先设置 3600 等较小值并复测，再逐步提高。
- 登录限流阈值为 `20r/m burst=10`；若校园共享出口导致误伤或攻击压力，后续按真实实测与 A/C 评估后调整并记录，不能为通过检查而关闭。
- 若证书目录属主/权限不允许 Nginx 读取，应按证书管理规定处理，不把私钥放宽到全局可读。
- 模板在 `/static/` 单独重复声明 `X-Content-Type-Options`、`X-Frame-Options` 和 `Referrer-Policy`，因为 location 内声明 `add_header` 不会继承 server 级响应头；同时关闭 `autoindex` 并仅使用 `expires` 生成缓存头，避免重复 `Cache-Control`。
- `listen 443 ssl http2;` 兼容维护前历史基线的 Nginx 1.18；若实际版本为 1.25+ 出现弃用提示，经 A/C 确认后按版本改写为 `listen 443 ssl;` + `http2 on;` 并用 `nginx -t` 复测。
- 生产配置安全检查（加载生产环境文件、显式 settings，不触发写操作）：

```bash
sudo -u lab-safety env -i \
  PATH=/opt/lab-safety/current/venv/bin:/usr/local/bin:/usr/bin:/bin \
  HOME=/tmp LANG=C.UTF-8 \
  bash -c '
    set -euo pipefail
    set -a; . /etc/lab-safety/lab-safety.env; set +a
    exec /opt/lab-safety/current/venv/bin/python \
      /opt/lab-safety/current/app/manage.py check --deploy \
      --settings=config.production_settings
  '
```

`check --deploy` 的 warning 须逐条记录；例如 HSTS 在首轮验证前为 0 属预期，不能把 warning 当成通过 HTTPS/HSTS 已验收。

## 8. 启用定时任务与发布后只读核验

Nginx 初步验证通过后，才启用三个定时器，禁止在 Web/Nginx 尚未验证前提前启动定时任务：

```bash
sudo systemctl enable --now lab-safety-due-events.timer lab-safety-reminders.timer lab-safety-backup.timer
sudo systemctl list-timers 'lab-safety-*' --no-pager
SSL_CERT_FILE=/etc/nginx/ssl/lab-safety/classroom-ca.crt \
  bash /opt/lab-safety/current/app/deploy/scripts/verify-deployment.sh lab-safety.classroom.local
```

`verify-deployment.sh` 会在服务、回环端口、HTTPS/跳转、静态资源或基础安全头不符时非零退出；建议使用有 `systemctl`/`journalctl` 只读权限的维护账号执行。脚本只读，不修改服务或数据库。实际课堂回环80提供301。首次使用系统CA运行脚本在TLS校验段失败；仅对验证进程指定课堂CA公钥后复测 rc=0，未禁用TLS校验（EV-26）。该脚本通过不替代 `check --deploy` 无错误、无警告要求。

同时按以下方法核对部署验收项，实际结果及边界见第11节：

1. **无网页访问的调度**：停止页面访问，跨过到期/提醒时间点，查看 `journalctl -u lab-safety-due-events.service` 与 `journalctl -u lab-safety-reminders.service`，确认任务每分钟触发、输出新增数量、退出状态为 0；失败保留日志和非零状态。
2. **定时任务幂等性**：在相同业务时间点重复执行 `process_due_events` 与 `send_business_reminders`（必须用第 5.5 节的生产环境文件和显式 `--settings`，以 `lab-safety` 身份），确认不重复产生自然到期事实、不重复发送提醒、不覆盖已读状态；两次执行之间不修改数据库。

```bash
# 手工复跑同样显式加载生产环境文件和 settings；不要输出环境变量值。
sudo -u lab-safety env -i \
  PATH=/opt/lab-safety/current/venv/bin:/usr/local/bin:/usr/bin:/bin \
  HOME=/tmp LANG=C.UTF-8 \
  bash -c '
    set -euo pipefail
    set -a; . /etc/lab-safety/lab-safety.env; set +a
    exec /opt/lab-safety/current/venv/bin/python \
      /opt/lab-safety/current/app/manage.py process_due_events \
      --batch-size 25 --max-batches 10 --settings=config.production_settings
  '
sudo -u lab-safety env -i \
  PATH=/opt/lab-safety/current/venv/bin:/usr/local/bin:/usr/bin:/bin \
  HOME=/tmp LANG=C.UTF-8 \
  bash -c '
    set -euo pipefail
    set -a; . /etc/lab-safety/lab-safety.env; set +a
    exec /opt/lab-safety/current/venv/bin/python \
      /opt/lab-safety/current/app/manage.py send_business_reminders \
      --batch-size 25 --settings=config.production_settings
  '
```
3. **资源与数据库连接**：检查 `free -h`、`df -h`、`systemctl show lab-safety-web -p MemoryCurrent -p MainPID`、MySQL 连接数/慢查询/锁等待，和只读预检基线比较；确认 1 核 1.7 GiB 下既有应用（若存在）与本项目无异常；业务账号只能连接 `lab_safety_prod`，应用表均为 InnoDB，不修改全局 MySQL 配置。
4. **日志与权限**：`journalctl -u lab-safety-web -n 50` 无未处理 traceback；Nginx error log 无新增权限/upstream 失败；`ss -ltnp` 无 `0.0.0.0:8001`；`readlink -f /opt/lab-safety/current` 指向本次 SHA。
5. **登录与 Session**：在真实浏览器或 HTTP 冒烟中检查注册、登录、退出、Session Cookie（`Secure`、`SameSite=Lax`、`HttpOnly`）、未登录访问拒绝和会话失效；不得使用真实生产密码写入仓库或日志。
6. **角色权限隔离**：分别验证普通成员、当地实验室负责人、平台管理员的可见范围、操作入口和服务端拒绝边界。
7. **核心业务**：验证 EQUIP、QUAL、RES、USAGE、FAULT 核心流程；AUDIT 审计记录与 NOTICE 关键通知行为符合接口约定；不修改业务状态机。

## 9. 备份、隔离恢复与版本回滚

### 9.1 备份

备份脚本 `deploy/scripts/backup-mysql.sh` 以 `lab-safety` 非 root 身份运行，读取 `/etc/lab-safety/backup-my.cnf`（`root:lab-safety 0640`，脚本拒绝其他用户可读或同组可写的配置），用 `mysqldump --single-transaction --quick --no-tablespaces --triggers --events` 导出后 gzip，校验 gzip 完整性与 SHA-256 后才原子发布，并在失败时清理临时/未验证文件；默认保留 14 天（可用 `RETENTION_DAYS` 调整）。脚本只接受 `lab_safety_` 前缀数据库名，拒绝根目录备份目录。备份目录 `lab-safety:lab-safety 0700`，备份与 `.sha256` 文件 `0600`。

```bash
sudo systemctl start lab-safety-backup.service
sudo journalctl -u lab-safety-backup.service -n 20 --no-pager
sudo ls -l /var/backups/lab-safety
sudo sha256sum -c /var/backups/lab-safety/<backup>.sql.gz.sha256
```

备份文件、校验文件、归档和任何密码都不得进入 Git 或 PR。

### 9.2 隔离恢复演练

A 侧已确认备份及隔离恢复演练为正式上线前必须完成的验收项，未实际执行并保存脱敏证据前不得宣称上线条件满足。仅在维护窗口使用隔离恢复账号配置 `/etc/lab-safety/restore-admin-my.cnf`（`root:root 0600`，使用 `lab_safety_restore` 专用账号而非 root/本地 DBA，不提交），恢复目标必须以 `lab_safety_restore_` 开头且匹配日期格式；脚本强制要求同名 `.sha256` 校验文件，且**校验文件必须恰好一条记录、记录的 basename 与实际恢复文件完全一致、SHA-256 与实际文件内容一致**，拒绝符号链接、组/其他用户可写、内容被篡改、另一份备份的 checksum、文件名/路径指向无关文件或格式异常的校验文件；校验失败不创建恢复库、不执行导入。脚本还会核对 gzip、拒绝已存在目标库、生产库或 legacy lab4 库名（防御性拒绝，不代表目标服务器实际存在该库），不自动删除临时库。成功条件包括业务表数量大于 0、非 InnoDB 表数量为 0、已应用迁移数大于 0；任何失败都会保留临时库并提示人工清理。

```bash
sudo bash /opt/lab-safety/current/app/deploy/scripts/restore-verify.sh \
  --create /var/backups/lab-safety/<backup>.sql.gz lab_safety_restore_YYYYMMDD
```

核对脚本输出的表数量、`非 InnoDB 表数量=0`、`已应用迁移数`；再用只读查询抽查关键表与 `django_migrations`。恢复库的 Django 迁移记录核验必须使用独立的恢复验证配置 `/etc/lab-safety/restore-verify.env`（`root:root 0600`，模板见 `deploy/env/restore-verify.env.example`）、独立临时密钥 `RESTORE_VALIDATION_SECRET_KEY` 和只读验证账号 `lab_safety_restore_verify`（仅 `SELECT/SHOW VIEW` 于 `lab_safety_restore_*`，不授予写入/DDL），**不得使用生产 settings、/etc/lab-safety/lab-safety.env、生产 `DJANGO_SECRET_KEY`、生产 `MYSQL_*` 变量或生产数据库账号**。

独立临时密钥在维护窗口现场生成（示例：`python3.13 -c "import secrets; print(secrets.token_urlsafe(32))"`），只写入 root:root 0600 的 `/etc/lab-safety/restore-verify.env`，仅本次恢复验证使用，不复用生产密钥、不写入仓库或日志。`config/restore_validation_settings.py` 完全不导入 `config.settings` / `config.production_settings`，只读取 `RESTORE_VALIDATION_*` 变量，因此不依赖继承生产环境变量，也不会读取生产环境文件补齐配置；执行时用 `env -i` 清空环境，仅从独立恢复验证文件注入所需变量：

```bash
sudo env -i \
  PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
  HOME=/tmp LANG=C.UTF-8 \
  bash -c '
    set -euo pipefail
    set -a; . /etc/lab-safety/restore-verify.env; set +a
    exec runuser -u lab-safety --preserve-environment -- \
      /opt/lab-safety/current/venv/bin/python \
      /opt/lab-safety/current/app/manage.py showmigrations \
      --settings=config.restore_validation_settings
  '
```

`config/restore_validation_settings.py` 仅接受 `lab_safety_restore_YYYYMMDD(_HHMM)` 临时库名和 `lab_safety_restore_verify` 账号，明确拒绝 `lab_safety_prod`、开发库、含 `lab4` 的 legacy/旧 Demo 库名（防御性拒绝，非目标服务器现状假设）、其他账号、非回环地址、弱/占位密钥以及复用生产 `DJANGO_SECRET_KEY`；该配置只用于只读 `showmigrations`/迁移记录查询，不用于启动 Web、定时任务或执行迁移。确认恢复库与生产库隔离、原生产服务未受影响后，才在维护窗口手动执行 `DROP DATABASE \`lab_safety_restore_YYYYMMDD\`;` 清理临时库。不得把恢复演练写成“已通过”直到实际执行并保存脱敏输出。

### 9.3 版本回滚与依赖恢复

`current` 软链接只切换 `app`、`venv` 与 `staticfiles`，**不会**自动恢复 `/etc/systemd/system/` 下的 unit/timer/drop-in 或 `/etc/nginx/sites-available/lab-safety.conf`。例如新版本配置含 Gunicorn 27 的 `--no-control-socket`，而旧 release 使用 Gunicorn 23.0.0，仅切换 `current` 后旧 Gunicorn 会因无法识别该参数启动失败。因此每次部署必须保存与 release SHA 绑定的配置快照，回滚必须按以下顺序恢复配置和代码：

1. **核对当前 release SHA 与目标回滚 SHA**：确认 `/opt/lab-safety/current` 指向当前 SHA、目标 release 目录完整（`app/manage.py`、独立 `venv/bin/python`、`staticfiles/`），并确认目标配置快照位于受限目录 `/var/lib/lab-safety/deploy-configs/<目标完整SHA>/`。若当前实际 SHA、目标 release 或配置快照不匹配，立即停止。
2. **确认数据库迁移兼容性并严格校验 `--db-backup` 指定备份**：必须由维护负责人显式确认旧版本代码兼容当前数据库迁移；随后复用 `restore-verify.sh` 同源的严格校验逻辑（`deploy/scripts/lib/backup-verify.sh`）校验 `--db-backup` 实际指定的文件：备份及 `${备份}.sha256` 不得是符号链接、不得允许组/其他用户写入；校验文件必须且只能有一条 64 位 SHA-256 记录且记录的文件名严格等于该备份 basename（不允许用另一份备份的校验清单、其他路径/文件名、格式异常清单通过），摘要一致后再执行 `gzip -t` 完整性校验。全部备份校验必须先于停止 Web/timer 和任何部署配置修改完成；不兼容或校验失败时不得仅切换代码/配置后强行启动旧版本，数据库恢复仍须按本节数据库兼容性说明执行。
3. **停止项目 Web 服务及相关 timer**：执行 `stop-services-safe.sh`，先停 `lab-safety-web.service` 接收新写入，再逐个停三个 `lab-safety-*.timer`。若当前某个受管单元因配置缺失处于 `LoadState=not-found`，记录并跳过停止（避免故障配置缺失阻断回滚）；真实停止失败仍必须中止。原有 oneshot 等待、超时与残留进程检查保持不变。
4. **等待已经启动的 oneshot 任务退出**：确认 due-events/reminders/backup oneshot 不再处于 active/activating，且无残留本项目业务进程；超时或残留则停止回滚并人工处理。
5. **保存当前配置及状态，保留失败现场**：将故障现场与目标版本严格快照分离，使用 `capture-incident-config.sh` 将当前实际存在的受管 systemd/Nginx 配置、current 链接、服务状态、监听/进程摘要保存到受限的 `deploy-configs/incidents/rollback-<时间>-<当前SHA>/`；允许当前缺少个别 unit/timer/drop-in/Nginx 配置并在 `current-config/missing.txt` 明确记录，不完整现场使用独立的 `capture.env` 而不生成 `metadata.env`/`SHA256SUMS`，不能被误用为有效 release 快照，也不覆盖目标版本的正常配置快照。若磁盘不足、权限异常或实际写入失败导致现场保存失败，仍必须安全中止并记录原因，不得忽略错误。
6. **再次校验目标 release 及其匹配的配置备份**：严格校验目标快照 metadata 的 `release_sha` 等于目标 SHA、`SHA256SUMS` 覆盖全部文件且哈希匹配、必需 unit/timer/Nginx 文件齐全、无越界或非受管路径（正常 release 快照完整性要求不变）。缺失、篡改、绑定不匹配或以非受管文件混入时必须安全拒绝，且不修改当前配置。脚本在停止服务前会先做一次只读前置校验，进入恢复前再复核一次。
7. **恢复目标版本对应的 systemd 配置**：从目标快照恢复 4 个 service、3 个 timer 及本项目受管 drop-in，清理当前不在目标快照中的本项目旧 drop-in；不触碰无关系统服务。
8. **恢复需要随版本回滚的 Nginx 配置**：恢复 `/etc/nginx/sites-available/lab-safety.conf` 及快照记录的启用状态（只管理 `lab-safety.conf` 启用链接）。
9. **原子切换 current 软链接**：将 `/opt/lab-safety/current` 原子切回旧 `/opt/lab-safety/releases/<旧SHA>`（不能只替换 app 子目录或继续使用共享静态目录）；旧的 `current/venv` 随旧 release 保持不变，旧 `current/staticfiles/` 随旧 release 一并恢复，无需重新安装依赖或重新生成静态资源。
10. **执行 `systemctl daemon-reload`**：使恢复后的 unit/timer 配置生效。
11. **执行必要的 systemd 配置检查及 `nginx -t`**：`systemd-analyze verify` 检查本项目 4 个 service，`nginx -t` 检查 Nginx 配置；任一失败不得 reload、启动 Web 或恢复 timer。
12. **显式 reload Nginx 使目标版本配置实际生效**：在 `nginx -t` 通过后执行 `systemctl reload nginx.service`（不得用 `systemctl daemon-reload` 代替）；reload 失败时停止回滚流程，保持 Web/timer 停止并保留失败现场，不记录回滚成功。reload 必须在 HTTPS 冒烟及 timer 恢复之前成功完成。
13. **启动目标版本 Web 服务**：启动并等待 `lab-safety-web.service` 进入 `active`。
14. **检查实际 Gunicorn 版本、进程、监听端口及 journal**：核对 `current/venv/bin/gunicorn --version` 与目标 release `requirements-production.txt` 一致、存在 `gunicorn config.wsgi:application` 进程、`8001` 仅绑定 `127.0.0.1`、journal 可读取。
15. **验证 HTTP/HTTPS、静态资源及应用冒烟**：HTTPS `/login/` 返回 200 且带安全响应头与 CSRF 表单，HTTP 返回 301 跳转 HTTPS，`/static/css/base.css` 返回 200 且非空；不通过则停止 Web/保持 timer 停止并保留现场。
16. **验证通过后恢复应启用的 timer**：只恢复回滚前记录为已启用的 `lab-safety-*.timer`，并确认其进入 active；若回滚前未记录到已启用 timer，则按安全策略不自动启用。
17. **记录回滚结果**：将时间、当前/目标 SHA、配置快照校验值、失败现场路径、实际 Gunicorn 版本、Nginx reload 结果及恢复的 timer 写入受限的 `/var/lib/lab-safety/rollback-history.log`（不记录凭据）。

标准回滚命令：

```bash
sudo bash /opt/lab-safety/current/app/deploy/scripts/rollback-release.sh \
  --current-sha <当前完整SHA> \
  --target-sha <目标完整SHA> \
  --site-host <站点域名或受控IP> \
  --db-compatible-confirmed \
  --db-backup /var/backups/lab-safety/<已校验备份>.sql.gz
```

`rollback-release.sh` 严格按上述 17 步执行；任一关键步骤失败时会记录失败步骤、停止 Web 与 timer、保留失败现场且不恢复后台写入，进入人工恢复流程。验证还需核对 `readlink -f /opt/lab-safety/current`、旧版本 `current/app/manage.py` 与 `current/venv/bin/python`、以及 `current/staticfiles/` 均存在且静态资源可读；若任一步失败或静态资源恢复失败，保持 Web 与定时器停止并保留现场，等待负责人确认。记录回滚前后 SHA、静态资源版本和备份路径。

**首次部署失败撤回**：首次部署没有上一版本 release，**不得虚构可回滚的历史版本**，也不得用上述脚本回滚到不存在的目标 SHA。首次部署在固定 SHA 发布、迁移/静态、Web/Nginx/配置快照任一阶段失败且未通过验收时，使用单独流程：

```bash
sudo bash /opt/lab-safety/current/app/deploy/scripts/withdraw-first-deployment.sh <失败release完整SHA> --confirm
```

该流程保存失败现场快照与状态，停止并禁用本项目 Web/timer，等待 oneshot 退出，仅在 `current` 确认指向该失败 SHA 时移除 `current` 软链接，停用本项目 Nginx 站点并执行 `nginx -t`/reload；保留 release、venv、staticfiles、环境文件、数据库、备份及旧实验项目数据，不删除数据库或账号，不恢复 timer。若撤回过程中 `current` 目标变化或 Nginx 校验失败则拒绝继续并保留现场。首次部署失败后的数据/数据库处置由维护负责人另行确认，不能把“撤回访问”当作“删除数据”。

**数据库兼容性与数据库回滚**：迁移按向前兼容设计使用；回滚代码前先判断旧版本是否兼容当前表结构。不兼容时不得直接反向执行破坏性 SQL，也不得用新 venv 运行旧代码或反之。数据库回滚需 A/C/负责人确认：先停止新应用写入并保留当前库完整备份；把已验证备份恢复到新的隔离库 `lab_safety_restore_*`，核对迁移版本、业务数据和权限，再经明确发布审批切回旧库或按恢复方案重建；不删除/覆盖原生产库，必须先有备份和回滚窗口。

**回滚失败停损**：若旧版本与新迁移不兼容、恢复演练未通过、配置快照缺失/损坏或旧服务启动异常，保持 Web/定时器停止，保留当前配置、数据库、备份与日志现场，不继续强行发布，等待负责人确认。记录环境、SHA、命令、结果和遗留风险。

### 9.4 独立环境验证依据

Gunicorn 27.0.1及跨版本配置回滚的独立 Linux 真实请求链、模拟 systemd 和脚本验证详见附录A及EV-10。目标云端生产回滚仍无执行记录。

## 10. 既有应用隔离与复测方案

已有应用与旧实验项目完全隔离为强制要求。B线已记录旧实验项目备份、恢复验证与停用；发布维护前复核实际状态。维护前、发布后、回滚后各执行一次只读复测：

- 先只读确认目标服务器是否存在既有应用或旧 Demo；若存在，记录并对比其 systemd 单元状态、进程 PID/用户、监听端口、Nginx 配置摘要、网站只读探针 URL 的 HTTP 状态和响应时间、数据库名和现有数据库连接状态；若不存在则记录核查结论。
- 确认本项目未复用既有应用的目录、用户、虚拟环境、数据库、MySQL 账号、systemd 单元、Nginx server 块或端口；未修改系统 Python 3.10（若被既有应用使用）、MySQL 全局配置、Nginx 默认站点、现有 22/80 监听。
- 课堂公网仅开放受控22；80/443/18443/8001/3306/33060不对公网开放。临时直连443仅在独立明确授权及限制来源时采用；8001及数据库均仅回环。
- 如发现任何既有应用回归：立即停止新增切换，恢复 Nginx 配置备份并 `nginx -t && systemctl reload nginx`，停用本项目新单元（不删除数据/备份），保留日志和 `ss -ltnp`/`systemctl status` 证据，待负责人确认后再排查。

## 11. 部署验收清单与实际结果

以下为2026-12-22首次正式发布及补充验收记录，使用冻结版代码。分项列出实际结果与证据。

| 序号 | 验收项 | 命令/操作 | 预期结果 | 实际结果 | 证据位置/时间 |
| --- | --- | --- | --- | --- | --- |
| 1 | 只读基线与固定 SHA | `preflight-readonly.sh`、`git rev-parse HEAD` | 记录端口/服务/资源及既有应用/旧 Demo（若存在）；SHA 与评审一致 | 部分通过：冻结SHA与发布一致，既有项目停用/隔离，完整首次只读预检单未随包提供 | EV-18/24/25，local-verification/00、04 |
| 2 | 发布路径与 venv | `readlink -f /opt/lab-safety/current`、`pip check`、`current/app/manage.py` | current 指向 releases/<SHA>；独立 Python 3.13 venv 可用 | 通过：current指向冻结release；pip check通过 | EV-24，state/current-realpath.txt、logs/06～10 |
| 3 | 数据库权限与迁移 | `SHOW GRANTS`、迁移账号 `migrate --noinput`、应用账号 `check --database default` | 独立库/最小权限/InnoDB/迁移数已记录 | 通过：五类grants及负例；38迁移、33表均InnoDB | EV-25，logs/12～29 |
| 4 | 生产配置检查 | `check --deploy --settings=config.production_settings` | 最终 `check --deploy` 无错误、无警告 | 通过：最终 System check identified no issues (0 silenced).，rc=0，HSTS实测生效；初期W004、W005、W021保留历史 | EV-26，logs/23；EV-33，server-logs/20、23、24 |
| 5 | systemd/Gunicorn | `systemctl status`、`journalctl`、`ss -ltnp` | 非 root、回环 8001、日志正常 | 通过：非root，单worker/线程，回环8001，Web active/enabled | EV-26，logs/41、45～47、94 |
| 6 | Nginx/HTTPS 与版本化静态资源 | `nginx -t`、HTTPS 响应头、HTTP 301、`verify-deployment.sh`、`current/staticfiles/` 权限与版本核对、伪造 `X-Lab-Safety-Client-IP` 审计来源 IP 验证 | 独立域名/证书，安全响应头、静态资源 200 且随 release 切换；仅可信 Nginx 可提供客户端 IP，非可信伪造头不改变审计来源 IP | 部分通过：回环80/443、301/200、安全头及静态200；verify-deployment rc=0；HSTS及Windows隧道复验通过；真实代理伪造来源专项及跨release静态切换无证据 | EV-26，logs/53～59、74～75、93、95；EV-33 |
| 7 | 注册、登录、退出及 Session | 浏览器/HTTP 冒烟，检查 Cookie 与失效 | 注册/登录/退出正常；Cookie Secure/HttpOnly/SameSite=Lax | 部分通过：登录/退出、Cookie属性和禁用拒绝；Windows隧道CSRF退出复验通过；未实测成功注册 | EV-27，logs/92；EV-33 |
| 8 | 角色权限隔离 | 普通成员、实验室负责人、平台管理员分别访问 | 页面入口和服务端权限按角色隔离，越权被拒绝 | 通过所测范围：成员、负责人、管理员与跨实验室/通知归属拒绝 | EV-27/28，logs/92、浏览器摘要 |
| 9 | 核心业务 | EQUIP、QUAL、RES、USAGE、FAULT 核心流程 | 关键流程成功，冲突/校验/审计保持服务端约束 | 部分通过：业务页面、只读筛选及拒绝探测；正式云端未执行成功新业务写入 | EV-27/28，目标业务自动化；EV-23独立应用测试 |
| 10 | 审计与通知 | AUDIT 查询/记录、NOTICE 公告/提醒关键行为 | 应用入口无审计改删功能，通知与已读状态正确 | 部分通过：审计/公告/通知读取、归属拒绝；无成功业务写入及实际已读变更验收 | EV-27/28 |
| 11 | 无网页访问的调度 | 跨到期/提醒阈值查看 `journalctl` 两类任务 | 每分钟触发；自然到期和主动提醒均新增且退出 0 | 部分通过：两类timer每分钟自动成功，处理和提醒计数均0 | EV-30，logs/62～68、94～95 |
| 12 | 定时任务幂等性 | 重复执行 `process_due_events`、`send_business_reminders` | 不重复产生到期事实/提醒，不覆盖已读或业务状态 | 部分通过：重复手动调用成功、计数0；真实非零事件去重无云端证据 | EV-30，logs/65～68；EV-23应用测试 |
| 13 | 资源与数据库连接 | `free -h`、`df -h`、MySQL 连接/锁等待、`systemctl show` | CPU/内存/磁盘/连接数稳定；既有应用（若存在）无异常 | 通过采样检查：未发现失败单元、5xx或OOM；长期资源与锁等待未压测 | EV-26，logs/77、94～95 |
| 14 | 既有应用隔离复测 | 维护前/后只读探针、systemd、Nginx、数据库账户（若存在既有应用） | 网站/服务/数据库无回归，目录/用户/端口/库隔离 | 部分通过：旧应用已停用，旧库/备份保留，恢复账号拒绝旧库；无在运旧站点探针 | EV-18/25/31，logs/19、22、85、89 |
| 15 | 备份与隔离恢复 | `backup-mysql.sh`、`restore-verify.sh`、恢复验证配置 `showmigrations` | 备份可解压校验；校验文件与恢复文件绑定；恢复库 InnoDB 且不影响生产；只读验证账号可核验迁移记录 | 通过隔离恢复：手动systemd备份、SHA256/gzip、恢复33表/38迁移，生产计数不变；每日03:30首次自动备份成功，文件权限、校验绑定及gzip通过 | EV-30/31，logs/69～73、80～89、95；EV-34，server-logs/21 |
| 16 | 应用版本回滚、依赖与静态资源回滚及数据库恢复条件 | 固定旧 SHA/旧 venv/旧 staticfiles、静默脚本超时行为、迁移兼容性、数据库恢复演练 | 能按 9.3 回滚并验证代码/依赖/静态同步恢复；后台任务未结束时停止发布；不兼容时停止并由维护负责人决定恢复路径 | 未执行真实跨版本回滚：首次发布无旧正式release；独立Linux及Shell模拟证据保留 | EV-10/29/31 |
| 17 | 配置版本绑定与跨版本 systemd/Nginx 回滚 | `snapshot-deployment-config.sh`、`verify-config-snapshot.sh`、`rollback-release.sh`、配置缺失/损坏拒绝、回滚顺序与 daemon-reload/nginx -t/启动验证、首次部署失败 `withdraw-first-deployment.sh` | 每个 release 有受限配置快照；仅切 current 不兼容可被脚本完整恢复；失败保留现场且 timer 不提前恢复；无历史版本时不虚构回滚目标 | 部分通过：配置快照10文件校验通过；跨版本回滚和撤回仅模拟 | EV-31，logs/43～44；EV-29 Shell21组 |

首次发布历史记录与补充验收日期均为2026-12-22。初始 HSTS=0 时，check --deploy 报 W004；第一次修改脚本失败，配置保持原值。修正后设置3600秒，W004消失，但出现W005（includeSubDomains）及W021（preload）。最终设置 SECURE_HSTS_SECONDS=3600、SECURE_HSTS_INCLUDE_SUBDOMAINS=True、SECURE_HSTS_PRELOAD=True，HTTPS响应含 max-age=3600; includeSubDomains; preload，check --deploy 输出 System check identified no issues (0 silenced).（rc=0）。课堂私有域名未提交公共HSTS preload列表。Windows经SSH隧道登录、静态资源、CSRF退出及匿名权限跳转复验通过（EV-33）。

首次自动备份由 backup timer 于2026-12-22 03:30:00（UTC+8）触发，03:30:01完成，Result=success、ExecMainStatus=0，文件及校验文件为0600且属于服务账号，SHA256与文件名绑定及gzip检查通过（EV-34）。首次正式部署手动备份及隔离数据库恢复仍以 EV-30/31 为证据，此次自动备份未另行恢复。EV-37为A在本地环境开展的水平与垂直越权、设备搜索注入样式输入及简介XSS验证，详见[本地验收记录](verification/m4-manual-local/README.md)。核心业务写入及状态联动见EV-23，正式云端成功新业务写入无直接执行记录。首次正式发布没有上一正式版本，真实生产跨版本回滚未执行。

## 12. 本地可重复检查（非云端验收）

在仓库根目录使用项目虚拟环境 Python 3.13 和 bash（Linux 或 Git Bash）执行：

```bash
.venv/Scripts/python.exe deploy/tests/test_deployment_config.py -v   # Windows
# .venv/bin/python deploy/tests/test_deployment_config.py -v         # Linux
bash deploy/tests/test_deployment_scripts.sh
```

- `test_deployment_config.py` 覆盖：生产设置拒绝不安全 DEBUG/密钥/ALLOWED_HOSTS/CSRF/HTTPS 重定向/HSTS/静态路径/缺失或错误数据库/非法可信代理配置；发布目录、独立 venv、版本化静态资源与 `current` 路径契约；首次部署/升级/回滚及备份-迁移-静态-启动-Nginx-定时任务顺序静态核查；systemd 非 root、真实管理命令及生产 settings 加载；Nginx 隔离、客户端 IP 头清洗/代理解析、安全头和登录限流；MySQL 最小权限模板（含只读恢复验证账号）；生产配置与恢复验证配置隔离（独立 `RESTORE_VALIDATION_*` 干净环境、缺少独立密钥/数据库变量明确失败、不复用生产密钥、拒绝生产库/账号与 legacy lab4 库名）；生产环境与独立恢复验证环境模板 systemd/shell 兼容格式；配置快照按 release SHA 绑定、17 步回滚脚本顺序（严格备份绑定前置校验、故障现场分离捕获、nginx -t 后真实 reload 及失败停损）、首次部署失败撤回及 Gunicorn 27.0.1 证据；部署文件 LF 与敏感信息扫描。
- `test_deployment_scripts.sh` 使用模拟 `mysql`/`mysqldump`/`systemctl`/`pgrep`/`systemd-analyze`/`nginx` 覆盖备份成功、权限/数据库名/保留期拒绝、管道失败清理、校验失败清理、恢复目标/生产库/legacy lab4 库名/已存在库拒绝、校验文件与实际恢复文件绑定（正确/另一份 checksum/篡改内容/文件名或路径不匹配/格式异常/失败不创建恢复库不导入）、gzip 校验、成功恢复输出及非 InnoDB/空库/空迁移/恢复中断失败保留现场，`stop-services-safe.sh` 的后台 oneshot 等待、超时停止发布和残留进程拒绝，配置快照/恢复/回滚/首次部署撤回的安全拒绝与顺序（缺失或损坏快照、仅切 current 不兼容、daemon-reload/nginx -t、严格备份文件绑定与 gzip 前置拒绝、nginx -t/真实 reload 失败停损、故障现场缺失受管配置仍恢复目标版本与写入失败安全中止、回滚前 timer 不提前恢复），并检查生产环境与独立恢复验证环境模板可被 POSIX shell 解析；非 Linux 主机跳过文件权限位断言。
- 真实生产跨版本 systemd/Nginx 回滚须在有第二个正式 release 或授权维护窗口的条件下完成；9.4 的独立 Linux/Python 3.13 测试用于证明 Gunicorn 27.0.1 选择依据和协议/WSGI 兼容性，**不是** systemd、真实 MySQL 或云端 HTTPS 的运行验收；正式云端已独立完成真实 systemd、MySQL、HTTPS 与备份隔离恢复（EV-24～31），生产跨版本回滚仍无执行记录。

## 附录A Gunicorn 27.0.1 评估与独立 Linux/Python 3.13 验证证据（2026-12-21）

本节是独立测试机 Linux/Python 3.13 环境的兼容性与协议行为验证，**不替代**正式云端验收；测试机无真实 systemd/MySQL 服务，涉及 systemd 启停和数据库事务的隔离测试环境见下方限制说明。

- **版本选择**：生产依赖固定 `gunicorn==27.0.1`（`deploy/requirements-production.txt`），不使用 26.0.0。依据不是维护方 `SECURITY.md` 支持表（27.0.1 的实际 SECURITY.md 仍只列 26.0.0/25.3.0，明显滞后），而是官方发布记录、漏洞记录和实际协议/兼容性验证：
  - 27.0.0 修复多项 HTTP 协议解析边界：拒绝 `Transfer-Encoding` 不以 `chunked` 结尾（如 `identity`，即使带 Content-Length 也返回 400）、拒绝 header 名与冒号间空白、要求 Content-Length 为纯数字、拒绝 chunk 后缺失/非 CRLF 结束、拒绝请求路径控制字符、超长请求行返回 414，并收紧 ASGI/响应 framing 等；27.0.1 继续修复 keep-alive 连接退出/ASGI 1xx 顺序等。
  - 公开漏洞记录：CVE-2026-134820（25.2.0 before 27.0.0，ASGI parser 请求走私，CVSS 3.1 4.8 / v4 6.3 Medium）与 CVE-2026-134821（25.2.0 before 27.0.0，ASGI HTTP/1 无界缓冲内存耗尽，CVSS 8.7 High）均标记在 27.0.0 修复。本项目生产 worker 为 sync WSGI，不直接走 ASGI，但 26.0.0 同样缺少上述 WSGI HTTP 解析/边界修复，故选择 27.0.1。
  - 原始 HTTP 实测：直接连接 Gunicorn 26.0.0 时，`Transfer-Encoding: identity` 与路径控制字符请求会被接受并进入 Django（返回 301 跳转）；27.0.1 在进入应用前分别返回 `400 Bad Request`，超长请求行返回 `414 URI Too Long`，超长请求头返回 `431 Request Header Fields Too Large`。Nginx 反向代理可拦截部分畸形请求，但不能作为坚持旧版本的唯一依据。
- **pip-audit 实际结果（2026-12-21，pip-audit 2.10.1，Python 3.13.18）**：对完整生产依赖（Django 5.2.20、mysqlclient 2.3.2、Bandit 1.9.4、gunicorn==26.0.0 与 gunicorn==27.0.1）在隔离 venv 中用 `pip-audit -s pypi --strict` 与 `-s osv --strict` 扫描；两者对全部依赖均返回退出 0、`vulns: []`（26.0.0 的 OSV 首次请求超时后重试成功）。**pip-audit 无告警不等于不存在安全问题**：直接向 OSV 查询 gunicorn 26.0.0/27.0.0/27.0.1 均返回 0 条记录，说明公开库尚未收录/关联部分协议修复问题，必须结合官方修复记录判断。
- **兼容性实测**：隔离 venv 安装 `Django 5.2.20`、`mysqlclient 2.3.2`、`Bandit 1.9.4` 与 `gunicorn 26.0.0`/`27.0.1`/`23.0.0`，`pip check` 全部通过；使用项目真实 Django WSGI 应用（`config.wsgi:application`）和全部生产 CLI 参数（含 `--workers 2 --threads 1 --worker-class sync --timeout 30 --graceful-timeout 30 --keep-alive 5 --max-requests 1000 --max-requests-jitter 100 --forwarded-allow-ips 127.0.0.1 --no-control-socket --access-logfile - --error-logfile - --log-level info`）启动；27.0.1 与 26.0.0 均通过 Nginx 反向代理完成登录页 200/安全头/伪造 `X-Forwarded-Proto` 不生效/错误登录 400（审计来源 IP 保持 `127.0.0.1`，伪造头不改变）/静态资源 200/正确登录 302 与 Secure+HttpOnly+SameSite=Lax Session Cookie/登录后首页 200/退出 302/退出后访问 302/超长 Nginx 请求头 400 后恢复正常 200/SIGTERM 优雅退出且端口关闭；27.0.1 另在只读 HOME（`HOME=/nonexistent`、`XDG_RUNTIME_DIR=/nonexistent`、独立可写 `TMPDIR`、`PYTHONDONTWRITEBYTECODE=1`）下启动、请求和 SIGTERM 退出成功，未产生控制 socket。
- **跨版本回滚实测（历史基线 `19699f9`，2026-12-21，真实 Gunicorn 23.0.0/27.0.1 + 真实 Django WSGI + 真实 Nginx）**：在独立 Linux 测试机构造两个真实 release（旧 release `app/deploy/requirements-production.txt` 为 `gunicorn==23.0.0`，新 release 为 27.0.1，各有独立 venv/staticfiles），并使用测试路径适配的 unit 副本（仅替换 `/opt/lab-safety`、`/etc/lab-safety` 路径和 `User/Group`，其余 `ExecStart` 参数保持仓库模板）。结果：① 新配置（含 `--no-control-socket`）启动 Gunicorn 27.0.1，真实 Nginx HTTPS `/login/` 返回 200，运行目录无 control socket；② 仅把 `current` 切到 23.0.0 但保留新 unit 时，按 unit 的 `ExecStart` 启动真实失败，Gunicorn 输出 `unrecognized arguments: --no-control-socket`（退出码 1），确认跨版本配置不兼容风险；③ 执行 `rollback-release.sh`（NEW→OLD）16 步全部成功（当轮基线口径）：保存现场、恢复旧 systemd 配置并清理旧 drop-in、恢复 Nginx 配置与启用链接、原子切换 current、`daemon-reload`、真实 `systemd-analyze verify` 与真实 `nginx -t` 通过、旧 Gunicorn 23.0.0 实际启动并通过 HTTPS `/login/` 200、静态资源 200、HTTP 301、应用 CSRF 表单检查，timer 仅在 HTTP 冒烟通过后才 `enable --now`，历史记录 `result=success`；④ 恢复新配置并重新切换/启动 27.0.1 后真实请求成功；⑤ 目标快照缺失（退出码 3）或快照文件被篡改（退出码 4）时在停止服务前安全拒绝，运行中的 27.0.1 进程 PID 不变、current 不变且 HTTPS 仍返回 200。第三轮整改后的 17 步复验结果见下一条。
- **第三轮整改定向验收（2026-12-21，独立 Linux + 真实 Gunicorn 23.0.0/27.0.1 + 真实 Django WSGI + 真实 Nginx；systemd 为 harness 模拟）**：
  - **P1 Nginx reload 实际生效**：在测试专用 Nginx 配置副本上为新/旧版本分别设置测试响应头 `X-Lab-Safety-Deploy-Test: new-config` / `old-config`（仅存在于测试 harness 临时副本，仓库生产 Nginx 模板已核查不含该响应头）；回滚前真实 HTTPS `/login/` 返回 `new-config`，`rollback-release.sh` 按 17 步执行（真实 `nginx -t` 后执行 `systemctl reload nginx.service`，由 harness 真实触发 `nginx -s reload`）后同一 HTTPS 请求返回 `old-config`，同时 `current` 指向 23.0.0 且真实 Gunicorn 23.0.0 运行；真实日志顺序为 `nginx -t`→reload→`systemctl start lab-safety-web.service`→HTTPS 冒烟→`systemctl enable --now ...timer`，成功记录含 `nginx_reloaded=yes`；重新恢复新配置并真实 reload 后响应头恢复 `new-config`、Gunicorn 27.0.1 请求成功。
  - **P1 reload 失败停损**：harness 设置 `RB_NGINX_RELOAD_FAIL=1` 模拟 `systemctl reload nginx.service` 失败时，回滚退出码 1；Web 进程已停止且日志无 start/enable timer，timer 状态未恢复；故障现场 `incidents/rollback-.../current-config/capture.env` 与 `state.txt` 保留；历史仅记录 `result=failed step=reload-nginx`，其后再无 `result=success`。
  - **P2 数据库备份严格绑定**：真实回滚将另一份备份的合法校验清单作为指定备份的 `--db-backup` 对应清单时退出码 1（提示 `绑定不匹配`），运行中 27.0.1 PID、current 及 HTTPS 200（`new-config`）均未改变；shell 模拟测试另覆盖文件名/路径不匹配、格式异常/多行、清单缺失、摘要篡改、gzip 损坏及失败不调用 systemctl/不切 current/不改配置/不改 timer 状态。
  - **P2 故障现场与严格快照分离**：当前删除受管 Nginx 站点配置及 `lab-safety-backup.timer`、目标快照完整时，回滚仍成功恢复 OLD 23.0.0；现场 `missing.txt` 记录 `missing_nginx nginx/sites-available/lab-safety.conf` 与 `missing_unit systemd/lab-safety-backup.timer`，真实 HTTPS 返回 `old-config`、timer 在验收通过后恢复；目标 OLD 快照 `SHA256SUMS` 校验值在全部场景前后不变且最终 `verify-config-snapshot.sh` 通过；shell 模拟测试另覆盖当前缺 service/timer/drop-in、不完整现场被 `verify-config-snapshot.sh` 拒绝、目标快照缺失/损坏停服前拒绝、故障现场写入失败安全失败且不提前恢复 timer。
  - **测试命令与结果（VM Ubuntu 22.04 / Python 3.13.18 隔离 venv）**：`python deploy/tests/test_deployment_config.py -v` 29/29 通过（约 11.4s）；`bash deploy/tests/test_deployment_scripts.sh` 全部通过（约 80s，21 组 ok）；`git diff --check` 通过。真实跨版本回滚定向验收日志保存在测试机 `evidence/rollback-real-round3/acceptance.log`。
  - **测试限制**：独立测试机无真实 systemd PID 1 与 MySQL；`systemctl start/stop/show/enable/daemon-reload`、timer 状态及 `journalctl` 为 harness 模拟（`reload nginx.service` 在 harness 中真实执行 `/usr/sbin/nginx -s reload`；reload 失败场景仅模拟该 systemctl 命令失败）；`nginx -t`、真实 Nginx HTTP/HTTPS 请求与响应头、`systemd-analyze verify`、Gunicorn 23.0.0/27.0.1 进程与 Django 登录冒烟为真实执行。真实 systemd、真实 MySQL 事务及云端回滚验收仍须在正式部署维护窗口执行，未因本轮测试而视为已验收。
- **测试限制**：独立测试机无真实 systemd PID 1（无真实 `systemctl`/`daemon-reload`/`journalctl`），也无 MySQL 服务；跨版本回滚实测中 `systemd-analyze verify`、`nginx -t`、Gunicorn 进程与 HTTP 请求为真实执行，但 `systemctl start/stop/enable/daemon-reload`、timer 状态和 `journalctl` 由测试 harness 模拟——其中模拟 `systemctl start` 严格按当前 live unit 的 `ExecStart` 参数启动真实 Gunicorn，因此参数不兼容会真实失败；真实 systemd 的 `daemon-reload`/服务启动/重启与云端维护窗口验收仍未执行。真实 Django 登录冒烟使用测试机 SQLite 临时库并通过仓库外测试专用 compatibility shim 满足项目事务入口对 MySQL vendor/行锁能力的检查（不修改项目生产代码/配置），因此该冒烟证明 Gunicorn 27.0.1 与 Django WSGI/Nginx 请求链兼容，不等同于真实 MySQL 事务验收。云端真实 systemd 验收须在正式部署维护窗口按第 9.3/11 节执行。
