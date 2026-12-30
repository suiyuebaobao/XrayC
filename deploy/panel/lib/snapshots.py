"""实例级冷备份、版本切换与失败恢复。

停止本实例后封存完整 data 文件树及原版元数据。升级中断时由持久化事务记录定位回退点，
回退必须还原匹配的数据库与应用版本，绝不以单独更换映像代替数据回滚。
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import tempfile
import time
from pathlib import Path

from .common import (Failure, digest, fsync, private_file, read, require, save,
                     trusted_dir, version_key)
from .runtime import ENV, Runtime


def snapshot_id():
    return time.strftime("%Y%m%dT%H%M%SZ-", time.gmtime()) + secrets.token_hex(6)


def verify_key(base, payload):
    key = base / "snapshot.key"
    private_file(key)
    msg = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hmac.digest(key.read_bytes(), msg, hashlib.sha256).hex()


def tar(folder, *args):
    try:
        result = subprocess.run(["tar", "--numeric-owner", *args], cwd=folder, env=ENV,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=3600)
    except (subprocess.TimeoutExpired, OSError):
        raise Failure("snapshot_io") from None
    require(result.returncode == 0, "snapshot_io")


def cold_snapshot(runtime):
    """调用方已停机。拒绝外部表空间、挂载和链接，以免制作不完整快照。"""
    runtime.validate_data()
    base = runtime.base
    pgdata = base / "data/postgres"
    require(not (pgdata / "postmaster.pid").exists(), "database_not_stopped")
    size = 0
    for item in (base / "data").rglob("*"):
        st = item.lstat()
        require((stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode))
                and not item.is_mount(), "unsupported_data_layout")
        size += st.st_size + 2048
    require(shutil.disk_usage(base).free > size * 2 + 32 * 1024**2, "insufficient_snapshot_space")
    sid = snapshot_id()
    store = base / "snapshots"
    stage = Path(tempfile.mkdtemp(prefix=".backup-", dir=store))
    try:
        archive = stage / "data.tar"
        tar(base, "--create", "--file", str(archive), "--one-file-system", "data")
        fsync(archive)
        payload = {"backup_id": sid, "owner": runtime.state["owner"], "instance": base.name,
                   "version": runtime.rel["version"], "architecture": runtime.rel["architecture"],
                   "migration_version": runtime.rel["migration_version"], "database_major": 16,
                   "sha256": digest(archive)}
        save(stage / "metadata.json", {"payload": payload, "mac": verify_key(base, payload)})
        os.rename(stage, store / sid)
        fsync(store)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    return sid


def checked_snapshot(base, state, sid):
    require(isinstance(sid, str) and re.fullmatch(r"[0-9]{8}T[0-9]{6}Z-[a-f0-9]{12}", sid),
            "invalid_backup_id")
    source = base / "snapshots" / sid
    trusted_dir(source)
    meta = read(source / "metadata.json")
    payload = meta["payload"]
    require(hmac.compare_digest(meta["mac"], verify_key(base, payload)), "snapshot_metadata_invalid")
    require(payload["owner"] == state["owner"] and payload["instance"] == base.name and payload["backup_id"] == sid
            and payload["architecture"] == state["architecture"] and payload["database_major"] == 16,
            "snapshot_incompatible")
    private_file(source / "data.tar")
    require(digest(source / "data.tar") == payload["sha256"], "snapshot_corrupt")
    dest = Runtime(base, dict(state, version=payload["version"]))
    require(dest.rel["migration_version"] == payload["migration_version"], "migration_mismatch")
    return dest, source / "data.tar"


def swap_data(base, archive):
    # 新数据在私有路径解包。旧树另存，可核查失败版本写入过的数据。
    stage = Path(tempfile.mkdtemp(prefix=".restore-", dir=base))
    try:
        tar(stage, "--extract", "--file", str(archive), "--same-owner", "--same-permissions")
        trusted_dir(stage / "data")
        require((stage / "data/postgres/PG_VERSION").read_text().strip() == "16", "unsupported_database")
        fsync(stage / "data")
        if (base / "data").exists():
            trusted_dir(base / "data")
            os.rename(base / "data", base / "snapshots" / ("displaced-" + snapshot_id()))
            fsync(base / "snapshots")
        os.rename(stage / "data", base / "data")
        fsync(base)
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def backup(runtime, running):
    runtime.validate_data()
    if running:
        runtime.stop()
    try:
        sid = cold_snapshot(runtime)
    finally:
        if running:
            runtime.up()
    return sid


def complete(runtime):
    # state.json 和事务文件都在同一目录。断电若仍有事务标记，按上一版数据保守恢复。
    save(runtime.base / "state.json", runtime.state)
    (runtime.base / "transaction.json").unlink()
    fsync(runtime.base)


def recover(base, state):
    tx = read(base / "transaction.json")
    before, archive = checked_snapshot(base, state, tx["before"])
    before.images()
    # 所有代次共用同一个受保护的 project 与 owner，事务未完成时可能存在半套容器。
    current = Runtime(base, state, tx["target"])
    archived = current.stop_for_removal()
    current.down(archived)
    swap_data(base, archive)
    before.validate_data()
    if tx["running"]:
        before.up()
    complete(before)
    return before


def transition(runtime, target, running, archive=None):
    """先预检离线镜像，维护窗口内只停止本实例。成功或完整回滚后才清除事务记录。"""
    base = runtime.base
    if archive is None:
        require(version_key(target.rel["version"]) > version_key(runtime.rel["version"]),
                "upgrade_version_required")
        require(int(target.rel["migration_version"]) >= int(runtime.rel["migration_version"]),
                "older_migration_rejected")
        target.upgrade_key(runtime)
    target.images()
    runtime.images()
    txpath = base / "transaction.json"
    archived = runtime.stop_for_removal()
    try:
        sid = cold_snapshot(runtime)
        save(txpath, {"before": sid, "target": target.rel["version"], "running": running}, replace=False)
    except (Failure, OSError):
        if running:
            runtime.up()
        raise
    try:
        runtime.down(archived)
        if archive:
            swap_data(base, archive)
        else:
            target.upgrade_key(runtime, create=True)
        target.up()
        if not running:
            target.stop()
        complete(target)
    except (Failure, OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as error:
        cause = error.code if isinstance(error, Failure) else "local_operation_failed"
        try:
            restored = recover(base, runtime.state)
        except (Failure, OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
            raise Failure("recovery_required", rolled_back=False, cause=cause, backup_id=sid) from None
        raise Failure("restore_rolled_back" if archive else "upgrade_rolled_back",
                      rolled_back=True, cause=cause, version=restored.rel["version"], backup_id=sid) from None
    return sid
