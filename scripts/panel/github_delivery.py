#!/usr/bin/env python3
"""在受控 Actions 发布面板，离线签名机只导入六个标签的核验回执。

外部写操作仅允许在指定仓库 main 的手动工作流上执行。签名私钥永远不进入此程序。
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from urllib.error import HTTPError
import zlib

from images import archive_name, image_specs, inspect_images
from light_transport import decode_index, seed_archive
import registry
from verify import (ARCHES, ROLES, MANIFEST, SIGNATURE, CHECKSUMS, HEX, MIB, Reject, Source,
                    VERSION, json_object, package_name, regular_file, require, verify)

ROOT = Path(__file__).resolve().parents[2]
PINS = ROOT / "deploy/panel-github"
REPO = "suiyuebaobao/XrayC"
REGISTRY = "ghcr.io/suiyuebaobao/xrayc"
PAGES = "https://suiyuebaobao.github.io/XrayC"
DOWNLOADS = "https://suiyuebaobao.github.io/XrayC-Downloads"
PAGE_LIMIT = 990_000_000
ARTIFACTS = (MANIFEST, SIGNATURE, CHECKSUMS, *(package_name(a) for a in ARCHES))
LIGHT = "xrayc-panel-light.pyz"
LIGHT_SUM = "xrayc-panel-light.sha256"


def sha(path):
    h = hashlib.sha256()
    with regular_file(path) as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def pins(version):
    require(VERSION.fullmatch(version) and "-" not in version, "invalid_release_version")
    data = json_object((PINS / f"{version}.json").read_bytes())
    require(data["product_id"] == "xrayc" and type(data["contract_version"]) is int
            and data["contract_version"] == 1 and data["require_published"] is True,
            "invalid_policy")
    require(data["public_key"] == f"release-{version}.pem" and
            sha(Path(__file__).with_name("verify.py")) == data["verifier_sha256"], "unexpected_verifier")
    # 旧版签名清单仍绑定原地址。下载站只允许同一项目预先批准的根目录。
    require(data.get("pages_root", PAGES) in (PAGES, DOWNLOADS), "unapproved_pages_root")
    if data.get("pages_root") == DOWNLOADS:
        require(re.fullmatch("[0-9a-f]{40}", data.get("source_commit", "")) and
                "light_bootstrap" in data, "missing_source_pin")
    if "light_bootstrap" in data:
        item = data["light_bootstrap"]
        require(isinstance(item, dict) and isinstance(item.get("version"), str)
                and VERSION.fullmatch(item["version"]) and "-" not in item["version"]
                and isinstance(item.get("sha256"), str) and HEX.fullmatch(item["sha256"])
                and type(item.get("size")) is int and 0 < item["size"] <= MIB,
                "invalid_bootstrap_policy")
    return data


def release_files(policy):
    # 旧版始终只取原五件套。只有独立锁定引导程序的版本才能新增两项。
    return ARTIFACTS + ((LIGHT, LIGHT_SUM) if "light_bootstrap" in policy else ())


def check_bootstrap(folder, item):
    require((folder / LIGHT).stat().st_size == item["size"] and sha(folder / LIGHT) == item["sha256"],
            "unexpected_light_bootstrap")
    require(Source(str(folder)).small(LIGHT_SUM, 256) == f"{item['sha256']}  {LIGHT}\n".encode(),
            "invalid_bootstrap_checksum")


def check_inputs(folder, version, policy):
    for arch in ARCHES:
        for name in ("images.tar", "images.json"):
            require(sha(folder / arch / name) == policy["file_checksums"][arch + "-" + name],
                    "unexpected_build_input")
        items = image_specs(folder / arch, arch, version)
        with regular_file(folder / arch / "images.tar") as stream:
            inspect_images(stream, items, arch)
        for role, spec in items.items():
            require(spec["ref"] == f"xrayc/panel-{role}:{version}-{arch}" and not spec["registry_digest"],
                    "unexpected_local_reference")


def layout(source, target, version, arch):
    """将 Docker save 内的 OCI blob 原样交给 skopeo。引用按角色消歧，不执行映像。"""
    items = image_specs(source, arch, version)
    refs = {spec["ref"]: role for role, spec in items.items()}
    target.mkdir(mode=0o700)
    (target / "blobs/sha256").mkdir(parents=True)
    with regular_file(source / "images.tar") as stream, tarfile.open(fileobj=stream, mode="r:") as tf:
        for entry in tf:
            if entry.isdir():
                continue
            name = entry.name
            require(entry.isfile() and not entry.issparse(), "invalid_oci_input")
            if name == "manifest.json":
                continue
            require(name in ("index.json", "oci-layout") or re.fullmatch(r"blobs/sha256/[0-9a-f]{64}", name),
                    "unexpected_oci_member")
            with tf.extractfile(entry) as src, (target / name).open("xb") as dst:
                shutil.copyfileobj(src, dst, 1024 * 1024)
    index = target / "index.json"
    data = json_object(index.read_bytes())
    digests = {}
    for row in data["manifests"]:
        labels = row["annotations"]
        ref = archive_name(labels.get("io.containerd.image.name") or
                           labels.get("org.opencontainers.image.ref.name", ""))
        require(ref in refs and refs[ref] not in digests, "invalid_oci_reference")
        role = refs[ref]
        labels["org.opencontainers.image.ref.name"] = role
        digests[role] = row["digest"]
    require(set(digests) == set(ROLES), "missing_oci_role")
    index.write_bytes(registry.canonical(data))
    return digests


def gh(path, output=None):
    """只读取仓库 API，用不可执行的数字资产 ID 下载构建中间件和已签名文件。"""
    require(re.fullmatch(r"releases(?:/assets)?/[1-9][0-9]*", path), "invalid_asset_id")
    cmd = ["gh", "api", "--hostname", "github.com", f"repos/{REPO}/{path}"]
    if output:
        cmd += ["-H", "Accept: application/octet-stream"]
    p = subprocess.run(cmd, stdout=output or subprocess.PIPE, stderr=subprocess.PIPE, timeout=900)
    if p.returncode:
        match = re.search(rb"HTTP (\d{3})", p.stderr or b"")
        status = match[1].decode() if match else "unknown"
        raise Reject(("asset_read_failed_" if output else "draft_read_failed_") + status)
    if not output:
        return json_object(p.stdout)


def fetch(release_id, version, dest, inputs=False):
    meta = gh(f"releases/{release_id}")
    expected = "panel-input-" if inputs else "panel-"
    require(meta["tag_name"] == expected + version and (not inputs or meta["draft"] is True),
            "wrong_release")
    names = ([f"{a}-images.{kind}" for a in ARCHES for kind in ("tar", "json")]
             if inputs else release_files(pins(version)))
    files = {a["name"]: a for a in meta["assets"]}
    require(len(files) == len(meta["assets"]) and set(names) == set(files), "wrong_asset_set")
    dest.mkdir(parents=True, exist_ok=False)
    for name in names:
        asset = files[name]
        require(asset["state"] == "uploaded" and 0 < asset["size"] <= PAGE_LIMIT, "invalid_asset")
        dst = dest / name
        if inputs:
            arch, filename = name.split("-", 1)
            dst = dest / arch / filename
            dst.parent.mkdir(exist_ok=True)
        with dst.open("xb") as out:
            gh(f"releases/assets/{asset['id']}", out)
        require(dst.stat().st_size == asset["size"], "truncated_asset")


def skopeo(*args, data=None):
    env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG") if k in os.environ}
    return subprocess.run(["skopeo", *args], input=data or b"", capture_output=True, env=env, timeout=900)


def push(version, folder, receipts, tmp):
    """先核对全部标签，再补推尚不存在的项。已有不同字节的同名标签会阻止整轮。"""
    check_inputs(folder, version, pins(version))
    auth = tmp / "auth.json"
    actor = os.environ["GITHUB_ACTOR"]
    token = os.environ["GITHUB_TOKEN"]
    p = skopeo("login", "--authfile", str(auth), "-u", actor, "--password-stdin", "ghcr.io",
               data=(token + "\n").encode())
    require(p.returncode == 0, "package_login_failed")
    tasks = []
    for arch in ARCHES:
        directory = tmp / arch
        digests = layout(folder / arch, directory, version, arch)
        for role in ROLES:
            src = f"oci:{directory}:{role}"
            dst = f"docker://{REGISTRY}/panel-{role}:{version}-{arch}"
            existing = skopeo("inspect", "--raw", "--authfile", str(auth), dst)
            if existing.returncode == 0:
                require("sha256:" + hashlib.sha256(existing.stdout).hexdigest() == digests[role],
                        "tag_already_used")
                continue
            message = existing.stderr.lower()
            if not any(x in message for x in
                       (b"manifest unknown", b"name unknown", b"manifest_unknown", b"name_unknown")):
                cause = next((s for s in ("denied", "unauthorized", "forbidden", "404", "403", "timeout")
                              if s.encode() in message), "unknown")
                raise Reject("existing_tag_lookup_failed_" + cause)
            tasks.append((src, dst))
    for src, dst in tasks:
        require(skopeo("copy", "--all", "--preserve-digests", "--dest-authfile", str(auth),
                       src, dst).returncode == 0, "push_failed")
    # 上传完再通过 HTTPS 读回原始响应。只交接小型回执，不把密钥交给运行器。
    verified = tmp / "verified"
    registry.check(folder, verified, version, REGISTRY, github_token=True)
    for arch in ARCHES:
        (receipts / arch).mkdir(parents=True)
        for name in ("registry.json", "images.json"):
            shutil.copyfile(verified / arch / name, receipts / arch / name)


def join_receipts(folder, receipts, output, version):
    """签名机将 Actions 返回的小型回执与本地原始输入重组，再独立核对 OCI 和 Registry。"""
    check_inputs(folder, version, pins(version))
    require(not os.path.lexists(output), "output_already_exists")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        new = Path(temp) / "proof"
        for arch in ARCHES:
            dest = new / arch
            dest.mkdir(parents=True)
            for name in ("images.json", "registry.json"):
                with regular_file(receipts / arch / name) as f:
                    data = f.read(registry.MAX_RECORD + 1)
                require(0 < len(data) <= registry.MAX_RECORD, "invalid_receipt_size")
                (dest / name).write_bytes(data)
            rename = {f"xrayc/panel-{role}:{version}-{arch}":
                      f"{REGISTRY}/panel-{role}:{version}-{arch}" for role in ROLES}
            registry.replace_tags(folder / arch / "images.tar", dest / "images.tar", rename)
            specs = image_specs(dest, arch, version)
            require(all(spec["ref"] in rename.values() for spec in specs.values()), "wrong_registry")
            with regular_file(dest / "images.tar") as stream:
                inspect_images(stream, specs, arch)
            registry.validate_evidence(dest, specs, arch, version)
        new.rename(output)


def check_ranges(folder, doc, arch):
    """从离线包独立解码每个签名区段，对照整包解压结果，绝不执行发布资产。"""
    layers, total, skeleton = decode_index(doc, arch)
    path = folder / package_name(arch)
    with tempfile.TemporaryFile() as raw, regular_file(path) as source:
        seed_archive(raw, layers, total, skeleton, doc, arch)
        for layer in layers:
            source.seek(layer["offset"])
            raw.seek(layer["tar_offset"])
            digest = hashlib.sha256()
            decoder = zlib.decompressobj(-15)
            packed, remaining = layer["length"], layer["size"]
            while packed:
                block = source.read(min(packed, MIB))
                require(block, "truncated_light_range")
                packed -= len(block)
                if not packed:
                    # 与客户端相同，用空的 DEFLATE 结束块封闭 FULL_FLUSH 分段。
                    block += b"\x03\x00"
                while block:
                    data = decoder.decompress(block, min(MIB, remaining + 1))
                    require(not decoder.unused_data and len(data) <= remaining, "invalid_light_range")
                    remaining -= len(data)
                    raw.write(data)
                    digest.update(data)
                    block = decoder.unconsumed_tail
            require(decoder.eof and not remaining and "sha256:" + digest.hexdigest() == layer["digest"],
                    "light_layer_digest_mismatch")
        # 索引还携带控制文件和中间元数据。将每一字节与签名的完整包对照。
        raw.seek(0)
        source.seek(0)
        with gzip.GzipFile(fileobj=source, mode="rb") as full:
            while True:
                chunk = raw.read(MIB)
                require(chunk == full.read(MIB), "light_payload_mismatch")
                if not chunk:
                    break


def check_site(folder, version):
    policy = pins(version)
    require({p.name for p in folder.iterdir()} == set(release_files(policy)), "wrong_asset_set")
    doc = json_object(Source(str(folder)).small(MANIFEST, MIB))
    if "light_bootstrap" in policy:
        check_bootstrap(folder, policy["light_bootstrap"])
    require(("light_bootstrap" in doc) == ("light_bootstrap" in policy)
            and doc.get("light_bootstrap") == policy.get("light_bootstrap"), "bootstrap_policy_mismatch")
    if "light_bootstrap" in policy:
        require(isinstance(doc.get("light"), dict) and set(doc["light"]) == set(ARCHES),
                "missing_light_index")
    for arch in ARCHES:
        with tempfile.TemporaryDirectory() as tmp:
            verify(Source(str(folder)), PINS / policy["public_key"], version, Path(tmp) / "checked",
                   arch, policy["key_id"], require_published=True)
        expected = f"{policy.get('pages_root', PAGES)}/{version}/{package_name(arch)}"
        require(doc["artifact_urls"][arch] == expected, "wrong_pages_root")
        require(all(i["repository"] == f"{REGISTRY}/panel-{role}"
                    for role, i in doc["images"][arch].items()), "wrong_registry")
        if "light_bootstrap" in policy:
            check_ranges(folder, doc, arch)


def previous_versions(version, release_id):
    """部署索引只用于检查完整性，不以网站自己的记录替代受审归档清单。"""
    births = json_object((PINS / "archive.json").read_bytes())
    try:
        live = json_object(Source(PAGES).small("panel-archive.json", 65536))
    except HTTPError as error:
        require(error.code == 404 and not births, "cannot_confirm_archive")
        live = {}
    require(all(str(births.get(k)) == str(v) for k, v in live.items()), "would_drop_published_version")
    require(all(str(live.get(k)) == str(v) for k, v in births.items()), "unexpected_archive_entry")
    require(version not in live, "version_already_published")
    require(version not in births or str(births[version]) == release_id, "version_collision")
    births[version] = release_id
    return births


def pages(version, release_id, directory):
    """按受审目录重建全部正式版本，拒绝覆盖其它站点及超限发布。"""
    require(not directory.exists(), "output_already_exists")
    require(pins(version).get("pages_root", PAGES) == PAGES, "wrong_pages_workflow")
    births = previous_versions(version, release_id)
    directory.mkdir()
    for name, release in births.items():
        fetch(str(release), name, directory / name)
        check_site(directory / name, name)
    require(sum(f.stat().st_size for f in directory.rglob("*") if f.is_file()) <= PAGE_LIMIT, "site_too_large")
    (directory / "panel-archive.json").write_bytes(registry.canonical(births))
    print("Verified all release files for Pages", sorted(births))


def main():
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("action", choices=("images", "pages", "join"))
    cli.add_argument("--version", required=True)
    cli.add_argument("--release-id")
    cli.add_argument("--input", type=Path)
    cli.add_argument("--receipts", type=Path)
    cli.add_argument("--output", type=Path, required=True)
    opt = cli.parse_args()
    pins(opt.version)
    if opt.action == "join":
        require(opt.input and opt.receipts, "missing_receipt_paths")
        join_receipts(opt.input, opt.receipts, opt.output, opt.version)
        return
    require(os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("GITHUB_REPOSITORY") == REPO
            and os.environ.get("GITHUB_REF") == "refs/heads/main"
            and os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch", "manual_workflow_only")
    require(opt.release_id and re.fullmatch(r"[1-9][0-9]*", opt.release_id), "invalid_release_id")
    if opt.action == "images":
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "input"
            fetch(opt.release_id, opt.version, dest, inputs=True)
            push(opt.version, dest, opt.output, Path(tmp))
    else:
        pages(opt.version, opt.release_id, opt.output)


if __name__ == "__main__":
    try:
        main()
    except Reject as exc:
        sys.exit(str(exc))
    except (KeyError, ValueError, OSError, EOFError, TypeError, subprocess.SubprocessError,
            tarfile.TarError, zlib.error):
        sys.exit("github_delivery_failed")
