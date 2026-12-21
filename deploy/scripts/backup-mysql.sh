#!/usr/bin/env bash
set -euo pipefail

# 逻辑备份当前生产库；不读取或打印密码。
# 以非 root 的 lab-safety 服务账号运行；备份配置应为 root:lab-safety 0640。
# 依赖：mysql 客户端、mysqldump、gzip、sha256sum、find、stat。

CONFIG_PATH="${BACKUP_MY_CNF:-/etc/lab-safety/backup-my.cnf}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/lab-safety}"
DATABASE_NAME="${MYSQL_DATABASE:-lab_safety_prod}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"

if [[ ! -r "$CONFIG_PATH" || ! -f "$CONFIG_PATH" ]]; then
  echo "备份配置不可读或不是普通文件：$CONFIG_PATH" >&2
  exit 1
fi
if command -v stat >/dev/null 2>&1; then
  config_mode="$(stat -c '%a' "$CONFIG_PATH" 2>/dev/null || true)"
  if [[ "$config_mode" =~ ^[0-7]+$ ]]; then
    config_mode_value=$((8#$config_mode))
    if (( (config_mode_value & 0007) != 0 || (config_mode_value & 0030) != 0 )); then
      echo "备份配置权限过宽（禁止其他用户访问及同组写入/执行）：$CONFIG_PATH" >&2
      exit 1
    fi
  fi
fi
if [[ ! "$DATABASE_NAME" =~ ^lab_safety_[A-Za-z0-9_]+$ ]]; then
  echo "数据库名不合法（必须是本项目 lab_safety_ 前缀库）：$DATABASE_NAME" >&2
  exit 1
fi
if [[ ! "$RETENTION_DAYS" =~ ^[1-9][0-9]*$ ]]; then
  echo "RETENTION_DAYS 必须为正整数。" >&2
  exit 1
fi
if [[ -z "$BACKUP_DIR" || "$BACKUP_DIR" == "/" ]]; then
  echo "BACKUP_DIR 必须是非根目录。" >&2
  exit 1
fi

umask 077
mkdir -p -- "$BACKUP_DIR"
chmod 0700 -- "$BACKUP_DIR"
if [[ ! -d "$BACKUP_DIR" || ! -w "$BACKUP_DIR" ]]; then
  echo "备份目录不可写：$BACKUP_DIR" >&2
  exit 1
fi

timestamp="$(date '+%Y%m%d-%H%M%S')"
target="$BACKUP_DIR/${DATABASE_NAME}-${timestamp}.sql.gz"
checksum="${target}.sha256"
if [[ -e "$target" || -e "$checksum" ]]; then
  echo "目标备份或校验文件已存在，拒绝覆盖：$target" >&2
  exit 1
fi
temporary="${target}.tmp.$$"
checksum_tmp="${checksum}.tmp.$$"
publish_complete=0

cleanup() {
  rm -f -- "$temporary" "$checksum_tmp"
  if [[ "$publish_complete" != "1" ]]; then
    rm -f -- "$target"
  fi
}
trap cleanup EXIT

mysqldump \
  --defaults-extra-file="$CONFIG_PATH" \
  --protocol=TCP \
  --default-character-set=utf8mb4 \
  --single-transaction \
  --quick \
  --no-tablespaces \
  --hex-blob \
  --set-gtid-purged=OFF \
  --triggers \
  --events \
  "$DATABASE_NAME" | gzip -9 > "$temporary"

gzip -t -- "$temporary"
mv -- "$temporary" "$target"
hash="$(sha256sum -- "$target" | awk '{print $1}')"
if [[ ! "$hash" =~ ^[0-9a-fA-F]{64}$ ]]; then
  echo "无法生成有效的 SHA-256 校验值。" >&2
  exit 1
fi
printf '%s  %s\n' "$hash" "$(basename -- "$target")" > "$checksum_tmp"
chmod 0600 -- "$target" "$checksum_tmp"
(
  cd "$BACKUP_DIR"
  sha256sum -c -- "$(basename -- "$checksum_tmp")" >/dev/null
)
mv -- "$checksum_tmp" "$checksum"
publish_complete=1
trap - EXIT

find "$BACKUP_DIR" -maxdepth 1 -type f \
  \( -name "${DATABASE_NAME}-*.sql.gz" -o -name "${DATABASE_NAME}-*.sql.gz.sha256" \) \
  -mtime "+${RETENTION_DAYS}" -delete

echo "备份完成：$target"
echo "校验文件：$checksum"