# M4.B01 华为云部署手册（待维护窗口执行）

本文和 `deploy/` 下的模板是 **维护窗口操作手册**，不代表已经在华为云执行。当前尚未取得云服务器连接条件；任何真实安装、配置、迁移、恢复和发布都必须等连接条件、凭据、维护窗口及 A/C 确认后执行。

历史只读基线和最新待核对项见 [PROGRESS](PROGRESS.md)。模板中的域名、证书路径、密码均为占位符；真实密码、SSH 私钥、生产密钥和数据库备份不得提交仓库。

## 1. 部署目标与隔离边界

| 项目 | 本项目（lab-safety-management） | 隔离要求 |
| --- | --- | --- |
| 代码目录 | `/opt/lab-safety/releases/<git-sha>/app`，`/opt/lab-safety/current` 指向当前版本 | 不复用 Lab4 目录，不覆盖 Lab4 代码 |
| 运行身份 | 系统用户/组 `lab-safety`，禁止登录 | 非 root，Web、调度器、备份任务均使用该用户 |
| Python | `/opt/lab-safety/venv`，独立 Python 3.13 | 不替换、不修改系统 Python 3.10；不触碰 Lab4 虚拟环境 |
| WSGI | Gunicorn 绑定 `127.0.0.1:8001` | 只监听回环，不公网暴露；启用前确认端口空闲 |
| systemd | `lab-safety-web`、`lab-safety-due-events`、`lab-safety-reminders`、`lab-safety-backup` 及各自 timer | 单元名独立，不改动 Lab4 单元 |
| Nginx | 独立 `sites-available/lab-safety.conf`，独立 `server_name` 和证书 | 不改默认站点/Lab4 站点；HTTPS 使用独立 `server_name` |
| MySQL | 独立数据库 `lab_safety_prod`，InnoDB/utf8mb4 | 不复用 Lab4 数据库；不改变 MySQL 全局配置 |
| MySQL 账号 | `lab_safety_app`（DML）、`lab_safety_migrator`（DDL）、`lab_safety_backup`（只读备份）、`lab_safety_restore`（仅 `lab_safety_restore_*` 临时库） | 均为本机 `127.0.0.1` 最小权限账号，不使用 root |
| 静态文件 | `/var/lib/lab-safety/static` | 由 `collectstatic` 生成，目录 `lab-safety:www-data 2750`，不入库 |
| 备份 | `/var/backups/lab-safety`，权限 0700 | 属主/组 `lab-safety:lab-safety`；备份与校验文件 0600，仅服务账号可读，不提交仓库 |

SDD 中候选部署组件为 uWSGI；本方案按 M4.B01 要求改用 Gunicorn，候选依赖见 `deploy/requirements-production.txt`。该依赖和 `config/production_settings.py` 属于公共配置/依赖边界，**合并或安装前需 A 确认**。

## 2. 需要确认的前置条件

### 2.1 云主机与访问条件

开始维护窗口前需要提供并核实：

- 云主机公网/内网地址、SSH 端口、具有 `sudo` 权限的维护账号及受控 SSH 登录方式；私钥只通过受控渠道交付，不写入仓库或聊天记录。
- 域名解析记录（A/AAAA）指向云主机；可用的 TLS 证书文件及续期方式，或经批准使用 ACME（如 certbot）申请证书。证书私钥不得提交仓库。
- 云安全组/主机防火墙允许维护窗口临时需要的 443 入站（以及 SSH 现有入口）；不得为应用开放 8001、3306、33060。
- MySQL 本机管理入口（用于创建独立库和账号；不复用应用账号执行建库授权），以及现有数据库备份/恢复的维护权限。
- 一个明确维护窗口（建议至少 90–120 分钟），允许执行只读复核、部署、回滚和 Lab4 复测；窗口外不执行变更。
- A 对 `config/production_settings.py`、`deploy/requirements-production.txt`、Nginx 登录限流阈值、HSTS 启用策略和发布版本的确认；C/运维确认 Lab4 的服务单元、端口、URL 和只读探针。

### 2.2 当前未知事项

当前没有云主机 SSH 配置或只读凭据，因此以下内容 **尚未在云端复核**：

