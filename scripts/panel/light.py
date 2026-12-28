#!/usr/bin/env python3
"""C-SSH 轻量引导程序。先验证发布身份，再就地复用本机层，仅按范围下载缺口。

所有下载及重组在独立私有目录进行。完成前不调用 panelctl，也不触碰线上容器。
完整离线安装继续使用原版验签器。网络错误、校验失败或无索引均不会自动下载全包。
"""
from __future__ import annotations

import argparse
import collections
import contextlib
import http.client
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tarfile
import tempfile
import zlib

from light_cache import INSTANCE, reuse
from light_transport import Ranges, decode_index, manifest, materialize, seed_archive
import verify
from verify import Reject, Source, json_object, regular_file, require, target_architecture


def read_key(source, path):
    if not source.base:
        require(source.path.resolve() not in path.resolve().parents, "independent_trust_required")
    with regular_file(path) as handle:
        key = handle.read(8193)
    require(0 < len(key) <= 8192, "invalid_public_key")
    return key


def params():
    class Parser(argparse.ArgumentParser):
        def error(self, message):
            raise Reject("invalid_arguments")

    p = Parser(description=__doc__, allow_abbrev=False)
    p.add_argument("action", choices=("plan", "prepare", "install", "upgrade"))
    p.add_argument("--mode", choices=("light", "full"), default="light",
                   help="增量模式不自动回落。只有明确选择 full 时才下载完整离线包")
    p.add_argument("--source", required=True)
    p.add_argument("--public-key", type=Path, required=True)
    p.add_argument("--key-id", required=True)
    p.add_argument("--version", required=True)
    p.add_argument("--require-published", action="store_true", help="兼容原命令，始终强制要求正式通道")
    p.add_argument("--instance")
    p.add_argument("--root", type=Path, default=Path("/var/lib/xrayc-panels"))
    p.add_argument("--seed", action="append", type=Path, default=[], help="可读的已解包 images.tar，可重复指定")
    p.add_argument("--docker-cache", action=argparse.BooleanOptionalAction, default=None,
                   help="默认在有本地 Docker 的 Linux 主机复用匹配的映像，可显式禁用")
    p.add_argument("--max-download", type=int, help="允许的最大制品正文下载字节数，含元数据")
    p.add_argument("--dest", type=Path, help="仅 prepare 使用的新目录")
    p.add_argument("--port", type=int)
    p.add_argument("--public-url")
    return p.parse_args()


def local_instance(opt):
    if opt.action in ("install", "upgrade"):
        require(os.geteuid() == 0, "requires_root")
        require(opt.instance is not None, "missing_instance")
    require(opt.action == "install" or (opt.port is None and opt.public_url is None), "invalid_install_options")
    if opt.port is not None:
        require(1024 <= opt.port <= 65535, "invalid_port")
    require(opt.max_download is None or opt.max_download >= 0, "invalid_download_limit")
    require((opt.action == "prepare") == (opt.dest is not None), "invalid_destination")
    if opt.dest:
        require(not os.path.lexists(opt.dest) and opt.dest.parent.is_dir(), "destination_unavailable")
    if not opt.instance:
        return None
    require(INSTANCE.fullmatch(opt.instance) and opt.root.is_absolute() and opt.root.resolve() == opt.root,
            "invalid_instance")
    if os.path.lexists(opt.root / opt.instance):
        return opt.instance
    require(opt.action in ("install", "plan"), "instance_not_found")
    return None


def transfer(opt, source, doc, arch, raw, instance, summary):
    """先算出准确缺口，再开始请求；plan 不发出任何安装包请求。"""
    layers, total, skeleton = decode_index(doc, arch)
    seed_archive(raw, layers, total, skeleton, doc, arch)
    hits = reuse(raw, layers, root=opt.root, instance=instance, seeds=opt.seed,
                 docker_cache=opt.docker_cache, images=doc["images"][arch])
    missing = [row for row in layers if row["digest"] not in hits]
    estimated = sum(x["length"] for x in missing)
    summary.update(total_layers=len(layers), reused_layers=len(hits), needed_layers=len(missing),
                   reused_by=dict(collections.Counter(hits.values())),
                   planned_download_bytes=estimated + summary["metadata_bytes"],
                   reused_layer_bytes=sum(row["size"] for row in layers if row["digest"] in hits))
    if opt.action == "plan":
        return
    require(opt.max_download is None or summary["planned_download_bytes"] <= opt.max_download,
            "download_limit_exceeded")
    if not missing:
        return
    require(source.base, "light_requires_https")
    url = doc["artifact_urls"][arch]
    with contextlib.closing(Ranges(url, summary["full_package_bytes"])) as ranges:
        try:
            for row in missing:
                ranges.read_layer(row, raw)
                summary["downloaded_layers"] += 1
        finally:
            summary["layer_download_bytes"] = ranges.received
            summary["download_bytes"] += ranges.received


