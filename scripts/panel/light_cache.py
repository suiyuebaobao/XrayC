"""轻量安装只读复用源。按新清单所需的 OCI 层大小与 SHA-256 逐层校验。

先看指定实例持久化的正式归档，再看显式本地种子。由调用方按本机权限决定
是否只读导出匹配的 Docker 映像。不解出层内文件，不修改历史归档或实例。
"""
from __future__ import annotations

from contextlib import contextmanager, ExitStack
import errno
import hashlib
import io
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile

from verify import DIGEST, MAX_ARCHIVE, MIB, VERSION, Reject, json_object, require

INSTANCE = re.compile(r"[a-z][a-z0-9-]{0,39}")
BLOB = re.compile(r"blobs/sha256/([0-9a-f]{64})")
BASES = {"app": "docker.io/library/debian", "web": "docker.io/library/caddy",
         "postgres": "docker.io/library/postgres"}


@contextmanager
def _directory(path, trusted=False):
    # 每一层都从已打开的父目录继续，拒绝符号链接和 ..，不让路径切换绕过检查。
    path = Path(path)
    require(".." not in path.parts and "\0" not in str(path), "unsafe_cache_path")
    if trusted:
        require(path.is_absolute() and len(path.parts) >= 3, "unsafe_cache_path")
    path = path.absolute()
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    fd = os.open("/", flags)
    try:
        for position, name in enumerate(path.parts[1:], 1):
            child = os.open(name, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            if trusted:
                info = os.fstat(fd)
                sticky_parent = position < len(path.parts) - 1 and info.st_mode & stat.S_ISVTX
                require(info.st_uid in (0, os.geteuid()) and
                        (not info.st_mode & 0o022 or sticky_parent), "unsafe_cache_path")
        yield fd
    finally:
        os.close(fd)


def _regular(directory, name, trusted=False):
    require(name not in ("", ".", "..") and "\0" not in name, "unsafe_cache_path")
    fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory)
    stream = os.fdopen(fd, "rb")
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or (trusted and
            (info.st_uid != os.geteuid() or info.st_mode & 0o077 or info.st_nlink != 1)):
        stream.close()
        raise Reject("unsafe_cache_path")
    return stream


def _metadata(directory, name):
    with _regular(directory, name, trusted=True) as f:
        data = f.read(MIB + 1)
    require(len(data) <= MIB, "invalid_cache_metadata")
    try:
        return json_object(data)
    except (ValueError, RecursionError):
        raise Reject("invalid_cache_metadata") from None


def _version_order(name):
    # 同一日期的正式版优先于 rc，再按候选序号倒序。
    values = name.partition("-rc.")
    return tuple(map(int, values[0].split("."))) + (int(values[2]) if values[2] else 1_000_000,)


