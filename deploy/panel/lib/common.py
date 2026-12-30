"""面板安装合同的公共校验、原子记录和私有凭据交接。
只处理本地文件，不执行 Docker 操作。错误码中不得拼接配置或进程输出。
"""
import contextlib
import base64
import fcntl
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import socket
import stat
import tempfile
import time
from pathlib import Path

LAUNCHERS = ("panelctl.py", "compose.yaml", "lib/__init__.py", "lib/common.py",
             "lib/runtime.py", "lib/snapshots.py", "lib/lifecycle.py")
INSTANCE = re.compile(r"[a-z][a-z0-9-]{0,39}")
VERSION = re.compile(r"([0-9]{1,8})\.([0-9]{1,3})\.([0-9]{1,3})(?:-rc\.([0-9]{1,6}))?")
DIGEST = re.compile(r"[0-9a-f]{64}")
LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
PUBLIC = re.compile(rf"https://(?:{LABEL}\.)+[a-z][a-z0-9-]{{0,61}}[a-z0-9]")
# 只允许已签发的定版标签。registry 可带数字端口，不支持动态标签。
REF = re.compile(r"(?:[a-z0-9.-]+:[0-9]+/)?[a-z0-9][a-z0-9_./-]*:[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}")


class Failure(Exception):
    def __init__(self, code, **fields):
        super().__init__(code)
        self.code = code
        self.fields = fields


def require(condition, code):
    if not condition:
        raise Failure(code)


def version_key(value):
    m = VERSION.fullmatch(value)
    require(m, "invalid_version")
    return tuple(int(x) if x else 1000000 for x in m.groups())


def arch():
    known = {"x86_64": "amd64", "aarch64": "arm64"}
    require(platform.machine() in known, "unsupported_architecture")
    return known[platform.machine()]


def public_url(value):
    if value is not None:
        require(len(value) <= 261 and PUBLIC.fullmatch(value), "invalid_public_url")
    return value


def choose_port(port=None):
    require(port is None or 1024 <= port <= 65535, "invalid_port")
    try:
        with socket.socket() as sock:
            # Docker 刚停止后，已结束的连接仍可处于 TIME_WAIT。
            # 允许复用这一状态，同时以实际 listen 检查冲突，绝不启用 SO_REUSEPORT。
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", port or 0))
            sock.listen(1)
            return sock.getsockname()[1]
    except OSError:
        raise Failure("port_unavailable") from None