def light_payload(opt, source, arch, work, payload, instance, summary):
    key = read_key(source, opt.public_key)
    doc, count = manifest(source, opt.version, arch, key, opt.key_id, work)
    summary.update(metadata_bytes=count, download_bytes=count, layer_download_bytes=0,
                   downloaded_layers=0, full_package_bytes=doc["artifact_sizes"][arch],
                   version=doc["version"], key_id=opt.key_id, publication=doc["publication"])
    with tempfile.TemporaryFile(dir=work) as raw:
        transfer(opt, source, doc, arch, raw, instance, summary)
        if opt.action != "plan":
            materialize(raw, payload, doc, arch)
            summary["images_tar_sha256"] = doc["artifacts"][arch]["images_tar_sha256"]


def launch(opt, payload):
    argv = [sys.executable, "-I", "-B", str(payload / "panelctl.py"), opt.action,
            "--instance", opt.instance, "--root", str(opt.root)]
    if opt.port is not None:
        argv += ["--port", str(opt.port)]
    if opt.public_url:
        argv += ["--public-url", opt.public_url]
    p = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, cwd="/")
    report = json_object(p.stdout)
    require(report.get("action") == opt.action and (p.returncode == 0) == (report.get("ok") is True),
            "invalid_control_response")
    if not p.returncode:
        require(report["version"] == opt.version and report["instance"] == opt.instance,
                "installed_version_mismatch")
    return report


def execute(opt, summary):
    require(platform.system() == "Linux" and sys.version_info >= (3, 10), "requires_linux_python310")
    arch = target_architecture()
    instance = local_instance(opt)
    require(verify.VERSION.fullmatch(opt.version) and "-" not in opt.version, "release_version_required")
    require(verify.DIGEST.fullmatch(opt.key_id), "pinned_identity_required")
    source = Source(opt.source)
    summary.update(architecture=arch, mode=opt.mode)
    if opt.docker_cache is None:
        opt.docker_cache = (opt.mode == "light" and os.geteuid() == 0
                            and Path("/var/run/docker.sock").is_socket())
    with tempfile.TemporaryDirectory(prefix=".xrayc-fetch-", dir=opt.dest.parent if opt.dest else None) as d:
        work = Path(d).resolve()
        payload = work / "payload"
        if opt.mode == "light":
            light_payload(opt, source, arch, work, payload, instance, summary)
        else:
            require(opt.action != "plan" and not opt.seed and not opt.docker_cache
                    and opt.max_download is None, "invalid_full_options")
            proof = verify.verify(source, opt.public_key, opt.version, payload, arch, opt.key_id,
                                  require_published=True)
            summary.update(version=opt.version, sha256=proof["sha256"], publication="published",
                           key_id=opt.key_id)
        if opt.action == "prepare":
            require(not os.path.lexists(opt.dest), "destination_unavailable")
            payload.rename(opt.dest)
        if opt.action in ("install", "upgrade"):
            return launch(opt, payload)
        return {"action": opt.action, "ok": True, "product_id": "xrayc", "version": opt.version,
                "verified": opt.action == "prepare"}


def main():
    os.umask(0o077)
    result, summary = {"ok": False}, {}
    try:
        opt = params()
        result["action"] = opt.action
        result = execute(opt, summary)
    except Reject as error:
        result["error"] = str(error)
    except zlib.error:
        result["error"] = "invalid_compression"
    except (OSError, EOFError, tarfile.TarError, http.client.HTTPException, AttributeError,
            KeyError, ValueError, TypeError, RecursionError, IndexError, subprocess.SubprocessError):
        result["error"] = "light_fetch_or_io_failure"
    result["transfer"] = summary
    print(json.dumps(result, sort_keys=True, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
