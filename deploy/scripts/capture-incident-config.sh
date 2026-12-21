#!/usr/bin/env bash
set -euo pipefail

# 故障现场受管配置采集（与正常 release 严格快照分离）。
# 允许当前受管 unit/timer/drop-in/Nginx 配置缺失或异常并明确记录到 missing.txt；
# 只采集当前实际存在且为普通文件的受管配置，不跟随符号链接、不采集生产凭据/TLS 私钥。
# 输出目录仅写入 capture.env/missing.txt 与受管配置副本，不生成 metadata.env/SHA256SUMS，
# 因此不能作为有效 release 配置快照被 verify-config-snapshot.sh 使用。
# 配置缺失不是错误；磁盘不足、权限异常或写入失败等真实 I/O 错误必须非零退出。

usage() {
  cat >&2 <<'EOF'
用法：capture-incident-config.sh \
  --output-dir <独立故障现场目录> \
  [--current-sha <当前release完整SHA>] \
  [--reference-snapshot-dir <已验证目标配置快照目录>]
EOF
}

OUTPUT_DIR=""
CURRENT_SHA=""
REFERENCE_SNAPSHOT_DIR=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --output-dir) [[ $# -ge 2 ]] || { usage; exit 2; }; OUTPUT_DIR="$2"; shift 2 ;;
    --current-sha) [[ $# -ge 2 ]] || { usage; exit 2; }; CURRENT_SHA="$2"; shift 2 ;;
    --reference-snapshot-dir) [[ $# -ge 2 ]] || { usage; exit 2; }; REFERENCE_SNAPSHOT_DIR="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "未知参数：$1" >&2; usage; exit 2 ;;
  esac
done
[[ -n "$OUTPUT_DIR" && "$OUTPUT_DIR" == /* ]] || { echo "output-dir 必须为绝对路径。" >&2; exit 2; }
if [[ -n "$CURRENT_SHA" && ! "$CURRENT_SHA" =~ ^[0-9a-f]{40}$ ]]; then
  echo "current SHA 必须为完整 40 位小写十六进制。" >&2
  exit 2
fi
if [[ -e "$OUTPUT_DIR" && ! -d "$OUTPUT_DIR" ]]; then
  echo "故障现场输出路径已存在且不是目录：$OUTPUT_DIR" >&2
  exit 4
fi
if [[ -d "$OUTPUT_DIR" ]]; then
  if [[ -e "$OUTPUT_DIR/metadata.env" || -e "$OUTPUT_DIR/SHA256SUMS" ]]; then
    echo "拒绝把故障现场写入正常 release 配置快照目录：$OUTPUT_DIR" >&2
    exit 4
  fi
  if find "$OUTPUT_DIR" -mindepth 1 -maxdepth 1 -print -quit | grep -q .; then
    echo "故障现场输出目录非空，拒绝覆盖：$OUTPUT_DIR" >&2
    exit 4
  fi
fi

ETC_ROOT="${LAB_SAFETY_ETC_ROOT:-/}"
ETC_ROOT="${ETC_ROOT%/}"
etc_path() {
  printf '%s/%s' "$ETC_ROOT" "$1"
}
SYSTEMD_ROOT="$(etc_path etc/systemd/system)"
NGINX_AVAILABLE="$(etc_path etc/nginx/sites-available/lab-safety.conf)"
NGINX_ENABLED="$(etc_path etc/nginx/sites-enabled/lab-safety.conf)"

install -d -m 0700 "$OUTPUT_DIR" "$OUTPUT_DIR/systemd" "$OUTPUT_DIR/nginx/sites-available"
if [[ "$(id -u)" -eq 0 ]]; then
  chown root:root "$OUTPUT_DIR" "$OUTPUT_DIR/systemd" "$OUTPUT_DIR/nginx" "$OUTPUT_DIR/nginx/sites-available"
fi

MISSING_FILE="$OUTPUT_DIR/missing.txt"
CAPTURE_ENV="$OUTPUT_DIR/capture.env"
: > "$MISSING_FILE"
chmod 0600 "$MISSING_FILE"

record_missing() {
  printf '%s\n' "$1" >> "$MISSING_FILE"
}

required_units=(
  lab-safety-web.service
  lab-safety-due-events.service
  lab-safety-due-events.timer
  lab-safety-reminders.service
  lab-safety-reminders.timer
  lab-safety-backup.service
  lab-safety-backup.timer
)
captured_units=0
for unit in "${required_units[@]}"; do
  path="$SYSTEMD_ROOT/$unit"
  if [[ -L "$path" ]]; then
    record_missing "invalid_unit_symlink systemd/$unit"
  elif [[ -f "$path" ]]; then
    install -m 0600 "$path" "$OUTPUT_DIR/systemd/$unit"
    captured_units=$((captured_units + 1))
  else
    record_missing "missing_unit systemd/$unit"
  fi
done

captured_dropins=0
if [[ -d "$SYSTEMD_ROOT" ]]; then
  while IFS= read -r -d '' entry; do
    rel="${entry#"$SYSTEMD_ROOT"/}"
    if [[ -L "$entry" ]]; then
      record_missing "invalid_dropin_symlink systemd/$rel"
    elif [[ -f "$entry" ]]; then
      install -d -m 0700 "$OUTPUT_DIR/systemd/$(dirname -- "$rel")"
      install -m 0600 "$entry" "$OUTPUT_DIR/systemd/$rel"
      captured_dropins=$((captured_dropins + 1))
    else
      record_missing "invalid_dropin_non_regular systemd/$rel"
    fi
  done < <(find "$SYSTEMD_ROOT" -maxdepth 2 \( -type f -o -type l \) \
    \( -path "$SYSTEMD_ROOT/lab-safety-*.service.d/*.conf" \
       -o -path "$SYSTEMD_ROOT/lab-safety-*.timer.d/*.conf" \) -print0 | sort -z)
fi

# 若提供已验证目标快照，额外记录目标快照中存在但当前现场缺失的受管 drop-in
# （仅记录事实，不影响正常目标快照的恢复）。
if [[ -n "$REFERENCE_SNAPSHOT_DIR" && -d "$REFERENCE_SNAPSHOT_DIR/systemd" ]]; then
  while IFS= read -r -d '' ref_file; do
    rel="${ref_file#"$REFERENCE_SNAPSHOT_DIR/systemd"/}"
    [[ "$rel" == *".d/"*.conf ]] || continue
    live="$SYSTEMD_ROOT/$rel"
    if [[ ! -f "$live" || -L "$live" ]]; then
      record_missing "missing_dropin systemd/$rel"
    fi
  done < <(find "$REFERENCE_SNAPSHOT_DIR/systemd" -maxdepth 2 -type f -name '*.conf' -print0 | sort -z)
fi

captured_nginx_config="no"
if [[ -L "$NGINX_AVAILABLE" ]]; then
  record_missing "invalid_nginx_symlink nginx/sites-available/lab-safety.conf"
elif [[ -f "$NGINX_AVAILABLE" ]]; then
  install -m 0600 "$NGINX_AVAILABLE" "$OUTPUT_DIR/nginx/sites-available/lab-safety.conf"
  captured_nginx_config="yes"
else
  record_missing "missing_nginx nginx/sites-available/lab-safety.conf"
fi

nginx_enabled="no"
if [[ -L "$NGINX_ENABLED" ]]; then
  nginx_enabled="yes"
  if [[ ! -e "$NGINX_ENABLED" ]]; then
    record_missing "dangling_nginx_enabled_link nginx/sites-enabled/lab-safety.conf"
  fi
elif [[ -e "$NGINX_ENABLED" ]]; then
  nginx_enabled="invalid"
  record_missing "invalid_nginx_enabled_not_symlink nginx/sites-enabled/lab-safety.conf"
fi

missing_count="$(wc -l < "$MISSING_FILE" | tr -d ' ')"
{
  printf 'capture_type=incident\n'
  printf 'capture_format=1\n'
  printf 'captured_at=%s\n' "$(date -Is)"
  printf 'current_sha=%s\n' "${CURRENT_SHA:-unknown}"
  printf 'captured_units=%s\n' "$captured_units"
  printf 'captured_dropins=%s\n' "$captured_dropins"
  printf 'captured_nginx_config=%s\n' "$captured_nginx_config"
  printf 'nginx_enabled=%s\n' "$nginx_enabled"
  printf 'missing_count=%s\n' "$missing_count"
} > "$CAPTURE_ENV"
chmod 0600 "$CAPTURE_ENV"
if [[ "$(id -u)" -eq 0 ]]; then
  chown -R root:root "$OUTPUT_DIR"
fi

echo "已采集故障现场受管配置：$OUTPUT_DIR（缺失/异常项 ${missing_count} 条，详见 missing.txt）"