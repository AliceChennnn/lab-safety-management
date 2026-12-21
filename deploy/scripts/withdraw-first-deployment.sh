#!/usr/bin/env bash
set -euo pipefail

# 首次部署失败撤回流程（没有上一版本 release，绝不虚构历史版本回滚）。
# 停止并禁用本项目服务、等待 oneshot、保留代码/依赖/静态资源/环境文件/数据库/
# 备份，移除 current 软链接并停用本项目 Nginx 站点访问；不删除数据或旧实验项目。

if [[ $# -lt 2 ]]; then
  echo "用法：$0 <首次部署失败release完整SHA> --confirm" >&2
  exit 2
fi
FAILED_SHA="$1"; shift
CONFIRMED=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --confirm) CONFIRMED=1; shift ;;
    *) echo "未知参数：$1" >&2; exit 2 ;;
  esac
done
[[ "$FAILED_SHA" =~ ^[0-9a-f]{40}$ ]] || { echo "release SHA 非法。" >&2; exit 2; }
[[ "$CONFIRMED" -eq 1 ]] || { echo "首次部署撤回必须显式提供 --confirm。" >&2; exit 2; }

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RELEASES_ROOT="${LAB_SAFETY_RELEASES_ROOT:-/opt/lab-safety/releases}"
RELEASES_ROOT="${RELEASES_ROOT%/}"
CURRENT_LINK="${LAB_SAFETY_CURRENT_LINK:-/opt/lab-safety/current}"
CONFIG_BACKUP_ROOT="${LAB_SAFETY_CONFIG_BACKUP_ROOT:-/var/lib/lab-safety/deploy-configs}"
CONFIG_BACKUP_ROOT="${CONFIG_BACKUP_ROOT%/}"
ETC_ROOT_PREFIX="${LAB_SAFETY_ETC_ROOT:-/}"
ETC_ROOT_PREFIX="${ETC_ROOT_PREFIX%/}"
SYSTEMCTL_CMD="${LAB_SAFETY_SYSTEMCTL:-systemctl}"
NGINX_CMD="${LAB_SAFETY_NGINX:-nginx}"
JOURNALCTL_CMD="${LAB_SAFETY_JOURNALCTL:-journalctl}"
SS_CMD="${LAB_SAFETY_SS:-ss}"
PGREP_CMD="${LAB_SAFETY_PGREP:-pgrep}"
HISTORY_LOG="${LAB_SAFETY_ROLLBACK_HISTORY:-/var/lib/lab-safety/rollback-history.log}"
TIMER_UNITS=(
  lab-safety-due-events.timer
  lab-safety-reminders.timer
  lab-safety-backup.timer
)

if [[ -z "$ETC_ROOT_PREFIX" && "$(id -u)" -ne 0 ]]; then
  echo "执行首次部署撤回需要 root 权限。" >&2
  exit 1
fi

etc_path() {
  printf '%s/%s' "$ETC_ROOT_PREFIX" "$1"
}
NGINX_ENABLED="$(etc_path etc/nginx/sites-enabled/lab-safety.conf)"

append_history() {
  local line="$1" dir
  dir="$(dirname -- "$HISTORY_LOG")"
  install -d -m 0700 "$dir" 2>/dev/null || true
  if [[ "$(id -u)" -eq 0 ]]; then chown root:root "$dir" 2>/dev/null || true; fi
  if [[ ! -e "$HISTORY_LOG" ]]; then
    install -m 0600 /dev/null "$HISTORY_LOG" 2>/dev/null || true
    if [[ "$(id -u)" -eq 0 ]]; then chown root:root "$HISTORY_LOG" 2>/dev/null || true; fi
  fi
  printf '%s action=withdraw-first-deployment %s\n' "$(date -Is)" "$line" >> "$HISTORY_LOG" 2>/dev/null || true
}

STEP="preflight"
MAINTENANCE=0
FINISHED=0
INCIDENT_DIR=""
on_exit() {
  local rc=$?
  if [[ "$rc" -ne 0 && "$FINISHED" -eq 0 ]]; then
    echo "首次部署撤回在步骤「$STEP」失败；保留现场。" >&2
    if [[ "$MAINTENANCE" -eq 1 ]]; then
      "$SYSTEMCTL_CMD" stop lab-safety-web.service "${TIMER_UNITS[@]}" >/dev/null 2>&1 || true
    fi
    append_history "result=failed step=${STEP} failed_sha=${FAILED_SHA} incident_dir=${INCIDENT_DIR:-none}"
  fi
}
trap on_exit EXIT