def fsync(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic(path, raw, *, replace=True):
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".writing-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        if replace:
            os.replace(name, path)
        else:
            os.link(name, path)  # 禁止覆盖，交接凭据时也不跟随符号链接。
        fsync(path.parent)
    finally:
        Path(name).unlink(missing_ok=True)


def save(path, obj, *, replace=True):
    atomic(path, (json.dumps(obj, sort_keys=True) + "\n").encode(), replace=replace)


def read(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 1048576, "metadata_invalid")
    obj = json.loads(path.read_bytes())
    require(isinstance(obj, dict), "metadata_invalid")
    return obj


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def trusted_dir(path):
    st = path.lstat()
    require(stat.S_ISDIR(st.st_mode) and st.st_uid == 0 and not st.st_mode & 0o022, "unsafe_directory")


def safe_parent(path):
    require(path.is_absolute() and path.resolve() == path, "unsafe_path")
    for folder in reversed([path, *path.parents]):
        st = folder.lstat()
        # 允许 /tmp 等 root 拥有的粘滞目录，但实例与 secrets 自身必须私有。
        require(stat.S_ISDIR(st.st_mode) and st.st_uid == 0
                and (not st.st_mode & 0o022 or st.st_mode & stat.S_ISVTX), "unsafe_path")


@contextlib.contextmanager
def locked(root):
    require(re.fullmatch(r"/[A-Za-z0-9_./-]+", str(root)) and len(root.parts) >= 3, "unsafe_root")
    require(root.resolve() == root and root.name not in (".", ".."), "unsafe_root")
    if not root.exists():
        safe_parent(next(p for p in root.parents if p.exists()))
        root.mkdir(parents=True, mode=0o700, exist_ok=True)
    safe_parent(root)
    trusted_dir(root)
    # 目录级锁覆盖发现、选端口、镜像装载、快照及故障回退；不伪造进程锁文件。
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Failure("panel_busy") from None
        yield
    finally:
        os.close(fd)


def private_file(path, uid=0):
    st = path.lstat()
    require(stat.S_ISREG(st.st_mode) and st.st_uid == uid and not st.st_mode & 0o077
            and st.st_nlink == 1 and st.st_size > 0, "unsafe_private_file")


def release_from(bundle):
    rel = read(bundle / "release.json")
    require(rel["product_id"] == "xrayc" and rel["contract_version"] == 1, "incompatible_contract")
    require(rel["architecture"] == arch(), "wrong_architecture")
    version_key(rel["version"])
    require(re.fullmatch("[0-9]{8,18}", rel["migration_version"]), "invalid_migration")
    require(DIGEST.fullmatch(rel["images_tar_sha256"]), "invalid_digest")
    require(set(rel["images"]) == {"app", "web", "postgres"}, "invalid_image_set")
    for info in rel["images"].values():
        ref = info["ref"]
        require(REF.fullmatch(ref) and ref.split(":")[-1].lower() not in {"latest", "trial"}, "invalid_image")
        require(info["id"].startswith("sha256:") and DIGEST.fullmatch(info["id"][7:]), "invalid_image_id")
    require(len({i["ref"] for i in rel["images"].values()}) == 3, "invalid_image_set")
    return rel


def keep_release(base, bundle):
    # 外层由 C-SSH 按固定公钥验签并解包。内层再次确认归档和版本，防止重名替换。
    rel = release_from(bundle)
    target = base / "releases" / rel["version"]
    if target.exists():
        trusted_dir(target)
        for name in (*LAUNCHERS, "release.json"):
            require((bundle / name).read_bytes() == (target / name).read_bytes(), "version_collision")
        require(digest(bundle / "images.tar") == rel["images_tar_sha256"], "image_archive_corrupt")
        return rel
    stage = Path(tempfile.mkdtemp(prefix=".staging-", dir=target.parent))
    try:
        (stage / "lib").mkdir(mode=0o700)
        for name in (*LAUNCHERS, "release.json", "images.tar"):
            f = bundle / name
            require(f.is_file() and not f.is_symlink(), "invalid_package_file")
            shutil.copyfile(f, stage / name)
            if name == "panelctl.py":
                (stage / name).chmod(0o700)
            fsync(stage / name)
        require(digest(stage / "images.tar") == rel["images_tar_sha256"], "image_archive_corrupt")
        fsync(stage / "lib")
        fsync(stage)
        os.rename(stage, target)
        fsync(target.parent)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    return rel


def state_from(base):
    trusted_dir(base)
    private_file(base / "state.json")
    st = read(base / "state.json")
    require(st.get("product_id") == "xrayc" and st.get("instance") == base.name and st.get("directory") == str(base)
            and st.get("contract_version") == 1 and INSTANCE.fullmatch(base.name), "foreign_instance")
    require(st["phase"] in ("prepared", "installed", "uninstalled") and re.fullmatch("[0-9a-f]{32}", st["owner"]),
            "invalid_state")
    require(st["architecture"] == arch(), "wrong_architecture")
    require(1024 <= st["port"] <= 65535, "invalid_port")
    public_url(st["public_url"])
    version_key(st["version"])
    for name in ("snapshots", "logs", "releases", "handoff", "handoff/bootstrap", "backups"):
        trusted_dir(base / name)
    return st


def ops_key(base, *, create=False):
    """密钥和数据库同处一棵快照树。禁止在已有密文的实例上悄悄补写新密钥。"""
    directory = base / "data/secrets"
    trusted_dir(base / "data")
    trusted_dir(directory)
    path = directory / "ops-key"
    if not os.path.lexists(path):
        require(create, "ops_key_missing")
        atomic(path, secrets.token_urlsafe(32).encode(), replace=False)
        path.chmod(0o400)
        fsync(path)
    private_file(path)
    require(path.stat().st_size == 43, "ops_key_invalid")
    raw = path.read_bytes()
    require(re.fullmatch(rb"[A-Za-z0-9_-]{43}", raw)
            and base64.urlsafe_b64encode(base64.urlsafe_b64decode(raw + b"=")) == raw + b"=",
            "ops_key_invalid")


def new_instance(base, bundle, port, url):
    rel = release_from(bundle)
    require(INSTANCE.fullmatch(base.name) and not base.exists() and not base.is_symlink(), "foreign_instance")
    st = dict(product_id="xrayc", contract_version=1, instance=base.name, directory=str(base), version=rel["version"],
              architecture=arch(), port=choose_port(port), public_url=public_url(url),
              owner=secrets.token_hex(16), phase="prepared")
    temp = Path(tempfile.mkdtemp(prefix=".provision-", dir=base.parent))
    try:
        for name in ("releases", "snapshots", "backups", "logs", "data/postgres", "data/secrets",
                     "data/backup-ssh", "data/caddy-config", "data/caddy-data", "handoff/bootstrap"):
            (temp / name).mkdir(parents=True, mode=0o700)
        for name in ("api-jwt", "app-db", "pg-admin"):
            f = temp / "data/secrets" / name
            atomic(f, secrets.token_hex(48).encode())
            # 官方 postgres:16-alpine 在第二阶段以 postgres 用户读取挂载文件。
            if name != "api-jwt":
                os.chown(f, 70, -1)
            f.chmod(0o400)
            fsync(f)
        ops_key(temp, create=True)
        atomic(temp / "handoff/bootstrap/password", secrets.token_urlsafe(32).encode())
        atomic(temp / "snapshot.key", secrets.token_bytes(32))
        keep_release(temp, bundle)
        save(temp / "state.json", st)
        os.rename(temp, base)
        fsync(base.parent)
    finally:
        if temp.exists():
            shutil.rmtree(temp)
    return st


def handoff(base, output):
    # 输出必须是受信任目录下的新文件。先登记唯一目标，再原子发布，进程中断后只能续写同一目标。
    require(output and output.is_absolute() and base.parent not in output.parents, "invalid_output")
    safe_parent(output.parent)
    source = base / "handoff/pending"
    require(source.exists(), "already_claimed")
    private_file(source)
    intent = base / "handoff/destination.json"
    if intent.exists():
        require(read(intent).get("path") == str(output), "claim_pending")
    else:
        require(not output.exists() and not output.is_symlink(), "output_exists")
        save(intent, {"path": str(output)}, replace=False)
    require(not output.is_symlink(), "output_exists")
    credential = {"account": "admin", "password": source.read_text()}
    if output.exists():
        private_file(output)
        require(read(output) == credential, "output_exists")
    else:
        save(output, credential, replace=False)
    source.unlink()
    fsync(source.parent)
    intent.unlink()


def record(base, **event):
    with (base / "logs/events.jsonl").open("a") as f:
        f.write(json.dumps({"timestamp": int(time.time()), **event}, sort_keys=True) + "\n")
