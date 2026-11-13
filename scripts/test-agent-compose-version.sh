#!/usr/bin/env bash
# 用途：用纯 shell fake 工具检查接入安装的 Compose 版本与套件选择。
# 不调用真实 Docker、包管理器、curl 或 sudo，不连接服务器。
# 覆盖既有 v1 升级、可用 v2/新版独立程序保留和 Ubuntu v2 优先。
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
source "${ROOT}/scripts/lib/deploy-access-agent/tooling.sh"

tmp_dir="$(mktemp -d)"
trap 'rm -rf -- "$tmp_dir"' EXIT
calls="${tmp_dir}/calls"
fail() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }
log() { :; }
die() { fail "$*"; }
# command -v sees apt-get, while run_root below intercepts every invocation.
apt-get() { fail 'real package-manager dispatch is forbidden'; }
docker_run() {
  [[ "$*" == 'compose version --short' ]] || fail 'unexpected Docker command'
  [[ -n "$plugin_version" ]] || return 1
  printf '%s\n' "$plugin_version"
}
run_root() {
  case "$*" in
    'docker-compose version --short')
      [[ -n "$standalone_version" ]] || return 1
      printf '%s\n' "$standalone_version"
      ;;
    'env DEBIAN_FRONTEND=noninteractive apt-get update')
      printf 'apt update\n' >> "$calls"
      ;;
    'env DEBIAN_FRONTEND=noninteractive apt-get install -y '*)
      local package="${@: -1}"
      printf 'apt install %s\n' "$package" >> "$calls"
      [[ "$package" == "$available_package" ]] || return 1
      if [[ "$package" == docker-compose ]]; then
        standalone_version='1.29.2'
      else
        plugin_version='2.40.3'
      fi
      ;;
    'curl '*) printf 'static download\n' >> "$calls" ;;
    'install '*|'cp '*|'rm '*) : ;;
    *) fail 'unexpected privileged command' ;;
  esac
}
reset_fake() {
  plugin_version=''
  standalone_version=''
  available_package='docker-compose-v2'
  : > "$calls"
}

reset_fake
standalone_version='1.29.2'
if compose_v2_available; then fail 'Compose v1 was accepted'; fi
install_compose
[[ "$(cat "$calls")" == $'apt update\napt install docker-compose-v2' ]] \
  || fail 'existing v1 must install Ubuntu docker-compose-v2 first'

reset_fake
plugin_version='v2.40.3'
install_compose
[[ ! -s "$calls" ]] || fail 'working Compose v2 plugin was reinstalled'

for version in '2.40.3' 'v5.0.0'; do
  reset_fake
  standalone_version="$version"
  install_compose
  [[ ! -s "$calls" ]] || fail 'working modern standalone Compose was reinstalled'
done

reset_fake
available_package='docker-compose'
install_compose
[[ "$(cat "$calls")" == $'apt update\napt install docker-compose-v2\napt install docker-compose-plugin\napt install docker-compose\nstatic download' ]] \
  || fail 'a legacy package must not suppress the existing static fallback'

printf 'PASS: Compose v1 rejected, modern Compose preserved, Ubuntu v2 preferred, static fallback retained\n'
