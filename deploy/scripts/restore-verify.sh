#!/usr/bin/env bash
set -euo pipefail

# 把指定备份恢复到一个全新的隔离数据库并做只读完整性检查。
# 只允许 lab_safety_restore_ 前缀的临时库，禁止覆盖生产库或 legacy lab4 数据库名；
# 校验文件必须与待恢复文件严格绑定（单个记录、文件名 basename 一致、64 位 SHA-256），
# 校验失败不创建恢复库或导入数据；不自动删除临时库，失败后保留现场供人工排查。
# 用法：restore-verify.sh --create <backup.sql.gz> <lab_safety_restore_YYYYMMDD>

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/lib/backup-verify.sh"

ADMIN_CONFIG="${RESTORE_ADMIN_MY_CNF:-/etc/lab-safety/restore-admin-my.cnf}"
PRODUCTION_DATABASE="${MYSQL_DATABASE:-lab_safety_prod}"

usage() {
  echo "用法：$0 --create <backup.sql.gz> <lab_safety_restore_YYYYMMDD>" >&2
  exit 2
}

if [[ "${1:-}" != "--create" || "$#" -ne 3 ]]; then
  usage
fi
backup_file="$2"
restore_db="$3"

if [[ -L "$backup_file" || ! -r "$backup_file" || ! -f "$backup_file" ]]; then
  echo "备份文件不可读、不是普通文件或为符号链接：$backup_file" >&2
  exit 1
fi
if [[ ! -r "$ADMIN_CONFIG" || ! -f "$ADMIN_CONFIG" ]]; then
  echo "恢复配置不可读或不是普通文件：$ADMIN_CONFIG" >&2
  exit 1
fi
if [[ ! "$restore_db" =~ ^lab_safety_restore_[0-9]{8}(_[0-9]{4})?$ ]]; then
  echo "恢复目标库必须匹配 lab_safety_restore_YYYYMMDD（可带 _HHMM）。" >&2
  exit 1
fi
if [[ "$restore_db" == "$PRODUCTION_DATABASE" || "$restore_db" == *lab4* ]]; then
  echo "拒绝覆盖生产库或 legacy lab4 数据库名称。" >&2
  exit 1
fi
normalize_permissions_for_check "$backup_file" "备份文件" || exit 1

if ! verify_backup_checksum_binding "$backup_file"; then
  exit 1
fi
expected_hash="$VERIFIED_BACKUP_HASH"
if ! verify_backup_digest "$backup_file" "$expected_hash"; then
  exit 1
fi
backup_identity="$(stat -Lc '%d:%i' -- "$backup_file" 2>/dev/null || true)"
if ! gzip -t -- "$backup_file"; then
  echo "备份文件 gzip 完整性校验失败。" >&2
  exit 1
fi

existing_count="$(mysql --defaults-extra-file="$ADMIN_CONFIG" --batch --skip-column-names \
  -e "SELECT COUNT(*) FROM information_schema.schemata WHERE schema_name='${restore_db}';")"
if [[ "$existing_count" != "0" ]]; then
  echo "恢复目标库已存在，拒绝覆盖：$restore_db" >&2
  exit 1
fi

# 创建恢复库前再次绑定校验，避免校验后文件被替换或修改。
if [[ -n "$backup_identity" && "$(stat -Lc '%d:%i' -- "$backup_file" 2>/dev/null || true)" != "$backup_identity" ]]; then
  echo "备份文件在校验后被替换，拒绝恢复。" >&2
  exit 1
fi
if ! verify_backup_digest "$backup_file" "$expected_hash"; then
  exit 1
fi

mysql --defaults-extra-file="$ADMIN_CONFIG" \
  -e "CREATE DATABASE \`${restore_db}\` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;"

# 导入前最后复核，确保校验与恢复对象一致。
if [[ -n "$backup_identity" && "$(stat -Lc '%d:%i' -- "$backup_file" 2>/dev/null || true)" != "$backup_identity" ]]; then
  echo "备份文件在恢复前被替换；临时库 ${restore_db} 未自动删除，请人工核对。" >&2
  exit 1
fi
if ! verify_backup_digest "$backup_file" "$expected_hash"; then
  echo "备份文件在恢复前发生变化；临时库 ${restore_db} 未自动删除，请人工核对。" >&2
  exit 1
fi

if ! gunzip -c -- "$backup_file" | mysql --defaults-extra-file="$ADMIN_CONFIG" "$restore_db"; then
  echo "恢复失败；临时库 ${restore_db} 可能仅部分恢复，未自动删除，请人工核对后清理。" >&2
  exit 1
fi

non_innodb="$(mysql --defaults-extra-file="$ADMIN_CONFIG" --batch --skip-column-names \
  -e "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='${restore_db}' AND engine <> 'InnoDB';")"
table_count="$(mysql --defaults-extra-file="$ADMIN_CONFIG" --batch --skip-column-names \
  -e "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='${restore_db}';")"
migration_count="$(mysql --defaults-extra-file="$ADMIN_CONFIG" --batch --skip-column-names \
  -e "SELECT COUNT(*) FROM \`${restore_db}\`.django_migrations;")"

echo "隔离恢复库：$restore_db"
echo "表数量：$table_count"
echo "非 InnoDB 表数量：$non_innodb"
echo "已应用迁移数：$migration_count"

for value in "$non_innodb" "$table_count" "$migration_count"; do
  if [[ ! "$value" =~ ^[0-9]+$ ]]; then
    echo "恢复验证查询返回非数字结果；临时库 ${restore_db} 未自动删除。" >&2
    exit 1
  fi
done
if [[ "$table_count" == "0" ]]; then
  echo "恢复库没有业务表；临时库 ${restore_db} 未自动删除。" >&2
  exit 1
fi
if [[ "$non_innodb" != "0" ]]; then
  echo "发现非 InnoDB 表，恢复验证未通过；临时库 ${restore_db} 未自动删除。" >&2
  exit 1
fi
if [[ "$migration_count" == "0" ]]; then
  echo "恢复库没有已应用迁移记录；临时库 ${restore_db} 未自动删除。" >&2
  exit 1
fi

echo "请使用只读查询核对业务表与迁移记录，确认后再手动清理："
echo "DROP DATABASE \`${restore_db}\`;"