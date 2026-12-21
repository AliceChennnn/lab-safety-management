#!/usr/bin/env bash
set -euo pipefail

# 本地模拟命令测试备份/恢复脚本的失败处理与目标限制；不连接真实 MySQL。
# 可在 Linux 或 Git Bash 执行：bash deploy/tests/test_deployment_scripts.sh

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
BACKUP_SCRIPT="$REPO_ROOT/deploy/scripts/backup-mysql.sh"
RESTORE_SCRIPT="$REPO_ROOT/deploy/scripts/restore-verify.sh"

TMP_ROOT="${TMPDIR:-/tmp}"
TMP="$(mktemp -d "$TMP_ROOT/lab-safety-deploy-test.XXXXXX")"
cleanup() {
  rm -rf -- "$TMP"
}
trap cleanup EXIT

BIN="$TMP/bin"
mkdir -p "$BIN"
FAKE_LOG="$TMP/fake.log"
FAKE_MYSQL_LOG="$TMP/fake-mysql.log"
BACKUP_DIR="$TMP/backups"
BACKUP_CONFIG="$TMP/backup.cnf"
RESTORE_CONFIG="$TMP/restore.cnf"
printf '[client]\nuser=lab_safety_backup\npassword=CHANGE_ME\n' > "$BACKUP_CONFIG"
printf '[client]\nuser=lab_safety_restore\npassword=CHANGE_ME\n' > "$RESTORE_CONFIG"
chmod 600 "$BACKUP_CONFIG" "$RESTORE_CONFIG"

fail() {
  echo "测试失败：$*" >&2
  exit 1
}

expect_ok() {
  if ! "$@" > "$TMP/last.out" 2> "$TMP/last.err"; then
    echo "命令意外失败：$*" >&2
    cat "$TMP/last.out" >&2 || true
    cat "$TMP/last.err" >&2 || true
    exit 1
  fi
}

expect_fail() {
  if "$@" > "$TMP/last.out" 2> "$TMP/last.err"; then
    echo "命令本应失败但成功：$*" >&2
    cat "$TMP/last.out" >&2 || true
    cat "$TMP/last.err" >&2 || true
    exit 1
  fi
}

cat > "$BIN/stat" <<'EOF'
#!/usr/bin/env bash
if [[ "${1:-}" == "-c" && "${2:-}" == "%a" && -n "${FAKE_CONFIG_MODE:-}" ]]; then
  printf '%s\n' "$FAKE_CONFIG_MODE"
  exit 0
fi
exec /usr/bin/stat "$@"
EOF
cat > "$BIN/mysqldump" <<'EOF'
#!/usr/bin/env bash
printf 'mysqldump %s\n' "$*" >> "$FAKE_LOG"
if [[ "${FAKE_MYSQLDUMP_FAIL:-0}" == "1" ]]; then
  printf 'CREATE TABLE partial (id INT) ENGINE=InnoDB;\n'
  exit 1
fi
printf 'CREATE TABLE sample (id INT) ENGINE=InnoDB;\n'
EOF
cat > "$BIN/mysql" <<'EOF'
#!/usr/bin/env bash
printf 'mysql %s\n' "$*" >> "$FAKE_MYSQL_LOG"
args="$*"
if [[ "$args" == *"information_schema.schemata"* ]]; then
  printf '%s\n' "${FAKE_SCHEMA_EXISTS:-0}"
  exit 0
fi
if [[ "$args" == *"engine <> 'InnoDB'"* ]]; then
  printf '%s\n' "${FAKE_NON_INNODB:-0}"
  exit 0
fi
if [[ "$args" == *"SELECT COUNT(*) FROM information_schema.tables"* ]]; then
  printf '%s\n' "${FAKE_TABLE_COUNT:-12}"
  exit 0
fi
if [[ "$args" == *".django_migrations"* ]]; then
  printf '%s\n' "${FAKE_MIGRATION_COUNT:-45}"
  exit 0
fi
if [[ "$args" == *"CREATE DATABASE"* ]]; then
  exit 0
fi
if [[ "${FAKE_RESTORE_FAIL:-0}" == "1" ]]; then
  cat >/dev/null || true
  exit 1
fi
if [[ "$args" != *" -e "* && "$args" != *"--batch"* ]]; then
  cat >/dev/null
fi
exit 0
EOF
chmod +x "$BIN/stat" "$BIN/mysqldump" "$BIN/mysql"
mkdir -p "$TMP/bin-sha-fail"
cat > "$TMP/bin-sha-fail/sha256sum" <<'EOF'
#!/usr/bin/env bash
if [[ "$*" == *"-c"* ]]; then
  exit 1
fi
exec /usr/bin/sha256sum "$@"
EOF
chmod +x "$TMP/bin-sha-fail/sha256sum"

TEST_PATH="$BIN:$PATH"
CONFIG_MODE=640
DB_NAME=lab_safety_prod
RETENTION_DAYS=14
MYSQL_FAIL=0
RESTORE_PROD_DB=lab_safety_prod
FAKE_SCHEMA_EXISTS=0
FAKE_NON_INNODB=0
FAKE_TABLE_COUNT=12
FAKE_MIGRATION_COUNT=45
FAKE_RESTORE_FAIL=0

run_backup() {
  env PATH="$TEST_PATH" \
      FAKE_LOG="$FAKE_LOG" \
      BACKUP_MY_CNF="$BACKUP_CONFIG" \
      BACKUP_DIR="$BACKUP_DIR" \
      MYSQL_DATABASE="$DB_NAME" \
      RETENTION_DAYS="$RETENTION_DAYS" \
      FAKE_CONFIG_MODE="$CONFIG_MODE" \
      FAKE_MYSQLDUMP_FAIL="$MYSQL_FAIL" \
      bash "$BACKUP_SCRIPT"
}

run_restore() {
  env PATH="$TEST_PATH" \
      FAKE_MYSQL_LOG="$FAKE_MYSQL_LOG" \
      RESTORE_ADMIN_MY_CNF="$RESTORE_CONFIG" \
      MYSQL_DATABASE="$RESTORE_PROD_DB" \
      FAKE_SCHEMA_EXISTS="$FAKE_SCHEMA_EXISTS" \
      FAKE_NON_INNODB="$FAKE_NON_INNODB" \
      FAKE_TABLE_COUNT="$FAKE_TABLE_COUNT" \
      FAKE_MIGRATION_COUNT="$FAKE_MIGRATION_COUNT" \
      FAKE_RESTORE_FAIL="$FAKE_RESTORE_FAIL" \
      bash "$RESTORE_SCRIPT" "$@"
}

# --- 备份：成功、校验和与保留期清理 ---
rm -rf -- "$BACKUP_DIR"
mkdir -p "$BACKUP_DIR"
printf 'old\n' > "$BACKUP_DIR/lab_safety_prod-20200101-000000.sql.gz"
printf 'old\n' > "$BACKUP_DIR/lab_safety_prod-20200101-000000.sql.gz.sha256"
printf 'keep\n' > "$BACKUP_DIR/unrelated.sql.gz"
touch -d '20 days ago' \
  "$BACKUP_DIR/lab_safety_prod-20200101-000000.sql.gz" \
  "$BACKUP_DIR/lab_safety_prod-20200101-000000.sql.gz.sha256"
: > "$FAKE_LOG"
CONFIG_MODE=640; DB_NAME=lab_safety_prod; RETENTION_DAYS=14; MYSQL_FAIL=0
expect_ok run_backup
backup_file="$(find "$BACKUP_DIR" -maxdepth 1 -type f -name 'lab_safety_prod-*.sql.gz' ! -name '20200101-000000.sql.gz' | head -n 1)"
[[ -n "$backup_file" && -f "$backup_file" ]] || fail "未生成新的备份文件"
[[ -f "${backup_file}.sha256" ]] || fail "未生成校验文件"
( cd "$BACKUP_DIR" && sha256sum -c "$(basename -- "${backup_file}").sha256" >/dev/null ) || fail "校验文件无法通过"
[[ ! -e "$BACKUP_DIR/lab_safety_prod-20200101-000000.sql.gz" ]] || fail "过期备份未清理"
[[ ! -e "$BACKUP_DIR/lab_safety_prod-20200101-000000.sql.gz.sha256" ]] || fail "过期校验文件未清理"
[[ -e "$BACKUP_DIR/unrelated.sql.gz" ]] || fail "误删无关文件"
case "$(uname -s)" in
  Linux)
    [[ "$(stat -c '%a' "$BACKUP_DIR")" == "700" ]] || fail "备份目录权限不是 700"
    [[ "$(stat -c '%a' "$backup_file")" == "600" ]] || fail "备份文件权限不是 600"
    [[ "$(stat -c '%a' "${backup_file}.sha256")" == "600" ]] || fail "校验文件权限不是 600"
    ;;
  *)
    echo "skip: 当前主机不是 Linux，文件权限位断言留待真实 Linux 维护窗口复核"
    ;;
esac
if grep -q 'CHANGE_ME' "$FAKE_LOG"; then
  fail "命令行日志不应包含配置密码"
fi
echo "ok: 备份成功、校验和及保留期清理"

