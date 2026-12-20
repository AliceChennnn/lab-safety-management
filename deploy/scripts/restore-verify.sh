#!/usr/bin/env bash
set -euo pipefail

# 把指定备份恢复到一个全新的隔离数据库并做只读完整性检查。
# 只允许 lab_safety_restore_ 前缀的临时库，禁止覆盖生产库或 Lab4 库；
# 不自动删除临时库，失败后保留现场供人工排查。
# 用法：restore-verify.sh --create <backup.sql.gz> <lab_safety_restore_YYYYMMDD>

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

if [[ ! -r "$backup_file" || ! -f "$backup_file" ]]; then
  echo "备份文件不可读或不是普通文件：$backup_file" >&2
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
  echo "拒绝覆盖生产库或 Lab4 数据库。" >&2
  exit 1
fi

checksum_file="${backup_file}.sha256"
if [[ ! -r "$checksum_file" || ! -f "$checksum_file" ]]; then
  echo "缺少或不可读备份校验文件：$checksum_file" >&2
  exit 1
fi
backup_dir="$(cd -- "$(dirname -- "$backup_file")" && pwd)"
checksum_name="$(basename -- "$checksum_file")"
if ! ( cd -- "$backup_dir" && sha256sum -c -- "$checksum_name" >/dev/null ); then
  echo "备份文件 SHA-256 校验失败。" >&2
  exit 1
fi
gzip -t -- "$backup_file"

existing_count="$(mysql --defaults-extra-file="$ADMIN_CONFIG" --batch --skip-column-names \
  -e "SELECT COUNT(*) FROM information_schema.schemata WHERE schema_name='${restore_db}';")"
if [[ "$existing_count" != "0" ]]; then
  echo "恢复目标库已存在，拒绝覆盖：$restore_db" >&2
  exit 1
fi

mysql --defaults-extra-file="$ADMIN_CONFIG" \
  -e "CREATE DATABASE \`${restore_db}\` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;"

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