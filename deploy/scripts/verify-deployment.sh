#!/usr/bin/env bash
set -euo pipefail

# 发布后只读核验：服务、端口、定时器、日志摘要、HTTPS 基础响应与资源。
# 用法：verify-deployment.sh <https-site-host> [existing-app-probe-url]
# 可选探针对应目标服务器上实际只读确认存在的既有应用/旧 Demo；未确认时不要传。
# 建议以具有 systemctl/journalctl 只读权限的维护账号执行。

if [[ $# -lt 1 ]]; then
  echo "用法：$0 <https-site-host> [existing-app-probe-url]" >&2
  exit 2
fi
site_host="$1"
existing_app_probe_url="${2:-}"

fail() {
  echo "核验失败：$*" >&2
  exit 1
}

section() {
  printf '\n== %s ==\n' "$1"
}

section "服务与定时器状态"
for unit in lab-safety-web.service lab-safety-due-events.timer lab-safety-reminders.timer lab-safety-backup.timer nginx.service mysql.service; do
  status="$(systemctl is-active "$unit" 2>&1 || true)"
  printf '%-36s %s\n' "$unit" "$status"
  [[ "$status" == "active" ]] || fail "$unit 未处于 active 状态（实际：$status）"
done
systemctl list-timers 'lab-safety-*' --no-pager 2>&1 || true

section "Gunicorn 监听与端口"
if ! command -v ss >/dev/null 2>&1; then
  fail "缺少 ss 命令，无法核验监听端口。"
fi
ss -ltnp 2>&1 | grep -E ':(80|443|3306|33060|8001)\b' || true
if ss -ltn 2>/dev/null | grep -E '0\.0\.0\.0:8001|\[::\]:8001' >/dev/null; then
  fail "8001 端口不是仅回环监听。"
fi
if ! ss -ltn 2>/dev/null | grep -Eq '127\.0\.0\.1:8001|\[::1\]:8001'; then
  fail "未发现回环 8001 监听。"
fi

section "最近日志（只读摘要）"
journalctl -u lab-safety-web.service -n 30 --no-pager 2>&1 || true
journalctl -u lab-safety-due-events.service -n 10 --no-pager 2>&1 || true
journalctl -u lab-safety-reminders.service -n 10 --no-pager 2>&1 || true
journalctl -u lab-safety-backup.service -n 10 --no-pager 2>&1 || true

tmp_dir="$(mktemp -d)"
trap 'rm -rf -- "$tmp_dir"' EXIT
https_headers="$tmp_dir/https-headers.txt"

section "HTTPS 响应与基础响应头"
https_code="$(curl -sS --max-time 15 -D "$https_headers" -o /dev/null -w '%{http_code}' \
  --resolve "${site_host}:443:127.0.0.1" "https://${site_host}/login/")" \
  || fail "HTTPS /login/ 请求失败或证书校验失败。"
cat "$https_headers"
[[ "$https_code" == "200" ]] || fail "HTTPS /login/ 返回 ${https_code}，预期 200。"
grep -qi '^x-content-type-options:[[:space:]]*nosniff' "$https_headers" \
  || fail "HTTPS 响应缺少 X-Content-Type-Options: nosniff。"
grep -qi '^x-frame-options:[[:space:]]*deny' "$https_headers" \
  || fail "HTTPS 响应缺少 X-Frame-Options: DENY。"
grep -qi '^referrer-policy:[[:space:]]*same-origin' "$https_headers" \
  || fail "HTTPS 响应缺少 Referrer-Policy: same-origin。"

http_result="$(curl -sS --max-time 15 -o /dev/null -w '%{http_code} %{redirect_url}' \
  --resolve "${site_host}:80:127.0.0.1" "http://${site_host}/")" \
  || fail "HTTP 80 跳转请求失败。"
read -r http_code http_redirect <<< "$http_result"
printf 'HTTP / status=%s redirect=%s\n' "$http_code" "$http_redirect"
[[ "$http_code" == "301" ]] || fail "HTTP / 返回 ${http_code}，预期 301。"
[[ "$http_redirect" == "https://${site_host}/"* ]] \
  || fail "HTTP / 未跳转到 https://${site_host}/。"

section "静态资源示例"
static_code="$(curl -sS --max-time 15 -o /dev/null -w '%{http_code}' \
  --resolve "${site_host}:443:127.0.0.1" "https://${site_host}/static/css/base.css")" \
  || fail "静态资源 /static/css/base.css 请求失败。"
printf 'static css status=%s\n' "$static_code"
[[ "$static_code" == "200" ]] || fail "静态资源 /static/css/base.css 返回 ${static_code}，预期 200。"

section "资源"
free -h
df -h / /var /opt 2>/dev/null || df -h
systemctl show lab-safety-web.service -p ActiveState -p SubState -p MemoryCurrent -p MainPID 2>&1 || true

if [[ -n "$existing_app_probe_url" ]]; then
  section "既有应用只读探针（若存在，可能为旧 Demo；不改变业务状态）"
  if ! probe_result="$(curl -sS --max-time 15 -o /dev/null \
    -w 'existing-app status=%{http_code} time_total=%{time_total}' "$existing_app_probe_url")"; then
    fail "既有应用只读探针请求失败。"
  fi
  echo "$probe_result"
fi

echo "\n只读核验完成；未修改服务或数据库。"