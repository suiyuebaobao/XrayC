"""面板按层下载。只读取已验签的版本、架构、偏移与摘要，拒绝整包回落。
完整离线包继续使用 verify.py。此模块不执行包内程序，不写实例目录。
"""
from __future__ import annotations

import base64
import hashlib
import http.client
import os
from pathlib import Path
import ssl
import tarfile
from urllib.parse import urlsplit
import zlib

from verify import (CHECKSUMS, DIGEST, MANIFEST, MAX_ARCHIVE, MIB, PACKAGE_FILES, SIGNATURE,
                    Reject, assert_signature, checksum_list, copy_checked, json_object,
                    package_name, require, validate)

MAX_SKELETON = 4 * MIB
FORMAT = "oci-ranges-v1"


def manifest(source, version, arch, pub, key_id, work):
    """固定签署身份和版本。即使清单缺少增量索引也不能跳过正式验签。"""
    raw = source.small(MANIFEST, MIB)
    signature = source.small(SIGNATURE, 1024)
    actual = assert_signature(raw, signature, pub, work, published=True)
    require(actual == key_id, "unexpected_public_key")
    doc = json_object(raw)
    validate(doc, version, arch, actual)
    require(doc["publication"] == "published", "not_published")
    if source.base:
        require(doc["artifact_urls"][arch] == source.base + "/" + package_name(arch),
                "wrong_download_origin")
    sums = source.small(CHECKSUMS, 4096)
    require(sums == checksum_list(raw, signature, doc["checksums"]), "checksum_file_mismatch")
    return doc, len(raw) + len(signature) + len(sums)


def decode_index(doc, arch):
    idx = doc.get("light", {}).get(arch)
    require(isinstance(idx, dict) and idx.get("format") == FORMAT, "light_index_unavailable")
    total = idx["tar_size"]
    layers = idx["layers"]
    require(type(total) is int and 0 < total <= MAX_ARCHIVE and total % tarfile.BLOCKSIZE == 0
            and isinstance(layers, list) and 0 < len(layers) <= 1024, "invalid_light_index")
    seen, last, last_file, size = set(), 0, 10, 0
    for layer in layers:
        digest = layer["digest"]
        require(DIGEST.fullmatch(digest) and digest not in seen, "invalid_layer_digest")
        seen.add(digest)
        start, length, pos, raw = (layer[k] for k in ("offset", "length", "tar_offset", "size"))
        require(all(type(x) is int and x > 0 for x in (start, length, pos, raw))
                and start >= last_file and start + length <= doc["artifact_sizes"][arch] - 8
                and pos % tarfile.BLOCKSIZE == 0 and pos >= last and pos + raw <= total,
                "invalid_layer_extent")
        last, last_file = pos + raw, start + length
        size += raw
    require(0 < total - size <= MAX_SKELETON, "invalid_skeleton_size")
    z = zlib.decompressobj()
    skeleton = z.decompress(base64.b64decode(idx["skeleton"], validate=True), total - size + 1)
    require(len(skeleton) == total - size and z.eof and not z.unused_data and not z.unconsumed_tail,
            "invalid_skeleton")
    return layers, total, skeleton


