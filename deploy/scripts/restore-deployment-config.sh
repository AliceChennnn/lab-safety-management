#!/usr/bin/env bash
set -euo pipefail

# 将已验证的配置快照恢复到目标 release 对应的 systemd/Nginx 配置。
# 不执行 daemon-reload、reload、服务启动或数据库操作；调用方按回滚顺序执行。
# 仅处理本项目受管路径，不覆盖或删除无关系统服务配置及生产凭据文件。

if [[ $# -lt 1 ]]; then
  echo "用法：$0 <完整40位release SHA> [snapshot-id] [--systemd-only|--nginx-only]" >&2
  exit 2
fi

RELEASE_SHA="$1"; shift
SNAPSHOT_ID="$RELEASE_SHA"
if [[ $# -gt 0 && "$1" != --* ]]; then
  SNAPSHOT_ID="$1"; shift
fi
restore_systemd=1
restore_nginx=1
while [[ $# -gt 0 ]]; do
  case "$1" in
    --systemd-only) restore_systemd=1; restore_nginx=0 ;;
    --nginx-only) restore_systemd=0; restore_nginx=1 ;;
    *) echo "未知参数：$1" >&2; exit 2 ;;
  esac
  shift
done

if [[ ! "$RELEASE_SHA" =~ ^[0-9a-f]{40}$ ]]; then
  echo "release SHA 必须为完整 40 位小写十六进制。" >&2
  exit 2
fi
if [[ ! "$SNAPSHOT_ID" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]]; then
  echo "snapshot-id 仅允许字母、数字、点、下划线和短横线。" >&2
  exit 2
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ETC_ROOT="${LAB_SAFETY_ETC_ROOT:-/}"
ETC_ROOT="${ETC_ROOT%/}"
BACKUP_ROOT="${LAB_SAFETY_CONFIG_BACKUP_ROOT:-/var/lib/lab-safety/deploy-configs}"
BACKUP_ROOT="${BACKUP_ROOT%/}"

if [[ -z "$ETC_ROOT" && "$(id -u)" -ne 0 ]]; then
  echo "恢复真实 /etc 配置需要 root 权限。" >&2
  exit 1
fi

etc_path() {
  printf '%s/%s' "$ETC_ROOT" "$1"
}

bash "$SCRIPT_DIR/verify-config-snapshot.sh" "$RELEASE_SHA" "$SNAPSHOT_ID"
SNAP="$BACKUP_ROOT/$SNAPSHOT_ID"
SYSTEMD_ROOT="$(etc_path etc/systemd/system)"
NGINX_AVAILABLE="$(etc_path etc/nginx/sites-available/lab-safety.conf)"
NGINX_ENABLED="$(etc_path etc/nginx/sites-enabled/lab-safety.conf)"
nginx_enabled="$(sed -n 's/^nginx_enabled=//p' "$SNAP/metadata.env")"

if [[ "$restore_nginx" -eq 1 ]]; then
  if [[ -e "$NGINX_ENABLED" && ! -L "$NGINX_ENABLED" ]]; then
    echo "Nginx 启用项不是受管软链接，拒绝恢复：$NGINX_ENABLED" >&2
    exit 5
  fi
fi

ensure_dir() {
  local dir="$1"
  install -d -m 0755 "$dir"
  if [[ "$(id -u)" -eq 0 ]]; then
    chown root:root "$dir"
  fi
}

install_managed_file() {
  local src="$1" dest="$2" mode="$3" tmp
  ensure_dir "$(dirname -- "$dest")"
  tmp="${dest}.lab-safety-tmp.$$"
  install -m "$mode" "$src" "$tmp"
  if [[ "$(id -u)" -eq 0 ]]; then
    chown root:root "$tmp"
  fi
  mv -f -- "$tmp" "$dest"
}

if [[ "$restore_systemd" -eq 1 ]]; then
  ensure_dir "$SYSTEMD_ROOT"
  while IFS= read -r -d '' src; do
    rel="${src#"$SNAP/systemd"/}"
    if [[ ! "$rel" =~ ^lab-safety-[A-Za-z0-9-]+\.(service|timer)(\.d/[A-Za-z0-9_.-]+\.conf)?$ ]]; then
      echo "快照中存在非受管 systemd 路径：$rel" >&2
      exit 5
    fi
    install_managed_file "$src" "$SYSTEMD_ROOT/$rel" 0644
    echo "已恢复 systemd 配置：$SYSTEMD_ROOT/$rel"
  done < <(find "$SNAP/systemd" -type f -print0 | sort -z)

  # 只清理本项目前缀的旧 drop-in，不触碰无关 systemd 配置。
  while IFS= read -r -d '' live; do
    rel="${live#"$SYSTEMD_ROOT"/}"
    if [[ ! -f "$SNAP/systemd/$rel" ]]; then
      rm -f -- "$live"
      echo "已移除快照中不存在的旧项目 drop-in：$SYSTEMD_ROOT/$rel"
    fi
  done < <(find "$SYSTEMD_ROOT" -maxdepth 2 \( -type f -o -type l \) \
    \( -path "$SYSTEMD_ROOT/lab-safety-*.service.d/*.conf" \
       -o -path "$SYSTEMD_ROOT/lab-safety-*.timer.d/*.conf" \) -print0 | sort -z)
fi

if [[ "$restore_nginx" -eq 1 ]]; then
  install_managed_file "$SNAP/nginx/sites-available/lab-safety.conf" "$NGINX_AVAILABLE" 0644
  echo "已恢复 Nginx 站点配置：$NGINX_AVAILABLE"
  if [[ "$nginx_enabled" == "yes" ]]; then
    ensure_dir "$(dirname -- "$NGINX_ENABLED")"
    tmp_link="${NGINX_ENABLED}.lab-safety-tmp.$$"
    ln -sfn "$NGINX_AVAILABLE" "$tmp_link"
    mv -Tf -- "$tmp_link" "$NGINX_ENABLED"
    echo "已恢复 Nginx 启用链接：$NGINX_ENABLED -> $NGINX_AVAILABLE"
  else
    if [[ -L "$NGINX_ENABLED" ]]; then
      rm -f -- "$NGINX_ENABLED"
      echo "已按快照停用 Nginx 站点链接：$NGINX_ENABLED"
    else
      echo "Nginx 站点保持未启用：$NGINX_ENABLED"
    fi
  fi
fi

echo "配置恢复完成（尚未执行 daemon-reload、nginx -t 或服务启动）。"