- `docs/PROGRESS.md` 中 2026-12-11 只读基线（Ubuntu 22.04.5、1 核 1.7 GiB、40 GB 盘、Python 3.10.12、MySQL 8.0.46、Nginx 1.18.0、22/80 监听等）只能作为历史参考，不能当作本轮实测结果。
- Lab4 的实际 systemd 单元名、进程用户、目录、虚拟环境、端口/Unix socket、Nginx server_name 与证书路径、数据库名、健康检查 URL；不得猜测或复用。
- 443 是否已被占用、96 MB/1.7 GiB 内存是否足够运行 Lab4 + 2 个 Gunicorn worker、证书由谁签发和续期、7001/8001 端口是否空闲。
- 是否需要为 `python3.13` 采用 deadsnakes PPA 还是源码安装；这需要维护窗口前确认网络与软件源策略。
- 华为云安全组是否允许 443，以及现有 Nginx 是否启用 `default_server`/IPv6 监听。

### 2.3 维护窗口停损与人工确认点

以下任一情况出现时必须停止，不得跳过后继续发布：

- 固定 SHA 与评审通过版本不一致、工作区有未评审改动、只读预检发现端口/服务/Lab4 归属不明，或 8001/443/证书存在未处理冲突。
- `pip check`、`manage.py check`、迁移、`nginx -t`、服务启动或只读核验任一步骤失败；迁移前发现破坏性或不可逆变更且未获 A/C 书面确认。
- 发布后出现持续 5xx、权限/静态资源错误、调度器异常，或 Lab4 探针/原有服务状态相比基线异常。

人工确认点：①只读预检输出已保存；②固定 SHA 放置完成且 `pip check` 通过；③迁移与 `check --database default` 通过、InnoDB 核对完成；④启用 Nginx 前证书与 `nginx -t` 通过；⑤发布后只读核验、HTTPS/调度验证与 Lab4 复测通过；⑥备份/恢复演练输出已脱敏保存。每个确认点由维护负责人确认后才进入下一步；回滚同样按固定 SHA、兼容性判断和已验证备份执行。发布记录必须保存 `git rev-parse HEAD` 的完整固定 SHA；`git archive` 前确认工作区干净且该 SHA 与评审通过版本一致。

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

1. Lab4 对应服务、进程、监听端口/Unix socket、应用目录、虚拟环境、数据库和访问 URL；把只读探针 URL 保存下来作为部署后复测基准。
2. 8001 未被占用，443 未被其他站点占用或已明确共存方案；新 `server_name` 不与现有站点冲突。
3. `/opt/lab-safety`、`/etc/lab-safety`、`/var/lib/lab-safety`、`/var/backups/lab-safety` 不存在（或已确认是旧的本项目实例）。
4. MySQL 版本、`@@default_storage_engine`、`@@global.transaction_isolation`；不修改全局配置。Django 连接已配置 `READ COMMITTED`。
5. 现有 Nginx 配置备份位置与回滚路径（只读检查后，在修改前由 root 保存时间戳副本，例如 `/root/nginx-backup-YYYYMMDD.tgz`，不要写入仓库）。

## 4. 创建隔离运行环境

以下命令均在确认维护窗口后以 root 执行；若路径已存在须先确认归属，不能直接覆盖。

```bash
getent group lab-safety >/dev/null || groupadd --system lab-safety
id -u lab-safety >/dev/null 2>&1 || useradd --system \
  --gid lab-safety --home-dir /opt/lab-safety --shell /usr/sbin/nologin lab-safety

install -d -o root -g lab-safety -m 0750 /opt/lab-safety /opt/lab-safety/releases
install -d -o root -g lab-safety -m 0750 /etc/lab-safety
install -d -o root -g root -m 0755 /var/lib/lab-safety
install -d -o lab-safety -g www-data -m 2750 /var/lib/lab-safety/static
install -d -o lab-safety -g lab-safety -m 0700 /var/backups/lab-safety
```

### 4.1 Python 3.13 独立虚拟环境

系统 Python 3.10 保留给 Lab4，**不要**修改 `/usr/bin/python3`、alternatives 或 Lab4 venv。先检查是否已有 `python3.13`：

```bash
python3.13 --version
python3.10 --version
```

若尚无 Python 3.13，经确认后二选一：

- **deadsnakes PPA（需要网络及软件源审批）**：安装 `python3.13`、`python3.13-venv`、`python3.13-dev`、`build-essential`、`pkg-config`、`default-libmysqlclient-dev`；不更改系统默认 `python3`。
- **源码安装到独立前缀**（如 `/opt/python3.13`）：使用 `./configure --prefix=/opt/python3.13 --enable-optimizations` 和 `make altinstall`，不覆盖 `/usr/bin`；同样准备 mysqlclient 构建依赖。

