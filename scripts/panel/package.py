#!/usr/bin/env python3
"""从已导出的 Linux 映像生成 XrayC 面板离线包和可核验的版本清单。
不执行 Docker，不访问网络，不向远端发布；签名私钥和受信公钥都不进入包。
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
import zlib

import build_light

from images import image_specs, inspect_images
from light_pack import compress_bundle, image_layers
from verify import (
    ALGORITHM, ARCHES, CANDIDATE_KEY_ID, CHECKSUMS, LAUNCHERS, MANIFEST, MAX_ARCHIVE, MIB,
    SIGNATURE, VERSION, Reject, assert_signature, checksum_list, https_base,
    package_name, public_id, regular_file, require, ssl_tool, validate,
)

ROOT = Path(__file__).resolve().parents[2]
GIB = 1024 * MIB
LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
PUBLIC_URL = rf"^https://(?:{LABEL}\.)+[a-z][a-z0-9-]{{0,61}}[a-z0-9]$"


def canonical(obj) -> bytes:
    return (json.dumps(obj, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()


def contract(version: str, date: str, key_id: str) -> dict:
    migrations = [p.name.split("_")[0] for p in (ROOT / "migrations").glob("[0-9]*_*.sql")]
    require(migrations and all(v.isdecimal() for v in migrations), "invalid_migrations")
    return {
        "product_id": "xrayc", "contract_version": 1, "version": version,
        "release_date": date, "publication": "candidate",
        "signature": {"algorithm": ALGORITHM, "file": SIGNATURE, "key_id": key_id},
        "supported_architectures": [], "supported_platforms": [],
        "images": {}, "image_digests": {}, "artifacts": {}, "artifact_urls": {},
        "artifact_sizes": {}, "checksums": {}, "digest_kind": "docker-image-id",
        "required_services": ["postgres", "api", "worker", "web"],
        "service_images": {"postgres": "postgres", "api": "app", "worker": "app", "web": "web"},
        "required_ports": {
            "host": [{"address": "127.0.0.1", "port": "auto", "service": "web", "protocol": "tcp"}],
            "internal": {"web": 8080, "api": 3000, "postgres": 5432},
        },
        "persistent_directories": ["data/postgres", "data/caddy-data", "data/caddy-config",
                                   "data/backup-ssh", "data/secrets", "backups", "snapshots",
                                   "releases", "logs", "handoff"],
        "persistent_files": ["state.json", "snapshot.key"], "instance_root": "/var/lib/xrayc-panels",
        "pending_transaction": "transaction.json",
        "minimum_memory": GIB, "minimum_disk": 4 * GIB, "resource_unit": "bytes",
        "disk_reserve": "additional space for backup, upgrade and two copies of existing data",
        "dependencies": {"docker_engine_min": "28.0", "docker_compose_min": "2.20", "docker_init": True,
                         "python_min": "3.10", "tools": ["openssl", "GNU tar"], "user": "root"},
        "environment_schema": {
            "type": "object", "required": ["instance"], "additionalProperties": False,
            "properties": {
                "instance": {"type": "string", "pattern": "^[a-z][a-z0-9-]{0,39}$"},
                "port": {"type": "integer", "minimum": 1024, "maximum": 65535},
                "public_url": {"type": "string", "format": "uri", "pattern": PUBLIC_URL, "maxLength": 261},
            },
        },
        "health_checks": {"postgres": ["SELECT 1", "migration_version", "active_admin"],
                          "api": ["GET /health"], "worker": ["current_boot_database_heartbeat"],
                          "web": ["GET /", "GET /health", "GET /release.json release_id == version"]},
        "database_version": "16", "migration_version": str(max(map(int, migrations))),
        "upgrade_policy": {"action": "upgrade", "backup_required": True, "database_major": 16,
                           "health_required": True},
        "rollback_policy": {"restore_database_snapshot": True, "image_only_downgrade": False,
                            "requires": ["previous_release", "matching_snapshot", "instance_secrets"]},
        "entrypoint": "panelctl.py", "bootstrap": {"action": "claim", "one_time": True},
        "operations": {
            "actions": ["install", "discover", "start", "stop", "restart", "version", "status",
                        "logs", "backup", "restore", "upgrade", "uninstall", "claim", "recover"],
            "instance_optional_for": ["discover"],
            "required_options": {"claim": ["--output"], "restore": ["--backup"]},
            "uninstall_preserves_data": True,
            "ready": {"ok": True, "state": "running", "healthy": True},
        },
    }


class HashReader:
    """打包 images.tar 时顺便计算已装入的字节摘要。"""

    def __init__(self, handle):
        self.source = handle
        self.digest = hashlib.sha256()

    def read(self, amount):
        data = self.source.read(amount)
        self.digest.update(data)
        return data


def add_file(archive, name, size, stream, timestamp):
    entry = tarfile.TarInfo(name)
    entry.mode = 0o700 if name == "panelctl.py" else 0o600
    entry.mtime = timestamp
    entry.size = size
    archive.addfile(entry, stream)


def add_bytes(archive, name, data, timestamp):
    require(len(data) <= MIB, "invalid_launcher_size")
    add_file(archive, name, len(data), io.BytesIO(data), timestamp)


def write_bundle(source: Path, folder: Path, arch: str, meta: dict,
                 launchers: dict, base_url: str | None, *, published: bool = False, light: bool = False) -> None:
    version = meta["version"]
    images = image_specs(source, arch, version)
    if published:
        require(all(row["registry_digest"] for row in images.values()), "incomplete_published_release")
    destination = folder / package_name(arch)
    date = datetime.date.fromisoformat(meta["release_date"])
    timestamp = (date - datetime.date(1970, 1, 1)).days * 86400
    release = {k: meta[k] for k in ("product_id", "contract_version", "version", "release_date",
                                    "database_version", "migration_version")}
    with regular_file(source / "images.tar") as stream:
        before = os.fstat(stream.fileno())
        require(0 < before.st_size <= MAX_ARCHIVE, "invalid_images_tar_size")
        inspect_images(stream, images, arch)
        if published or any(row["registry_digest"] is not None for row in images.values()):
            # 只离线核对构建机从真实仓库取回的证据；签名机不接触推送凭据。
            from registry import validate_evidence
            validate_evidence(source, images, arch, version)
        layers = image_layers(stream, required=light or published)
        stream.seek(0)
        reader = HashReader(stream)
        # 临时文件只存在于私有构建目录，一次只写一个架构。直接使用 tarfile 的真实
        # 偏移，避免大文件的 PAX 头及尾部补齐导致 Range 指错位置。
        with tempfile.TemporaryFile(dir=folder) as uncompressed:
            with tarfile.open(fileobj=uncompressed, mode="w:", copybufsize=MIB) as bundle:
                for name, data in launchers.items():
                    add_bytes(bundle, name, data, timestamp)
                add_file(bundle, "images.tar", before.st_size, reader, timestamp)
                images_start = bundle.offset - before.st_size - (-before.st_size % tarfile.BLOCKSIZE)
                after = os.fstat(stream.fileno())
                require((before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns),
                        "image_changed_during_packaging")
                release.update(architecture=arch, images=images, images_tar_sha256=reader.digest.hexdigest())
                add_bytes(bundle, "release.json", canonical(release), timestamp)
            index = compress_bundle(uncompressed, destination, layers, images_start)
            if index is not None:
                meta.setdefault("light", {})[arch] = index
    digest = hashlib.sha256()
    with destination.open("rb") as raw:
        for chunk in iter(lambda: raw.read(MIB), b""):
            digest.update(chunk)
    meta["supported_architectures"].append(arch)
    meta["supported_platforms"].append("linux/" + arch)
    meta["images"][arch] = images
    meta["image_digests"][arch] = {role: obj["id"] for role, obj in images.items()}
    meta["checksums"][arch] = digest.hexdigest()
    meta["artifact_sizes"][arch] = destination.stat().st_size
    meta["artifact_urls"][arch] = base_url + "/" + destination.name if base_url else None
    meta["artifacts"][arch] = {"filename": destination.name, "images_tar_bytes": before.st_size,
                               "images_tar_sha256": release["images_tar_sha256"]}


def launcher_files(root: Path) -> dict:
    # 使用固定清单读取受版本控制的部署程序，避免按目录递归收录运行时私有文件。
    result = {}
    for name in LAUNCHERS:
        path = root / name
        require(root.resolve() in path.resolve().parents, "launcher_outside_release_tree")
        with regular_file(path) as source:
            data = source.read(MIB + 1)
        require(b"\0" not in data and len(data) <= MIB, "unexpected_launcher_data")
        require(not re.search(rb"-----BEGIN (?:[A-Z ]+)?PRIVATE KEY-----|://[^\s/:]+:[^\s/@]+@", data),
                "launcher_may_contain_credentials")
        if name.endswith(".py"):
            try:
                compile(data, name, "exec")
            except SyntaxError:
                raise Reject("launcher_syntax_error") from None
        result[name] = data
    return result


def build(source: Path, output: Path, version: str, signing_key: Path,
          date: str, base_url: str | None, *, launchers: Path = ROOT / "deploy/panel",
          published: bool = False, light: bool = False, bootstrap_version: str | None = None) -> dict:
    require(VERSION.fullmatch(version) and len(version) < 100, "invalid_version")
    require(not os.path.lexists(output), "output_already_exists")
    require(datetime.date.fromisoformat(date).isoformat() == date, "invalid_date")
    key = signing_key.lstat()
    require(stat.S_ISREG(key.st_mode) and key.st_uid == os.geteuid()
            and key.st_nlink == 1 and not (key.st_mode & 0o077), "unsafe_private_key_permissions")
    require(not signing_key.resolve().is_relative_to((ROOT / "deploy/artifacts").resolve())
            and not signing_key.resolve().is_relative_to(source.resolve()),
            "unsafe_private_key_location")
    arches = [a for a in ARCHES if (source / a).is_dir()]
    require(arches, "missing_architecture")
    if base_url:
        base_url = https_base(base_url)
    if published:
        require(base_url and "-" not in version and tuple(arches) == ARCHES,
                "incomplete_published_release")
        require(base_url.endswith("/" + version), "invalid_artifact_url")
    scripts = launcher_files(launchers)
    public = ssl_tool("pkey", "-in", str(signing_key), "-pubout", error="signing_key_unavailable")
    key_id = public_id(public, published=published)
    require(not published or key_id != CANDIDATE_KEY_ID, "candidate_signer_not_allowed")
    meta = contract(version, date, key_id)
    output.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".pack-") as tmp:
        staged = Path(tmp) / "output"
        staged.mkdir(mode=0o700)
        if bootstrap_version is not None:
            require(VERSION.fullmatch(bootstrap_version) and "-" not in bootstrap_version,
                    "invalid_bootstrap_version")
            size, digest = build_light.deliver(staged / "xrayc-panel-light.pyz")
            meta["light_bootstrap"] = {"version": bootstrap_version, "size": size, "sha256": digest}
            light = True
        for arch in arches:
            write_bundle(source / arch, staged, arch, meta, scripts, base_url, published=published, light=light)
        if published:
            meta["publication"] = "published"
        for arch in arches:
            validate(meta, version, arch, key_id)
        raw = canonical(meta)
        require(len(raw) <= MIB, "manifest_too_large")
        signature = ssl_tool("dgst", "-sha256", "-sign", str(signing_key), data=raw,
                             error="manifest_signing_failed")
        assert_signature(raw, signature, public, Path(tmp), published=published)
        (staged / MANIFEST).write_bytes(raw)
        (staged / SIGNATURE).write_bytes(signature)
        (staged / CHECKSUMS).write_bytes(checksum_list(raw, signature, meta["checksums"]))
        require(not os.path.lexists(output), "output_already_exists")
        staged.rename(output)
    return {"product_id": "xrayc", "version": version, "architectures": arches,
            "key_id": key_id, "publication": meta["publication"], "manifest": MANIFEST}


def main() -> None:
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--input", type=Path, required=True, help="包含 amd64 或 arm64 子目录，每个提供 images.json、images.tar")
    cli.add_argument("--output", type=Path, required=True, help="新建的独立交付目录")
    cli.add_argument("--version", required=True)
    cli.add_argument("--signing-key", type=Path, required=True)
    cli.add_argument("--date", default=datetime.datetime.now(datetime.timezone.utc).date().isoformat())
    cli.add_argument("--base-url", help="授权的实际 HTTPS 分发目录，默认只声明离线文件")
    cli.add_argument("--light", action="store_true", help="要求输入的所有架构均可生成分层下载索引")
    cli.add_argument("--bootstrap-version", help="随包发布受信引导程序和摘要，在清单中一同签名")
    cli.add_argument("--published", action="store_true", help="仅用于已有发布凭据及双架构远程摘要的正式版本")
    args = cli.parse_args()
    try:
        result = build(args.input, args.output, args.version, args.signing_key, args.date, args.base_url,
                       published=args.published, light=args.light, bootstrap_version=args.bootstrap_version)
        print(json.dumps(result))
    except Reject as exc:
        sys.exit(json.dumps({"packaged": False, "error": str(exc)}))
    except (OSError, EOFError, tarfile.TarError, ValueError, KeyError, TypeError,
            subprocess.SubprocessError, AttributeError, IndexError, RecursionError, zlib.error):
        sys.exit('{"packaged":false,"error":"invalid_build_input_or_io_failure"}')


if __name__ == "__main__":
    main()
