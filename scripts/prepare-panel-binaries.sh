#!/usr/bin/env bash
# 面板发行构建第一步。只编译两种 Linux 架构的 API、Worker 和正式 Web。
# 仅构建机需要 Rust、cargo-zigbuild、Zig、Node 和已锁定的前端依赖。
# 不需要 Docker。版本写入三个服务供安装时核对。产物目录必须是新的。
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
version="${1:?请指定面板版本}"
output="${2:?请指定不存在的输出目录}"
[[ "$version" =~ ^[0-9]+[.][0-9]+[.][0-9]+(-[a-zA-Z0-9.-]+)?$ ]] || { echo '版本格式无效' >&2; exit 2; }
shift 2
if [[ "$#" == 0 ]]; then set -- arm64 amd64; fi
mkdir -p "$(dirname "$output")"
mkdir "$output"
output=$(cd "$output" && pwd)
export CARGO_PROFILE_RELEASE_STRIP=symbols XRAYC_BUILD_ID="$version" VITE_BUILD_ID="$version"
# 避免 Rust 错误位置将构建机的用户目录、依赖目录或源码路径带入发布程序。
# 沿用调用方已有的编译选项，编码参数分隔符允许路径包含空格。
flags=${CARGO_ENCODED_RUSTFLAGS-}
if [[ -z "$flags" && -n "${RUSTFLAGS-}" ]]; then
  flags=${RUSTFLAGS// /$'\x1f'}
fi
for path in "$HOME" "${CARGO_HOME:-$HOME/.cargo}" "$PWD"; do
  flags="${flags:+$flags$'\x1f'}--remap-path-prefix=$path=/build/xrayc"
done
export CARGO_ENCODED_RUSTFLAGS="$flags"
for arch in "$@"; do
  case "$arch" in
    arm64) cpu=aarch64 ;;
    amd64) cpu=x86_64 ;;
    *) echo '仅支持 arm64 和 amd64' >&2; exit 2 ;;
  esac
  triple="$cpu-unknown-linux-gnu"
  cargo zigbuild --locked --release --target "$triple.2.35" -p xrayc-api -p xrayc-worker
  mkdir "$output/$arch"
  for exe in xrayc-api xrayc-worker; do
    install -m 0755 "${CARGO_TARGET_DIR:-target}/$triple/release/$exe" "$output/$arch/$exe"
  done
done
(cd frontend && ./node_modules/.bin/vue-tsc --noEmit && ./node_modules/.bin/vite build --outDir "$output/web")