创建本项目专用 venv 并安装依赖（作为 root 安装，服务账号只读使用）：

```bash
python3.13 -m venv /opt/lab-safety/venv
/opt/lab-safety/venv/bin/python -m pip install --upgrade pip
/opt/lab-safety/venv/bin/python -m pip install -r /opt/lab-safety/current/app/deploy/requirements-production.txt
/opt/lab-safety/venv/bin/python -m pip check
/opt/lab-safety/venv/bin/python --version
chown -R root:lab-safety /opt/lab-safety/venv
chmod -R g+rX,o-rwx /opt/lab-safety/venv
```

记录 `pip freeze` 输出（不含凭据）作为发布证据；不要执行在仓库 `.venv` 中。

### 4.2 放置发布版本

从已评审合并的固定 SHA 导出代码，不使用未提交工作区，不覆盖旧版本以便回滚：

```bash
release_sha=<待发布SHA>
install -d -o root -g lab-safety -m 0750 "/opt/lab-safety/releases/${release_sha}"
git archive --prefix=app/ "${release_sha}" | tar -x -C "/opt/lab-safety/releases/${release_sha}"
# 导出后最终保证 /opt/lab-safety/releases/<sha>/app/manage.py 存在且只读。
chown -R root:lab-safety "/opt/lab-safety/releases/${release_sha}"
chmod -R g+rX,o-rwx "/opt/lab-safety/releases/${release_sha}"
ln -sfn "/opt/lab-safety/releases/${release_sha}/app" /opt/lab-safety/current.new
mv -Tf /opt/lab-safety/current.new /opt/lab-safety/current
```

发布前确认 `current` 指向正确、上一版 release 目录保留；不要使用 `git pull` 在服务目录直接改工作区。

### 4.3 环境文件与权限

```bash
install -o root -g lab-safety -m 0640 /dev/null /etc/lab-safety/lab-safety.env
# 从 deploy/env/lab-safety.env.example 复制后现场填写，不在聊天、命令行参数或仓库中存放真实值。
```

现场生成 `DJANGO_SECRET_KEY`；MySQL 密码建议使用 `secrets.token_urlsafe(32)` 等仅含 URL-safe 字符的随机值，避免 shell/systemd 解析问题；如包含特殊字符，须按 systemd `EnvironmentFile` 规则单独核验。文件应为 `0640 root:lab-safety`，普通用户和 Web 进程不可写。

`DJANGO_ALLOWED_HOSTS` 只填实际域名；`DJANGO_CSRF_TRUSTED_ORIGINS` 必须是 `https://域名`（不带末尾 `/`、路径或通配符）。首次证书验证前 `DJANGO_SECURE_HSTS_SECONDS=0`；`DJANGO_DEBUG=0` 且生产设置模块会拒绝 `1/true/yes/on` 等任意启用写法、过短/占位密钥、通配主机、不安全 CSRF 源、关闭 HTTPS 重定向以及项目源码树内或根目录静态路径。

## 5. 数据库初始化、最小权限与迁移

以本机 MySQL 管理入口创建独立数据库和四个最小权限账号（应用、迁移、备份、隔离恢复）；将模板中的占位密码替换为维护窗口现场生成的值，执行后不要把填好密码的 SQL 保存到仓库。`CREATE USER IF NOT EXISTS` 不会自动轮换已有账号密码，重复执行前按 `ALTER USER` 单独处理：

```bash
# 在交互式 mysql 会话中按 deploy/mysql/create-database-and-users.sql.example 执行。
```

核对（`lab_safety_restore` 只应看到 `lab_safety_restore_*` 数据库范围，不能访问 `lab_safety_prod` 或 Lab4）：

```sql
SHOW GRANTS FOR 'lab_safety_app'@'127.0.0.1';
SHOW GRANTS FOR 'lab_safety_migrator'@'127.0.0.1';
SHOW GRANTS FOR 'lab_safety_backup'@'127.0.0.1';
SHOW GRANTS FOR 'lab_safety_restore'@'127.0.0.1';
SHOW CREATE DATABASE lab_safety_prod;
```

迁移前确认目标库为空（或确认为本项目待升级的独立发布库，不能是 Lab4/开发库），且只由迁移账号执行，不使用 `--fake`：

