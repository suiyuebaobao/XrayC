#!/usr/bin/env python3
"""C-SSH 可独立预置的面板验签器。仅使用标准库和 OpenSSL，不执行下载的程序。
先校验独立公钥及签名，再读取清单字段，按架构校验和解包到新目录。
不能信任从待校验包中提取的验签程序或公钥。
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import http.client
import json
import os
from pathlib import Path
import platform
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
import zlib
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler


MANIFEST = "xrayc-panel-manifest.json"
SIGNATURE = MANIFEST + ".sig"
CHECKSUMS = "xrayc-panel.sha256"
ALGORITHM = "RSA-PKCS1-v1_5-SHA256"
ARCHES = ("amd64", "arm64")
ROLES = ("app", "web", "postgres")
LAUNCHERS = ("panelctl.py", "compose.yaml", "lib/__init__.py", "lib/common.py",
             "lib/runtime.py", "lib/snapshots.py", "lib/lifecycle.py")
PACKAGE_FILES = set(LAUNCHERS) | {"release.json", "images.tar"}
MIB = 1024 * 1024
MAX_ARCHIVE = 16 * 1024 * MIB
HEX = re.compile(r"[0-9a-f]{64}")
DIGEST = re.compile("sha256:" + HEX.pattern)
VERSION = re.compile(r"[0-9]{1,8}\.[0-9]{1,3}\.[0-9]{1,3}(?:-rc\.[0-9]{1,6})?")
# 已交接的候选身份永远不得提升为正式身份。正式身份由独立可信渠道固定，可轮换。
CANDIDATE_KEY_ID = "sha256:87fc9c5edfc5d1949a2eab7bcc9ebac53d16a66e2dad959238f79ec650cffdb7"
REGISTRY_PATH = re.compile(
    r"(?:localhost|[a-z0-9][a-z0-9.-]*[.][a-z0-9-]+|[a-z0-9][a-z0-9-]*(?=[:]))"
    r"(?::[0-9]{1,5})?(?:/[a-z0-9][a-z0-9._-]*)*"
)


class Reject(ValueError):
    """对外仅返回固定错误码，不输出系统命令、归档内容或凭据。"""


def require(ok: object, reason: str) -> None:
    if not ok:
        raise Reject(reason)


def json_object(data: bytes) -> dict:
    def unique(items):
        obj = dict(items)
        require(len(obj) == len(items), "duplicate_json_key")
        return obj

    obj = json.loads(data.decode("utf-8"), object_pairs_hook=unique)
    require(type(obj) is dict, "invalid_object")
    return obj


def ssl_tool(*args: str, data: bytes = b"", error: str) -> bytes:
    command = subprocess.run(["openssl", *args], input=data, capture_output=True, timeout=30)
    require(command.returncode == 0, error)
    return command.stdout


def public_id(pem: bytes, *, published: bool = False) -> str:
    text = ssl_tool("rsa", "-pubin", "-text", "-noout", data=pem, error="invalid_rsa_key")
    bits = re.search(rb"\(([0-9]+) bit\)", text.splitlines()[0])
    require(bits and 3072 <= int(bits[1]) <= 8192, "unsupported_rsa_key_size")
    if published:
        require(int(bits[1]) == 3072, "unsupported_rsa_key_size")
    der = ssl_tool("rsa", "-pubin", "-pubout", "-outform", "DER", data=pem, error="invalid_rsa_key")
    return "sha256:" + hashlib.sha256(der).hexdigest()


def assert_signature(raw: bytes, sig: bytes, pub: bytes, work: Path, *, published: bool = False) -> str:
    # OpenSSL 从私有临时目录读取刚才识别的同一把公钥与同一份二进制签名。
    key_id = public_id(pub, published=published)
    key = work / "trusted.pem"
    detached = work / "manifest.sig"
    key.write_bytes(pub)
    detached.write_bytes(sig)
    ssl_tool("dgst", "-sha256", "-verify", str(key), "-signature", str(detached),
             data=raw, error="signature_rejected")
    return key_id


def https_base(value: str) -> str:
    require(isinstance(value, str), "untrusted_url")
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise Reject("untrusted_url") from None
    require(parts.scheme == "https" and parts.hostname and parts.username is None
            and not parts.netloc.endswith(":") and port != 0
            and not any(c in value for c in ("?", "#", "\\", "%"))
            and not re.search(r"[\s\x00-\x1f\x7f]", value)
            and re.fullmatch(r"[/a-zA-Z0-9._~-]*", parts.path)
            and "//" not in parts.path
            and not {"..", "."}.intersection(parts.path.split("/")), "untrusted_url")
    return value.rstrip("/")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise Reject("redirect_rejected")


def regular_file(path: Path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise Reject("regular_file_required")
    return os.fdopen(fd, "rb")


class Source:
    """只从调用者指定的单一目录读取，不跟随远端重定向或清单指定的任意地址。"""

    def __init__(self, location: str):
        self.base = https_base(location) if "://" in location else None
        self.path = Path(location) if self.base is None else None

    def open(self, name: str):
        if self.base is not None:
            url = self.base + "/" + name
            response = build_opener(NoRedirect).open(url, timeout=60)
            if (response.status != 200 or response.geturl() != url or
                    response.headers.get("Content-Encoding", "identity").lower() != "identity"):
                response.close()
                raise Reject("non_direct_download")
            return response
        return regular_file(self.path / name)

    def small(self, name: str, limit: int) -> bytes:
        with self.open(name) as stream:
            data = stream.read(limit + 1)
        require(0 < len(data) <= limit, "metadata_size_invalid")
        return data


def package_name(arch: str) -> str:
    return "xrayc-panel-linux-" + arch + ".tar.gz"


def checksum_list(raw: bytes, sig: bytes, sums: dict) -> bytes:
    files = {MANIFEST: hashlib.sha256(raw).hexdigest(), SIGNATURE: hashlib.sha256(sig).hexdigest()}
    files.update({package_name(arch): sums[arch] for arch in sorted(sums)})
    return "".join(f"{digest}  {name}\n" for name, digest in files.items()).encode()


def published_fields(doc: dict, version: str, key_id: str) -> None:
    """离线导入也要验证所有平台共用版本目录和仓库，不能只检查本机条目。"""
    require(key_id != CANDIDATE_KEY_ID, "candidate_signer_not_allowed")
    require("-" not in version and set(doc["supported_architectures"]) == set(ARCHES),
            "incomplete_published_release")
    base = None
    prefix = None
    for arch in ARCHES:
        url = doc["artifact_urls"][arch]
        require(isinstance(url, str) and url.endswith("/" + package_name(arch)), "invalid_artifact_url")
        current = https_base(url.rsplit("/", 1)[0])
        require(current.endswith("/" + version) and url == current + "/" + package_name(arch)
                and (base is None or base == current), "invalid_artifact_url")
        base = current
        for role in ROLES:
            image = doc["images"][arch][role]
            remote = image.get("registry_digest")
            require(isinstance(remote, str) and DIGEST.fullmatch(remote) and remote != "sha256:" + "0" * 64,
                    "missing_registry_digest")
            repo = image.get("repository")
            suffix = "/panel-" + role
            require(isinstance(repo, str) and repo.endswith(suffix), "invalid_repository")
            namespace = repo[:-len(suffix)]
            host = namespace.partition("/")[0]
            port = host.partition(":")[2]
            require(REGISTRY_PATH.fullmatch(namespace) and ".." not in namespace
                    and (not port or (port.isdecimal() and 0 < int(port) <= 65535))
                    and (prefix is None or prefix == namespace)
                    and image["ref"] == f"{repo}:{version}-{arch}", "invalid_repository")
            prefix = namespace
            release = image.get("version")
            require(isinstance(release, str) and (
                (role == "app" and release == version)
                or (role == "postgres" and re.fullmatch(r"16[.][0-9]+(?:[.][0-9]+)?", release))
                or (role == "web" and re.fullmatch(r"2[.][0-9]+[.][0-9]+", release))
            ), "image_version_mismatch")


def validate(doc: dict, version: str, arch: str, key_id: str) -> dict:
    require(doc["product_id"] == "xrayc" and type(doc["contract_version"]) is int
            and doc["contract_version"] == 1, "unknown_product_or_contract")
    require(VERSION.fullmatch(version) and doc["version"] == version, "wrong_version")
    require(doc["signature"] == {"algorithm": ALGORITHM, "file": SIGNATURE, "key_id": key_id},
            "wrong_signer")
    require(doc["publication"] in ("candidate", "published")
            and re.fullmatch(r"[0-9]{8,18}", doc["migration_version"])
            and doc["database_version"] == "16", "incompatible_release")
    require(datetime.date.fromisoformat(doc["release_date"]).isoformat() == doc["release_date"],
            "invalid_date")
    arches = doc["supported_architectures"]
    require(isinstance(arches, list) and all(a in ARCHES for a in arches)
            and len(arches) == len(set(arches)) and arch in arches, "unsupported_architecture")
    require(doc["supported_platforms"] == ["linux/" + a for a in arches], "unsupported_platform")
    for k in ("images", "image_digests", "artifacts", "artifact_sizes", "checksums", "artifact_urls"):
        require(type(doc[k]) is dict and set(doc[k]) == set(arches), "architecture_fields_missing")
    for a in arches:
        item = doc["artifacts"][a]
        size = doc["artifact_sizes"][a]
        require(item["filename"] == package_name(a) and type(size) is int and 0 < size <= MAX_ARCHIVE
                and type(item["images_tar_bytes"]) is int and 0 < item["images_tar_bytes"] <= MAX_ARCHIVE
                and HEX.fullmatch(doc["checksums"][a]) and HEX.fullmatch(item["images_tar_sha256"]),
                "invalid_artifact")
        require(set(doc["images"][a]) == set(ROLES) == set(doc["image_digests"][a]), "invalid_image_set")
        for role, image in doc["images"][a].items():
            require(DIGEST.fullmatch(image["id"]) and image["id"] == doc["image_digests"][a][role]
                    and DIGEST.fullmatch(image["config_digest"])
                    and image["ref"].endswith(":" + version + "-" + a), "invalid_image")
    if doc["publication"] == "published":
        published_fields(doc, version, key_id)
    return doc["artifacts"][arch]


def copy_checked(stream, out, size: int, sha256: str) -> None:
    digest = hashlib.sha256()
    remaining = size
    while remaining:
        chunk = stream.read(min(remaining, MIB))
        require(chunk, "truncated_file")
        digest.update(chunk)
        out.write(chunk)
        remaining -= len(chunk)
    require(not stream.read(1), "size_mismatch")
    require(digest.hexdigest() == sha256, "checksum_mismatch")


def unpack(archive: Path, payload: Path, doc: dict, arch: str) -> None:
    # 不使用 extractall。只允许合同列出的普通文件，不继承 uid、模式、链接或路径。
    item = doc["artifacts"][arch]
    payload.mkdir(mode=0o700)
    (payload / "lib").mkdir(mode=0o700)
    seen = set()
    with tarfile.open(archive, "r|gz", bufsize=MIB) as tar:
        for member in tar:
            name = member.name
            require(name in PACKAGE_FILES and name not in seen and member.type == tarfile.REGTYPE
                    and not member.issparse(), "unsafe_archive_member")
            limit = MAX_ARCHIVE if name == "images.tar" else MIB
            require(0 <= member.size <= limit, "archive_member_too_large")
            seen.add(name)
            with tar.extractfile(member) as reader, (payload / name).open("xb") as writer:
                os.fchmod(writer.fileno(), 0o600)
                if name == "images.tar":
                    require(item["images_tar_bytes"] == member.size, "image_archive_size_mismatch")
                    copy_checked(reader, writer, member.size, item["images_tar_sha256"])
                else:
                    data = reader.read()
                    require(len(data) == member.size, "truncated_member")
                    writer.write(data)
    require(seen == PACKAGE_FILES, "incomplete_archive")
    release = json_object((payload / "release.json").read_bytes())
    require(type(release["contract_version"]) is int and release["architecture"] == arch
            and release["images"] == doc["images"][arch]
            and release["images_tar_sha256"] == item["images_tar_sha256"], "release_mismatch")
    for k in ("product_id", "contract_version", "version", "release_date", "migration_version", "database_version"):
        require(release[k] == doc[k], "release_mismatch")
    (payload / "panelctl.py").chmod(0o700)


def target_architecture() -> str:
    require(platform.system() == "Linux", "target_must_be_linux")
    arch = {"x86_64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(platform.machine())
    require(arch, "unsupported_architecture")
    return arch


def verify(source: Source, public_key: Path, version: str, dest: Path,
           arch: str, expected_key_id: str | None = None, *, require_published: bool = False) -> dict:
    require(not os.path.lexists(dest), "destination_exists")
    if source.path is not None and expected_key_id is None:
        require(source.path.resolve() not in public_key.resolve().parents, "independent_trust_required")
    raw = source.small(MANIFEST, MIB)
    sig = source.small(SIGNATURE, 1024)
    with regular_file(public_key) as key:
        pub = key.read(8193)
    require(len(pub) <= 8192, "invalid_rsa_key")
    dest.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".verify-", dir=dest.parent) as tmp:
        work = Path(tmp)
        key_id = assert_signature(raw, sig, pub, work, published=require_published)
        require(expected_key_id is None or expected_key_id == key_id, "unexpected_public_key")
        doc = json_object(raw)
        item = validate(doc, version, arch, key_id)
        require(not require_published or doc["publication"] == "published", "not_published")
        require(not require_published or expected_key_id is not None, "pinned_identity_required")
        if source.base is not None:
            require(doc["artifact_urls"][arch] == source.base + "/" + package_name(arch),
                    "wrong_download_origin")
        require(source.small(CHECKSUMS, 4096) == checksum_list(raw, sig, doc["checksums"]),
                "checksum_file_mismatch")
        blob = work / "bundle.tar.gz"
        with source.open(package_name(arch)) as stream, blob.open("xb") as out:
            copy_checked(stream, out, doc["artifact_sizes"][arch], doc["checksums"][arch])
        payload = work / "package"
        unpack(blob, payload, doc, arch)
        require(not os.path.lexists(dest), "destination_exists")
        payload.rename(dest)
    return {"verified": True, "product_id": "xrayc", "version": version, "architecture": arch,
            "publication": doc["publication"],
            "key_id": key_id, "sha256": doc["checksums"][arch], "entrypoint": "panelctl.py"}


def main() -> None:
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source", required=True)
    cli.add_argument("--public-key", type=Path, required=True)
    cli.add_argument("--key-id", help="正式通道必填的外部固定 SPKI 指纹，格式 sha256:<hex>")
    cli.add_argument("--version", required=True)
    cli.add_argument("--dest", type=Path, required=True)
    cli.add_argument("--arch", choices=ARCHES, help="显式目标架构仅供跨平台预检，实际安装仍须检查 Linux 宿主")
    cli.add_argument("--require-published", action="store_true", help="正式应用商店必须指定，拒绝候选制品")
    args = cli.parse_args()
    try:
        result = verify(Source(args.source), args.public_key, args.version, args.dest,
                        args.arch or target_architecture(), args.key_id, require_published=args.require_published)
        print(json.dumps(result))
    except Reject as exc:
        sys.exit(json.dumps({"verified": False, "error": str(exc)}))
    except (OSError, EOFError, tarfile.TarError, http.client.HTTPException, zlib.error,
            ValueError, KeyError, TypeError, AttributeError,
            subprocess.SubprocessError, RecursionError, IndexError):
        sys.exit('{"verified":false,"error":"invalid_source_or_io_failure"}')


if __name__ == "__main__":
    main()
