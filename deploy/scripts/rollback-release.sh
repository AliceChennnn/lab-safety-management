#!/usr/bin/env bash
set -euo pipefail

# 按固定顺序回滚到旧 release：停服静默，校验数据库备份与目标配置快照，
# 保存故障现场（允许当前配置缺失但不允许写入失败），恢复该 release 绑定的
# systemd/Nginx 配置，原子切换 current，daemon-reload，配置检查并 reload Nginx，
# 启动 Web 并完成 HTTP/HTTPS 冒烟，最后才恢复 timer。
# 任一关键步骤失败时保持服务和后台写入停止并记录失败现场，不自动继续开放服务。

usage() {
  cat >&2 <<'EOF'
用法：rollback-release.sh \
  --current-sha <当前release完整SHA> \
  --target-sha <目标release完整SHA> \
  --site-host <HTTPS站点主机名或IP> \
  --db-compatible-confirmed \
  --db-backup <已校验的数据库备份.sql.gz> \
  [--snapshot-id <目标配置快照ID>]
EOF
}

die() {
  echo "回滚失败：$*" >&2
  exit 1
}

CURRENT_SHA=""
TARGET_SHA=""
SITE_HOST=""
SNAPSHOT_ID=""
DB_CONFIRMED="${LAB_SAFETY_DB_COMPATIBLE_CONFIRMED:-no}"
DB_BACKUP="${LAB_SAFETY_DB_BACKUP_PATH:-}"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --current-sha) [[ $# -ge 2 ]] || { usage; exit 2; }; CURRENT_SHA="$2"; shift 2 ;;
    --target-sha) [[ $# -ge 2 ]] || { usage; exit 2; }; TARGET_SHA="$2"; shift 2 ;;
    --site-host) [[ $# -ge 2 ]] || { usage; exit 2; }; SITE_HOST="$2"; shift 2 ;;
    --snapshot-id) [[ $# -ge 2 ]] || { usage; exit 2; }; SNAPSHOT_ID="$2"; shift 2 ;;
    --db-compatible-confirmed) DB_CONFIRMED="yes"; shift ;;
    --db-backup) [[ $# -ge 2 ]] || { usage; exit 2; }; DB_BACKUP="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "未知参数：$1" >&2; usage; exit 2 ;;
  esac
done

[[ "$CURRENT_SHA" =~ ^[0-9a-f]{40}$ ]] || { echo "current SHA 非法。" >&2; exit 2; }
[[ "$TARGET_SHA" =~ ^[0-9a-f]{40}$ ]] || { echo "target SHA 非法。" >&2; exit 2; }
[[ -n "$SITE_HOST" && "$SITE_HOST" =~ ^[A-Za-z0-9._-]+$ ]] || { echo "site host 非法。" >&2; exit 2; }
[[ "$CURRENT_SHA" != "$TARGET_SHA" ]] || { echo "当前 release 与目标 release 不能相同。" >&2; exit 2; }
SNAPSHOT_ID="${SNAPSHOT_ID:-$TARGET_SHA}"
[[ "$SNAPSHOT_ID" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || { echo "snapshot-id 非法。" >&2; exit 2; }

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/lib/backup-verify.sh"
RELEASES_ROOT="${LAB_SAFETY_RELEASES_ROOT:-/opt/lab-safety/releases}"
RELEASES_ROOT="${RELEASES_ROOT%/}"
CURRENT_LINK="${LAB_SAFETY_CURRENT_LINK:-/opt/lab-safety/current}"
CONFIG_BACKUP_ROOT="${LAB_SAFETY_CONFIG_BACKUP_ROOT:-/var/lib/lab-safety/deploy-configs}"
CONFIG_BACKUP_ROOT="${CONFIG_BACKUP_ROOT%/}"
ETC_ROOT_PREFIX="${LAB_SAFETY_ETC_ROOT:-/}"
ETC_ROOT_PREFIX="${ETC_ROOT_PREFIX%/}"
SYSTEMCTL_CMD="${LAB_SAFETY_SYSTEMCTL:-systemctl}"
SYSTEMD_ANALYZE_CMD="${LAB_SAFETY_SYSTEMD_ANALYZE:-systemd-analyze}"
NGINX_CMD="${LAB_SAFETY_NGINX:-nginx}"
JOURNALCTL_CMD="${LAB_SAFETY_JOURNALCTL:-journalctl}"
SS_CMD="${LAB_SAFETY_SS:-ss}"
PGREP_CMD="${LAB_SAFETY_PGREP:-pgrep}"
HISTORY_LOG="${LAB_SAFETY_ROLLBACK_HISTORY:-/var/lib/lab-safety/rollback-history.log}"
INCIDENT_ROOT="${LAB_SAFETY_INCIDENT_ROOT:-$CONFIG_BACKUP_ROOT/incidents}"
INCIDENT_ROOT="${INCIDENT_ROOT%/}"
WEB_START_TIMEOUT="${LAB_SAFETY_WEB_START_TIMEOUT:-30}"
WEB_START_SLEEP="${LAB_SAFETY_WEB_START_SLEEP:-1}"
BIND_PORT="${LAB_SAFETY_BIND_PORT:-8001}"
HTTP_PORT="${LAB_SAFETY_HTTP_PORT:-80}"
HTTPS_PORT="${LAB_SAFETY_HTTPS_PORT:-443}"
CURL_INSECURE="${LAB_SAFETY_CURL_INSECURE:-0}"

if [[ -z "$ETC_ROOT_PREFIX" && "$(id -u)" -ne 0 ]]; then
  die "执行真实 /etc 回滚需要 root 权限。"
fi
if [[ -z "$RELEASES_ROOT" || "$RELEASES_ROOT" != /* || -z "$CONFIG_BACKUP_ROOT" || "$CONFIG_BACKUP_ROOT" != /* ]]; then
  die "release 根目录和配置快照目录必须为绝对路径。"
fi
SNAPSHOT_DIR="$CONFIG_BACKUP_ROOT/$SNAPSHOT_ID"
if [[ "$INCIDENT_ROOT" == "$SNAPSHOT_DIR" || "$INCIDENT_ROOT" == "$SNAPSHOT_DIR/"* || "$SNAPSHOT_DIR" == "$INCIDENT_ROOT/"* ]]; then
  die "故障现场目录不得与目标配置快照目录重叠：$INCIDENT_ROOT / $SNAPSHOT_DIR"
fi

export LAB_SAFETY_CONFIG_BACKUP_ROOT="$CONFIG_BACKUP_ROOT"
export LAB_SAFETY_ETC_ROOT="${ETC_ROOT_PREFIX:-/}"
if [[ "$SYSTEMCTL_CMD" == */* ]]; then
  SYSTEMCTL_DIR="$(cd "$(dirname "$SYSTEMCTL_CMD")" && pwd)"
  export PATH="$SYSTEMCTL_DIR:$PATH"
fi

etc_path() {
  printf '%s/%s' "$ETC_ROOT_PREFIX" "$1"
}

STEP="preflight"
MAINTENANCE=0
FINISHED=0
INCIDENT_DIR=""
TIMER_UNITS=(
  lab-safety-due-events.timer
  lab-safety-reminders.timer
  lab-safety-backup.timer
)

append_history() {
  local line="$1" dir
  dir="$(dirname -- "$HISTORY_LOG")"
  install -d -m 0700 "$dir" 2>/dev/null || true
  if [[ "$(id -u)" -eq 0 ]]; then
    chown root:root "$dir" 2>/dev/null || true
  fi
  if [[ ! -e "$HISTORY_LOG" ]]; then
    install -m 0600 /dev/null "$HISTORY_LOG" 2>/dev/null || true
    if [[ "$(id -u)" -eq 0 ]]; then
      chown root:root "$HISTORY_LOG" 2>/dev/null || true
    fi
  fi
  printf '%s action=rollback %s\n' "$(date -Is)" "$line" >> "$HISTORY_LOG" 2>/dev/null || true
}

on_exit() {
  local rc=$?
  if [[ "$rc" -ne 0 && "$FINISHED" -eq 0 ]]; then
    echo "回滚在步骤「$STEP」失败；保留失败现场，继续停止 Web/timer，不恢复后台写入。" >&2
    if [[ "$MAINTENANCE" -eq 1 ]]; then
      "$SYSTEMCTL_CMD" stop lab-safety-web.service "${TIMER_UNITS[@]}" >/dev/null 2>&1 || true
    fi
    append_history "result=failed step=${STEP} current_sha=${CURRENT_SHA} target_sha=${TARGET_SHA} snapshot_id=${SNAPSHOT_ID} incident_dir=${INCIDENT_DIR:-none}"
  fi
}
trap on_exit EXIT

echo "1/17 核对当前 release SHA 与目标回滚 SHA"
[[ -d "$RELEASES_ROOT" ]] || die "release 根目录不存在：$RELEASES_ROOT"
RELEASES_ROOT_ABS="$(cd "$RELEASES_ROOT" && pwd -P)"
TARGET_RELEASE="$RELEASES_ROOT_ABS/$TARGET_SHA"
[[ -d "$TARGET_RELEASE" ]] || die "目标 release 目录不存在：$TARGET_RELEASE"
[[ -f "$TARGET_RELEASE/app/manage.py" ]] || die "目标 release 缺少 manage.py。"
[[ -x "$TARGET_RELEASE/venv/bin/python" ]] || die "目标 release 缺少独立 venv。"
[[ -d "$TARGET_RELEASE/staticfiles" ]] || die "目标 release 缺少 staticfiles 目录。"
CURRENT_REAL="$(readlink -f "$CURRENT_LINK" 2>/dev/null || true)"
[[ "$CURRENT_REAL" == "$RELEASES_ROOT_ABS/$CURRENT_SHA" ]] \
  || die "current 未指向声明的当前 release：$CURRENT_REAL"
echo "current=$CURRENT_REAL target=$TARGET_RELEASE"

STEP="database-compatibility-confirmation"
echo "2/17 确认数据库迁移兼容性及必要备份（严格校验指定文件绑定、SHA256 与 gzip）"
[[ "$DB_CONFIRMED" == "yes" ]] || die "必须显式提供 --db-compatible-confirmed，确认旧版本兼容当前数据库迁移。"
[[ -n "$DB_BACKUP" ]] || die "缺少有效的数据库备份文件：<未提供>"
if ! verify_backup_file_integrity "$DB_BACKUP"; then
  die "数据库备份校验失败：$DB_BACKUP"
fi
echo "数据库兼容性已人工确认，备份绑定/SHA256/gzip 校验通过：$DB_BACKUP"

STEP="preflight-config-snapshot"
echo "前置检查：目标 release 与配置快照绑定及完整性（此时不修改运行现场）"
bash "$SCRIPT_DIR/verify-config-snapshot.sh" "$TARGET_SHA" "$SNAPSHOT_ID"

STEP="record-enabled-timers"
ENABLED_TIMERS=()
for timer in "${TIMER_UNITS[@]}"; do
  state="$("$SYSTEMCTL_CMD" is-enabled "$timer" 2>/dev/null || true)"
  case "$state" in
    enabled|enabled-runtime) ENABLED_TIMERS+=("$timer") ;;
  esac
done
echo "回滚前已启用的 timer：${ENABLED_TIMERS[*]:-无}"

STEP="stop-web-and-timers"
echo "3/17 停止 Web 服务与 timer，进入维护静默状态"
MAINTENANCE=1
LAB_SAFETY_STOP_TIMEOUT="${LAB_SAFETY_STOP_TIMEOUT:-90}" bash "$SCRIPT_DIR/stop-services-safe.sh"
STEP="wait-oneshot"
echo "4/17 已等待已启动 oneshot 自然结束并确认无残留业务进程"

STEP="preserve-incident"
echo "5/17 保存当前配置与状态，保留失败现场（允许当前受管配置缺失）"
INCIDENT_ID="rollback-$(date +%Y%m%d-%H%M%S)-${CURRENT_SHA}-$$"
INCIDENT_DIR="$INCIDENT_ROOT/$INCIDENT_ID"
install -d -m 0700 "$CONFIG_BACKUP_ROOT" "$INCIDENT_ROOT" "$INCIDENT_DIR"
if [[ "$(id -u)" -eq 0 ]]; then
  chown root:root "$CONFIG_BACKUP_ROOT" "$INCIDENT_ROOT" "$INCIDENT_DIR"
fi
if ! bash "$SCRIPT_DIR/capture-incident-config.sh" \
  --output-dir "$INCIDENT_DIR/current-config" \
  --current-sha "$CURRENT_SHA" \
  --reference-snapshot-dir "$CONFIG_BACKUP_ROOT/$SNAPSHOT_ID"; then
  echo "故障现场配置采集失败（磁盘不足、权限异常或写入失败）；停止回滚并保留现有现场。" >&2
  exit 1
fi
{
  printf 'captured_at=%s\n' "$(date -Is)"
  printf 'current_link=%s\n' "$(readlink -f "$CURRENT_LINK" 2>/dev/null || true)"
  printf 'target_sha=%s\n' "$TARGET_SHA"
  for unit in lab-safety-web.service "${TIMER_UNITS[@]}"; do
    printf 'unit_state %s=%s\n' "$unit" "$("$SYSTEMCTL_CMD" is-active "$unit" 2>/dev/null || true)"
  done
  printf '%s\n' '--- listeners ---'
  "$SS_CMD" -ltn 2>/dev/null || true
  printf '%s\n' '--- processes ---'
  "$PGREP_CMD" -af 'gunicorn|manage\.py' 2>/dev/null || true
} > "$INCIDENT_DIR/state.txt"
chmod 0600 "$INCIDENT_DIR/state.txt"
echo "失败现场已保存：$INCIDENT_DIR"

STEP="recheck-config-snapshot"
echo "6/17 再次校验目标 release 与匹配的配置快照"
bash "$SCRIPT_DIR/verify-config-snapshot.sh" "$TARGET_SHA" "$SNAPSHOT_ID"

STEP="restore-systemd-config"
echo "7/17 恢复目标版本对应的 systemd 配置"
bash "$SCRIPT_DIR/restore-deployment-config.sh" "$TARGET_SHA" "$SNAPSHOT_ID" --systemd-only

STEP="restore-nginx-config"
echo "8/17 恢复目标版本对应的 Nginx 站点配置与启用状态"
bash "$SCRIPT_DIR/restore-deployment-config.sh" "$TARGET_SHA" "$SNAPSHOT_ID" --nginx-only

STEP="switch-current"
echo "9/17 原子切换 current 软链接到目标 release"
ln -sfn "$TARGET_RELEASE" "$CURRENT_LINK.new"
mv -Tf "$CURRENT_LINK.new" "$CURRENT_LINK"
[[ "$(readlink -f "$CURRENT_LINK")" == "$TARGET_RELEASE" ]] \
  || die "current 切换后未指向目标 release。"

STEP="daemon-reload"
echo "10/17 执行 systemctl daemon-reload"
"$SYSTEMCTL_CMD" daemon-reload

STEP="config-check"
echo "11/17 执行 systemd 配置检查与 nginx -t"
"$SYSTEMD_ANALYZE_CMD" verify \
  "$(etc_path etc/systemd/system/lab-safety-web.service)" \
  "$(etc_path etc/systemd/system/lab-safety-due-events.service)" \
  "$(etc_path etc/systemd/system/lab-safety-reminders.service)" \
  "$(etc_path etc/systemd/system/lab-safety-backup.service)"
"$NGINX_CMD" -t

STEP="reload-nginx"
echo "12/17 显式 reload Nginx 使目标版本配置实际生效"
"$SYSTEMCTL_CMD" reload nginx.service

STEP="start-web"
echo "13/17 启动目标版本 Web 服务"
"$SYSTEMCTL_CMD" start lab-safety-web.service
elapsed=0
while :; do
  web_state="$("$SYSTEMCTL_CMD" is-active lab-safety-web.service 2>/dev/null || true)"
  [[ "$web_state" == "active" ]] && break
  (( elapsed >= WEB_START_TIMEOUT )) && die "Web 服务在 ${WEB_START_TIMEOUT}s 内未进入 active。"
  sleep "$WEB_START_SLEEP"
  elapsed=$((elapsed + WEB_START_SLEEP))
done

STEP="verify-runtime"
echo "14/17 检查实际 Gunicorn 版本、进程、监听端口与 journal"
expected_version="$(sed -n 's/^gunicorn==//p' "$CURRENT_LINK/app/deploy/requirements-production.txt" | tail -n 1)"
[[ -n "$expected_version" ]] || die "无法从目标 release requirements-production.txt 解析 Gunicorn 版本。"
actual_version="$("$CURRENT_LINK/venv/bin/gunicorn" --version 2>&1)"
echo "expected_gunicorn=$expected_version actual_gunicorn=$actual_version"
[[ "$actual_version" == *"$expected_version"* ]] || die "实际 Gunicorn 版本与目标 release 不一致。"
"$PGREP_CMD" -af 'gunicorn.*config\.wsgi:application' >/dev/null 2>&1 \
  || die "未发现目标版本 gunicorn config.wsgi:application 进程。"
ss_out="$("$SS_CMD" -ltn 2>/dev/null || true)"
printf '%s\n' "$ss_out" | grep -Eq "127\.0\.0\.1:${BIND_PORT}([[:space:]]|$)" \
  || die "未发现 127.0.0.1:${BIND_PORT} 回环监听。"
if printf '%s\n' "$ss_out" | grep -Eq "(0\.0\.0\.0|\[::\]):${BIND_PORT}([[:space:]]|$)"; then
  die "端口 ${BIND_PORT} 不应监听在非回环地址。"
fi
journal_tmp="$(mktemp)"
if ! "$JOURNALCTL_CMD" -u lab-safety-web.service -n 30 --no-pager > "$journal_tmp" 2>&1; then
  rm -f -- "$journal_tmp"
  die "读取 Web journal 失败。"
fi
echo "journal_lines=$(wc -l < "$journal_tmp")"
rm -f -- "$journal_tmp"

STEP="http-smoke"
echo "15/17 验证 HTTP/HTTPS、静态资源及应用基础冒烟"
smoke_tmp="$(mktemp -d)"
curl_args=(-sS --max-time 15)
if [[ "$CURL_INSECURE" == "1" ]]; then
  curl_args+=(-k)
fi
https_base="https://${SITE_HOST}"
if [[ "$HTTPS_PORT" != "443" ]]; then
  https_base="${https_base}:${HTTPS_PORT}"
fi
http_base="http://${SITE_HOST}"
if [[ "$HTTP_PORT" != "80" ]]; then
  http_base="${http_base}:${HTTP_PORT}"
fi
login_headers="$smoke_tmp/login.headers"
login_body="$smoke_tmp/login.html"
login_code="$(curl "${curl_args[@]}" --resolve "${SITE_HOST}:${HTTPS_PORT}:127.0.0.1" \
  -D "$login_headers" -o "$login_body" -w '%{http_code}' "${https_base}/login/")" \
  || die "HTTPS /login/ 请求失败。"
[[ "$login_code" == "200" ]] || die "HTTPS /login/ 返回 $login_code，预期 200。"
grep -qi '^x-content-type-options:[[:space:]]*nosniff' "$login_headers" || die "缺少 X-Content-Type-Options: nosniff。"
grep -qi '^x-frame-options:[[:space:]]*deny' "$login_headers" || die "缺少 X-Frame-Options: DENY。"
grep -qi '^referrer-policy:[[:space:]]*same-origin' "$login_headers" || die "缺少 Referrer-Policy: same-origin。"
grep -q 'csrfmiddlewaretoken' "$login_body" || die "登录页缺少 CSRF 表单标记。"

http_result="$(curl "${curl_args[@]}" --resolve "${SITE_HOST}:${HTTP_PORT}:127.0.0.1" \
  -o /dev/null -w '%{http_code} %{redirect_url}' "${http_base}/")" || die "HTTP 跳转请求失败。"
read -r http_code http_redirect <<< "$http_result"
[[ "$http_code" == "301" ]] || die "HTTP / 返回 $http_code，预期 301。"
[[ "$http_redirect" == "https://${SITE_HOST}/"* || "$http_redirect" == "https://${SITE_HOST}:${HTTPS_PORT}/"* ]] \
  || die "HTTP 跳转目标异常：$http_redirect"

static_tmp="$smoke_tmp/base.css"
static_code="$(curl "${curl_args[@]}" --resolve "${SITE_HOST}:${HTTPS_PORT}:127.0.0.1" \
  -o "$static_tmp" -w '%{http_code}' "${https_base}/static/css/base.css")" || die "静态资源请求失败。"
[[ "$static_code" == "200" && -s "$static_tmp" ]] || die "静态资源 /static/css/base.css 返回 $static_code 或为空。"
rm -rf -- "$smoke_tmp"
echo "HTTPS /login/=200 static=200 HTTP=301 app_form=ok"

STEP="resume-timers"
echo "16/17 验证通过后恢复回滚前已启用的 timer"
if [[ ${#ENABLED_TIMERS[@]} -gt 0 ]]; then
  "$SYSTEMCTL_CMD" enable --now "${ENABLED_TIMERS[@]}"
  for timer in "${ENABLED_TIMERS[@]}"; do
    state="$("$SYSTEMCTL_CMD" is-active "$timer" 2>/dev/null || true)"
    [[ "$state" == "active" ]] || die "timer 恢复后未处于 active：$timer ($state)"
  done
  echo "已恢复 timer：${ENABLED_TIMERS[*]}"
else
  echo "回滚前未记录到已启用 timer；按安全策略不自动启用任何 timer。"
fi

STEP="record-result"
echo "17/17 记录回滚结果"
TARGET_SNAPSHOT_CHECKSUM="$(sha256sum "$CONFIG_BACKUP_ROOT/$SNAPSHOT_ID/SHA256SUMS" | awk '{print $1}')"
append_history "result=success current_sha=${CURRENT_SHA} target_sha=${TARGET_SHA} snapshot_id=${SNAPSHOT_ID} snapshot_checksum_sha256=${TARGET_SNAPSHOT_CHECKSUM} incident_dir=${INCIDENT_DIR} gunicorn=${expected_version} timers_resumed=${ENABLED_TIMERS[*]:-none} nginx_reloaded=yes"
FINISHED=1
MAINTENANCE=0
echo "回滚完成：current -> $TARGET_RELEASE；结果已记录到 $HISTORY_LOG"