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
      LAB_SAFETY_STOP_TIMEOUT="${LAB_SAFETY_STOP_TIMEOUT:-5}" \
      LAB_SAFETY_STOP_SLEEP=0 \
      bash "$STOP_SCRIPT"
}
: > "$TMP/fake-systemctl.log"; rm -f "$TMP/fake-active-count"
expect_ok run_stop
[[ "$(head -n 1 "$TMP/fake-systemctl.log")" == "systemctl stop lab-safety-web.service" ]] || fail "未先停止 Web 服务"
grep -q 'systemctl stop lab-safety-due-events.timer lab-safety-reminders.timer lab-safety-backup.timer' "$TMP/fake-systemctl.log" || fail "未先停止相关 timer"
grep -q 'systemctl is-active lab-safety-due-events.service' "$TMP/fake-systemctl.log" || fail "未检查 oneshot 服务状态"
[[ "$(cat "$TMP/fake-active-count")" == "2" ]] || fail "未等待 oneshot 由 activating 转为 inactive"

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

echo "部署脚本本地模拟测试通过。"