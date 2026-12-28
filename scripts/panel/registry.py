#!/usr/bin/env python3
"""经 HTTPS 只读回查六个版本标签，生成独立的已核验打包输入。

仅执行 HTTPS GET，不从 Docker 配置读取凭据，不推送映像。按标签获取
索引或单平台清单，核对原始字节和摘要，再将描述符链与离线 Docker 归档绑定。
查证记录仅供受控发布流水线使用，不随面板包分发。
"""
from __future__ import annotations

import argparse
import base64
import binascii
import datetime
import http.client
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import ssl
import sys
import tarfile
import tempfile
from urllib.parse import urlencode

from images import archive_name, digest_of, image_specs, inspect_images, small
from verify import ARCHES, DIGEST, MAX_ARCHIVE, MIB, ROLES, VERSION, Reject, json_object, regular_file, require

INDEX = ("application/vnd.oci.image.index.v1+json",
         "application/vnd.docker.distribution.manifest.list.v2+json")
MANIFEST = ("application/vnd.oci.image.manifest.v1+json",
            "application/vnd.docker.distribution.manifest.v2+json")
ACCEPT = ", ".join(INDEX + MANIFEST)
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
PART = re.compile(r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*")
MAX_BODY = 4 * MIB
MAX_RECORD = 36 * MIB
GHCR = "ghcr.io"


def canonical(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()


def prefix(value: str) -> tuple[str, str]:
    """只接受明确的仓库主机及命名空间，禁止 URL、内嵌凭据及隐式 Docker Hub。"""
    authority, _, namespace = value.partition("/")
    host, sep, port = authority.partition(":")
    require((host == "localhost" or "." in host or sep)
            and len(host) <= 253 and all(LABEL.fullmatch(x) for x in host.split("."))
            and (not sep or (re.fullmatch(r"[1-9][0-9]{0,4}", port) and int(port) <= 65535))
            and len(value) <= 235 and all(PART.fullmatch(x) for x in namespace.split("/")),
            "invalid_registry_prefix")
    return authority, namespace


def ghcr_bearer(repo: str, challenge: str, context: ssl.SSLContext, github_token: bool) -> str:
    """只接受 GHCR 对当前仓库发出的只读请求，不使用响应中的 URL 发起连接。"""
    scope = f"repository:{repo}:pull"
    expected = (r'(?i:Bearer) +realm="https://ghcr\.io/token", *service="ghcr\.io", *'
                r'scope="' + re.escape(scope) + '"')
    require(re.fullmatch(expected, challenge) and all(PART.fullmatch(p) for p in repo.split("/")),
            "ghcr_challenge_rejected")
    headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
    if github_token:
        # 仅显式选择 GitHub Actions 身份时使用。凭据只送至固定的 GHCR 令牌端点。
        actor, secret = os.getenv("GITHUB_ACTOR", ""), os.getenv("GITHUB_TOKEN", "")
        require(re.fullmatch(r"[a-zA-Z0-9_.\[\]-]{1,128}", actor)
                and re.fullmatch(r"[!-~]{1,8192}", secret), "github_credentials_unavailable")
        headers["Authorization"] = "Basic " + base64.b64encode(f"{actor}:{secret}".encode()).decode()
    path = "/token?" + urlencode({"service": GHCR, "scope": scope})
    connection = http.client.HTTPSConnection(GHCR, timeout=45, context=context)
    try:
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        require(response.status == 200 and
                response.getheader("Content-Type", "").partition(";")[0].strip() == "application/json"
                and response.getheader("Content-Encoding", "identity") == "identity",
                "ghcr_token_request_failed")
        data = response.read(65537)
        require(0 < len(data) <= 65536, "invalid_ghcr_token_response")
        token = json_object(data).get("token")
        require(isinstance(token, str) and re.fullmatch(r"[a-zA-Z0-9._~+/-]{1,16384}=*", token),
                "invalid_ghcr_token_response")
        return token
    finally:
        connection.close()


def read_manifest(authority: str, repo: str, reference: str, context: ssl.SSLContext,
                  *, github_token=False) -> dict:
    # HTTPSConnection 不读取代理环境或跟随 30x。仅 GHCR 可在 401 后换一次只读令牌。
    require(not github_token or authority == GHCR, "github_credentials_wrong_registry")
    path = f"/v2/{repo}/manifests/{reference}"
    headers = {"Accept": ACCEPT, "Accept-Encoding": "identity"}
    for attempt in range(2):
        connection = http.client.HTTPSConnection(authority, timeout=45, context=context)
        try:
            connection.request("GET", path, headers=headers.copy())
            response = connection.getresponse()
            if response.status == 401 and authority == GHCR and not attempt:
                challenge = response.getheader("WWW-Authenticate", "")
            else:
                require(response.status == 200, "registry_get_failed")
                digest = response.getheader("Docker-Content-Digest", "")
                media = response.getheader("Content-Type", "").split(";", 1)[0].strip()
                require(DIGEST.fullmatch(digest) and media in INDEX + MANIFEST
                        and response.getheader("Content-Encoding", "identity") == "identity",
                        "invalid_registry_headers")
                body = response.read(MAX_BODY + 1)
                require(0 < len(body) <= MAX_BODY, "invalid_registry_size")
                # 拒绝把意外反射的鉴权材料带入原始清单回执。
                if attempt:
                    blocked = [headers["Authorization"].partition(" ")[2]]
                    if github_token:
                        secret = os.environ["GITHUB_TOKEN"]
                        encoded = base64.b64encode(f"{os.environ['GITHUB_ACTOR']}:{secret}".encode()).decode()
                        blocked.extend((secret, encoded))
                    require(all(value.encode() not in body for value in blocked), "unsafe_registry_response")
                return {"request": path, "digest": digest, "media_type": media,
                        "body_base64": base64.b64encode(body).decode("ascii")}
        finally:
            connection.close()
        headers["Authorization"] = "Bearer " + ghcr_bearer(repo, challenge, context, github_token)
    raise Reject("registry_get_failed")


def checked_manifest(row: dict, repo: str, reference: str, descriptor=None) -> dict:
    require(row["request"] == f"/v2/{repo}/manifests/{reference}", "registry_reference_mismatch")
    raw = base64.b64decode(row["body_base64"], validate=True)
    require(0 < len(raw) <= MAX_BODY and digest_of(raw) == row["digest"], "registry_digest_mismatch")
    if descriptor:
        require(row["digest"] == descriptor["digest"] and len(raw) == descriptor["size"]
                and row["media_type"] == descriptor["mediaType"], "registry_child_mismatch")
    doc = json_object(raw)
    require(doc["schemaVersion"] == 2 and row["media_type"] in INDEX + MANIFEST
            and doc.get("mediaType", row["media_type"]) == row["media_type"], "registry_schema_mismatch")
    return doc


def platform_manifest(doc, arch):
    """只允许唯一目标平台及其构建证明，禁止以跨架构通用索引冒充架构标签。"""
    items = doc["manifests"]
    rows = [item for item in items if item.get("platform", {}).get("os") == "linux"
            and item["platform"].get("architecture") == arch]
    require(len(rows) == 1, "registry_platform_mismatch")
    child = rows[0]
    require(DIGEST.fullmatch(child["digest"]) and child["mediaType"] in MANIFEST,
            "invalid_registry_child")
    for item in items:
        if item is child:
            continue
        annotations = item.get("annotations", {})
        target = item.get("platform", {})
        require(target.get("os") == target.get("architecture") == "unknown"
                and annotations.get("vnd.docker.reference.type") == "attestation-manifest"
                and annotations.get("vnd.docker.reference.digest") == child["digest"],
                "registry_platform_mismatch")
    return child


def resolve(repo: str, tag: str, arch: str, records: list, fetch=None) -> dict:
    """在线读取和签名机上的离线复核执行同一套原始字节和描述符检查。"""
    if fetch is not None:
        records.append(fetch(repo, tag))
    require(len(records) in (1, 2), "invalid_registry_record")
    doc = checked_manifest(records[0], repo, tag)
    if records[0]["media_type"] in INDEX:
        child = platform_manifest(doc, arch)
        if fetch is not None:
            records.append(fetch(repo, child["digest"]))
        require(len(records) == 2, "missing_registry_child")
        doc = checked_manifest(records[1], repo, child["digest"], child)
    else:
        require(len(records) == 1, "unexpected_registry_child")
    require(DIGEST.fullmatch(doc["config"]["digest"]) and doc["layers"], "invalid_registry_manifest")
    return doc


def validate_evidence(source: Path, images: dict, arch: str, version: str) -> None:
    """打包器在 inspect_images 校验实际 config、层和 OCI 链后调用。本函数不出网。"""
    path = source / "registry.json"
    require(path.is_file() and not path.is_symlink(), "missing_registry_evidence")
    with regular_file(path) as stream:
        raw = stream.read(MAX_RECORD + 1)
    require(len(raw) <= MAX_RECORD, "registry_evidence_too_large")
    receipt = json_object(raw)
    authority, namespace = prefix(receipt["registry"])
    require(receipt["version"] == version and receipt["architecture"] == arch
            and set(receipt["images"]) == set(ROLES), "registry_evidence_mismatch")
    for role in ROLES:
        image = images[role]
        repo = f"{namespace}/panel-{role}"
        tag = f"{version}-{arch}"
        require(image["ref"] == f"{authority}/{repo}:{tag}" and image["repository"] == f"{authority}/{repo}",
                "registry_reference_mismatch")
        records = receipt["images"][role]
        manifest = resolve(repo, tag, arch, records)
        require(records[0]["digest"] == image["registry_digest"] and
                manifest["config"]["digest"] == image["config_digest"], "registry_evidence_mismatch")


def replace_tags(old, new, rename):
    """仅重写离线归档外层引用，保留内容寻址的原始 OCI manifest、config 和层字节。"""
    with regular_file(old) as handle, tarfile.open(fileobj=handle, mode="r:") as archive, \
            tarfile.open(new, "x:") as output:
        require(0 < os.fstat(handle.fileno()).st_size <= MAX_ARCHIVE, "invalid_images_tar_size")
        seen = set()
        for item in archive:
            require(not PurePosixPath(item.name).is_absolute() and ".." not in PurePosixPath(item.name).parts
                    and not item.issparse() and (item.isdir() or item.isfile()), "unsafe_image_member")
            if item.isdir():
                continue
            require(item.name not in seen, "duplicate_image_member")
            seen.add(item.name)
            out = tarfile.TarInfo(item.name)
            out.size = item.size
            if item.name == "manifest.json":
                entries = json.loads(small(archive, item))
                require(type(entries) is list and len(entries) == len(ROLES), "unexpected_docker_manifest")
                for row in entries:
                    tags = row["RepoTags"]
                    require(type(tags) is list and len(tags) == 1 and archive_name(tags[0]) in rename,
                            "image_tag_mismatch")
                    row["RepoTags"] = [rename[archive_name(tags[0])]]
                stream = io.BytesIO(canonical(entries))
                out.size = stream.getbuffer().nbytes
            elif item.name == "index.json":
                index = json_object(small(archive, item))
                targets = set()
                for desc in index["manifests"]:
                    tags = desc["annotations"]
                    outer = tags.get("io.containerd.image.name") or tags.get("org.opencontainers.image.ref.name")
                    key = archive_name(outer)
                    require(key in rename and key not in targets, "oci_image_reference_mismatch")
                    targets.add(key)
                    tags["io.containerd.image.name"] = rename[key]
                    tags["org.opencontainers.image.ref.name"] = rename[key].rsplit(":", 1)[1]
                require(targets == set(rename), "oci_image_reference_mismatch")
                stream = io.BytesIO(canonical(index))
                out.size = stream.getbuffer().nbytes
            else:
                stream = archive.extractfile(item)
            with stream:
                output.addfile(out, stream)
        require("index.json" in seen and "manifest.json" in seen, "oci_archive_required")


def stage(source: Path, dest: Path, registry: str, version: str, arch: str, context,
          *, github_token=False) -> dict:
    authority, namespace = prefix(registry)
    images = image_specs(source, arch, version)
    evidence = {"registry": registry, "version": version, "architecture": arch,
                "checked_at": datetime.datetime.now(datetime.timezone.utc).isoformat(), "images": {}}
    rename = {}
    tag = f"{version}-{arch}"
    for role, image in images.items():
        repo = f"{namespace}/panel-{role}"
        target = f"{authority}/{repo}:{tag}"
        local = archive_name(image["ref"])
        require(local in {f"xrayc/panel-{role}:{tag}", archive_name(target)}, "unexpected_local_reference")
        require(image["registry_digest"] is None, "registry_digest_already_set")
        rename[local] = target
        image["ref"] = target
        del image["repository"]
        records = evidence["images"][role] = []
        resolve(repo, tag, arch, records,
                lambda r, t: read_manifest(authority, r, t, context, github_token=github_token))
        image["registry_digest"] = records[0]["digest"]
    dest.mkdir(mode=0o700)
    replace_tags(source / "images.tar", dest / "images.tar", rename)
    (dest / "images.json").write_bytes(canonical(images) + b"\n")
    (dest / "registry.json").write_bytes(canonical(evidence) + b"\n")
    specs = image_specs(dest, arch, version)
    with regular_file(dest / "images.tar") as stream:
        inspect_images(stream, specs, arch)
    validate_evidence(dest, specs, arch, version)
    return {role: {"ref": i["ref"], "registry_digest": i["registry_digest"]} for role, i in specs.items()}


def check(source: Path, output: Path, version: str, registry: str, ca_file=None, *, github_token=False):
    require(VERSION.fullmatch(version) and "-" not in version, "release_version_required")
    authority, _ = prefix(registry)
    require(not github_token or authority == GHCR, "github_credentials_wrong_registry")
    require(not (github_token and ca_file), "github_credentials_custom_ca")
    require(all((source / a).is_dir() for a in ARCHES), "missing_architecture")
    require(not os.path.lexists(output) and source.resolve() not in output.resolve().parents,
            "output_already_exists_or_nested")
    context = ssl.create_default_context(cafile=ca_file)
    output.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(prefix=".registry-", dir=output.parent) as tmp:
        root = Path(tmp) / "verified"
        root.mkdir(mode=0o700)
        result = {arch: stage(source / arch, root / arch, registry, version, arch, context,
                              github_token=github_token) for arch in ARCHES}
        require(not os.path.lexists(output), "output_already_exists_or_nested")
        root.rename(output)
    return {"verified": True, "version": version, "images": result}


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # 错误参数中可能误填了凭据，不能把原始值拼入错误输出。
        self.exit(2, '{"verified":false,"error":"invalid_arguments"}\n')


def main():
    os.umask(0o077)
    cli = Parser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--input", required=True, type=Path)
    cli.add_argument("--output", required=True, type=Path)
    cli.add_argument("--version", required=True)
    cli.add_argument("--registry", required=True, help="仓库前缀，例如 registry.example.com/xrayc")
    cli.add_argument("--ca-file", type=Path, help="可选的独立可信 CA，保留主机名和 TLS 证书链校验")
    cli.add_argument("--github-token", action="store_true",
                     help="仅 GHCR 从 GitHub Actions 环境读取 GITHUB_ACTOR 和 GITHUB_TOKEN，不接受凭据参数")
    args = cli.parse_args()
    try:
        print(json.dumps(check(args.input, args.output, args.version, args.registry, args.ca_file,
                               github_token=args.github_token)))
    except Reject as error:
        sys.exit(json.dumps({"verified": False, "error": str(error)}))
    except (OSError, ValueError, http.client.HTTPException, binascii.Error, IndexError, KeyError, TypeError,
            AttributeError, RecursionError, tarfile.TarError):
        sys.exit('{"verified":false,"error":"registry_or_archive_failure"}')


if __name__ == "__main__":
    main()