# --- 备份：不安全输入和权限拒绝 ---
: > "$FAKE_LOG"
CONFIG_MODE=644; DB_NAME=lab_safety_prod; RETENTION_DAYS=14; MYSQL_FAIL=0
expect_fail run_backup
[[ ! -s "$FAKE_LOG" ]] || fail "配置权限过宽时不应调用 mysqldump"

: > "$FAKE_LOG"
CONFIG_MODE=640; DB_NAME=lab4_prod
expect_fail run_backup
[[ ! -s "$FAKE_LOG" ]] || fail "非本项目数据库名不应调用 mysqldump"

: > "$FAKE_LOG"
DB_NAME=lab_safety_prod; RETENTION_DAYS=0
expect_fail run_backup
[[ ! -s "$FAKE_LOG" ]] || fail "非法保留期不应调用 mysqldump"

: > "$FAKE_LOG"
RETENTION_DAYS=14
env PATH="$TEST_PATH" FAKE_LOG="$FAKE_LOG" BACKUP_MY_CNF="$BACKUP_CONFIG" BACKUP_DIR="/" \
  MYSQL_DATABASE="lab_safety_prod" RETENTION_DAYS="14" FAKE_CONFIG_MODE="640" \
  bash "$BACKUP_SCRIPT" > "$TMP/last.out" 2> "$TMP/last.err" && fail "根目录备份目录应被拒绝"
[[ ! -s "$FAKE_LOG" ]] || fail "非法备份目录不应调用 mysqldump"
echo "ok: 备份脚本拒绝不安全输入"

# --- 备份：mysqldump 失败时清理部分文件 ---
rm -rf -- "$BACKUP_DIR"
mkdir -p "$BACKUP_DIR"
: > "$FAKE_LOG"
CONFIG_MODE=640; DB_NAME=lab_safety_prod; RETENTION_DAYS=14; MYSQL_FAIL=1
expect_fail run_backup
if find "$BACKUP_DIR" -maxdepth 1 -type f | grep -q .; then
  fail "mysqldump 失败后遗留部分备份文件"
fi
echo "ok: 备份管道失败清理"

# --- 备份：校验失败时清理未发布目标 ---
rm -rf -- "$BACKUP_DIR"
mkdir -p "$BACKUP_DIR"
: > "$FAKE_LOG"
TEST_PATH="$TMP/bin-sha-fail:$BIN:$PATH"
CONFIG_MODE=640; DB_NAME=lab_safety_prod; RETENTION_DAYS=14; MYSQL_FAIL=0
expect_fail run_backup
if find "$BACKUP_DIR" -maxdepth 1 -type f | grep -q .; then
  fail "校验失败后遗留未验证备份或校验文件"
fi
TEST_PATH="$BIN:$PATH"
echo "ok: 备份校验失败清理"

# --- 恢复：准备有效备份与校验 ---
valid_backup="$TMP/valid.sql.gz"
printf 'CREATE TABLE sample (id INT) ENGINE=InnoDB;\n' | gzip -c > "$valid_backup"
( cd "$TMP" && sha256sum "valid.sql.gz" > "valid.sql.gz.sha256" )

# --- 恢复：拒绝非法目标和参数，且不得调用 mysql ---
expect_restore_rejected_without_mysql() {
  : > "$FAKE_MYSQL_LOG"
  expect_fail run_restore "$@"
  [[ ! -s "$FAKE_MYSQL_LOG" ]] || fail "非法恢复请求不应调用 mysql：$*"
}

expect_restore_rejected_without_mysql "$valid_backup" lab_safety_restore_20261220
expect_restore_rejected_without_mysql --create "$valid_backup" lab_safety_restore_2026122
expect_restore_rejected_without_mysql --create "$valid_backup" lab_safety_restore_20261220_12
expect_restore_rejected_without_mysql --create "$valid_backup" lab_safety_prod
expect_restore_rejected_without_mysql --create "$valid_backup" lab4
expect_restore_rejected_without_mysql --create "$valid_backup" lab4_prod
expect_restore_rejected_without_mysql --create "$valid_backup" lab_safety_restore_bad
expect_restore_rejected_without_mysql --create "$valid_backup" 'lab_safety_restore_20261220;DROP'
expect_restore_rejected_without_mysql --create "$valid_backup" lab_safety_restore_20261220_extra

RESTORE_PROD_DB=lab_safety_restore_20261220
expect_restore_rejected_without_mysql --create "$valid_backup" lab_safety_restore_20261220
RESTORE_PROD_DB=lab_safety_prod

cp "$valid_backup" "$TMP/no-checksum.sql.gz"
expect_restore_rejected_without_mysql --create "$TMP/no-checksum.sql.gz" lab_safety_restore_20261220

cp "$valid_backup" "$TMP/bad-checksum.sql.gz"
printf '%064d  bad-checksum.sql.gz\n' 0 > "$TMP/bad-checksum.sql.gz.sha256"
expect_restore_rejected_without_mysql --create "$TMP/bad-checksum.sql.gz" lab_safety_restore_20261220

# 校验文件与实际恢复文件绑定：另一份备份的 checksum、文件名/路径不匹配、格式异常、内容被修改均拒绝且不创建库/不导入。
cp "$valid_backup" "$TMP/other.sql.gz"
( cd "$TMP" && sha256sum "other.sql.gz" > "other.sql.gz.sha256" )
cp "$TMP/other.sql.gz.sha256" "$TMP/bound-other.sql.gz.sha256"
cp "$valid_backup" "$TMP/bound-other.sql.gz"
expect_restore_rejected_without_mysql --create "$TMP/bound-other.sql.gz" lab_safety_restore_20261220
grep -q '绑定不匹配\|校验失败' "$TMP/last.err" || fail "另一备份 checksum 未因绑定不匹配被拒绝"

cp "$valid_backup" "$TMP/tampered.sql.gz"
( cd "$TMP" && sha256sum "tampered.sql.gz" > "tampered.sql.gz.sha256" )
printf 'tampered\n' >> "$TMP/tampered.sql.gz"
expect_restore_rejected_without_mysql --create "$TMP/tampered.sql.gz" lab_safety_restore_20261220

cp "$valid_backup" "$TMP/path-mismatch.sql.gz"
printf '%s  ../valid.sql.gz\n' "$(sha256sum "$valid_backup" | awk '{print $1}')" > "$TMP/path-mismatch.sql.gz.sha256"
expect_restore_rejected_without_mysql --create "$TMP/path-mismatch.sql.gz" lab_safety_restore_20261220

cp "$valid_backup" "$TMP/malformed.sql.gz"
printf 'not-a-sha256  malformed.sql.gz\n' > "$TMP/malformed.sql.gz.sha256"
expect_restore_rejected_without_mysql --create "$TMP/malformed.sql.gz" lab_safety_restore_20261220

cp "$valid_backup" "$TMP/multi-line.sql.gz"
( printf '%s  multi-line.sql.gz\n' "$(sha256sum "$valid_backup" | awk '{print $1}')"; printf '%s  valid.sql.gz\n' "$(sha256sum "$valid_backup" | awk '{print $1}')" ) > "$TMP/multi-line.sql.gz.sha256"
expect_restore_rejected_without_mysql --create "$TMP/multi-line.sql.gz" lab_safety_restore_20261220
echo "ok: 恢复校验文件与恢复文件严格绑定"

printf 'not a gzip file\n' > "$TMP/bad-gzip.sql.gz"
( cd "$TMP" && sha256sum "bad-gzip.sql.gz" > "bad-gzip.sql.gz.sha256" )
expect_restore_rejected_without_mysql --create "$TMP/bad-gzip.sql.gz" lab_safety_restore_20261220
echo "ok: 恢复目标与备份校验限制"

# --- 恢复：已存在目标库拒绝覆盖 ---
: > "$FAKE_MYSQL_LOG"
RESTORE_PROD_DB=lab_safety_prod
FAKE_SCHEMA_EXISTS=1
expect_fail run_restore --create "$valid_backup" lab_safety_restore_20261220
grep -q 'information_schema.schemata' "$FAKE_MYSQL_LOG" || fail "未查询目标库是否存在"
if grep -q 'CREATE DATABASE' "$FAKE_MYSQL_LOG"; then
  fail "目标库已存在时仍尝试 CREATE DATABASE"
fi
FAKE_SCHEMA_EXISTS=0
echo "ok: 恢复拒绝覆盖已有数据库"

# --- 恢复：成功路径与非 InnoDB/空库/迁移失败处理 ---
: > "$FAKE_MYSQL_LOG"
FAKE_NON_INNODB=0; FAKE_TABLE_COUNT=12; FAKE_MIGRATION_COUNT=45; FAKE_RESTORE_FAIL=0
expect_ok run_restore --create "$valid_backup" lab_safety_restore_20261220_1230
grep -q '表数量：12' "$TMP/last.out" || fail "成功输出缺少表数量"
grep -q '非 InnoDB 表数量：0' "$TMP/last.out" || fail "成功输出缺少 InnoDB 结果"
grep -q '已应用迁移数：45' "$TMP/last.out" || fail "成功输出缺少迁移数"
grep -q 'CREATE DATABASE `lab_safety_restore_20261220_1230`' "$FAKE_MYSQL_LOG" || fail "未创建隔离恢复库"
if grep -qE 'lab_safety_prod|lab4' "$FAKE_MYSQL_LOG"; then
  fail "恢复命令不应访问生产库或 legacy lab4 数据库"
