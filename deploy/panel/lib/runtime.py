"""本地 Docker Engine 与 PostgreSQL 运行边界。
只认已记录的 Compose 项目、实例标签和资源 ID。日志重建为固定事件，不转发容器原始文本。
"""
import datetime
import http.client
import json
import os
import re
import subprocess
import time
from collections import deque

from .common import (Failure, arch, digest, private_file, release_from, require,
                     trusted_dir, version_key, fsync)

SERVICES = {"postgres": "postgres", "web": "web", "api": "app", "worker": "app"}
# 不继承调用方的 DOCKER_HOST / CONTEXT、代理、环境变量插值或 Compose 副文件。
ENV = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
       "HOME": "/root", "LC_ALL": "C", "DOCKER_HOST": "unix:///var/run/docker.sock",
       "COMPOSE_DISABLE_ENV_FILE": "1", "COMPOSE_MENU": "false"}
INIT_ROLE = """
DO $init$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='xrayc') THEN
    EXECUTE format('CREATE ROLE xrayc LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD %L',
                   pg_read_file('/run/app-db'));
    ALTER DATABASE xrayc OWNER TO xrayc;
  END IF;
END
$init$;
"""


def docker(*args, code="engine_error", variables=None, stdin=None, timeout=60, missing=False):
    try:
        p = subprocess.run(["docker", *args], input=stdin or b"", timeout=timeout,
                           env={**ENV, **(variables or {})}, cwd="/", capture_output=True)
    except (OSError, subprocess.TimeoutExpired):
        raise Failure(code) from None
    if p.returncode:
        if missing and b"no such image" in p.stderr.lower():
            return ""
        raise Failure(code)
    return p.stdout.decode("utf-8", "replace").strip()


def require_engine():
    version = docker("version", "--format", "{{.Server.Version}}", code="engine_missing")
    require(re.match(r"^\d+\.", version) and int(version.split(".")[0]) >= 28, "engine_too_old")
    compose = docker("compose", "version", "--short", code="compose_missing").lstrip("v")
    require(re.match(r"^\d+\.\d+", compose) and tuple(map(int, compose.split(".")[:2])) >= (2, 20),
            "compose_too_old")


def require_log_driver():
    # 面板不指定容器日志驱动。新实例只接受原生支持本地读取的默认驱动。
    # 第三方驱动的双写缓存可以被关闭，不能在创建前凭驱动名称推断可读性。
    driver = docker("info", "--format", "{{.LoggingDriver}}",
                    code="log_driver_check_failed").strip().lower()
    require(driver and driver != "<no value>", "log_driver_check_failed")
    require(driver in {"json-file", "local", "journald"}, "log_driver_unsupported")


def allowed_ids(image):
    return {image["id"], image.get("config_digest", image["id"])}


def image_present(image):
    content = docker("image", "inspect", image["ref"], missing=True, code="image_inspect_failed")
    if not content:
        return False
    info = json.loads(content)[0]
    require(info["Id"] in allowed_ids(image), "image_tag_conflict")
    require(info["Architecture"] == arch() and info["Os"] == "linux", "wrong_architecture")
    return True