```bash
sudo bash -c '
  set -a
  . /etc/lab-safety/lab-safety.env
  MYSQL_USER=lab_safety_migrator
  MYSQL_PASSWORD="$(sed -n "s/^password=//p" /etc/lab-safety/migrator-my.cnf)"
  set +a
  export MYSQL_USER MYSQL_PASSWORD
  runuser -u lab-safety --preserve-environment -- \
    /opt/lab-safety/venv/bin/python /opt/lab-safety/current/app/manage.py migrate --noinput
'
```

迁移后只读核对：

```bash
sudo -u lab-safety --preserve-environment -- \
  /opt/lab-safety/venv/bin/python /opt/lab-safety/current/app/manage.py check --database default
```

同时用 Django 查询或 `information_schema.tables` 核对业务表均为 `InnoDB`，记录迁移前后 `django_migrations` 数量；不修改 MySQL 全局 sql_mode/存储引擎/隔离级别。日常 Web 服务环境中的 `MYSQL_USER` 保持为 `lab_safety_app`，不要改成迁移账号。

生成静态文件（用 `lab-safety` 身份、不写入代码目录）：

```bash
sudo -u lab-safety bash -c '
  set -a; . /etc/lab-safety/lab-safety.env; set +a
  exec /opt/lab-safety/venv/bin/python /opt/lab-safety/current/app/manage.py collectstatic --noinput --clear
'
```

确认 `/var/lib/lab-safety/static` 属主 `lab-safety:www-data`、目录 `2750`（setgid 便于新文件归组）、文件 `0640` 或 `0644`（允许 www-data 读取），且不存在目录列表泄露。

## 6. systemd 与 Gunicorn

从 `deploy/systemd/` 复制以下模板到 `/etc/systemd/system/`，按实际路径/端口核对后再启用：

- `lab-safety-web.service`：Gunicorn，2 个 sync worker（若内存紧张可改为 1 个，需经确认并记录）；绑定 `127.0.0.1:8001`；超时 30s；日志写入 journal；`ProtectSystem=strict`、`PrivateTmp`、非 root、内存限制 512M。
- `lab-safety-due-events.service` + `.timer`：每分钟执行 `process_due_events --batch-size 25 --max-batches 10`，负责业务自然到期；单次超时 50s；服务为 oneshot。
- `lab-safety-reminders.service` + `.timer`：每分钟执行 `send_business_reminders --batch-size 25`，独立于 Web 请求和自然到期任务；单次超时 50s；服务为 oneshot。
- `lab-safety-backup.service` + `.timer`：以 `lab-safety` 非 root 身份每日 03:30 执行逻辑备份脚本，写入 `/var/backups/lab-safety`；只读取 `/etc/lab-safety/backup-my.cnf`，不加载 Web 环境变量文件。

创建备份、迁移与隔离恢复配置并限制权限（密码只在维护窗口填写，不提交仓库）：

```bash
install -o root -g lab-safety -m 0640 /dev/null /etc/lab-safety/backup-my.cnf
install -o root -g root -m 0600 /dev/null /etc/lab-safety/migrator-my.cnf
install -o root -g root -m 0600 /dev/null /etc/lab-safety/restore-admin-my.cnf
# 分别按 deploy/mysql/backup-my.cnf.example、migrator-my.cnf.example、restore-admin-my.cnf.example 填写。
```

验证并启动（先确认现有 Lab4 单元不受影响；`systemd-analyze verify` 失败或出现关键警告时停止并排查，不静默忽略）：

```bash
sudo cp deploy/systemd/lab-safety-*.service deploy/systemd/lab-safety-*.timer /etc/systemd/system/
sudo chmod 0644 /etc/systemd/system/lab-safety-*.service /etc/systemd/system/lab-safety-*.timer
sudo systemd-analyze verify /etc/systemd/system/lab-safety-web.service \
  /etc/systemd/system/lab-safety-due-events.service \
  /etc/systemd/system/lab-safety-reminders.service \
  /etc/systemd/system/lab-safety-backup.service
sudo systemctl daemon-reload
sudo systemctl enable --now lab-safety-web.service
sudo systemctl enable --now lab-safety-due-events.timer lab-safety-reminders.timer lab-safety-backup.timer
sudo systemctl status lab-safety-web.service --no-pager
sudo journalctl -u lab-safety-web.service -n 50 --no-pager
```

