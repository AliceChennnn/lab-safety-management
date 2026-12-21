#!/usr/bin/env bash
set -euo pipefail

# 校验配置快照与目标 release SHA 的绑定、清单完整性及文件范围。
# 缺失、篡改、清单异常或混入非受管配置时均非零退出，不修改任何生产配置。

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

BACKUP_ROOT="${LAB_SAFETY_CONFIG_BACKUP_ROOT:-/var/lib/lab-safety/deploy-configs}"
BACKUP_ROOT="${BACKUP_ROOT%/}"
if [[ -z "$BACKUP_ROOT" || "$BACKUP_ROOT" != /* ]]; then
  echo "配置快照根目录必须为绝对路径且不能为根目录。" >&2
  exit 2
fi
SNAP="$BACKUP_ROOT/$SNAPSHOT_ID"

if [[ ! -d "$SNAP" || -L "$SNAP" ]]; then
  echo "配置快照不存在或不是目录：$SNAP" >&2
  exit 3
fi
if [[ ! -f "$SNAP/metadata.env" || -L "$SNAP/metadata.env" ]]; then
  echo "配置快照缺少 metadata.env。" >&2
  exit 3
fi
if [[ ! -f "$SNAP/SHA256SUMS" || -L "$SNAP/SHA256SUMS" ]]; then
  echo "配置快照缺少 SHA256SUMS。" >&2
  exit 3
fi

meta_release="$(sed -n 's/^release_sha=//p' "$SNAP/metadata.env")"
if [[ "$meta_release" != "$RELEASE_SHA" ]]; then
  echo "配置快照与目标 release 绑定不匹配：metadata=${meta_release:-<缺失>} target=$RELEASE_SHA" >&2
  exit 4
fi
nginx_enabled="$(sed -n 's/^nginx_enabled=//p' "$SNAP/metadata.env")"
if [[ "$nginx_enabled" != "yes" && "$nginx_enabled" != "no" ]]; then
  echo "配置快照 metadata.env 中 nginx_enabled 非法。" >&2
  exit 4
fi

required_files=(
  systemd/lab-safety-web.service
  systemd/lab-safety-due-events.service
  systemd/lab-safety-due-events.timer
  systemd/lab-safety-reminders.service
  systemd/lab-safety-reminders.timer
  systemd/lab-safety-backup.service
  systemd/lab-safety-backup.timer
  nginx/sites-available/lab-safety.conf
)
for rel in "${required_files[@]}"; do
  if [[ ! -f "$SNAP/$rel" || -L "$SNAP/$rel" ]]; then
    echo "配置快照缺少必需文件：$rel" >&2
    exit 4
  fi
done

# 清单必须格式正确、路径安全且恰好覆盖快照中除 SHA256SUMS 外的全部文件。
actual_list="$(mktemp)"
manifest_list="$(mktemp)"
cleanup() { rm -f -- "$actual_list" "$manifest_list"; }
trap cleanup EXIT
( cd "$SNAP" && find . -type f ! -name SHA256SUMS -print | LC_ALL=C sort ) > "$actual_list"
awk '{ if ($0 !~ /^[0-9a-f]{64}  \.\//) exit 1; print $2 }' "$SNAP/SHA256SUMS" | LC_ALL=C sort > "$manifest_list"
if ! cmp -s "$actual_list" "$manifest_list"; then
  echo "配置快照文件清单与 SHA256SUMS 不一致。" >&2
  exit 4
fi
while IFS= read -r path; do
  if [[ "$path" == *".."* || "$path" != ./* ]]; then
    echo "配置快照包含不安全路径：$path" >&2
    exit 4
  fi
  if [[ ! "$path" =~ ^\./(metadata\.env|SHA256SUMS|nginx/sites-available/lab-safety\.conf|systemd/lab-safety-(web|due-events|reminders|backup)\.(service|timer)|systemd/lab-safety-[A-Za-z0-9-]+\.(service|timer)\.d/[A-Za-z0-9_.-]+\.conf)$ ]]; then
    echo "配置快照包含非受管配置，拒绝使用：$path" >&2
    exit 4
  fi
done < "$manifest_list"

if ! ( cd "$SNAP" && sha256sum -c SHA256SUMS >/dev/null ); then
  echo "配置快照 SHA256 校验失败。" >&2
  exit 4
fi

echo "配置快照校验通过：release_sha=$RELEASE_SHA nginx_enabled=$nginx_enabled snapshot=$SNAP"
echo "snapshot_checksum_sha256=$(sha256sum "$SNAP/SHA256SUMS" | awk '{print $1}')"