fi
if grep -q 'DROP DATABASE' "$FAKE_MYSQL_LOG"; then
  fail "恢复脚本不应自动删除临时库"
fi

FAKE_NON_INNODB=1
expect_fail run_restore --create "$valid_backup" lab_safety_restore_20261220
grep -q '非 InnoDB' "$TMP/last.err" || fail "非 InnoDB 未明确失败"
FAKE_NON_INNODB=0; FAKE_TABLE_COUNT=0
expect_fail run_restore --create "$valid_backup" lab_safety_restore_20261220
grep -q '没有业务表' "$TMP/last.err" || fail "空库未明确失败"
FAKE_TABLE_COUNT=12; FAKE_MIGRATION_COUNT=0
expect_fail run_restore --create "$valid_backup" lab_safety_restore_20261220
grep -q '没有已应用迁移记录' "$TMP/last.err" || fail "空迁移未明确失败"
FAKE_MIGRATION_COUNT=45; FAKE_RESTORE_FAIL=1
expect_fail run_restore --create "$valid_backup" lab_safety_restore_20261220
grep -q '临时库' "$TMP/last.err" || fail "恢复失败未提示临时库未删除"
FAKE_RESTORE_FAIL=0
echo "ok: 恢复验证成功路径及失败保留现场"

# --- 后台写入停止顺序：先 Web、再 timer、等待 oneshot，超时/残留进程拒绝 ---
STOP_SCRIPT="$REPO_ROOT/deploy/scripts/stop-services-safe.sh"
cat > "$BIN/systemctl" <<'EOF'
#!/usr/bin/env bash
printf 'systemctl %s\n' "$*" >> "$FAKE_SYSTEMCTL_LOG"
action="${1:-}"
shift || true
if [[ "$action" == "is-active" ]]; then
  unit="${1:-}"
  if [[ "${FAKE_ALWAYS_ACTIVE:-0}" == "1" ]]; then
    echo active
    exit 0
  fi
  if [[ "$unit" == "lab-safety-due-events.service" ]]; then
    count="$(cat "$FAKE_ACTIVE_COUNT" 2>/dev/null || echo 0)"
    if [[ "$count" -lt 2 ]]; then
      echo $((count + 1)) > "$FAKE_ACTIVE_COUNT"
      echo activating
      exit 0
    fi
  fi
  echo inactive
  exit 3
fi
if [[ "$action" == "show" ]]; then
  unit="${!#}"
  if [[ "${FAKE_MISSING_UNIT:-}" == "$unit" ]]; then
    echo not-found
  else
    echo loaded
  fi
  exit 0
fi
if [[ "$action" == "stop" ]]; then
  unit="${1:-}"
  if [[ "${FAKE_STOP_FAIL_UNIT:-}" == "$unit" || "${FAKE_STOP_FAIL_UNIT:-}" == "all" ]]; then
    exit 5
  fi
  if [[ "${FAKE_MISSING_UNIT:-}" == "$unit" ]]; then
    exit 5
  fi
  exit 0
fi
exit 0
EOF
cat > "$BIN/pgrep" <<'EOF'
#!/usr/bin/env bash
if [[ "${FAKE_LINGERING_PROC:-0}" == "1" && "$*" == *"/opt/lab-safety/"* ]]; then
  echo "123 /opt/lab-safety/releases/old/app/manage.py process_due_events"
  exit 0
fi
if [[ "${FAKE_LINGERING_GUNICORN:-0}" == "1" && "$*" == *"config.wsgi:application"* ]]; then
  echo "124 gunicorn config.wsgi:application"
  exit 0
fi
exit 1
EOF
chmod +x "$BIN/systemctl" "$BIN/pgrep"

run_stop() {
  env PATH="$TEST_PATH" \
      FAKE_SYSTEMCTL_LOG="$TMP/fake-systemctl.log" \
      FAKE_ACTIVE_COUNT="$TMP/fake-active-count" \
      FAKE_ALWAYS_ACTIVE="${FAKE_ALWAYS_ACTIVE:-0}" \
      FAKE_LINGERING_PROC="${FAKE_LINGERING_PROC:-0}" \
      FAKE_LINGERING_GUNICORN="${FAKE_LINGERING_GUNICORN:-0}" \
      FAKE_MISSING_UNIT="${FAKE_MISSING_UNIT:-}" \
      FAKE_STOP_FAIL_UNIT="${FAKE_STOP_FAIL_UNIT:-}" \
      LAB_SAFETY_STOP_TIMEOUT="${LAB_SAFETY_STOP_TIMEOUT:-5}" \
      LAB_SAFETY_STOP_SLEEP=0 \
      bash "$STOP_SCRIPT"
}
: > "$TMP/fake-systemctl.log"; rm -f "$TMP/fake-active-count"
expect_ok run_stop
grep -q '^systemctl stop lab-safety-web.service$' "$TMP/fake-systemctl.log" || fail "未先停止 Web 服务"
for timer in lab-safety-due-events.timer lab-safety-reminders.timer lab-safety-backup.timer; do
  grep -q "^systemctl stop ${timer}$" "$TMP/fake-systemctl.log" || fail "未停止相关 timer：$timer"
done
web_stop_line="$(grep -n '^systemctl stop lab-safety-web.service$' "$TMP/fake-systemctl.log" | cut -d: -f1)"
first_timer_stop_line="$(grep -n '^systemctl stop .*\.timer$' "$TMP/fake-systemctl.log" | head -1 | cut -d: -f1)"
(( web_stop_line < first_timer_stop_line )) || fail "未先停止 Web 再停止 timer"
grep -q 'systemctl is-active lab-safety-due-events.service' "$TMP/fake-systemctl.log" || fail "未检查 oneshot 服务状态"
[[ "$(cat "$TMP/fake-active-count")" == "2" ]] || fail "未等待 oneshot 由 activating 转为 inactive"

# 当前受管 Web 单元缺失时应跳过停止并继续 oneshot/残留检查；真实 stop 失败仍需中止。
: > "$TMP/fake-systemctl.log"; rm -f "$TMP/fake-active-count"
FAKE_MISSING_UNIT=lab-safety-web.service expect_ok run_stop
grep -q '未加载' "$TMP/last.err" || fail "受管单元缺失时未记录跳过停止"
grep -q 'systemctl is-active lab-safety-due-events.service' "$TMP/fake-systemctl.log" || fail "跳过缺失单元后仍应执行 oneshot 等待检查"
: > "$TMP/fake-systemctl.log"; rm -f "$TMP/fake-active-count"
FAKE_STOP_FAIL_UNIT=lab-safety-due-events.timer expect_fail run_stop
grep -q '停止单元失败' "$TMP/last.err" || fail "真实停止单元失败未中止发布流程"

: > "$TMP/fake-systemctl.log"; rm -f "$TMP/fake-active-count"
FAKE_ALWAYS_ACTIVE=1 LAB_SAFETY_STOP_TIMEOUT=1 expect_fail run_stop
grep -q '停止发布流程' "$TMP/last.err" || fail "oneshot 超时未明确停止发布"
FAKE_ALWAYS_ACTIVE=0

: > "$TMP/fake-systemctl.log"; rm -f "$TMP/fake-active-count"
FAKE_LINGERING_PROC=1 expect_fail run_stop
grep -q '残留的本项目业务进程' "$TMP/last.err" || fail "残留业务进程未明确拒绝"
FAKE_LINGERING_PROC=0
echo "ok: 后台写入停止顺序、oneshot 等待超时及残留进程检查"

# --- 环境变量模板：POSIX shell/systemd EnvironmentFile 兼容格式解析 ---
ENV_TEMPLATE="$REPO_ROOT/deploy/env/lab-safety.env.example"
env_check="$(env -i PATH="$PATH" bash -c '
  set -euo pipefail
  set -a
  . "$1"
  set +a
  printf "%s|%s|%s|%s\n" \
    "$DJANGO_SETTINGS_MODULE" "$MYSQL_DATABASE" "$MYSQL_USER" "$DJANGO_STATIC_ROOT"
' _ "$ENV_TEMPLATE")"
[[ "$env_check" == "config.production_settings|lab_safety_prod|lab_safety_app|/opt/lab-safety/current/staticfiles" ]] || \
  fail "环境变量模板无法被 shell 正确解析：$env_check"
echo "ok: 环境变量模板可由 POSIX shell 解析且关键变量正确"

# --- 独立恢复验证环境模板：只包含 RESTORE_VALIDATION_* 与安全占位符，不输出密钥值 ---
RESTORE_ENV_TEMPLATE="$REPO_ROOT/deploy/env/restore-verify.env.example"
restore_env_keys="$(env -i PATH="$PATH" bash -c '
  set -euo pipefail
  set -a
  . "$1"
  set +a
  printf "%s|%s|%s|%s|%s|%s|%s|%s\n" \
    "$RESTORE_VALIDATION_MYSQL_DATABASE" "$RESTORE_VALIDATION_MYSQL_USER" \
    "$RESTORE_VALIDATION_MYSQL_HOST" "$RESTORE_VALIDATION_MYSQL_PORT" \
    "${DJANGO_SECRET_KEY:+unexpected}" "${MYSQL_PASSWORD:+unexpected}" \
    "$(printf "%s" "$RESTORE_VALIDATION_SECRET_KEY" | grep -c CHANGE_ME || true)" \
    "$(printf "%s" "$RESTORE_VALIDATION_MYSQL_PASSWORD" | grep -c CHANGE_ME || true)"