核对：`ss -ltnp` 中 8001 只绑定 `127.0.0.1`；`systemctl list-timers 'lab-safety-*'` 显示下一个触发时间；不启动 `lab-safety-web` 以外的无关服务。若 `systemd-analyze verify` 因环境差异给出警告，须逐条记录并在维护窗口确认，不能静默忽略关键失败。

## 7. Nginx 反向代理与 HTTPS

模板 `deploy/nginx/lab-safety.conf` 包含独立 80→443 跳转、443 TLS、`/static/` 别名、登录端点限流（`20r/m`，`burst=10`）和回环代理头。操作前先备份现有配置，替换 `server_name` 与证书路径后再启用：

```bash
# 仅作为维护窗口参考；先确认 sites-enabled 中没有同名站点或冲突的 default_server。
sudo install -o root -g root -m 0644 /opt/lab-safety/current/app/deploy/nginx/lab-safety.conf /etc/nginx/sites-available/lab-safety.conf
# 编辑 /etc/nginx/sites-available/lab-safety.conf：
#   server_name lab-safety.example.com;
#   ssl_certificate /etc/ssl/lab-safety/fullchain.pem;
#   ssl_certificate_key /etc/ssl/lab-safety/privkey.pem;
sudo ln -s /etc/nginx/sites-available/lab-safety.conf /etc/nginx/sites-enabled/lab-safety.conf
sudo nginx -t
sudo systemctl reload nginx
```

注意：

- 不编辑或删除现有 Lab4/默认站点配置；如 80/443 已有 `default_server`，只新增独立 `server_name` 的 server 块。模板默认只监听 IPv4；若主机启用 IPv6 且确认需要，再补充 `listen [::]:80;` / `listen [::]:443 ssl http2;` 并用 `nginx -t` 验证，不得盲目 reload。
- `X-Forwarded-Proto` 由 Nginx 用 `$scheme` 覆盖，不能透传客户端伪造值；Gunicorn 仅绑定回环，`config.production_settings` 才信任该代理头。
- 证书 `server_name` 与 `ALLOWED_HOSTS`、`CSRF_TRUSTED_ORIGINS` 三者一致；先确认 HTTPS 证书链有效，再讨论启用 HSTS。HSTS 初始保持 `DJANGO_SECURE_HSTS_SECONDS=0`，经发布评审确认后可设置 3600 等较小值并复测。
- 登录限流阈值 `20r/m burst=10` 是初始候选值；若校园共享出口导致误伤或攻击压力，需与 A/C 评估后调整并记录，不能为通过检查而关闭。
- 若证书目录属主/权限不允许 Nginx 读取，应按证书管理规定处理，不把私钥放宽到全局可读。
- 模板在 `/static/` 单独重复声明 `X-Content-Type-Options`、`X-Frame-Options` 和 `Referrer-Policy`，因为 location 内声明 `add_header` 不会继承 server 级响应头；同时关闭 `autoindex` 并仅使用 `expires` 生成缓存头，避免重复 `Cache-Control`。
- `listen 443 ssl http2;` 兼容维护前历史基线的 Nginx 1.18；若实际版本为 1.25+ 出现弃用提示，经 A/C 确认后按版本改写为 `listen 443 ssl;` + `http2 on;` 并用 `nginx -t` 复测。
- 应用安全配置核验（在有环境文件且不触发写操作的前提下）：

```bash
sudo -u lab-safety bash -c '
  set -a; . /etc/lab-safety/lab-safety.env; set +a
  cd /opt/lab-safety/current/app
  exec /opt/lab-safety/venv/bin/python manage.py check --deploy --settings=config.production_settings
'
```

`check --deploy` 的 warning 须逐条记录；例如 HSTS 在首轮验证前为 0 属预期，不能把 warning 当成通过 HTTPS/HSTS 已验收。

## 8. 发布后只读核验与调度验证

```bash
# 建议使用有 systemctl/journalctl 只读权限的维护账号执行；脚本会在服务/端口/HTTPS/静态资源不符时非零退出。
bash /opt/lab-safety/current/app/deploy/scripts/verify-deployment.sh <站点域名> <可选-Lab4只读探针URL>
```

同时人工核对：

