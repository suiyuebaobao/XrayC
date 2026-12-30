#!/usr/bin/env bash
# 只在显式授权的隔离 Linux Docker 主机运行。入参为 access-agent 的 lib 测试程序、
# 两个来自官方发行包的 Xray 可执行文件和已验证的本地 Debian 基底映像。
# 每版使用全新空文件和小容量 tmpfs，不接触节点、原有挂载、宿主网络或业务数据。
set -euo pipefail
umask 077
[[ "$(uname -s)" == Linux && "${XRAYC_ISOLATED_LINUX:-}" == 1 ]] || {
  echo "请在隔离 Linux 设 XRAYC_ISOLATED_LINUX=1" >&2; exit 2
}
[[ $# == 4 ]] || { echo "参数为 测试程序 26.5.9核心 26.12.22核心 本地映像" >&2; exit 2; }
tests="$(realpath "$1")"
image="$4"
work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
for v in 26.5.9 26.12.22; do
  if [[ "$v" == 26.5.9 ]]; then xray="$(realpath "$2")"; else xray="$(realpath "$3")"; fi
  [[ -x "$tests" && -x "$xray" ]]
  # 降权容器只执行独立副本，不变更构建产物所有者或权限。
  install -m 0755 "$tests" "$work/agent-test"
  install -m 0755 "$xray" "$work/xray"
  live="$work/$v.json"
  : >"$live"
  inode="$(stat -c '%d:%i' "$live")"
  mounts=(--pull never --network none --read-only --cap-drop ALL --security-opt no-new-privileges:true
    --tmpfs /tmp:rw,mode=1777,size=96m --tmpfs /mnt/xrayc-full:rw,mode=0700,size=1m
    --mount "type=bind,src=$work/agent-test,dst=/opt/agent-test,readonly"
    --mount "type=bind,src=$work/xray,dst=/opt/xray,readonly"
    --mount "type=bind,src=$live,dst=/test/config.json")
  docker run --rm "${mounts[@]}" "$image" /opt/xray version | grep -F "Xray $v "
  # 限制仅在写入正式文件的子进程中生效，候选和 16 字节旧文件仍由这版真实核心验证。
  docker run --rm "${mounts[@]}" -e XRAYC_TEST_XRAY_BINARY=/opt/xray "$image" /opt/agent-test \
    --exact runtime::tests::commit_faults::real_fsize_limit_efbig_restores_the_original_16_bytes \
    | tee "$work/$v.efbig"
  grep -q 'test result: ok. 1 passed' "$work/$v.efbig"
  docker run --rm "${mounts[@]}" \
    -e XRAYC_TEST_XRAY_BINARY=/opt/xray -e XRAYC_TEST_BIND_CONFIG=/test/config.json \
    -e XRAYC_TEST_SMALL_FS=/mnt/xrayc-full "$image" /opt/agent-test \
    --ignored --test-threads=1 --nocapture real_xray_ | tee "$work/$v.out"
  grep -q 'real_xray_commits_bind_mount' "$work/$v.out"
  grep -q 'real_xray_validates_candidate_outbounds_and_rejects_invalid_refresh' "$work/$v.out"
  grep -q 'test result: ok. 2 passed' "$work/$v.out"
  [[ "$inode" == "$(stat -c '%d:%i' "$live")" ]]
  python3 -c 'import json,sys; assert json.load(open(sys.argv[1]))["inbounds"]' "$live"
  docker run --rm "${mounts[@]}" "$image" /opt/xray run -test -format json -config /test/config.json
done
