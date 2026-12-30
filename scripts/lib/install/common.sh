#!/usr/bin/env bash
# 一键部署公共库:日志、docker 自检、端口/服务冲突闸、密钥生成、.env 写入、健康检查。
# 被 install.sh 与各角色 helper source;不直接执行。
# 端口冲突闸是安全红线:占用者非本项目(陌生服务)一律中止,绝不自动停他人服务。
# 密钥一律本地生成、写 0600 .env、不进 git/日志。
# 本头部满足仓库前十行中文注释约束。
set -euo pipefail

log()  { printf '\033[36m[xrayc]\033[0m %s\n' "$*"; }
warn() { printf '\033[33m[xrayc][warn]\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[31m[xrayc][err]\033[0m %s\n' "$*" >&2; exit 1; }

require_docker() {
  command -v docker >/dev/null 2>&1 || die "未装 docker,请先安装(curl -fsSL https://get.docker.com | sh)"
  docker compose version >/dev/null 2>&1 || die "未装 docker compose v2"
}

# 端口冲突闸:占用者是本项目(xrayc-*)→可走升级;陌生服务→中止,绝不动别人服务。
port_guard() {
  local port="$1"
  local line; line="$(ss -tlnp 2>/dev/null | awk -v p=":${port} " '$4 ~ p {print; exit}')" || true
  [ -z "$line" ] && return 0
  if printf '%s' "$line" | grep -q 'xrayc'; then
    warn "端口 ${port} 被本项目占用,将走升级/覆盖流程"; return 0
  fi
  die "端口 ${port} 被非本项目服务占用,已中止(绝不自动停他人服务)"
}

gen_secret() { openssl rand -hex "${1:-24}"; }

# 写 0600 .env(键值对,目录权限收紧)
write_env() {
  local path="$1"; shift
  install -d -m 700 "$(dirname "$path")"
  umask 077; : > "$path"
  local kv
  for kv in "$@"; do printf '%s\n' "$kv" >> "$path"; done
  chmod 600 "$path"
}

# 轮询某 URL 直到 200(或超次数返回非 0)
wait_http_200() {
  local url="$1" tries="${2:-30}"
  local _
  for _ in $(seq 1 "$tries"); do
    [ "$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "$url")" = "200" ] && return 0
    sleep 3
  done
  return 1
}

# 只在首次启用时创建独立运维密钥。旧模板重装不覆盖已有密钥或 .env。
# 分开部署多个后端时通过 --ops-key-file 分发同一私有文件，不在命令行上传递明文。
validate_install_ops_key() {
  local path="$1" mode
  [ -f "$path" ] && [ ! -L "$path" ] && [ -O "$path" ] || die "运维密钥必须是当前用户持有的普通文件"
  mode="$(stat -c '%h:%a' "$path" 2>/dev/null || stat -f '%l:%Lp' "$path")"
  [[ "$mode" == "1:400" || "$mode" == "1:600" ]] || die "请将独立运维密钥权限设置为 0400 或 0600"
  # 32 字节的 Base64（含可选填充），不把文件内容放到参数或日志。
  LC_ALL=C awk 'NR != 1 || (length != 43 && length != 44) { exit 1 }
    length == 44 && substr($0,44,1)!="=" {exit 1}
    substr($0,43,1)!~/^[AEIMQUYcgkosw048]$/ {exit 1}
    substr($0,1,43)!~/^[A-Za-z0-9+\/]+$/ && substr($0,1,43)!~/^[A-Za-z0-9_-]+$/ {exit 1}
    END { if (NR != 1) exit 1 }' "$path" || die "运维密钥必须为 32 字节的 Base64 编码"
}

ensure_install_ops_key() (
  umask 077
  local root="$1" key="$1/secrets/ops-key" supplied="${XRAYC_INSTALL_OPS_KEY_FILE:-}" temp
  [ ! -L "$root" ] && [ ! -L "$root/secrets" ] && [ ! -L "$root/.env" ] &&
    [ ! -L "$root/docker-compose.yml" ] && [ ! -L "$key" ] || die "安装目录不允许使用链接"
  install -d -m 700 "$root" "$root/secrets"
  if [ -n "$supplied" ]; then validate_install_ops_key "$supplied"; fi
  if [ -e "$key" ]; then
    validate_install_ops_key "$key"
    [ -z "$supplied" ] || cmp -s "$supplied" "$key" || die "拒绝替换已存在的运维密钥"
    return 0
  fi
  if [ -z "$supplied" ] && [ -f "$root/docker-compose.yml" ] &&
      grep -Fq 'XRAYC_OPS_ENCRYPTION_KEY_FILE:' "$root/docker-compose.yml"; then
    die "已有实例缺少运维密钥，请从对应备份恢复"
  fi
  temp="$(mktemp "$root/secrets/.ops-key.XXXXXXXX")"
  trap 'rm -f -- "$temp"' EXIT
  if [ -n "$supplied" ]; then
    cat -- "$supplied" > "$temp"
  else
    openssl rand -base64 32 > "$temp"
  fi
  chmod 400 "$temp"
  validate_install_ops_key "$temp"
  ln "$temp" "$key" || die "运维密钥安装失败"
)
