"""面板生命期命令，项目归属校验先于变更。每个实例独立持久化，卸载不删除数据。"""
from .common import (Failure, INSTANCE, choose_port, handoff, keep_release, locked, new_instance,
                     public_url, record, release_from, require, save, state_from)
from .runtime import Runtime, require_engine, require_log_driver, service_events
from .snapshots import backup, checked_snapshot, recover, transition

ACTIONS = ("install", "discover", "start", "stop", "restart", "version", "status",
           "logs", "backup", "restore", "upgrade", "uninstall", "claim", "recover")


def summary(base, st):
    loopback = f"http://127.0.0.1:{st['port']}"
    return {"product_id": "xrayc", "instance": base.name, "version": st["version"], "contract_version": 1,
            "architecture": st["architecture"], "port": st["port"], "local_url": loopback,
            "url": st["public_url"] or loopback, "phase": st["phase"], "project": "xrcp_" + st["owner"],
            "claim_available": (base / "handoff/pending").is_file() and st["phase"] == "installed",
            "recovery_required": (base / "transaction.json").exists()}


def discover(root):
    entries = []
    for base in sorted(root.iterdir()):
        if not INSTANCE.fullmatch(base.name) or base.is_symlink() or not (base / "state.json").is_file():
            continue
        try:
            entries.append(summary(base, state_from(base)))
        except (Failure, OSError, ValueError, KeyError, TypeError):
            continue
    return {"instances": entries}


def status(runtime):
    info = summary(runtime.base, runtime.state)
    if info["recovery_required"]:
        return {**info, "state": "recovery_required", "healthy": False}
    items = runtime.inventory(networks=True)
    services = {k: v["State"]["Status"] for k, v in items.items()}
    state = "stopped"
    error = None
    if runtime.state["phase"] == "uninstalled" and not items:
        state = "uninstalled"
    elif any(item["State"]["Running"] for item in items.values()):
        try:
            runtime.health()
            state = "running"
        except Failure as exc:
            error = exc.code
            state = "degraded"
        except (OSError, ValueError):
            error = "web_probe_failed"
            state = "degraded"
    return {**info, "state": state, "healthy": state == "running", "services": services, "issue": error}


def start(runtime, running):
    if not running:
        choose_port(runtime.port)
    runtime.up()
    if runtime.state["phase"] != "installed":
        runtime.state["phase"] = "installed"
        save(runtime.base / "state.json", runtime.state)


def dispatch(args, bundle, base, state):
    action = args.action
    if action == "version":
        return summary(base, state)
    if action == "claim":
        require(state["phase"] == "installed", "not_installed")
        handoff(base, args.output)
        return {**summary(base, state), "claimed": True}

    runtime = Runtime(base, state)
    if action == "logs":
        return {**summary(base, state), **runtime.logs(args.tail)}
    if action == "recover":
        require((base / "transaction.json").exists(), "no_interrupted_change")
        return status(recover(base, state))
    if action == "status":
        return status(runtime)

    items = runtime.inventory(networks=True)
    running = any(item["State"]["Running"] for item in items.values())
    if action == "install":
        require(args.port is None or args.port == state["port"], "instance_port_conflict")
        require(not args.public_url or args.public_url == state["public_url"], "instance_url_conflict")
        require(release_from(bundle) == runtime.rel, "use_upgrade")
        if items:
            service_events(items, 1)
        if state["phase"] != "prepared" and bundle != runtime.release_dir:
            keep_release(base, bundle)
        # 已安装实例不重新引导，不修改密码或重建容器。
        start(runtime, running)
    elif action == "uninstall":
        archived = runtime.stop_for_removal()
        runtime.down(archived)
        if state["phase"] != "prepared":
            state["phase"] = "uninstalled"
            save(base / "state.json", state)
    else:
        require(state["phase"] == "installed", "not_installed")
        if action == "start":
            start(runtime, running)
        elif action == "stop":
            runtime.stop()
        elif action == "restart":
            runtime.validate_data()
            runtime.stop()
            runtime.up()
        elif action == "backup":
            sid = backup(runtime, running)
            return {**status(runtime), "backup_id": sid}
        elif action in ("upgrade", "restore"):
            if action == "restore":
                target, archive = checked_snapshot(base, state, args.backup)
            else:
                release = keep_release(base, bundle)
                target = Runtime(base, dict(state, version=release["version"]))
                archive = None
            sid = transition(runtime, target, running, archive)
            return {**status(target), "backup_id": sid}
        else:
            raise Failure("invalid_action")
    return status(runtime)


def execute(args, bundle):
    action = args.action
    require(action in ACTIONS, "invalid_action")
    require(args.instance is None if action == "discover" else INSTANCE.fullmatch(args.instance or ""),
            "invalid_instance")
    require(action == "install" or (args.port is None and args.public_url is None), "unexpected_install_options")
    require((action == "restore") == (args.backup is not None), "invalid_backup_option")
    require((action == "claim") == (args.output is not None), "invalid_claim_option")
    require(1 <= args.tail <= 500, "invalid_tail")
    public_url(args.public_url)
    with locked(args.root):
        if action == "discover":
            return discover(args.root)
        base = args.root / args.instance
        if action not in ("claim", "version"):
            require_engine()
        # 在生成首密、保存版本、导入映像或停机前检查。卸载则以实际容器为准。
        if action in ("install", "upgrade", "restore", "recover"):
            require_log_driver()
        if not base.exists():
            require(action == "install", "instance_not_found")
            new_instance(base, bundle, args.port, args.public_url)
        state = state_from(base)
        if (base / "transaction.json").exists():
            require(action in ("recover", "logs", "status", "version"), "recovery_required")
        try:
            result = dispatch(args, bundle, base, state)
        except Failure as error:
            try:
                record(base, action=action, version=state["version"], ok=False, code=error.code)
            except OSError:
                # 日志卷写满时仍要向调用方保留真实的预检错误码。
                error.fields["event_log_failed"] = True
            raise
        if action not in ("status", "version", "logs"):
            record(base, action=action, version=result["version"], ok=True)
        return result