def seed_archive(target, layers, total, skeleton, doc, arch):
    """先定位唯一 images.tar，确保任何取回的层都无法改写脚本和发布元数据。"""
    target.truncate(total)
    offset = position = 0
    for layer in layers:
        amount = layer["tar_offset"] - position
        target.seek(position)
        target.write(skeleton[offset:offset + amount])
        offset += amount
        position = layer["tar_offset"] + layer["size"]
    target.seek(position)
    target.write(skeleton[offset:])
    target.seek(0)
    with tarfile.open(fileobj=target, mode="r:") as tar:
        seen = set()
        for entry in tar:
            require(entry.name in PACKAGE_FILES and entry.name not in seen
                    and entry.type == tarfile.REGTYPE and not entry.issparse(), "unsafe_archive_member")
            seen.add(entry.name)
            if entry.name == "images.tar":
                require(entry.size == doc["artifacts"][arch]["images_tar_bytes"]
                        and entry.offset_data <= layers[0]["tar_offset"]
                        and layers[-1]["tar_offset"] + layers[-1]["size"] <= entry.offset_data + entry.size,
                        "layer_outside_images")
            else:
                require(0 <= entry.size <= MIB, "oversized_launcher")
        require(seen == PACKAGE_FILES, "incomplete_archive")
        info = json_object(tar.extractfile("release.json").read())
        require(info["architecture"] == arch and info["images"] == doc["images"][arch]
                and info["images_tar_sha256"] == doc["artifacts"][arch]["images_tar_sha256"]
                and all(info[k] == doc[k] for k in ("product_id", "contract_version", "version",
                                                    "release_date", "database_version", "migration_version")),
                "release_mismatch")


def materialize(target, payload, doc, arch):
    """从私有暂存文件发布到全新目录。images.tar 全量读回通过后才能调用运维入口。"""
    target.seek(0)
    payload.mkdir(mode=0o700)
    (payload / "lib").mkdir(mode=0o700)
    with tarfile.open(fileobj=target, mode="r:") as tar:
        for entry in tar:
            require(entry.name in PACKAGE_FILES and entry.type == tarfile.REGTYPE,
                    "unsafe_archive_member")
            dest = payload / entry.name
            with tar.extractfile(entry) as src, dest.open("xb") as out:
                os.fchmod(out.fileno(), 0o600)
                if entry.name == "images.tar":
                    copy_checked(src, out, entry.size, doc["artifacts"][arch]["images_tar_sha256"])
                else:
                    data = src.read(MIB + 1)
                    require(len(data) == entry.size and len(data) <= MIB, "invalid_launcher")
                    out.write(data)
    (payload / "panelctl.py").chmod(0o700)


class Ranges:
    """只允许源站精确的 206 和 Content-Range。复用连接，不跟随重定向。"""

    def __init__(self, url, total):
        u = urlsplit(url)
        self.connection = http.client.HTTPSConnection(u.hostname, u.port, timeout=100,
                                                       context=ssl.create_default_context())
        self.path = u.path
        self.total = total
        self.received = 0

    def close(self):
        self.connection.close()

    def read_layer(self, layer, target):
        start, size = layer["offset"], layer["length"]
        end = start + size - 1
        self.connection.request("GET", self.path, headers={
            "Range": f"bytes={start}-{end}", "Accept-Encoding": "identity",
        })
        with self.connection.getresponse() as r:
            require(r.status == 206, "range_request_rejected")
            require(r.getheader("Content-Range") == f"bytes {start}-{end}/{self.total}"
                    and r.getheader("Content-Encoding", "identity").lower() == "identity"
                    and r.getheader("Content-Length", str(size)) == str(size)
                    and not r.getheader("Location"), "invalid_range_response")
            target.seek(layer["tar_offset"])
            remaining, written = size, 0
            decomp = zlib.decompressobj(-15)
            check = hashlib.sha256()
            while True:
                if remaining:
                    block = r.read(min(remaining, MIB))
                    require(block, "incomplete_range")
                    self.received += len(block)
                    remaining -= len(block)
                    last = False
                else:
                    # 每个签名段以 FULL_FLUSH 结束；独立解码需要一个空的结束块。
                    require(not r.read(1), "oversized_range")
                    block, last = b"\x03\x00", True
                while block:
                    data = decomp.decompress(block, min(MIB, layer["size"] - written + 1))
                    require(written + len(data) <= layer["size"] and not decomp.unused_data,
                            "invalid_layer_stream")
                    written += len(data)
                    check.update(data)
                    target.write(data)
                    block = decomp.unconsumed_tail
                if last:
                    break
            require(written == layer["size"] and decomp.eof
                    and "sha256:" + check.hexdigest() == layer["digest"], "layer_digest_mismatch")