' _ "$RESTORE_ENV_TEMPLATE")"
[[ "$restore_env_keys" == "lab_safety_restore_YYYYMMDD|lab_safety_restore_verify|127.0.0.1|3306|||1|1" ]] || \
  fail "独立恢复验证模板解析结果不符合预期"
if grep -qE '^(DJANGO_SECRET_KEY|MYSQL_PASSWORD|MYSQL_USER|MYSQL_DATABASE)=' "$RESTORE_ENV_TEMPLATE"; then
  fail "独立恢复验证模板不应包含生产环境变量"
fi
echo "ok: 独立恢复验证环境模板可由 POSIX shell 解析且不复用生产变量"

# --- 配置版本绑定、跨版本回滚与首次部署失败撤回（模拟 systemctl/curl）---
SNAPSHOT_SCRIPT="$REPO_ROOT/deploy/scripts/snapshot-deployment-config.sh"
VERIFY_SNAPSHOT_SCRIPT="$REPO_ROOT/deploy/scripts/verify-config-snapshot.sh"
RESTORE_CONFIG_SCRIPT="$REPO_ROOT/deploy/scripts/restore-deployment-config.sh"
ROLLBACK_SCRIPT="$REPO_ROOT/deploy/scripts/rollback-release.sh"
WITHDRAW_SCRIPT="$REPO_ROOT/deploy/scripts/withdraw-first-deployment.sh"
CAPTURE_INCIDENT_SCRIPT="$REPO_ROOT/deploy/scripts/capture-incident-config.sh"
RB="$TMP/rollback-env"
RB_BIN="$TMP/bin-rollback"
RB_STATE="$TMP/rb-state"
RB_CFG_ROOT="$RB/var/lib/lab-safety/deploy-configs"
RB_HISTORY="$RB/var/lib/lab-safety/rollback-history.log"
mkdir -p "$RB_BIN" "$RB_STATE" "$RB/etc/systemd/system" "$RB/etc/nginx/sites-available" \
  "$RB/etc/nginx/sites-enabled" "$RB/opt/lab-safety/releases"
RB_SYSTEMCTL_LOG="$TMP/rb-systemctl.log"
RB_CURL_LOG="$TMP/rb-curl.log"
OLD_SHA="1111111111111111111111111111111111111111"
NEW_SHA="2222222222222222222222222222222222222222"
MISSING_SHA="3333333333333333333333333333333333333333"
CORRUPT_SHA="6666666666666666666666666666666666666666"
FAIL_SHA="5555555555555555555555555555555555555555"

cat > "$RB_BIN/systemctl" <<'EOF'
#!/usr/bin/env bash
printf 'systemctl %s\n' "$*" >> "$RB_SYSTEMCTL_LOG"
[[ -n "${RB_EVENT_LOG:-}" ]] && printf 'systemctl %s\n' "$*" >> "$RB_EVENT_LOG" || true
action="${1:-}"; shift || true
case "$action" in
  show)
    echo loaded
    exit 0 ;;
  is-enabled)
    if [[ "${1:-}" == *.timer ]]; then echo "${RB_TIMER_ENABLED:-enabled}"; else echo enabled; fi
    exit 0 ;;
  is-active)
    unit="${1:-}"
    case "$unit" in
      lab-safety-web.service)
        if [[ -f "$RB_STATE_DIR/web_active" ]]; then echo active; exit 0; else echo inactive; exit 3; fi ;;
      *.timer)
        if [[ -f "$RB_STATE_DIR/timers_active" ]]; then echo active; exit 0; else echo inactive; exit 3; fi ;;
      *) echo inactive; exit 3 ;;
    esac ;;
  start)
    if [[ "${1:-}" == "lab-safety-web.service" ]]; then : > "$RB_STATE_DIR/web_active"; fi
    exit 0 ;;
  stop)
    for unit in "$@"; do
      case "$unit" in
        lab-safety-web.service) rm -f "$RB_STATE_DIR/web_active" ;;
        *.timer) rm -f "$RB_STATE_DIR/timers_active" ;;
      esac
    done
    exit 0 ;;
  enable)
    for arg in "$@"; do [[ "$arg" == *.timer ]] && : > "$RB_STATE_DIR/timers_active"; done
    exit 0 ;;
  disable)
    rm -f "$RB_STATE_DIR/web_active" "$RB_STATE_DIR/timers_active"; exit 0 ;;
  daemon-reload) exit 0 ;;
  reload)
    if [[ "${RB_NGINX_RELOAD_FAIL:-0}" == "1" ]]; then exit 1; fi
    exit 0 ;;
  *) exit 0 ;;
esac
EOF
cat > "$RB_BIN/pgrep" <<'EOF'
#!/usr/bin/env bash
if [[ "$*" == *"/opt/lab-safety/"* || "$*" == *"[[:space:]]"* ]]; then exit 1; fi
if [[ "$*" == *"config\.wsgi:application"* ]]; then
  echo "123 /opt/lab-safety/current/venv/bin/python /opt/lab-safety/current/venv/bin/gunicorn config.wsgi:application"
  exit 0
fi
exit 1
EOF
cat > "$RB_BIN/journalctl" <<'EOF'
#!/usr/bin/env bash
printf 'journalctl %s\n' "$*" >> "$RB_JOURNAL_LOG"
echo "fake journal line"
exit 0
EOF
cat > "$RB_BIN/ss" <<'EOF'
#!/usr/bin/env bash
echo "LISTEN 0 2048 127.0.0.1:8001 0.0.0.0:*"
exit 0
EOF
cat > "$RB_BIN/systemd-analyze" <<'EOF'
#!/usr/bin/env bash
printf 'systemd-analyze %s\n' "$*" >> "$RB_SYSTEMD_ANALYZE_LOG"
[[ -n "${RB_EVENT_LOG:-}" ]] && printf 'systemd-analyze %s\n' "$*" >> "$RB_EVENT_LOG" || true
exit 0
EOF
cat > "$RB_BIN/nginx" <<'EOF'
#!/usr/bin/env bash
printf 'nginx %s\n' "$*" >> "$RB_NGINX_LOG"
[[ -n "${RB_EVENT_LOG:-}" ]] && printf 'nginx %s\n' "$*" >> "$RB_EVENT_LOG" || true
if [[ "${RB_NGINX_TEST_FAIL:-0}" == "1" ]]; then exit 1; fi
exit 0
EOF
cat > "$RB_BIN/curl" <<'EOF'
#!/usr/bin/env bash
printf 'curl %s\n' "$*" >> "$RB_CURL_LOG"
out=""; hdr=""; url=""; wfmt=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    -D) hdr="$2"; shift 2 ;;
    -o) out="$2"; shift 2 ;;
    -w) wfmt="$2"; shift 2 ;;
    --resolve|--max-time|--data-urlencode|-H|-b|-c) shift 2 ;;
    -sS|-k) shift ;;
    http*|https*) url="$1"; shift ;;
    *) shift ;;
  esac
done
[[ -n "${RB_EVENT_LOG:-}" ]] && printf 'curl %s\n' "$url" >> "$RB_EVENT_LOG" || true
if [[ "$wfmt" == *"%{http_code} %{redirect_url}"* ]]; then
  printf '301 https://lab-safety.test/\n'
  exit 0
fi
if [[ "$url" == *"/login/"* ]]; then
  [[ -n "$hdr" ]] && printf 'HTTP/1.1 200 OK\r\nX-Content-Type-Options: nosniff\r\nX-Frame-Options: DENY\r\nReferrer-Policy: same-origin\r\n\r\n' > "$hdr"
  [[ -n "$out" ]] && printf '<form><input type="hidden" name="csrfmiddlewaretoken" value="x"></form>\n' > "$out"
  printf '200'
elif [[ "$url" == *"/static/css/base.css"* ]]; then
  [[ -n "$out" ]] && printf 'body{color:#000}\n' > "$out"
  printf '200'
else
  printf '200'
fi
EOF
chmod +x "$RB_BIN/"*

make_release() {
  local sha="$1" version="$2" dir="$RB/opt/lab-safety/releases/$1"
  mkdir -p "$dir/app/deploy" "$dir/venv/bin" "$dir/staticfiles"
  : > "$dir/app/manage.py"
  printf 'gunicorn==%s\n' "$version" > "$dir/app/deploy/requirements-production.txt"
  printf '#!/usr/bin/env bash\necho "gunicorn (version %s)"\n' "$version" > "$dir/venv/bin/gunicorn"
  printf '#!/usr/bin/env bash\nexit 0\n' > "$dir/venv/bin/python"
  chmod +x "$dir/venv/bin/gunicorn" "$dir/venv/bin/python"
}
make_release "$OLD_SHA" "23.0.0"
make_release "$NEW_SHA" "27.0.1"
make_release "$MISSING_SHA" "27.0.1"
make_release "$CORRUPT_SHA" "27.0.1"
make_release "$FAIL_SHA" "27.0.1"

