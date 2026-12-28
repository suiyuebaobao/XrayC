"""为完整离线包生成签名层索引。普通解压器仍读取一个连续的 gzip 成员。
签名清单保留除层内容外的原始 tar 字节，并精确指向可独立解压的区段。
只处理已由打包器校验的 Docker save 归档，不读取 Docker 配置或访问网络。
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import json
from pathlib import Path
import re
import tarfile
import zlib

from images import small
from verify import MAX_ARCHIVE, MIB, require


MAX_SKELETON = 4 * MIB
MAX_LAYERS = 1024
BLOB = re.compile(r"blobs/sha256/[0-9a-f]{64}")


def image_layers(stream, *, required: bool) -> list[dict]:
    """从三个映像的层引用取并集，按归档偏移排序。同一层只安排一次。"""
    with tarfile.open(fileobj=stream, mode="r:") as images:
        entries = json.loads(small(images, images.getmember("manifest.json")))
        names = {name for row in entries for name in row["Layers"]}
        if ("index.json" not in images.getnames() or not names or
                not all(BLOB.fullmatch(name) for name in names)):
            # 传统的 Docker save 没有可复用的 OCI 摘要，只能输出原有完整包。
            require(not required, "light_oci_required")
            return []
        require(len(names) <= MAX_LAYERS, "too_many_light_layers")
        members = sorted((images.getmember(name) for name in names), key=lambda m: m.offset_data)
        layers = []
        for member in members:
            require(member.isfile() and not member.issparse() and member.size > 0, "invalid_light_layer")
            layers.append({"digest": "sha256:" + member.name.rsplit("/", 1)[1],
                           "size": member.size, "tar_offset": member.offset_data})
        return layers


def compress_bundle(bundle, destination: Path, layers: list[dict], images_start: int) -> dict | None:
    """输入为未压缩的外层 tar 和其中 images.tar 的实际数据起点。偏移均为字节。"""
    end = bundle.tell()
    require(0 < end <= MAX_ARCHIVE, "bundle_too_large")
    if layers:
        require(0 < end - sum(r["size"] for r in layers) <= MAX_SKELETON, "light_skeleton_too_large")
    bundle.seek(0)
    skeleton = bytearray()
    indexed = []
    with destination.open("xb") as raw, gzip.GzipFile(
            filename="", mode="wb", compresslevel=1, fileobj=raw, mtime=0) as gzip_out:

        def emit(count, layer=False):
            # 内存使用限于小型骨架和一个传输块。只核对实际写入层中的字节。
            check = hashlib.sha256() if layer else None
            require(count >= 0, "invalid_light_offset")
            while count:
                block = bundle.read(min(count, MIB))
                require(block, "truncated_bundle")
                if check is not None:
                    check.update(block)
                elif layers:
                    require(len(skeleton) + len(block) <= MAX_SKELETON, "light_skeleton_too_large")
                    skeleton.extend(block)
                gzip_out.write(block)
                count -= len(block)
            return "sha256:" + check.hexdigest() if check is not None else None

        for layer in layers:
            position = images_start + layer["tar_offset"]
            require(position + layer["size"] <= end, "invalid_light_offset")
            emit(position - bundle.tell())
            # 清空前一段的滑动字典并对齐到下一字节。区段自身包含末尾 FULL_FLUSH，
            # 在独立 raw DEFLATE 解码器中追加空的结束块即可核验完整流。
            gzip_out.flush(zlib.Z_FULL_FLUSH)
            offset = raw.tell()
            digest = emit(layer["size"], layer=True)
            require(digest == layer["digest"], "light_layer_digest_mismatch")
            gzip_out.flush(zlib.Z_FULL_FLUSH)
            indexed.append({**layer, "tar_offset": position, "offset": offset,
                            "length": raw.tell() - offset})
        emit(end - bundle.tell())
    if not layers:
        return None
    return {"format": "oci-ranges-v1", "tar_size": end, "layers": indexed,
            "skeleton": base64.b64encode(zlib.compress(skeleton, 9)).decode("ascii")}