1. `systemctl is-active`：`lab-safety-web`、`nginx`、`mysql`；三个 timer 已启用且有下次触发时间。
2. `journalctl -u lab-safety-web -n 50` 无未处理 traceback；Nginx error log 无新增权限/upstream 失败；`ss -ltnp` 无 `0.0.0.0:8001`。
3. HTTPS 页面（登录页、静态 CSS）返回 200，HTTP 返回 301 HTTPS；响应头含 `X-Content-Type-Options`、`X-Frame-Options`、安全 Cookie（`Secure`、`SameSite=Lax`、`HttpOnly`），实际登录后核对 Session Cookie。
4. 调度任务：停止访问网页，跨过提醒/到期时间点后查看 `journalctl -u lab-safety-reminders.service` 与 `journalctl -u lab-safety-due-events.service`，确认输出新增数量、退出状态为 0；重复运行 `send_business_reminders` 应返回零新增，核对收件箱与已读状态未被覆盖。失败时保留非零退出码和日志，不虚构成功。
5. 资源：`free -h`、`df -h`、`systemctl show lab-safety-web -p MemoryCurrent`，与维护前基线比较；确认 1 核 1.7 GiB 下 Lab4 与原服务无异常。
6. 数据库：业务账号只能连接 `lab_safety_prod`；应用表均为 InnoDB；禁止出现项目库外的连接库名，禁止尝试修改全局 MySQL 配置。

## 9. 备份、隔离恢复与版本回滚

### 9.1 备份

备份脚本 `deploy/scripts/backup-mysql.sh` 以 `lab-safety` 非 root 身份运行，读取 `/etc/lab-safety/backup-my.cnf`（`root:lab-safety 0640`，脚本拒绝其他用户可读或同组可写的配置），用 `mysqldump --single-transaction --quick --no-tablespaces --triggers --events` 导出后 gzip，校验 gzip 完整性与 SHA-256 后才原子发布，并在失败时清理临时/未验证文件；默认保留 14 天（可用 `RETENTION_DAYS` 调整）。脚本只接受 `lab_safety_` 前缀数据库名，拒绝根目录备份目录。备份目录 `lab-safety:lab-safety 0700`，备份与 `.sha256` 文件 `0600`。

```bash
sudo systemctl start lab-safety-backup.service
sudo journalctl -u lab-safety-backup.service -n 20 --no-pager
sudo ls -l /var/backups/lab-safety
```

备份文件、校验文件、归档和任何密码都不得进入 Git 或 PR。

### 9.2 隔离恢复演练

只在维护窗口使用隔离恢复账号配置 `/etc/lab-safety/restore-admin-my.cnf`（`root:root 0600`，使用 `lab_safety_restore` 专用账号而非 root/本地 DBA，不提交），恢复目标必须以 `lab_safety_restore_` 开头且匹配日期格式；脚本强制要求同名 `.sha256` 校验文件并核对 SHA-256、gzip、拒绝已存在目标库、生产库或 Lab4 库，不自动删除临时库。成功条件包括业务表数量大于 0、非 InnoDB 表数量为 0、已应用迁移数大于 0；任何失败都会保留临时库并提示人工清理。

```bash
sudo bash /opt/lab-safety/current/app/deploy/scripts/restore-verify.sh \
  --create /var/backups/lab-safety/<backup>.sql.gz lab_safety_restore_YYYYMMDD
```

核对脚本输出的表数量、`非 InnoDB 表数量=0`、`已应用迁移数`；再用只读查询抽查关键表与 `django_migrations`，并可用独立只读连接/临时设置核验 `manage.py showmigrations`。确认恢复库与生产库隔离、原生产服务未受影响后，才在维护窗口手动执行 `DROP DATABASE \`lab_safety_restore_YYYYMMDD\`;` 清理临时库。不得把恢复演练写成“已通过”直到实际执行并保存脱敏输出。

### 9.3 版本回滚

1. **代码回滚（首选）**：保留上一版 release 目录。Web 与调度器停止窗口内将 `/opt/lab-safety/current` 原子切回上一版，使用上一版重新执行 `collectstatic`，`systemctl restart lab-safety-web` 并确认 timers 下一次执行使用同一 `current`；验证页面、日志与 Lab4。记录回滚前后 SHA。
2. **数据库兼容性**：迁移按向前兼容设计使用；代码回滚前先判断上一版是否兼容当前表结构。兼容则只需代码回滚；不兼容时不得直接反向执行破坏性 SQL。
3. **数据库回滚（需 A/C/负责人确认）**：先停止新应用写入并保留当前库完整备份；把已验证备份恢复到新的隔离库 `lab_safety_restore_*`，核对迁移版本、业务数据和权限，再经明确发布审批切回旧库或按恢复方案重建；不删除/覆盖原生产库，必须先有备份和回滚窗口。整个演练需记录环境、SHA、命令、结果和遗留风险。