rm -rf "$RB/etc/systemd/system" "$RB/etc/nginx/sites-available" "$RB/etc/nginx/sites-enabled"
mkdir -p "$RB/etc/systemd/system" "$RB/etc/nginx/sites-available" "$RB/etc/nginx/sites-enabled"
cp "$REPO_ROOT/deploy/systemd/"* "$RB/etc/systemd/system/"
cp "$REPO_ROOT/deploy/nginx/lab-safety.conf" "$RB/etc/nginx/sites-available/lab-safety.conf"
ln -sfn "$RB/etc/nginx/sites-available/lab-safety.conf" "$RB/etc/nginx/sites-enabled/lab-safety.conf"
mkdir -p "$RB/etc/systemd/system/lab-safety-web.service.d"
echo '[Service]' > "$RB/etc/systemd/system/lab-safety-web.service.d/override.conf"
# 不应进入配置快照的敏感/无关文件。
mkdir -p "$RB/etc/lab-safety" "$RB/etc/ssl/lab-safety"
echo 'MYSQL_PASSWORD=SHOULD_NOT_BE_SNAPSHOTTED' > "$RB/etc/lab-safety/lab-safety.env"
echo 'TLS_PRIVATE_KEY_SENTINEL' > "$RB/etc/ssl/lab-safety/privkey.pem"

run_snapshot() {
  env LAB_SAFETY_ETC_ROOT="$RB" LAB_SAFETY_CONFIG_BACKUP_ROOT="$RB_CFG_ROOT" \
    bash "$SNAPSHOT_SCRIPT" "$@"
}
run_verify_snapshot() {
  env LAB_SAFETY_CONFIG_BACKUP_ROOT="$RB_CFG_ROOT" bash "$VERIFY_SNAPSHOT_SCRIPT" "$@"
}
run_restore_config() {
  env LAB_SAFETY_ETC_ROOT="$RB" LAB_SAFETY_CONFIG_BACKUP_ROOT="$RB_CFG_ROOT" \
    bash "$RESTORE_CONFIG_SCRIPT" "$@"
}
run_rollback() {
  env PATH="$RB_BIN:$PATH" \
    LAB_SAFETY_RELEASES_ROOT="$RB/opt/lab-safety/releases" \
    LAB_SAFETY_CURRENT_LINK="$RB/opt/lab-safety/current" \
    LAB_SAFETY_CONFIG_BACKUP_ROOT="$RB_CFG_ROOT" \
    LAB_SAFETY_INCIDENT_ROOT="${RB_INCIDENT_ROOT:-$RB_CFG_ROOT/incidents}" \
    LAB_SAFETY_ETC_ROOT="$RB" \
    LAB_SAFETY_SYSTEMCTL="$RB_BIN/systemctl" \
    LAB_SAFETY_SYSTEMD_ANALYZE="$RB_BIN/systemd-analyze" \
    LAB_SAFETY_NGINX="$RB_BIN/nginx" \
    LAB_SAFETY_JOURNALCTL="$RB_BIN/journalctl" \
    LAB_SAFETY_SS="$RB_BIN/ss" \
    LAB_SAFETY_PGREP="$RB_BIN/pgrep" \
    LAB_SAFETY_ROLLBACK_HISTORY="$RB_HISTORY" \
    LAB_SAFETY_WEB_START_SLEEP=0 LAB_SAFETY_STOP_SLEEP=0 LAB_SAFETY_STOP_TIMEOUT=5 \
    RB_SYSTEMCTL_LOG="$RB_SYSTEMCTL_LOG" RB_STATE_DIR="$RB_STATE" \
    RB_JOURNAL_LOG="$TMP/rb-journal.log" RB_SYSTEMD_ANALYZE_LOG="$TMP/rb-systemd-analyze.log" \
    RB_NGINX_LOG="$TMP/rb-nginx.log" RB_CURL_LOG="$RB_CURL_LOG" \
    RB_EVENT_LOG="${RB_EVENT_LOG:-$TMP/rb-events.log}" \
    RB_NGINX_TEST_FAIL="${RB_NGINX_TEST_FAIL:-0}" \
    RB_NGINX_RELOAD_FAIL="${RB_NGINX_RELOAD_FAIL:-0}" \
    bash "$ROLLBACK_SCRIPT" "$@"
}
run_withdraw() {
  env PATH="$RB_BIN:$PATH" \
    LAB_SAFETY_RELEASES_ROOT="$RB/opt/lab-safety/releases" \
    LAB_SAFETY_CURRENT_LINK="$RB/opt/lab-safety/current" \
    LAB_SAFETY_CONFIG_BACKUP_ROOT="$RB_CFG_ROOT" \
    LAB_SAFETY_ETC_ROOT="$RB" \
    LAB_SAFETY_SYSTEMCTL="$RB_BIN/systemctl" \
    LAB_SAFETY_NGINX="$RB_BIN/nginx" \
    LAB_SAFETY_JOURNALCTL="$RB_BIN/journalctl" \
    LAB_SAFETY_SS="$RB_BIN/ss" \
    LAB_SAFETY_PGREP="$RB_BIN/pgrep" \
    LAB_SAFETY_ROLLBACK_HISTORY="$RB_HISTORY" \
    LAB_SAFETY_STOP_SLEEP=0 LAB_SAFETY_STOP_TIMEOUT=5 \
    RB_SYSTEMCTL_LOG="$RB_SYSTEMCTL_LOG" RB_STATE_DIR="$RB_STATE" \
    bash "$WITHDRAW_SCRIPT" "$@"
}

# 保存 NEW/OLD 两个 release 的配置快照；OLD 配置不含 --no-control-socket。
expect_ok run_snapshot "$NEW_SHA"
expect_ok run_verify_snapshot "$NEW_SHA"
if find "$RB_CFG_ROOT/$NEW_SHA" -type f -name 'lab-safety.env' -o -name 'privkey.pem' | grep -q .; then
  fail "配置快照不应包含环境文件或 TLS 私钥"
fi
grep -q 'SHOULD_NOT_BE_SNAPSHOTTED' -R "$RB_CFG_ROOT/$NEW_SHA" && fail "配置快照泄露了环境文件内容"
if grep -q 'TLS_PRIVATE_KEY_SENTINEL' -R "$RB_CFG_ROOT/$NEW_SHA"; then fail "配置快照泄露了 TLS 私钥内容"; fi
case "$(uname -s)" in
  Linux)
    [[ "$(stat -c '%a' "$RB_CFG_ROOT/$NEW_SHA")" == "700" ]] || fail "配置快照目录权限不是 700"
    [[ "$(stat -c '%a' "$RB_CFG_ROOT/$NEW_SHA/SHA256SUMS")" == "600" ]] || fail "配置快照清单权限不是 600"
    ;;
esac
expect_fail run_snapshot "$NEW_SHA"
grep -q '拒绝覆盖' "$TMP/last.err" || fail "重复快照未拒绝覆盖"

# 构造 OLD 配置（Gunicorn 23 配置不含 --no-control-socket，且无 drop-in）。
rm -rf "$RB/etc/systemd/system/lab-safety-web.service.d"
cp "$REPO_ROOT/deploy/systemd/lab-safety-web.service" "$TMP/old-web.service"
grep -v -- '--no-control-socket' "$TMP/old-web.service" > "$RB/etc/systemd/system/lab-safety-web.service"
expect_ok run_snapshot "$OLD_SHA"
expect_ok run_verify_snapshot "$OLD_SHA"

# 损坏/缺失快照校验拒绝。
expect_ok run_snapshot "$OLD_SHA" "corrupttest"
printf '# tampered\n' >> "$RB_CFG_ROOT/corrupttest/systemd/lab-safety-web.service"
expect_fail run_verify_snapshot "$OLD_SHA" "corrupttest"
expect_fail run_verify_snapshot "$MISSING_SHA"
echo "ok: 配置快照按 release SHA 绑定、排除生产凭据并拒绝损坏/缺失快照"

# 恢复配置：从 OLD 恢复到 NEW，再恢复 OLD；旧项目 drop-in 清理且 Nginx 正确恢复。
expect_ok run_restore_config "$NEW_SHA" --systemd-only
grep -q -- '--no-control-socket' "$RB/etc/systemd/system/lab-safety-web.service" || fail "恢复 NEW systemd 配置失败"
[[ -f "$RB/etc/systemd/system/lab-safety-web.service.d/override.conf" ]] || fail "未恢复 NEW drop-in"
mkdir -p "$RB/etc/systemd/system/lab-safety-web.service.d"
echo '[Service]' > "$RB/etc/systemd/system/lab-safety-web.service.d/stale.conf"
expect_ok run_restore_config "$OLD_SHA" --systemd-only
if grep -q -- '--no-control-socket' "$RB/etc/systemd/system/lab-safety-web.service"; then fail "恢复 OLD systemd 配置后仍含新参数"; fi
[[ ! -e "$RB/etc/systemd/system/lab-safety-web.service.d/stale.conf" ]] || fail "恢复 OLD 配置后未清理旧 drop-in"
expect_ok run_restore_config "$OLD_SHA" --nginx-only
[[ -L "$RB/etc/nginx/sites-enabled/lab-safety.conf" ]] || fail "未恢复 Nginx 启用链接"
echo "ok: 配置恢复清理旧 drop-in 并恢复 Nginx 站点"

