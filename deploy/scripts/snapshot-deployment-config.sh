#!/usr/bin/env bash
set -euo pipefail

# 将当前生产部署配置绑定到指定 release SHA，保存到受限目录。
# 仅采集本项目 systemd 单元/drop-in 与 Nginx 站点配置；绝不采集 env、数据库
# 凭据、TLS 私钥或无关系统服务配置。

if [[ $# -lt 1 || $# -gt 2 ]]; then
  echo "用法：$0 <完整40位release SHA> [snapshot-id]" >&2
  exit 2
fi

RELEASE_SHA="$1"
SNAPSHOT_ID="${2:-$RELEASE_SHA}"
if [[ ! "$RELEASE_SHA" =~ ^[0-9a-f]{40}$ ]]; then
  echo "release SHA 必须为完整 40 位小写十六进制。" >&2
  exit 2
fi
if [[ ! "$SNAPSHOT_ID" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]]; then
  echo "snapshot-id 仅允许字母、数字、点、下划线和短横线。" >&2
  exit 2
fi

ETC_ROOT="${LAB_SAFETY_ETC_ROOT:-/}"
ETC_ROOT="${ETC_ROOT%/}"
BACKUP_ROOT="${LAB_SAFETY_CONFIG_BACKUP_ROOT:-/var/lib/lab-safety/deploy-configs}"
BACKUP_ROOT="${BACKUP_ROOT%/}"
if [[ -z "$BACKUP_ROOT" || "$BACKUP_ROOT" != /* ]]; then
  echo "配置快照根目录必须为绝对路径且不能为根目录。" >&2
  exit 2
fi

if [[ -z "$ETC_ROOT" && "$(id -u)" -ne 0 ]]; then
  echo "写入真实 /etc 配置快照需要 root 权限。" >&2
  exit 1
fi

etc_path() {
  printf '%s/%s' "$ETC_ROOT" "$1"
}

SYSTEMD_ROOT="$(etc_path etc/systemd/system)"
NGINX_AVAILABLE="$(etc_path etc/nginx/sites-available/lab-safety.conf)"
NGINX_ENABLED="$(etc_path etc/nginx/sites-enabled/lab-safety.conf)"
DEST="$BACKUP_ROOT/$SNAPSHOT_ID"

if [[ -e "$DEST" ]]; then
  echo "目标快照已存在，拒绝覆盖：$DEST" >&2
  exit 3
fi

required_units=(
  lab-safety-web.service
  lab-safety-due-events.service
  lab-safety-due-events.timer
  lab-safety-reminders.service
  lab-safety-reminders.timer
  lab-safety-backup.service
  lab-safety-backup.timer
)
for unit in "${required_units[@]}"; do
  path="$SYSTEMD_ROOT/$unit"
  if [[ ! -f "$path" || -L "$path" ]]; then
    echo "缺少本项目 systemd 配置或不是普通文件：$path" >&2
    exit 4
  fi
done
if [[ ! -f "$NGINX_AVAILABLE" || -L "$NGINX_AVAILABLE" ]]; then
  echo "缺少本项目 Nginx 站点配置或不是普通文件：$NGINX_AVAILABLE" >&2
  exit 4
fi
if [[ -e "$NGINX_ENABLED" && ! -L "$NGINX_ENABLED" ]]; then
  echo "Nginx 启用项不是受管软链接，拒绝处理：$NGINX_ENABLED" >&2
  exit 4
fi

install -d -m 0700 "$BACKUP_ROOT"
TMP_DIR="$(mktemp -d "$BACKUP_ROOT/.snapshot-${SNAPSHOT_ID}.XXXXXX")"
cleanup() {
  if [[ -n "${TMP_DIR:-}" && -d "$TMP_DIR" ]]; then
    rm -rf -- "$TMP_DIR"
  fi
}
trap cleanup EXIT
chmod 0700 "$TMP_DIR"
install -d -m 0700 "$TMP_DIR/systemd" "$TMP_DIR/nginx/sites-available"

for unit in "${required_units[@]}"; do
  install -m 0600 "$SYSTEMD_ROOT/$unit" "$TMP_DIR/systemd/$unit"
done

while IFS= read -r -d '' dropin; do
  rel="${dropin#"$SYSTEMD_ROOT"/}"
  install -d -m 0700 "$TMP_DIR/systemd/$(dirname -- "$rel")"
  install -m 0600 "$dropin" "$TMP_DIR/systemd/$rel"
done < <(find "$SYSTEMD_ROOT" -maxdepth 2 -type f \
  \( -path "$SYSTEMD_ROOT/lab-safety-*.service.d/*.conf" \
     -o -path "$SYSTEMD_ROOT/lab-safety-*.timer.d/*.conf" \) -print0 | sort -z)

if find "$SYSTEMD_ROOT" -maxdepth 2 -type l \
  \( -path "$SYSTEMD_ROOT/lab-safety-*.service.d/*.conf" \
     -o -path "$SYSTEMD_ROOT/lab-safety-*.timer.d/*.conf" \) -print -quit | grep -q .; then
  echo "发现受管 drop-in 为符号链接，拒绝纳入配置快照。" >&2
  exit 4
fi

install -m 0600 "$NGINX_AVAILABLE" "$TMP_DIR/nginx/sites-available/lab-safety.conf"
nginx_enabled="no"
nginx_target=""
if [[ -L "$NGINX_ENABLED" ]]; then
  nginx_enabled="yes"
  nginx_target="$(readlink "$NGINX_ENABLED")"
fi

# 只记录配置版本绑定与 Nginx 启用状态；不记录任何生产凭据。
{
  printf 'snapshot_format=1\n'
  printf 'release_sha=%s\n' "$RELEASE_SHA"
  printf 'snapshot_id=%s\n' "$SNAPSHOT_ID"
  printf 'captured_at=%s\n' "$(date -Is)"
  printf 'nginx_enabled=%s\n' "$nginx_enabled"
  printf 'nginx_enabled_target=%s\n' "$nginx_target"
} > "$TMP_DIR/metadata.env"
chmod 0600 "$TMP_DIR/metadata.env"

( cd "$TMP_DIR" && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS )
chmod 0600 "$TMP_DIR/SHA256SUMS"

if [[ "$(id -u)" -eq 0 ]]; then
  chown -R root:root "$TMP_DIR"
  chown root:root "$BACKUP_ROOT"
fi
chmod 0700 "$TMP_DIR"
mv "$TMP_DIR" "$DEST"
trap - EXIT

echo "已保存配置快照：$DEST"
echo "release_sha=$RELEASE_SHA nginx_enabled=$nginx_enabled files=$(wc -l < "$DEST/SHA256SUMS")"
echo "snapshot_checksum_sha256=$(sha256sum "$DEST/SHA256SUMS" | awk '{print $1}')"