def events(container, limit):
    # 即便上游将口令、私钥、连接串、客户端地址写到任意位置，也不原样透传。
    try:
        p = subprocess.run(["docker", "logs", "--timestamps", "--tail", str(limit), container],
                           cwd="/", env=ENV, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        raise Failure("log_read_failed") from None
    require(not p.returncode, "log_read_failed")
    rows = []
    for entry in p.stdout.decode("utf-8", "replace").splitlines():
        at, _, text = entry.partition(" ")
        if not re.fullmatch(r"[0-9TZ.:-]{20,35}", at):
            continue
        level = next((label for label in ("fatal", "error", "warn", "info", "debug") if label in text.lower()), "log")
        kind = next((kind for marker, kind in [
            ("ready to accept connections", "database_ready"), ("starting xrayc api", "api_start"),
            ("starting xrayc worker", "worker_start"), ("worker job finished", "job_done"),
            ("worker version heartbeat failed", "heartbeat_failed"), ("worker job failed", "job_failed"),
            ("serving initial configuration", "web_start"), ("migration", "migration"),
            ("shutdown", "shutdown"), ("failed", "service_failure"),
        ] if marker in text.lower()), "redacted")
        rows.append({"at": at, "level": level, "event": kind})
    return rows


def service_events(items, tail):
    # 既有容器的驱动可能不同于当前 daemon 默认值。none 有时会返回空输出，
    # 通过 inspect 先区分禁用和可正常读取但目前没有任何日志的情况。
    for item in items.values():
        driver = ((item.get("HostConfig") or {}).get("LogConfig") or {}).get("Type")
        require(isinstance(driver, str) and driver.strip(), "log_driver_check_failed")
        require(driver.strip().lower() != "none", "log_driver_unsupported")
    rows = []
    for name, item in items.items():
        for row in events(item["Id"], tail):
            rows.append({"service": name, **row})
    rows.sort(key=lambda row: row["at"])
    return rows


class Runtime:
    def __init__(self, base, state, version=None):
        self.base = base
        self.state = state
        version = version or state["version"]
        version_key(version)
        self.release_dir = base / "releases" / version
        trusted_dir(self.release_dir)
        self.rel = release_from(self.release_dir)
        require(self.rel["version"] == version, "invalid_release")
        self.project = "xrcp_" + state["owner"]
        self.port = state["port"]
        self.target = state["public_url"] or f"http://127.0.0.1:{self.port}"
        self.labels = {"io.xrayc.panel.owner": state["owner"],
                       "io.xrayc.panel.instance": state["instance"],
                       "com.docker.compose.project": self.project}
        self.env = {"XRC_OWNER": state["owner"], "XRC_INSTANCE": state["instance"],
                    "XRC_PORT": str(self.port), "XRC_PUBLIC_URL": self.target,
                    "XRC_DATA": str(base / "data"), "XRC_BOOT": str(base / "handoff/bootstrap"),
                    "XRC_BACKUPS": str(base / "backups")}
        self.env.update({"XRC_" + k.upper(): v["ref"] for k, v in self.rel["images"].items()})

    def images(self):
        # 逐个预检所有标签，后续导入不得覆盖另一个实例的同名镜像。
        found = [image_present(i) for i in self.rel["images"].values()]
        if all(found):
            return
        tar = self.release_dir / "images.tar"
        require(not tar.is_symlink() and digest(tar) == self.rel["images_tar_sha256"], "image_archive_corrupt")
        docker("image", "load", "--input", str(tar), timeout=1200, code="image_load_failed")
        require(all(image_present(i) for i in self.rel["images"].values()), "image_unavailable")

    def compose(self, *args):
        return docker("compose", "--project-directory", str(self.base), "--project-name", self.project,
                      "--file", str(self.release_dir / "compose.yaml"), *args,
                      code="compose_" + args[0] + "_failed", timeout=240, variables=self.env)

    def inventory(self, *, networks=False):
        # 不信任名称前缀，不操作同项目标签下缺少实例所有权标记的服务。
        selector = "label=com.docker.compose.project=" + self.project
        ids = docker("container", "ls", "-aq", "--no-trunc", "--filter", selector).splitlines()
        containers = {}
        for item in json.loads(docker("container", "inspect", *ids)) if ids else []:
            labels = item["Config"].get("Labels") or {}
            name = labels.get("com.docker.compose.service")
            require(name in SERVICES and name not in containers and self.labels.items() <= labels.items(),
                    "foreign_container")
            containers[name] = item
        if networks:
            nets = docker("network", "ls", "--no-trunc", "--format", "{{.ID}} {{.Name}}").splitlines()
            for line in nets:
                net_id, name = line.split(" ", 1)
                if name != self.project + "_default":
                    continue
                info = json.loads(docker("network", "inspect", net_id))[0]
                require(self.labels.items() <= (info.get("Labels") or {}).items()
                        and set(info.get("Containers") or {}) <= set(ids), "foreign_network")
        return containers

    def validate_data(self):
        d = self.base / "data"
        for name in (".", "secrets", "backup-ssh", "caddy-data", "caddy-config"):
            trusted_dir(d / name)
        require((d / "postgres").is_dir() and not (d / "postgres").is_symlink(), "data_missing")
        if self.state["phase"] != "prepared":
            require((d / "postgres/PG_VERSION").read_text().strip() == "16", "unsupported_database")
        for secret in ("api-jwt", "app-db", "pg-admin"):
            private_file(d / "secrets" / secret, 0 if secret == "api-jwt" else 70)

    @staticmethod
    def running(item):
        return (item["State"]["Running"] and not item["State"]["Restarting"]
                and not item["State"]["Paused"])

    def check_service(self, name, item):
        require(self.running(item), name + "_not_running")
        expected = self.rel["images"][SERVICES[name]]
        require(item["Image"] in allowed_ids(expected), name + "_image_mismatch")
        ports = {key: val for key, val in (item["NetworkSettings"].get("Ports") or {}).items() if val}
        wanted = {"8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(self.port)}]} if name == "web" else {}
        require(ports == wanted, "unexpected_port_binding")
        require(item["State"].get("Health", {}).get("Status") == "healthy", name + "_not_healthy")

    def sql(self, pg, query):
        return docker("exec", "-i", pg["Id"], "psql", "-X", "-qAt", "-v", "ON_ERROR_STOP=1",
                      "-U", "postgres", "-d", "xrayc", stdin=query.encode(), timeout=15, code="database_check_failed")

    def web(self, path):
        # 直接访问当前实例环回映射，不继承系统代理，不跟随重定向至其他服务。
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=4)
        try:
            conn.request("GET", path)
            res = conn.getresponse()
            require(res.status == 200, "web_probe_failed")
            return res.read(1024 * 1024)
        finally:
            conn.close()

    def health(self):
        items = self.inventory()
        for name in SERVICES:
            require(name in items, name + "_not_found")
            self.check_service(name, items[name])
        ver = self.rel["version"]
        since = items["worker"]["State"]["StartedAt"]
        require(re.fullmatch(r"[0-9TZ.:-]{20,35}", since), "worker_clock_invalid")
        # Worker 每次启动都登记新 UUID，要求与容器启动相符且至少成功更新过一次心跳。
        query = f"""
            SELECT current_database()='xrayc' AND NOT pg_is_in_recovery();
            SELECT bool_and(success) AND max(version)={self.rel["migration_version"]} FROM _sqlx_migrations;
            SELECT EXISTS(SELECT 1 FROM users WHERE is_admin AND NOT disabled);
            SELECT EXISTS(SELECT 1 FROM service_runtime_versions WHERE service_name='worker'
              AND release_id='{ver}' AND started_at >= '{since}'::timestamptz
              AND heartbeat_at > started_at
              AND heartbeat_at > now()-make_interval(secs=>GREATEST(90,heartbeat_interval_seconds*3)));
        """
        checks = self.sql(items["postgres"], query).splitlines()
        require(len(checks) == 4, "database_check_failed")
        for result, code in zip(checks, ["database_check_failed", "migration_mismatch", "admin_missing",
                                         "worker_heartbeat_missing"]):
            require(result == "t", code)
        info = json.loads(self.web("/health"))
        require(info.get("success") is True and info.get("service") == "xrayc-api"
                and info.get("release_id") == ver, "api_release_mismatch")
        require(json.loads(self.web("/release.json")).get("release_id") == ver, "web_release_mismatch")
        require(b'id="app"' in self.web("/"), "frontend_missing")

    def wait(self, names=None, seconds=90):
        deadline = time.monotonic() + seconds
        while True:
            try:
                if names:
                    items = self.inventory()
                    for name in names:
                        require(name in items, name + "_not_found")
                        self.check_service(name, items[name])
                else:
                    self.health()
                return
            except Failure as exc:
                if exc.code in ("unexpected_port_binding", "foreign_container", "migration_mismatch",
                                "api_release_mismatch", "web_release_mismatch", "admin_missing"):
                    raise
                issue = exc.code
            except (ValueError, OSError, http.client.HTTPException):
                issue = "web_probe_failed"
            if time.monotonic() > deadline:
                raise Failure(issue)
            time.sleep(1)

    def up(self):
        self.validate_data()
        self.inventory(networks=True)
        self.images()
        create = ("up", "-d", "--no-build", "--pull", "never", "--no-recreate")
        if self.state["phase"] == "prepared":
            self.compose(*create, "postgres")
            self.wait(["postgres"])
            pg = self.inventory()["postgres"]
            self.sql(pg, INIT_ROLE)
            self.compose(*create, "api")
            self.wait(["postgres", "api"])
            require(self.sql(pg, "SELECT EXISTS(SELECT 1 FROM users WHERE is_admin AND NOT disabled);") == "t",
                    "admin_missing")
            pending = self.base / "handoff/pending"
            bootstrap = self.base / "handoff/bootstrap/password"
            if bootstrap.exists():
                require(not pending.exists(), "bootstrap_conflict")
                os.rename(bootstrap, pending)
                fsync(bootstrap.parent)
                fsync(pending.parent)
            private_file(pending)
            # 首次事务完成后立即换掉读取过首密的进程，重启不再携带 bootstrap env。
            self.compose("restart", "--no-deps", "api")
        self.compose(*create)
        self.wait()

    def stop(self, archived=None):
        items = self.inventory(networks=True)
        if archived is not None:
            require(archived == {i["Id"] for i in items.values()}, "container_set_changed")
        if items:
            self.compose("stop")
            require(not any(i["State"]["Running"] for i in self.inventory().values()), "stop_incomplete")

    def stop_for_removal(self):
        # 先完整读取每个容器，再统一保存脱敏事件。任何读取或落盘失败都不能先停服。
        items = self.inventory(networks=True)
        archived = {i["Id"] for i in items.values()}
        if items:
            entries = service_events(items, 200)
            directory = self.base / "logs"
            try:
                fd = os.open(directory / "services.jsonl",
                             os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "a") as f:
                    for event in entries:
                        f.write(json.dumps(event) + "\n")
                    f.flush()
                    os.fsync(f.fileno())
                fsync(directory)
            except OSError:
                raise Failure("log_archive_failed") from None
            self.stop(archived)
        return archived

    def down(self, archived):
        items = self.inventory(networks=True)
        require(archived == {i["Id"] for i in items.values()}, "container_set_changed")
        require(not any(i["State"]["Running"] for i in items.values()), "stop_required")
        # 卷和镜像永久保留。不会操作接入节点，也不清理 orphan。
        self.compose("down")
        require(not self.inventory(), "uninstall_incomplete")

    def logs(self, tail):
        entries = service_events(self.inventory(), tail)
        result = {}
        for filename in ("services", "events"):
            saved = self.base / "logs" / (filename + ".jsonl")
            if saved.exists():
                with saved.open() as stream:
                    result[filename] = [json.loads(row) for row in deque(stream, maxlen=tail)]
            else:
                result[filename] = []
        result["services"] = (result["services"] + entries)[-tail:]
        return result