# 模拟回滚：当前 NEW 配置与 current，回滚到 OLD（Gunicorn 23 配置）。
RB_EVENT_LOG="$TMP/rb-events.log"
make_db_backup() {
  local path="$1" content="${2:-db-backup-content}"
  printf '%s' "$content" | gzip -c > "$path"
  ( cd "$(dirname -- "$path")" && sha256sum "$(basename -- "$path")" > "$(basename -- "$path").sha256" )
}
reset_new_active_state() {
  expect_ok run_restore_config "$NEW_SHA"
  ln -sfn "$RB/opt/lab-safety/releases/$NEW_SHA" "$RB/opt/lab-safety/current"
  : > "$RB_STATE/web_active"; : > "$RB_STATE/timers_active"
  : > "$RB_SYSTEMCTL_LOG"; : > "$RB_CURL_LOG"; : > "$RB_EVENT_LOG"
  : > "$TMP/rb-nginx.log"; : > "$TMP/rb-systemd-analyze.log"
}
snapshot_incident_dirs() {
  find "$RB_CFG_ROOT/incidents" -mindepth 1 -maxdepth 1 -type d 2>/dev/null | sort > "$1"
}
new_incident_since() {
  local before_file="$1" dir
  while IFS= read -r dir; do
    if ! grep -qxF "$dir" "$before_file"; then
      printf '%s\n' "$dir"
      return 0
    fi
  done < <(find "$RB_CFG_ROOT/incidents" -mindepth 1 -maxdepth 1 -type d 2>/dev/null | sort)
  return 1
}

make_db_backup "$RB/db-backup.sql.gz" 'db-backup-content'
reset_new_active_state
expect_ok run_rollback --current-sha "$NEW_SHA" --target-sha "$OLD_SHA" --site-host lab-safety.test \
  --db-compatible-confirmed --db-backup "$RB/db-backup.sql.gz"
[[ "$(readlink -f "$RB/opt/lab-safety/current")" == "$RB/opt/lab-safety/releases/$OLD_SHA" ]] || fail "回滚未切换 current 到 OLD"
if grep -q -- '--no-control-socket' "$RB/etc/systemd/system/lab-safety-web.service"; then fail "回滚后 systemd 配置仍为新版"; fi
[[ -f "$RB_STATE/timers_active" ]] || fail "回滚验证通过后未恢复 timer"
[[ "$(tail -n 1 "$RB_HISTORY")" == *'result=success'* && "$(tail -n 1 "$RB_HISTORY")" == *'nginx_reloaded=yes'* ]] || fail "回滚历史未记录成功及 Nginx reload"
grep -q 'snapshot_checksum_sha256=' "$RB_HISTORY" || fail "回滚历史缺少配置快照校验值"
incident_normal="$(find "$RB_CFG_ROOT/incidents" -mindepth 1 -maxdepth 1 -type d | sort | tail -1)"
[[ -f "$incident_normal/current-config/capture.env" ]] || fail "未保存故障现场配置采集"
grep -qx 'capture_type=incident' "$incident_normal/current-config/capture.env" || fail "故障现场类型标记错误"
[[ -f "$incident_normal/current-config/missing.txt" && ! -s "$incident_normal/current-config/missing.txt" ]] || fail "完整现场不应记录缺失项"
[[ ! -e "$incident_normal/current-config/metadata.env" && ! -e "$incident_normal/current-config/SHA256SUMS" ]] || fail "故障现场不应伪装为正常 release 快照"
[[ -f "$incident_normal/state.txt" ]] || fail "故障现场缺少状态记录"
# Nginx -t、reload、Web 启动、HTTPS 冒烟及 timer 恢复顺序：
# nginx -t -> systemctl reload nginx.service -> start Web -> curl /login/ -> enable --now timer。
nginx_t_line="$(grep -n '^nginx -t$' "$RB_EVENT_LOG" | tail -1 | cut -d: -f1)"
reload_line="$(grep -n '^systemctl reload nginx.service$' "$RB_EVENT_LOG" | tail -1 | cut -d: -f1)"
start_web_line="$(grep -n '^systemctl start lab-safety-web.service$' "$RB_EVENT_LOG" | tail -1 | cut -d: -f1)"
curl_login_line="$(grep -n '^curl https://lab-safety.test/login/$' "$RB_EVENT_LOG" | head -1 | cut -d: -f1)"
enable_timer_line="$(grep -n '^systemctl enable --now .*\.timer$' "$RB_EVENT_LOG" | head -1 | cut -d: -f1)"
stop_web_line="$(grep -n '^systemctl stop lab-safety-web.service$' "$RB_EVENT_LOG" | head -1 | cut -d: -f1)"
daemon_line="$(grep -n '^systemctl daemon-reload$' "$RB_EVENT_LOG" | tail -1 | cut -d: -f1)"
[[ -n "$stop_web_line" && -n "$nginx_t_line" && -n "$daemon_line" && -n "$reload_line" && -n "$start_web_line" && -n "$curl_login_line" && -n "$enable_timer_line" ]] \
  || fail "回滚关键事件日志不完整"
(( stop_web_line < daemon_line && daemon_line < reload_line && reload_line < start_web_line )) || fail "回滚 daemon-reload/reload/start 顺序错误"
(( nginx_t_line < reload_line )) || fail "nginx -t 未早于 nginx reload"
(( start_web_line < curl_login_line && curl_login_line < enable_timer_line )) || fail "HTTPS 冒烟后置恢复 timer 顺序错误"
if awk -v s="$stop_web_line" -v e="$enable_timer_line" 'NR>s && NR<e && /^systemctl enable --now .*\.timer$/' "$RB_EVENT_LOG" | grep -q .; then
  fail "回滚过程中 timer 在关键验收前被提前恢复"
fi
grep -q 'systemd-analyze verify' "$TMP/rb-systemd-analyze.log" || fail "回滚未执行 systemd 配置检查"
grep -q 'nginx -t' "$TMP/rb-nginx.log" || fail "回滚未执行 nginx -t"
grep -q '^systemctl reload nginx.service$' "$RB_SYSTEMCTL_LOG" || fail "回滚未执行 Nginx reload"
echo "ok: 跨版本回滚顺序、配置恢复、daemon-reload/nginx -t/reload 及 timer 延后恢复"

# 数据库备份严格校验：必须先于停服；所有失败均不改变运行中的服务、current、配置和 timer。
expect_backup_preflight_rejected() {
  local backup_file="$1" expected_msg="$2" before_hash before_log before_inc
  reset_new_active_state
  before_hash="$(sha256sum "$RB/etc/systemd/system/lab-safety-web.service" | awk '{print $1}')"
  before_log="$(wc -l < "$RB_SYSTEMCTL_LOG")"
  snapshot_incident_dirs "$TMP/inc-before-preflight.txt"
  expect_fail run_rollback --current-sha "$NEW_SHA" --target-sha "$OLD_SHA" --site-host lab-safety.test \
    --db-compatible-confirmed --db-backup "$backup_file"
  grep -Eq "$expected_msg" "$TMP/last.err" || fail "备份拒绝原因不符合预期（${expected_msg}）：$(cat "$TMP/last.err")"
  [[ "$(wc -l < "$RB_SYSTEMCTL_LOG")" == "$before_log" ]] || fail "备份前置校验失败前不应调用 systemctl"
  [[ "$(readlink -f "$RB/opt/lab-safety/current")" == "$RB/opt/lab-safety/releases/$NEW_SHA" ]] || fail "备份校验失败仍切换 current"
  [[ -f "$RB_STATE/web_active" && -f "$RB_STATE/timers_active" ]] || fail "备份校验失败不应停止 Web 或 timer"
  [[ "$(sha256sum "$RB/etc/systemd/system/lab-safety-web.service" | awk '{print $1}')" == "$before_hash" ]] || fail "备份校验失败不应修改部署配置"
  if new_incident_since "$TMP/inc-before-preflight.txt" >/dev/null; then fail "备份校验失败不应创建停服现场"; fi
}

# 1) 正确备份及正确清单（由正常回滚覆盖），这里补充通过前置校验的情况。
reset_new_active_state
cp "$RB/db-backup.sql.gz" "$RB/good.sql.gz"
make_db_backup "$RB/good.sql.gz" 'good-db-backup'
( cd "$RB" && sha256sum good.sql.gz > good.sql.gz.sha256 )
expect_ok run_rollback --current-sha "$NEW_SHA" --target-sha "$OLD_SHA" --site-host lab-safety.test \
  --db-compatible-confirmed --db-backup "$RB/good.sql.gz"

# 2) 另一份备份的有效校验清单：目标文件名不匹配，应拒绝。
make_db_backup "$RB/other-db.sql.gz" 'other-db-backup'
cp "$RB/other-db.sql.gz" "$RB/candidate-db.sql.gz"
cp "$RB/other-db.sql.gz.sha256" "$RB/candidate-db.sql.gz.sha256"
expect_backup_preflight_rejected "$RB/candidate-db.sql.gz" '绑定不匹配|校验失败'