def _instance_files(root, instance, scan, candidates):
    require(isinstance(instance, str) and INSTANCE.fullmatch(instance), "invalid_instance")
    base = Path(root) / instance
    try:
        with _directory(base, trusted=True) as directory:
            state = _metadata(directory, "state.json")
            current = state.get("version")
            require(state.get("product_id") == "xrayc" and type(state.get("contract_version")) is int
                    and state.get("contract_version") == 1 and state.get("instance") == instance
                    and state.get("directory") == str(base)
                    and state.get("phase") in ("installed", "prepared", "uninstalled")
                    and re.fullmatch(r"[0-9a-f]{32}", str(state.get("owner", "")))
                    and isinstance(current, str) and VERSION.fullmatch(current)
                    and state.get("architecture") in ("amd64", "arm64"), "foreign_instance")
            try:
                os.stat("transaction.json", dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise Reject("recovery_required")
        with _directory(base / "releases", trusted=True) as releases:
            others = [v for v in os.listdir(releases) if v != current and VERSION.fullmatch(v)]
        for v in [current, *sorted(others, key=_version_order, reverse=True)]:
            with _directory(base / "releases" / v, trusted=True) as folder:
                if candidates is not None and v == current:
                    rel = _metadata(folder, "release.json")
                    require(rel.get("product_id") == "xrayc" and rel.get("version") == v and
                            rel.get("architecture") == state["architecture"], "invalid_cache_metadata")
                    candidates.append(rel.get("images", {}))
                try:
                    f = _regular(folder, "images.tar", trusted=True)
                except FileNotFoundError:
                    continue
                with f:
                    if scan(f, "instance"):
                        break
    except FileNotFoundError:
        raise Reject("instance_cache_missing") from None


def _matching_bytes(f, size, digest, target, offset):
    # 只暂存可能命中的一层。完整验证后回填，防止受损或并发变化的缓存污染目标。
    with tempfile.SpooledTemporaryFile(max_size=2 * MIB) as layer:
        h = hashlib.sha256()
        remaining = size
        while remaining:
            chunk = f.read(min(MIB, remaining))
            if not chunk:
                return False
            h.update(chunk)
            layer.write(chunk)
            remaining -= len(chunk)
        if "sha256:" + h.hexdigest() != digest:
            return False
        layer.seek(0)
        target.seek(offset)
        shutil.copyfileobj(layer, target, MIB)
    return True


def _blobs(f):
    # Docker save 的裸归档按 512 字节对齐。只读普通 blob 文件。跳过不相关层和
    # 扩展头，避免对不可信归档作递归展开、跟随链接或使用大块元数据分配内存。
    size = os.fstat(f.fileno()).st_size
    require(size <= MAX_ARCHIVE, "cache_too_large")
    pos = 0
    while pos + 512 <= size:
        f.seek(pos)
        try:
            member = tarfile.TarInfo.frombuf(f.read(512), "utf-8", "surrogateescape")
        except tarfile.HeaderError:
            break
        pos += 512
        if not 0 <= member.size <= size - pos:
            break
        if member.type in (tarfile.REGTYPE, tarfile.AREGTYPE):
            name = BLOB.fullmatch(member.name)
            if name:
                yield "sha256:" + name[1], member.size
        pos += (member.size + 511) // 512 * 512


def _references(image_sets):
    # 只从本次签名清单或指定实例的当前记录取候选，不遍历 Docker 里其他项目的镜像。
    seen = set()
    for images in image_sets:
        require(isinstance(images, dict), "invalid_cache_metadata")
        for role, base in BASES.items():
            image = images.get(role, {})
            require(isinstance(image, dict), "invalid_cache_metadata")
            ref = image.get("ref", "")
            ids = {i for i in (image.get("id"), image.get("config_digest")) if isinstance(i, str)
                   and DIGEST.fullmatch(i)}
            if (isinstance(ref, str) and ref not in seen and ids and
                    re.fullmatch(r"(?:[a-z0-9][a-z0-9.:/_-]*/)?xrayc/panel-" + role +
                                 ":" + VERSION.pattern + r"-(?:arm64|amd64)", ref)):
                seen.add(ref)
                yield ref, ids
            source = image.get("source_digest")
            if image.get("source_repository") == base and isinstance(source, str) and DIGEST.fullmatch(source):
                ref = base + "@" + source
                if ref not in seen:
                    seen.add(ref)
                    yield ref, {source}


def _docker_files(candidates, scan):
    require(platform.system() == "Linux", "docker_cache_requires_linux")
    with tempfile.TemporaryDirectory() as directory:
        env = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
               "HOME": directory, "DOCKER_CONFIG": directory, "LC_ALL": "C",
               "DOCKER_HOST": "unix:///var/run/docker.sock"}
        def docker(*args, output=subprocess.PIPE):
            return subprocess.run(["docker", "image", *args], stdout=output, cwd="/",
                                  stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
                                  timeout=600 if args[0] == "save" else 30)
        done = set()
        for ref, ids in _references(candidates):
            result = docker("inspect", "--format", "{{.Id}}", ref)
            ident = result.stdout.decode("ascii", "ignore").strip()
            if result.returncode or ident not in ids or ident in done:
                continue
            # 导出不可变 ID。inspect 到 save 之间重打标签也不会导出其他业务内容。
            done.add(ident)
            with tempfile.TemporaryFile(dir=directory) as f:
                require(not docker("save", ident, output=f).returncode, "docker_cache_export_failed")
                if scan(f, "docker"):
                    return


def reuse(target, layers, *, root=Path("/var/lib/xrayc-panels"), instance=None,
          seeds=(), docker_cache=False, images=None, progress=None):
    """返回通过摘要验证的层及其来源。调用者仅需下载未命中的层。"""
    pending = {}
    for row in layers:
        key = row["digest"]
        require(isinstance(key, str) and DIGEST.fullmatch(key) and key not in pending
                and type(row["size"]) is int and 0 < row["size"] <= MAX_ARCHIVE
                and type(row["tar_offset"]) is int and 0 <= row["tar_offset"] <= MAX_ARCHIVE - row["size"],
                "invalid_cache_layer")
        pending[key] = row
    hits, scanned = {}, set()
    try:
        destination = os.fstat(target.fileno())
    except (AttributeError, io.UnsupportedOperation):
        destination = None

    def scan(f, kind):
        info = os.fstat(f.fileno())
        require(destination is None or not os.path.samestat(info, destination), "cache_is_destination")
        identity = (info.st_dev, info.st_ino)
        if kind != "docker":
            # Docker 的匿名临时文件关闭后可能立即复用上一份导出的 inode。
            if identity in scanned:
                return not pending
            scanned.add(identity)
        for digest, size in _blobs(f):
            row = pending.get(digest)
            if row and row["size"] == size and _matching_bytes(f, size, digest, target, row["tar_offset"]):
                hits[digest] = kind
                del pending[digest]
                if progress:
                    progress(digest, kind, size)
                if not pending:
                    return True
        return not pending

    try:
        with ExitStack() as stack:
            files = []
            for seed in ((seeds,) if isinstance(seeds, (str, os.PathLike)) else seeds):
                p = Path(seed)
                directory = stack.enter_context(_directory(p.parent))
                files.append(stack.enter_context(_regular(directory, p.name)))
            candidates = [] if docker_cache else None
            if instance is not None:
                _instance_files(root, instance, scan, candidates)
            for f in files:
                if not pending or scan(f, "seed"):
                    break
            if pending and docker_cache:
                _docker_files([*(candidates or []), images or {}], scan)
    except subprocess.SubprocessError:
        raise Reject("docker_cache_export_failed") from None
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.EISDIR, errno.EACCES, errno.EPERM):
            raise Reject("unsafe_cache_path") from None
        if exc.errno in (errno.ENOSPC, errno.EDQUOT):
            raise Reject("cache_space_exhausted") from None
        raise Reject("cache_io_failure") from None
    return hits
