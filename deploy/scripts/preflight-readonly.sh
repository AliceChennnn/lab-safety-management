#!/usr/bin/env bash
set -euo pipefail

# 维护窗口前的只读检查；不启动、停止、重启任何服务，不修改配置或数据库。

section() {
  printf '\n== %s ==\n' "$1"
}

section "系统与资源"
uname -a
if [[ -r /etc/os-release ]]; then
  grep -E '^(PRETTY_NAME|VERSION_ID)=' /etc/os-release || true
fi
free -h
df -h / /opt /var 2>/dev/null || df -h
uptime

section "关键进程与服务"
systemctl is-active nginx mysql 2>&1 || true
systemctl list-units --type=service --state=running 2>/dev/null \
  | grep -Ei 'nginx|mysql|lab|uwsgi|gunicorn|python' || true
ps -eo user,pid,ppid,stat,etime,cmd \
  | grep -Ei 'nginx|mysql|mariadb|lab4|uwsgi|gunicorn|django|flask|node|java|python' \
  | grep -v grep || true

section "监听端口（含 80/443/3306/8001/33060）"
ss -ltnp 2>&1 || netstat -ltnp 2>&1 || true

section "Nginx 现状（只读）"
if command -v nginx >/dev/null 2>&1; then
  nginx -v 2>&1 || true
  if command -v sudo >/dev/null 2>&1; then
    sudo -n nginx -T 2>&1 | sed -n '1,220p' || true
  else
    nginx -T 2>&1 | sed -n '1,220p' || true
  fi
else
  echo "未找到 nginx 命令"
fi

section "Python 与工具版本"
for command_name in python3 python3.13 python3.10 mysql mysqldump gunicorn systemctl; do
  if command -v "$command_name" >/dev/null 2>&1; then
    command -v "$command_name"
    "$command_name" --version 2>&1 || true
  else
    echo "$command_name: 未安装"
  fi
done
if command -v python3.10 >/dev/null 2>&1; then
  echo "系统 Python 3.10 若被既有应用或旧 Demo 使用则保留，不替换、不覆盖；先只读确认归属与依赖。"
fi

section "部署路径（尚未创建时应显示不存在）"
for path in /opt/lab-safety /etc/lab-safety /var/lib/lab-safety /var/backups/lab-safety; do
  if [[ -e "$path" ]]; then
    ls -ld "$path"
  else
    echo "$path: 不存在"
  fi
done

section "MySQL 只读核对（需要本地可用的管理凭据或 auth_socket）"
if command -v mysql >/dev/null 2>&1; then
  mysql --batch --skip-column-names -e "SELECT VERSION(), @@default_storage_engine, @@global.transaction_isolation;" 2>&1 || true
  mysql --batch --skip-column-names -e "SHOW DATABASES;" 2>&1 || true
else
  echo "未找到 mysql 客户端"
fi

echo "\n只读检查完成；未执行任何写入操作。"