# 3) 校验清单指向其他路径/其他文件：应拒绝。
cp "$RB/other-db.sql.gz" "$RB/path-db.sql.gz"
printf '%s  ../other-db.sql.gz\n' "$(sha256sum "$RB/path-db.sql.gz" | awk '{print toupper($1)}')" > "$RB/path-db.sql.gz.sha256"
expect_backup_preflight_rejected "$RB/path-db.sql.gz" '绑定不匹配|校验失败|格式异常'

# 4) 清单记录的文件名与备份文件不匹配：应拒绝。
cp "$RB/other-db.sql.gz" "$RB/name-db.sql.gz"
printf '%s  other-name.sql.gz\n' "$(sha256sum "$RB/name-db.sql.gz" | awk '{print $1}')" > "$RB/name-db.sql.gz.sha256"
expect_backup_preflight_rejected "$RB/name-db.sql.gz" '绑定不匹配|校验失败'

# 5) 清单格式异常（非 64 位摘要、多行）：应拒绝。
cp "$RB/other-db.sql.gz" "$RB/malformed-db.sql.gz"
printf 'not-a-sha256  malformed-db.sql.gz\n' > "$RB/malformed-db.sql.gz.sha256"
expect_backup_preflight_rejected "$RB/malformed-db.sql.gz" '格式异常'
cp "$RB/other-db.sql.gz" "$RB/multiline-db.sql.gz"
printf '%s  multiline-db.sql.gz\n%s  other-db.sql.gz\n' \
  "$(sha256sum "$RB/multiline-db.sql.gz" | awk '{print $1}')" \
  "$(sha256sum "$RB/multiline-db.sql.gz" | awk '{print $1}')" > "$RB/multiline-db.sql.gz.sha256"
expect_backup_preflight_rejected "$RB/multiline-db.sql.gz" '格式异常'

# 6) 备份文件内容被篡改（校验清单为篡改前摘要）：应拒绝。
make_db_backup "$RB/tampered-db.sql.gz" 'original-content'
printf 'tampered\n' >> "$RB/tampered-db.sql.gz"
expect_backup_preflight_rejected "$RB/tampered-db.sql.gz" 'SHA-256 校验失败'

# 7) 校验清单缺失：应拒绝。
cp "$RB/other-db.sql.gz" "$RB/no-checksum-db.sql.gz"
expect_backup_preflight_rejected "$RB/no-checksum-db.sql.gz" '缺少或不可读备份校验文件'

# 8) gzip 文件损坏但摘要正确：应拒绝。
printf 'not a gzip file\n' > "$RB/corrupt-gzip-db.sql.gz"
printf '%s  corrupt-gzip-db.sql.gz\n' "$(sha256sum "$RB/corrupt-gzip-db.sql.gz" | awk '{print $1}')" > "$RB/corrupt-gzip-db.sql.gz.sha256"
expect_backup_preflight_rejected "$RB/corrupt-gzip-db.sql.gz" 'gzip 完整性校验失败'
echo "ok: 数据库备份严格绑定校验及前置拒绝（不停止服务/不切 current/不改配置）"

# Nginx -t 失败：不得 reload、启动 Web 或恢复 timer，保留现场且不记录成功。
reset_new_active_state
: > "$RB_HISTORY"
snapshot_incident_dirs "$TMP/inc-before-nginxtest.txt"
RB_NGINX_TEST_FAIL=1
expect_fail run_rollback --current-sha "$NEW_SHA" --target-sha "$OLD_SHA" --site-host lab-safety.test \
  --db-compatible-confirmed --db-backup "$RB/db-backup.sql.gz"
RB_NGINX_TEST_FAIL=0
grep -q 'result=failed step=config-check' "$RB_HISTORY" || fail "nginx -t 失败未记录失败步骤"
if grep -q 'result=success' "$RB_HISTORY"; then fail "nginx -t 失败不应记录回滚成功"; fi
if grep -q '^systemctl reload nginx.service$' "$RB_EVENT_LOG"; then fail "nginx -t 失败不应继续 reload Nginx"; fi
if grep -q '^systemctl start lab-safety-web.service$' "$RB_EVENT_LOG"; then fail "nginx -t 失败不应启动 Web"; fi
if grep -q '^systemctl enable --now' "$RB_EVENT_LOG"; then fail "nginx -t 失败不应恢复 timer"; fi
[[ ! -f "$RB_STATE/web_active" && ! -f "$RB_STATE/timers_active" ]] || fail "nginx -t 失败后 Web/timer 应保持停止"
nginx_t_incident="$(new_incident_since "$TMP/inc-before-nginxtest.txt")" || fail "nginx -t 失败未保留现场"
[[ -f "$nginx_t_incident/current-config/capture.env" ]] || fail "nginx -t 失败现场配置采集缺失"
echo "ok: nginx -t 失败时停止回滚，不 reload/启动 Web/恢复 timer 且保留现场"

# Nginx reload 失败：Web 和 timer 保持停止，失败现场保留，不记录成功。
reset_new_active_state
: > "$RB_HISTORY"
RB_NGINX_RELOAD_FAIL=1
expect_fail run_rollback --current-sha "$NEW_SHA" --target-sha "$OLD_SHA" --site-host lab-safety.test \
  --db-compatible-confirmed --db-backup "$RB/db-backup.sql.gz"
RB_NGINX_RELOAD_FAIL=0
grep -q 'result=failed step=reload-nginx' "$RB_HISTORY" || fail "Nginx reload 失败未记录失败步骤"
if grep -q 'result=success' "$RB_HISTORY"; then fail "Nginx reload 失败不应记录回滚成功"; fi
grep -q '^systemctl reload nginx.service$' "$RB_EVENT_LOG" || fail "Nginx reload 未实际尝试执行"
if grep -q '^systemctl start lab-safety-web.service$' "$RB_EVENT_LOG"; then fail "Nginx reload 失败不应启动 Web"; fi
if grep -q '^systemctl enable --now' "$RB_EVENT_LOG"; then fail "Nginx reload 失败不应恢复 timer"; fi
[[ ! -f "$RB_STATE/web_active" && ! -f "$RB_STATE/timers_active" ]] || fail "Nginx reload 失败后 Web/timer 应保持停止"
reload_incident="$(find "$RB_CFG_ROOT/incidents" -mindepth 1 -maxdepth 1 -type d | sort | tail -1)"
[[ -f "$reload_incident/current-config/capture.env" && -f "$reload_incident/state.txt" ]] || fail "Nginx reload 失败未保留现场"
expect_ok run_verify_snapshot "$OLD_SHA"
echo "ok: Nginx reload 失败时安全停止并保留现场，不记录成功"

# 快照缺失/损坏时安全拒绝，不停止当前服务、不切换 current。
reset_new_active_state
cp "$RB_SYSTEMCTL_LOG" "$TMP/rb-before-reject.log"
expect_fail run_rollback --current-sha "$NEW_SHA" --target-sha "$MISSING_SHA" --site-host lab-safety.test \
  --db-compatible-confirmed --db-backup "$RB/db-backup.sql.gz"
[[ "$(readlink -f "$RB/opt/lab-safety/current")" == "$RB/opt/lab-safety/releases/$NEW_SHA" ]] || fail "快照缺失时仍修改了 current"
[[ -f "$RB_STATE/web_active" && -f "$RB_STATE/timers_active" ]] || fail "快照缺失拒绝时不应停止当前服务"
[[ "$(wc -l < "$RB_SYSTEMCTL_LOG")" == "$(wc -l < "$TMP/rb-before-reject.log")" ]] || fail "快照缺失拒绝发生前已执行 systemctl 操作"

expect_ok run_snapshot "$CORRUPT_SHA"
printf '# tampered\n' >> "$RB_CFG_ROOT/$CORRUPT_SHA/systemd/lab-safety-web.service"
expect_fail run_rollback --current-sha "$NEW_SHA" --target-sha "$CORRUPT_SHA" --site-host lab-safety.test \
  --db-compatible-confirmed --db-backup "$RB/db-backup.sql.gz"
[[ "$(readlink -f "$RB/opt/lab-safety/current")" == "$RB/opt/lab-safety/releases/$NEW_SHA" ]] || fail "快照损坏时仍修改了 current"
[[ -f "$RB_STATE/web_active" && -f "$RB_STATE/timers_active" ]] || fail "快照损坏拒绝时不应停止当前服务"
echo "ok: 配置快照缺失或损坏时在停止服务前安全拒绝"

# 故障现场允许当前受管配置缺失：缺少 service / timer / Nginx 配置仍可恢复有效目标版本。
target_snapshot_sum_before="$(sha256sum "$RB_CFG_ROOT/$OLD_SHA/SHA256SUMS" | awk '{print $1}')"

# 缺少受管 service（lab-safety-web.service）。
reset_new_active_state
rm -f "$RB/etc/systemd/system/lab-safety-web.service"
snapshot_incident_dirs "$TMP/inc-before-missing-service.txt"
expect_ok run_rollback --current-sha "$NEW_SHA" --target-sha "$OLD_SHA" --site-host lab-safety.test \
  --db-compatible-confirmed --db-backup "$RB/db-backup.sql.gz"
