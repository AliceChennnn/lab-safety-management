#!/usr/bin/env bash
# 共享的数据库备份严格校验函数（供 restore-verify.sh 与 rollback-release.sh 复用）。
# 规则与 #82 既有恢复校验保持一致：备份与校验文件不得为符号链接且不得组/其他可写；
# 校验文件必须且只能包含一条 64 位 SHA-256 记录，目标文件名必须严格等于备份 basename；
# 摘要匹配后执行 gzip 完整性检查。函数失败返回非零并输出原因，不修改任何数据库或服务。
# 调用前需已开启 set -euo pipefail。

normalize_permissions_for_check() {
  local path="$1" label="$2" mode
  if [[ -L "$path" ]]; then
    echo "${label}不能是符号链接：$path" >&2
    return 1
  fi
  if mode="$(stat -c '%a' -- "$path" 2>/dev/null)"; then
    if (( (8#$mode & 8#022) != 0 )); then
      echo "${label}不得允许组或其他用户写入：$path (mode $mode)" >&2
      return 1
    fi
  fi
}

verify_backup_digest() {
  local backup_file="$1" expected_hash="$2" actual
  actual="$(sha256sum -- "$backup_file" | awk '{print tolower($1)}')"
  if [[ "$actual" != "$expected_hash" ]]; then
    echo "备份文件 SHA-256 校验失败。" >&2
    return 1
  fi
}

# 校验 backup_file 及其严格绑定的 <backup_file>.sha256；成功时设置 VERIFIED_BACKUP_HASH。
verify_backup_checksum_binding() {
  local backup_file="$1" checksum_file backup_name checksum_line expected_hash checksum_target
  local -a checksum_lines=()

  if [[ -L "$backup_file" || ! -r "$backup_file" || ! -f "$backup_file" ]]; then
    echo "备份文件不可读、不是普通文件或为符号链接：$backup_file" >&2
    return 1
  fi
  normalize_permissions_for_check "$backup_file" "备份文件" || return 1

  checksum_file="${backup_file}.sha256"
  if [[ -L "$checksum_file" || ! -r "$checksum_file" || ! -f "$checksum_file" ]]; then
    echo "缺少或不可读备份校验文件：$checksum_file" >&2
    return 1
  fi
  normalize_permissions_for_check "$checksum_file" "校验文件" || return 1

  mapfile -t checksum_lines < "$checksum_file"
  if [[ ${#checksum_lines[@]} -ne 1 ]]; then
    echo "备份校验文件格式异常：必须且只能包含一条 SHA-256 记录。" >&2
    return 1
  fi
  checksum_line="${checksum_lines[0]}"
  if [[ ! "$checksum_line" =~ ^([0-9a-fA-F]{64})\ [\ *](.+)$ ]]; then
    echo "备份校验文件格式异常：应为 '<64位SHA-256>  <文件名>'。" >&2
    return 1
  fi
  expected_hash="${BASH_REMATCH[1]}"
  expected_hash="${expected_hash,,}"
  checksum_target="${BASH_REMATCH[2]}"
  backup_name="$(basename -- "$backup_file")"
  if [[ "$checksum_target" != "$backup_name" || "$checksum_target" == */* || "$checksum_target" == ".." || "$checksum_target" == "." ]]; then
    echo "备份校验文件绑定不匹配：期望文件名 ${backup_name}，实际为 ${checksum_target}。" >&2
    return 1
  fi

  VERIFIED_BACKUP_HASH="$expected_hash"
  return 0
}

# 完整前置校验：严格校验绑定与摘要，再验证 gzip 完整性。
verify_backup_file_integrity() {
  local backup_file="$1"
  verify_backup_checksum_binding "$backup_file" || return 1
  verify_backup_digest "$backup_file" "$VERIFIED_BACKUP_HASH" || return 1
  if ! gzip -t -- "$backup_file"; then
    echo "备份文件 gzip 完整性校验失败。" >&2
    return 1
  fi
  return 0
}