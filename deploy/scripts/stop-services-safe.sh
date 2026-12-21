#!/usr/bin/env bash
set -euo pipefail

# 进入发布静默状态：先停止 Web 接收新写入，再停止 timer 并等待已启动的 oneshot
# 自然结束，最后确认没有残留的本项目业务进程。失败时退出非零，调用方不得继续
# 备份、迁移或切换版本。

WEB_UNIT="${LAB_SAFETY_WEB_UNIT:-lab-safety-web.service}"
TIMER_UNITS=(
  lab-safety-due-events.timer
  lab-safety-reminders.timer
  lab-safety-backup.timer
)
ONESHOT_UNITS=(
  lab-safety-due-events.service
  lab-safety-reminders.service
  lab-safety-backup.service
)
WAIT_TIMEOUT="${LAB_SAFETY_STOP_TIMEOUT:-90}"
SLEEP_INTERVAL="${LAB_SAFETY_STOP_SLEEP:-2}"

if [[ ! "$WAIT_TIMEOUT" =~ ^[0-9]+$ || "$WAIT_TIMEOUT" -le 0 ]]; then
  echo "LAB_SAFETY_STOP_TIMEOUT 必须为正整数秒。" >&2
  exit 2
fi

stop_unit_if_loaded() {
  local unit="$1" load_state rc
  if load_state="$(systemctl show --property=LoadState --value "$unit" 2>/dev/null)"; then
    if [[ "$load_state" == "not-found" ]]; then
      echo "单元未加载（配置可能缺失），跳过停止：${unit}" >&2
      return 0
    fi
  fi
  set +e
  systemctl stop "$unit"
  rc=$?
  set -e
  if [[ "$rc" -ne 0 ]]; then
    load_state="$(systemctl show --property=LoadState --value "$unit" 2>/dev/null || true)"
    if [[ "$load_state" == "not-found" ]]; then
      echo "单元未加载（配置可能缺失），按无需停止处理：${unit}" >&2
      return 0
    fi
    echo "停止单元失败：${unit}（rc=${rc}）" >&2
    return "$rc"
  fi
}

echo "1/5 停止 Web 服务，进入维护静默状态：${WEB_UNIT}"
stop_unit_if_loaded "$WEB_UNIT"

echo "2/5 停止定时器，防止触发新的 due-events / reminders / backup 任务"
for timer in "${TIMER_UNITS[@]}"; do
  stop_unit_if_loaded "$timer"
done

unit_is_running() {
  local state
  state="$(systemctl is-active "$1" 2>/dev/null || true)"
  [[ "$state" == "active" || "$state" == "activating" || "$state" == "deactivating" || "$state" == "reloading" ]]
}

echo "3/5 等待已启动的 oneshot 服务自然结束（超时 ${WAIT_TIMEOUT}s；超时则停止发布并由人工处理）"
deadline=$((SECONDS + WAIT_TIMEOUT))
while :; do
  running=()
  for unit in "${ONESHOT_UNITS[@]}"; do
    if unit_is_running "$unit"; then
      running+=("$unit")
    fi
  done
  if [[ ${#running[@]} -eq 0 ]]; then
    break
  fi
  if (( SECONDS >= deadline )); then
    echo "后台 oneshot 服务在 ${WAIT_TIMEOUT}s 内未结束：${running[*]}。已停止发布流程；请人工确认后再继续。" >&2
    exit 3
  fi
  sleep "$SLEEP_INTERVAL"
done

echo "4/5 复核相关服务均不处于 active/activating 状态"
for unit in "$WEB_UNIT" "${ONESHOT_UNITS[@]}"; do
  if unit_is_running "$unit"; then
    echo "服务仍在运行，拒绝继续发布：${unit}" >&2
    exit 4
  fi
done

echo "5/5 检查是否仍有本项目旧版本业务写入进程"
lingering="$(pgrep -af '/opt/lab-safety/(current|releases)/.*(manage\.py|gunicorn)' || true)"
if [[ -n "$lingering" ]]; then
  echo "检测到残留的本项目业务进程，拒绝继续发布；请人工确认：" >&2
  echo "$lingering" >&2
  exit 5
fi
if pgrep -af 'gunicorn[[:space:]].*config\.wsgi:application' >/dev/null 2>&1; then
  echo "检测到仍在本机运行的 gunicorn config.wsgi:application 进程，拒绝继续发布；请人工确认。" >&2
  exit 5
fi

echo "已完成静默确认：无运行中的本项目 Web、timer 或 oneshot 业务进程；可记录人工确认点后执行备份、迁移与切换。"