missing_svc_incident="$(new_incident_since "$TMP/inc-before-missing-service.txt")" || fail "缺少 service 时未生成现场"
grep -q '^missing_unit systemd/lab-safety-web.service$' "$missing_svc_incident/current-config/missing.txt" || fail "未记录缺失 service"
[[ -f "$RB/etc/systemd/system/lab-safety-web.service" ]] || fail "缺少 service 时未恢复目标版本 unit"
[[ "$(readlink -f "$RB/opt/lab-safety/current")" == "$RB/opt/lab-safety/releases/$OLD_SHA" ]] || fail "缺少 service 时回滚未成功"
[[ -f "$RB_STATE/timers_active" ]] || fail "缺少 service 时验证通过后未恢复 timer"

# 缺少受管 timer（lab-safety-backup.timer）。
reset_new_active_state
rm -f "$RB/etc/systemd/system/lab-safety-backup.timer"
snapshot_incident_dirs "$TMP/inc-before-missing-timer.txt"
expect_ok run_rollback --current-sha "$NEW_SHA" --target-sha "$OLD_SHA" --site-host lab-safety.test \
  --db-compatible-confirmed --db-backup "$RB/db-backup.sql.gz"
missing_timer_incident="$(new_incident_since "$TMP/inc-before-missing-timer.txt")" || fail "缺少 timer 时未生成现场"
grep -q '^missing_unit systemd/lab-safety-backup.timer$' "$missing_timer_incident/current-config/missing.txt" || fail "未记录缺失 timer"
[[ -f "$RB/etc/systemd/system/lab-safety-backup.timer" ]] || fail "缺少 timer 时未恢复目标版本 timer"
[[ "$(readlink -f "$RB/opt/lab-safety/current")" == "$RB/opt/lab-safety/releases/$OLD_SHA" ]] || fail "缺少 timer 时回滚未成功"

# 缺少 Nginx 站点配置。
reset_new_active_state
rm -f "$RB/etc/nginx/sites-available/lab-safety.conf"
snapshot_incident_dirs "$TMP/inc-before-missing-nginx.txt"
expect_ok run_rollback --current-sha "$NEW_SHA" --target-sha "$OLD_SHA" --site-host lab-safety.test \
  --db-compatible-confirmed --db-backup "$RB/db-backup.sql.gz"
missing_nginx_incident="$(new_incident_since "$TMP/inc-before-missing-nginx.txt")" || fail "缺少 Nginx 配置时未生成现场"
grep -q '^missing_nginx nginx/sites-available/lab-safety.conf$' "$missing_nginx_incident/current-config/missing.txt" || fail "未记录缺失 Nginx 配置"
[[ -f "$RB/etc/nginx/sites-available/lab-safety.conf" ]] || fail "缺少 Nginx 配置时未恢复目标版本配置"
[[ -L "$RB/etc/nginx/sites-enabled/lab-safety.conf" ]] || fail "缺少 Nginx 配置时未恢复启用链接"
[[ "$(readlink -f "$RB/opt/lab-safety/current")" == "$RB/opt/lab-safety/releases/$OLD_SHA" ]] || fail "缺少 Nginx 配置时回滚未成功"

# 故障现场记录缺失 drop-in，且不完整现场不能作为正常 release 快照使用。
reset_new_active_state
expect_ok run_restore_config "$OLD_SHA"
capture_dropin_dir="$TMP/incident-dropin-capture"
rm -rf "$capture_dropin_dir"
expect_ok env LAB_SAFETY_ETC_ROOT="$RB" LAB_SAFETY_CONFIG_BACKUP_ROOT="$RB_CFG_ROOT" \
  bash "$CAPTURE_INCIDENT_SCRIPT" --output-dir "$capture_dropin_dir" --current-sha "$OLD_SHA" \
  --reference-snapshot-dir "$RB_CFG_ROOT/$NEW_SHA"
grep -q '^missing_dropin systemd/lab-safety-web.service.d/override.conf$' "$capture_dropin_dir/missing.txt" || fail "未记录缺失 drop-in"
grep -qx 'capture_type=incident' "$capture_dropin_dir/capture.env" || fail "现场采集类型错误"
[[ ! -e "$capture_dropin_dir/metadata.env" && ! -e "$capture_dropin_dir/SHA256SUMS" ]] || fail "现场采集生成了正常快照元数据"
cp -a "$capture_dropin_dir" "$RB_CFG_ROOT/incident-misuse-as-release"
expect_fail run_verify_snapshot "$OLD_SHA" "incident-misuse-as-release"
rm -rf "$RB_CFG_ROOT/incident-misuse-as-release" "$capture_dropin_dir"
echo "ok: 缺失受管 service/timer/Nginx/drop-in 记录完整且不阻止恢复，现场不可冒用为 release 快照"

# 目标快照严格校验未弱化且未被覆盖。
expect_ok run_verify_snapshot "$OLD_SHA"
[[ "$(sha256sum "$RB_CFG_ROOT/$OLD_SHA/SHA256SUMS" | awk '{print $1}')" == "$target_snapshot_sum_before" ]] || fail "目标版本正常配置快照被覆盖或修改"

# 故障现场实际写入失败：安全失败、保持停服、不切 current、不记录成功。
reset_new_active_state
rm -f "$TMP/incident-root-is-file"; : > "$TMP/incident-root-is-file"
: > "$RB_HISTORY"
RB_INCIDENT_ROOT="$TMP/incident-root-is-file"
expect_fail run_rollback --current-sha "$NEW_SHA" --target-sha "$OLD_SHA" --site-host lab-safety.test \
  --db-compatible-confirmed --db-backup "$RB/db-backup.sql.gz"
unset RB_INCIDENT_ROOT
grep -q 'result=failed step=preserve-incident' "$RB_HISTORY" || fail "现场写入失败未记录失败步骤"
if grep -q 'result=success' "$RB_HISTORY"; then fail "现场写入失败不应记录成功"; fi
[[ ! -f "$RB_STATE/web_active" && ! -f "$RB_STATE/timers_active" ]] || fail "现场写入失败后 Web/timer 应保持停止"
if grep -q '^systemctl start lab-safety-web.service$' "$RB_EVENT_LOG"; then fail "现场写入失败不应启动 Web"; fi
if grep -q '^systemctl enable --now' "$RB_EVENT_LOG"; then fail "现场写入失败不应恢复 timer"; fi
[[ "$(readlink -f "$RB/opt/lab-safety/current")" == "$RB/opt/lab-safety/releases/$NEW_SHA" ]] || fail "现场写入失败不应切换 current"
grep -q -- '--no-control-socket' "$RB/etc/systemd/system/lab-safety-web.service" || fail "现场写入失败不应恢复目标配置"
# 直接验证采集脚本在父路径为普通文件（实际写入失败）时非零退出。
: > "$TMP/capture-parent-is-file"
expect_fail env LAB_SAFETY_ETC_ROOT="$RB" bash "$CAPTURE_INCIDENT_SCRIPT" \
  --output-dir "$TMP/capture-parent-is-file/current-config" --current-sha "$NEW_SHA"
expect_ok run_verify_snapshot "$OLD_SHA"
echo "ok: 故障现场写入失败时安全失败并保留停止状态，不提前恢复 timer"

# 首次部署失败撤回：不虚构历史版本，保留 release/数据并只停用本项目访问。
ln -sfn "$RB/opt/lab-safety/releases/$FAIL_SHA" "$RB/opt/lab-safety/current"
expect_ok run_restore_config "$NEW_SHA"
expect_ok run_snapshot "$FAIL_SHA"
: > "$RB_STATE/web_active"; : > "$RB_STATE/timers_active"
: > "$RB_SYSTEMCTL_LOG"
expect_fail run_withdraw "$FAIL_SHA"
grep -q -- '--confirm' "$TMP/last.err" || fail "首次部署撤回缺少确认时应拒绝"
expect_fail run_withdraw "$NEW_SHA" --confirm
[[ -L "$RB/opt/lab-safety/current" ]] || fail "current 不匹配时不应移除 current"
expect_ok run_withdraw "$FAIL_SHA" --confirm
[[ ! -e "$RB/opt/lab-safety/current" && ! -L "$RB/opt/lab-safety/current" ]] || fail "首次部署撤回未移除 current"
[[ -d "$RB/opt/lab-safety/releases/$FAIL_SHA" ]] || fail "首次部署撤回不应删除 release 目录"
[[ ! -e "$RB/etc/nginx/sites-enabled/lab-safety.conf" && ! -L "$RB/etc/nginx/sites-enabled/lab-safety.conf" ]] || fail "首次部署撤回未停用 Nginx 站点"
[[ -f "$RB/etc/nginx/sites-available/lab-safety.conf" ]] || fail "首次部署撤回不应删除 Nginx 站点配置"
grep -q 'systemctl disable lab-safety-web.service' "$RB_SYSTEMCTL_LOG" || fail "首次部署撤回未禁用 Web 服务"
[[ ! -f "$RB_STATE/timers_active" ]] || fail "首次部署撤回不应恢复 timer"
grep -q 'action=withdraw-first-deployment result=success' "$RB_HISTORY" || fail "首次部署撤回未记录结果"
echo "ok: 首次部署失败撤回、无历史版本不虚构回滚目标"

echo "部署脚本本地模拟测试通过。"