## 10. Lab4 隔离与复测方案

维护前、发布后、回滚后各执行一次只读复测：

- 记录并对比 Lab4 的 systemd 单元状态、进程 PID/用户、监听端口、Nginx 配置摘要、只读探针 URL 的 HTTP 状态和响应体摘要（或响应时间）。
- 确认本项目未复用 Lab4 的目录、用户、虚拟环境、数据库、MySQL 账号、systemd 单元、Nginx server 块或端口；未修改系统 Python 3.10、MySQL 全局配置、Nginx 默认站点、现有 22/80 监听。
- 公网只开放 22（受控 SSH）、80（跳转/现有服务）、443（新增 HTTPS，经安全组批准）；8001 仅回环，3306/33060 仅回环；不开放新数据库端口。
- 如发现任何 Lab4 回归：立即停止新增切换，恢复 Nginx 配置备份并 `nginx -t && systemctl reload nginx`，停用本项目新单元（不删除数据/备份），保留日志和 `ss -ltnp`/`systemctl status` 证据，待负责人确认后再排查。

## 11. 部署证据清单（维护窗口填写）

| 项 | 命令/操作 | 预期 | 实际 | 证据位置/时间 |
| --- | --- | --- | --- | --- |
| 只读基线 | `preflight-readonly.sh` | 记录端口/服务/资源/Lab4 | 待执行 | 待填写 |
| Python 3.13 与 venv | `python3.13 --version`、`pip check` | 独立 3.13，系统 3.10 未变 | 待执行 | 待填写 |
| 数据库权限与迁移 | `SHOW GRANTS`、`migrate --noinput`、`check --database default` | 独立库/最小权限/InnoDB | 待执行 | 待填写 |
| 生产配置检查 | `manage.py check --deploy --settings=config.production_settings` | 关键安全项通过，warning 已审阅 | 待执行 | 待填写 |
| systemd/Gunicorn | `systemctl status`、`ss -ltnp` | 非 root、回环 8001、日志正常 | 待执行 | 待填写 |
| Nginx/HTTPS | `nginx -t`、HTTPS 响应头、静态资源 | 独立域名/证书，Cookie 安全 | 待执行 | 待填写 |
| 调度器 | timers、跨阈值日志、重复运行 | 每分钟触发、零重复提醒 | 待执行 | 待填写 |
| 备份/隔离恢复 | `backup-mysql.sh`、`restore-verify.sh` | 备份可解压、恢复库 InnoDB | 待执行 | 待填写 |
| Lab4 复测 | 维护前/后只读探针与服务状态 | 无变化、无回归 | 待执行 | 待填写 |

目前以上云端项均 **未执行**；在获得连接条件和维护窗口前，本手册及模板只作为准备成果，不构成云端验收结论。

## 12. 本地可重复检查（非云端验收）

在仓库根目录使用项目虚拟环境 Python 3.13 和 bash（Linux 或 Git Bash）执行：

```bash
.venv/Scripts/python.exe deploy/tests/test_deployment_config.py -v   # Windows
# .venv/bin/python deploy/tests/test_deployment_config.py -v         # Linux
bash deploy/tests/test_deployment_scripts.sh
```

- `test_deployment_config.py` 覆盖：生产设置拒绝不安全 DEBUG/密钥/ALLOWED_HOSTS/CSRF/HTTPS 重定向/HSTS/静态路径；systemd 非 root 与真实管理命令；Nginx 隔离、代理头、安全头和登录限流；MySQL 最小权限模板；部署文件 LF 与敏感信息扫描。
- `test_deployment_scripts.sh` 使用模拟 `mysql`/`mysqldump` 覆盖备份成功、权限/数据库名/保留期拒绝、管道失败清理、校验失败清理、恢复目标/生产库/Lab4/已存在库拒绝、校验和与 gzip 校验、成功恢复输出及非 InnoDB/空库/空迁移/恢复中断失败保留现场；非 Linux 主机跳过文件权限位断言。
- 上述检查 **不是** systemd、Nginx、Gunicorn、真实 MySQL 或 HTTPS 的运行验收；这些云端项仍待维护窗口实际执行。