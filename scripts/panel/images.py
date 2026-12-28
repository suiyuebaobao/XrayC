"""检查 Linux 构建机导出的 docker save 归档和对应版本描述，不运行 Docker。
接收 app / web / postgres 三个固定版本映像，核对平台、标签、配置摘要和实际内容。
支持 Docker 传统归档和带 OCI 描述符的新版导出格式，不把本地映像 ID 称作远端发布摘要。
"""
from __future__ import annotations

import hashlib
from pathlib import Path, PurePosixPath
import re
import tarfile

from verify import DIGEST, MIB, ROLES, json_object, regular_file, require

REPO = re.compile(r"(?:(?:[a-z0-9.-]+)(?::[0-9]+)?/)?[a-z0-9][a-z0-9_./-]*")
VERSION_FIELD = re.compile(r"[0-9][a-zA-Z0-9._-]{0,99}")
SENSITIVE = re.compile(r"(^|_)(PASSWORD|PASSWD|TOKEN|SECRET|PRIVATE_KEY|DATABASE_URL|API_KEY)($|_)", re.I)


def digest_of(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def image_specs(source: Path, arch: str, version: str) -> dict:
    with regular_file(source / "images.json") as stream:
        raw = stream.read(MIB + 1)
    require(len(raw) <= MIB, "image_metadata_too_large")
    specs = json_object(raw)
    require(set(specs) == set(ROLES), "missing_panel_images")
    for role, row in specs.items():
        require(type(row) is dict and set(row) <= {"ref", "id", "version", "source_digest",
                                                   "source_repository", "registry_digest"},
                "unknown_image_metadata")
        ref = row["ref"]
        repository, _, tag = ref.rpartition(":")
        require(REPO.fullmatch(repository) and ".." not in repository and "//" not in repository
                and tag == f"{version}-{arch}", "image_tag_mismatch")
        require(DIGEST.fullmatch(row["id"]), "invalid_image_id")
        row["repository"] = repository
        row.setdefault("registry_digest", None)
        row.setdefault("source_digest", None)
        for key in ("registry_digest", "source_digest"):
            require(row[key] is None or DIGEST.fullmatch(row[key]), "invalid_digest")
        if "source_repository" in row:
            require(REPO.fullmatch(row["source_repository"]), "invalid_source_repository")
        value = row["version"]
        require(VERSION_FIELD.fullmatch(value) and (
            (role == "app" and value == version) or
            (role == "web" and value.startswith("2.")) or
            (role == "postgres" and value.startswith("16."))), "incompatible_dependency_version")
    require(len({i["ref"] for i in specs.values()}) == len(ROLES), "duplicate_image_ref")
    return specs


def archive_name(name: str) -> str:
    return name.removeprefix("docker.io/")


def oci_images(archive, files: dict) -> dict:
    """新版 Docker 可能把本地 ID 指向顶层 manifest 或 index，按归档内描述符链核对。"""
    if "index.json" not in files:
        return {}
    result = {}

    def visit(desc, chain: tuple, ref: str) -> None:
        digest = desc["digest"]
        require(len(chain) < 4 and DIGEST.fullmatch(digest) and digest not in chain, "invalid_oci_index")
        name = "blobs/sha256/" + digest[7:]
        data = small(archive, files.get(name))
        require(digest_of(data) == digest and desc.get("size", len(data)) == len(data), "oci_descriptor_mismatch")
        node = json_object(data)
        if "config" in node:
            config = node["config"]["digest"]
            require(DIGEST.fullmatch(config), "invalid_oci_config")
            key = (ref, config)
            require(key not in result, "duplicate_oci_config")
            result[key] = ((*chain, digest), node)
            for layer in node["layers"]:
                layer_digest = layer["digest"]
                blob = files.get("blobs/sha256/" + layer_digest[7:])
                require(DIGEST.fullmatch(layer_digest) and blob and layer.get("size", blob.size) == blob.size,
                        "missing_oci_layer")
        else:
            for child in node["manifests"]:
                visit(child, (*chain, digest), ref)

    index = json_object(small(archive, files["index.json"]))
    for item in index["manifests"]:
        tags = item.get("annotations", {})
        ref = tags.get("io.containerd.image.name") or tags.get("org.opencontainers.image.ref.name") or ""
        visit(item, (), archive_name(ref))
    return result


def small(archive, item) -> bytes:
    require(item and item.isfile() and item.size < 4 * MIB, "invalid_image_metadata_member")
    return archive.extractfile(item).read()


def check_published_layers(archive, files, manifest, entry, checked):
    """正式映像按原始 OCI 描述符逐层验证。拒绝同名篡改、调整次序和元数据替换。"""
    config = manifest["config"]
    require(entry["Config"] == "blobs/sha256/" + config["digest"][7:]
            and files[entry["Config"]].size == config["size"], "oci_config_mismatch")
    names = ["blobs/sha256/" + layer["digest"][7:] for layer in manifest["layers"]]
    require(names == entry["Layers"], "oci_layers_mismatch")
    for name, layer in zip(names, manifest["layers"]):
        require(files[name].size == layer["size"], "oci_layer_size_mismatch")
        if name in checked:
            continue
        h = hashlib.sha256()
        with archive.extractfile(files[name]) as stream:
            for block in iter(lambda: stream.read(MIB), b""):
                h.update(block)
        require("sha256:" + h.hexdigest() == layer["digest"], "oci_layer_digest_mismatch")
        checked.add(name)


def inspect_images(stream, specs: dict, arch: str) -> None:
    import json
    by_tag = {archive_name(i["ref"]): i for i in specs.values()}
    with tarfile.open(fileobj=stream, mode="r:") as archive:
        files = {}
        for entry in archive:
            parts = PurePosixPath(entry.name)
            require(not parts.is_absolute() and ".." not in parts.parts and not entry.issparse()
                    and (entry.isfile() or entry.isdir()), "unsafe_image_member")
            if entry.isfile():
                require(entry.name not in files, "duplicate_image_member")
                files[entry.name] = entry
        manifest = json.loads(small(archive, files.get("manifest.json")))
        require(type(manifest) is list and len(manifest) == len(ROLES), "unexpected_docker_manifest")
        oci = oci_images(archive, files)
        seen, checked = set(), set()
        for entry in manifest:
            tags = entry["RepoTags"]
            require(type(tags) is list and len(tags) == 1, "unexpected_image_tags")
            tag = archive_name(tags[0])
            require(tag in by_tag and tag not in seen, "image_tag_mismatch")
            seen.add(tag)
            image = by_tag[tag]
            raw = small(archive, files.get(entry["Config"]))
            digest = digest_of(raw)
            descriptors, node = oci.get((tag, digest), ((), None))
            require(image["id"] == digest or image["id"] in descriptors, "docker_image_id_mismatch")
            if image["registry_digest"] is not None:
                require(image["registry_digest"] in descriptors, "unconfirmed_registry_digest")
                check_published_layers(archive, files, node, entry, checked)
            require(not oci or descriptors, "oci_image_reference_mismatch")
            image["config_digest"] = digest
            config = json_object(raw)
            require(config["os"] == "linux" and config["architecture"] == arch, "image_platform_mismatch")
            require(entry["Layers"] and len(entry["Layers"]) == len(config["rootfs"]["diff_ids"])
                    and all(name in files and files[name].size for name in entry["Layers"]),
                    "missing_image_layer")
            for pair in config["config"].get("Env") or []:
                key, _, value = pair.partition("=")
                require(not (value and SENSITIVE.search(key)), "image_contains_secret_environment")
    stream.seek(0)