echo "1/6 校验 current 指向本次首次部署的失败 release"
[[ -d "$RELEASES_ROOT" ]] || { echo "release 根目录不存在：$RELEASES_ROOT" >&2; exit 3; }
RELEASES_ROOT_ABS="$(cd "$RELEASES_ROOT" && pwd -P)"
FAILED_RELEASE="$RELEASES_ROOT_ABS/$FAILED_SHA"
[[ -d "$FAILED_RELEASE" ]] || { echo "失败 release 目录不存在：$FAILED_RELEASE" >&2; exit 3; }
CURRENT_REAL="$(readlink -f "$CURRENT_LINK" 2>/dev/null || true)"
[[ "$CURRENT_REAL" == "$FAILED_RELEASE" ]] || {
  echo "current 未指向声明的失败 release，拒绝首次部署撤回：$CURRENT_REAL" >&2
  exit 3
}

STEP="preserve-incident"
echo "2/6 保存失败现场配置与状态"
INCIDENT_ID="withdraw-first-$(date +%Y%m%d-%H%M%S)-${FAILED_SHA}-$$"
INCIDENT_DIR="$CONFIG_BACKUP_ROOT/incidents/$INCIDENT_ID"
install -d -m 0700 "$CONFIG_BACKUP_ROOT" "$CONFIG_BACKUP_ROOT/incidents" "$INCIDENT_DIR"
if [[ "$(id -u)" -eq 0 ]]; then
  chown root:root "$CONFIG_BACKUP_ROOT" "$CONFIG_BACKUP_ROOT/incidents" "$INCIDENT_DIR"
fi
if LAB_SAFETY_CONFIG_BACKUP_ROOT="$INCIDENT_DIR/config-snapshots" \
  bash "$SCRIPT_DIR/snapshot-deployment-config.sh" "$FAILED_SHA" "$FAILED_SHA" >/dev/null 2>&1; then
  echo "已保存配置现场快照：$INCIDENT_DIR/config-snapshots/$FAILED_SHA"
else
  echo "配置不完整，未能生成完整配置快照；保留状态记录并继续停用服务。" >&2
fi
{
  printf 'captured_at=%s\n' "$(date -Is)"
  printf 'current_link=%s\n' "$CURRENT_REAL"
  printf 'nginx_enabled_link=%s\n' "$(readlink "$NGINX_ENABLED" 2>/dev/null || true)"
  for unit in lab-safety-web.service "${TIMER_UNITS[@]}"; do
    printf 'unit_state %s=%s\n' "$unit" "$("$SYSTEMCTL_CMD" is-active "$unit" 2>/dev/null || true)"
  done
  "$SS_CMD" -ltn 2>/dev/null || true
  "$PGREP_CMD" -af 'gunicorn|manage\.py' 2>/dev/null || true
} > "$INCIDENT_DIR/state.txt"
chmod 0600 "$INCIDENT_DIR/state.txt"

STEP="stop-and-disable"
echo "3/6 停止 Web/timer、等待 oneshot 并禁用本项目单元"
MAINTENANCE=1
LAB_SAFETY_STOP_TIMEOUT="${LAB_SAFETY_STOP_TIMEOUT:-90}" bash "$SCRIPT_DIR/stop-services-safe.sh"
"$SYSTEMCTL_CMD" disable lab-safety-web.service "${TIMER_UNITS[@]}"

STEP="remove-current-link"
echo "4/6 移除 current 软链接（保留 release、venv、staticfiles、env 与数据库）"
[[ "$(readlink -f "$CURRENT_LINK" 2>/dev/null || true)" == "$FAILED_RELEASE" ]] \
  || { echo "current 在撤回过程中发生变化，拒绝移除。" >&2; exit 4; }
rm -f -- "$CURRENT_LINK"

STEP="disable-nginx-site"
echo "5/6 停用本项目 Nginx 站点访问"
if [[ -L "$NGINX_ENABLED" ]]; then
  old_target="$(readlink "$NGINX_ENABLED")"
  rm -f -- "$NGINX_ENABLED"
  if ! "$NGINX_CMD" -t; then
    ln -sfn "$old_target" "$NGINX_ENABLED"
    echo "nginx -t 失败，已恢复原启用链接。" >&2
    exit 5
  fi
  "$SYSTEMCTL_CMD" reload nginx.service
  echo "已停用 Nginx 站点链接：$NGINX_ENABLED"
else
  echo "Nginx 站点链接原本未启用：$NGINX_ENABLED"
  "$NGINX_CMD" -t
fi

STEP="record-result"
echo "6/6 记录首次部署撤回结果"
append_history "result=success failed_sha=${FAILED_SHA} incident_dir=${INCIDENT_DIR} current_removed=yes release_preserved=yes nginx_site_disabled=yes timers_disabled=yes"
FINISHED=1
MAINTENANCE=0
echo "首次部署失败撤回完成：服务已停止并禁用，current 已移除，release 与数据全部保留；未虚构旧版本，未恢复 timer。"