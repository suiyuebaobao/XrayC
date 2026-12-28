#!/usr/bin/env python3
"""面板运维协议的本地回归测试，不启动或调用 Docker。
覆盖命令输入、冷备元数据、端口选择、凭据交接、离线归档、隔离和状态切换。
真实容器、Worker 心跳和升级验收另在 Linux 隔离机执行。
"""
import errno
import json
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch, Mock

sys.dont_write_bytecode = True
BUNDLE = Path(__file__).resolve().parents[1] / "deploy/panel"
sys.path.insert(0, str(BUNDLE))

from lib import common as c
from lib import lifecycle, runtime, snapshots


class PanelLifecycle(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.base = self.tmp / "panels/local"
        self.base.mkdir(parents=True)
        for component in ("releases", "handoff", "snapshots", "logs"):
            (self.base / component).mkdir()
        self.pkg = self.tmp / "package"
        (self.pkg / "lib").mkdir(parents=True)
        for launcher in c.LAUNCHERS:
            (self.pkg / launcher).write_bytes((BUNDLE / launcher).read_bytes())
        self.tar = self.pkg / "images.tar"
        self.tar.write_bytes(b"synthetic archive used only for installer unit tests")
        self.rel = {"product_id": "xrayc", "contract_version": 1, "architecture": "arm64",
                    "version": "2026.12.27-rc.1", "migration_version": "202610060003",
                    "images_tar_sha256": c.digest(self.tar),
                    "images": {r: {"id": "sha256:" + str(i) * 64, "ref": f"example.test/{r}:1-arm64"}
                               for i, r in enumerate(("postgres", "app", "web"))}}
        c.save(self.pkg / "release.json", self.rel)
        self.patch = patch("lib.common.arch", return_value="arm64")
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_service_init_and_worker_probe(self):
        # 对 Rust 服务开启 Docker 信号转发后，PID 1 不再是 Worker 本身。
        compose = (BUNDLE / "compose.yaml").read_text()
        for name in ("api", "worker"):
            service = compose.split(f"\n  {name}:\n", 1)[1].split("\n\n", 1)[0]
            self.assertIn("    init: true", service)
        self.assertNotIn("/proc/1/cmdline", compose)
        self.assertIn("xrayc-worker /proc/[0-9]*/comm", compose)

    def test_inputs(self):
        for val in ("", "../dbname", "UPPER", "two words", ".abc", "a/b", "test:$PWD", "a" * 41):
            self.assertIsNone(c.INSTANCE.fullmatch(val))
        self.assertEqual(c.public_url("https://panel.example.test"), "https://panel.example.test")
        for url in ("http://example.test", "https://example.test/user", "https://me@example.test",
                    "https://example.test?a", "https://example.test\n", "https://example.test:8080"):
            with self.assertRaisesRegex(c.Failure, "invalid_public_url"):
                c.public_url(url)
        self.assertLess(c.version_key("2026.12.27-rc.2"), c.version_key("2026.12.27-rc.10"))
        self.assertLess(c.version_key("2026.12.27-rc.10"), c.version_key("2026.12.27"))

    def test_port_conflict_keeps_listener(self):
        for reuse in (0, 1):
            with self.subTest(reuse=reuse), socket.socket() as server:
                server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, reuse)
                server.bind(("127.0.0.1", 0))
                server.listen()
                with self.assertRaisesRegex(c.Failure, "port_unavailable"):
                    c.choose_port(server.getsockname()[1])
                with socket.create_connection(server.getsockname(), timeout=1) as client:
                    peer, _ = server.accept()
                    with peer:
                        client.sendall(b"ok")
                        self.assertEqual(peer.recv(2), b"ok")

    def test_port_reuse_after_active_close(self):
        # 让服务端先发 FIN，模拟停止有真实连接的 Docker 环回映射。
        with socket.socket() as server:
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.bind(("127.0.0.1", 0))
            server.listen(1)
            addr = server.getsockname()
            with socket.create_connection(addr, timeout=2) as client:
                peer, _ = server.accept()
                with peer:
                    peer.settimeout(2)
                    peer.shutdown(socket.SHUT_WR)
                    self.assertEqual(client.recv(1), b"")
                    client.shutdown(socket.SHUT_WR)
                    self.assertEqual(peer.recv(1), b"")
        if sys.platform.startswith("linux"):
            states = {row.split()[3] for row in Path("/proc/net/tcp").read_text().splitlines()[1:]
                      if row.split()[1] == f"0100007F:{addr[1]:04X}"}
            self.assertIn("06", states)  # TIME_WAIT
            self.assertNotIn("0A", states)  # LISTEN
        with socket.socket() as original, self.assertRaises(OSError) as err:
            original.bind(addr)
        self.assertEqual(err.exception.errno, errno.EADDRINUSE)
        self.assertEqual(c.choose_port(addr[1]), addr[1])

    def test_wrong_arch_rejected_before_install(self):
        self.rel["architecture"] = "amd64"
        c.save(self.pkg / "release.json", self.rel)
        with self.assertRaisesRegex(c.Failure, "wrong_architecture"):
            c.keep_release(self.base, self.pkg)
        self.assertFalse(list((self.base / "releases").iterdir()))

    def test_corrupt_tar_rejected_and_staging_cleaned(self):
        self.tar.write_bytes(b"corrupt")
        with self.assertRaisesRegex(c.Failure, "image_archive_corrupt"):
            c.keep_release(self.base, self.pkg)
        self.assertFalse(list((self.base / "releases").iterdir()))

    def test_immutable_release_whitelist(self):
        (self.pkg / "unrelated").write_text("ignored")
        installed = c.keep_release(self.base, self.pkg)
        path = self.base / "releases" / installed["version"]
        files = {str(f.relative_to(path)) for f in path.rglob("*") if f.is_file()}
        self.assertEqual(files, set(c.LAUNCHERS) | {"images.tar", "release.json"})
        self.assertEqual((path / "panelctl.py").stat().st_mode & 0o777, 0o700)
        (self.pkg / "lib/lifecycle.py").write_bytes(b"changed")
        with patch("lib.common.trusted_dir"), self.assertRaisesRegex(c.Failure, "version_collision"):
            c.keep_release(self.base, self.pkg)

    def test_handoff_never_overwrites_and_is_one_time(self):
        path = self.base / "handoff/pending"
        output = self.tmp / "new.json"
        secret = secrets.token_urlsafe(32)
        c.atomic(path, secret.encode())
        output.write_bytes(b"occupied")
        with patch("lib.common.safe_parent"), patch("lib.common.private_file"):
            with self.assertRaisesRegex(c.Failure, "output_exists"):
                c.handoff(self.base, output)
            self.assertEqual(output.read_bytes(), b"occupied")
            output.unlink()
            c.handoff(self.base, output)
            self.assertEqual(output.stat().st_mode & 0o777, 0o600)
            self.assertTrue(c.read(output) == {"account": "admin", "password": secret})
            self.assertFalse(path.exists())
            with self.assertRaisesRegex(c.Failure, "already_claimed"):
                c.handoff(self.base, self.tmp / "second")

    def test_handoff_symlink_blocked(self):
        c.atomic(self.base / "handoff/pending", secrets.token_bytes(32))
        path = self.tmp / "link"
        path.symlink_to(self.tmp / "target")
        with patch("lib.common.safe_parent"), patch("lib.common.private_file"):
            with self.assertRaisesRegex(c.Failure, "output_exists"):
                c.handoff(self.base, path)
        self.assertFalse((self.tmp / "target").exists())

    def test_ownership_conflict_stops_before_compose(self):
        panel = object.__new__(runtime.Runtime)
        panel.project = "xrcp_" + secrets.token_hex(16)
        panel.labels = {"io.xrayc.panel.owner": secrets.token_hex(16)}
        wrong = [{"Config": {"Labels": {"com.docker.compose.service": "api"}}}]
        with patch("lib.runtime.docker", side_effect=["id", json.dumps(wrong)]) as run:
            with self.assertRaisesRegex(c.Failure, "foreign_container"):
                panel.stop()
            self.assertEqual(run.call_count, 2)

    def test_unknown_container_logs_and_secrets_never_returned(self):
        secret = secrets.token_hex(20)
        content = f"2026-12-27T03:06:00.000Z ERROR {secret}\n2026-12-27T03:06:02.000Z starting xrayc worker\n"
        with patch("lib.runtime._docker_lines", return_value=content.encode().splitlines()):
            events = list(runtime.events("container", 50))
        self.assertEqual(events[0]["event"], "redacted")
        self.assertEqual(events[1]["event"], "worker_start")
        self.assertFalse(secret in json.dumps(events))

    def test_install_rejects_unreadable_default_before_instance_creation(self):
        args = SimpleNamespace(action="install", root=self.base.parent, instance="empty",
                               output=None, backup=None, port=None, public_url=None, tail=50)
        for driver, code in [("none", "log_driver_unsupported"), ("custom", "log_driver_unsupported"),
                             ("", "log_driver_check_failed"), ("<no value>", "log_driver_check_failed")]:
            with self.subTest(driver=driver), patch("lib.common.safe_parent"), patch("lib.common.trusted_dir"), \
                    patch("lib.runtime.docker", side_effect=["29.1.3", "2.40.3", driver]) as cli, \
                    patch("lib.lifecycle.new_instance") as setup, self.assertRaisesRegex(c.Failure, code):
                try:
                    lifecycle.execute(args, self.pkg)
                finally:
                    setup.assert_not_called()
                    self.assertEqual(cli.call_count, 3)
                    self.assertEqual(cli.call_args.args, ("info", "--format", "{{.LoggingDriver}}"))
                    self.assertFalse((args.root / args.instance).exists())

    def test_driver_query_and_native_readers(self):
        for driver in ["json-file", "journald", "local"]:
            with self.subTest(driver=driver), patch("lib.runtime.docker", return_value=driver):
                runtime.require_log_driver()
        with patch("lib.runtime.subprocess.run", side_effect=subprocess.TimeoutExpired("info", 60)), \
                self.assertRaisesRegex(c.Failure, "log_driver_check_failed"):
            runtime.require_log_driver()

    def removal_fixture(self):
        prepared = {"phase": "installed", "owner": "f" * 32, "version": self.rel["version"],
                    "architecture": "arm64", "port": 18080, "public_url": None}
        panel = object.__new__(runtime.Runtime)
        panel.base, panel.state = self.base, prepared
        items = {name: {"Id": "sample-" + name, "State": {"Running": True},
                        "HostConfig": {"LogConfig": {"Type": "json-file"}}}
                 for name in runtime.SERVICES}
        panel.inventory = Mock(side_effect=lambda **opts: dict(items))
        panel.compose = Mock()
        return panel, items, prepared

    def uninstall(self, panel, prepared):
        with patch("lib.lifecycle.Runtime", return_value=panel):
            return lifecycle.dispatch(SimpleNamespace(action="uninstall"), self.pkg, self.base, prepared)

    def test_disabled_container_logs_leave_all_services_running(self):
        panel, items, state = self.removal_fixture()
        items["worker"]["HostConfig"]["LogConfig"]["Type"] = "none"
        with patch("lib.runtime.events") as reader, self.assertRaisesRegex(c.Failure, "log_driver_unsupported"):
            self.uninstall(panel, state)
        reader.assert_not_called()
        panel.compose.assert_not_called()
        self.assertEqual(state["phase"], "installed")
        self.assertTrue(all(c["State"]["Running"] for c in items.values()))
        self.assertFalse((self.base / "logs/services.jsonl").exists())

    def test_unreadable_container_logs_fail_before_any_stop_or_partial_archive(self):
        log_marker = "synthetic log message for redaction checks"
        launch = subprocess.Popen

        def mock_cli(step):
            if isinstance(step, Exception):
                raise step
            child = f"import sys;print('2026-12-28T02:05:46.000Z INFO {log_marker}');sys.exit({step})"
            return launch([sys.executable, "-c", child], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

        for error in [subprocess.TimeoutExpired("logs", 30), OSError("unavailable"), 1]:
            panel, _, state = self.removal_fixture()
            stages = iter([0, error, 0, 0])
            with self.subTest(case=type(error).__name__), \
                    patch("lib.runtime.subprocess.Popen", side_effect=lambda *_a, **_k: mock_cli(next(stages))), \
                    self.assertRaisesRegex(c.Failure, "log_read_failed") as caught:
                self.uninstall(panel, state)
            self.assertNotIn(log_marker, str(caught.exception))
            panel.compose.assert_not_called()
            self.assertFalse((self.base / "logs/services.jsonl").exists())

    def test_log_archive_io_failure_still_precedes_stop(self):
        panel, _, state = self.removal_fixture()
        with patch("lib.runtime.events", return_value=[]), \
                patch("lib.runtime.os.fsync", side_effect=OSError(errno.ENOSPC, "disk full")), \
                self.assertRaisesRegex(c.Failure, "log_archive_failed"):
            self.uninstall(panel, state)
        panel.compose.assert_not_called()

    def test_normal_logs_archived_before_uninstall_and_not_read_after_stop(self):
        panel, items, state = self.removal_fixture()
        calls = []
        archive = self.base / "logs/services.jsonl"
        secret = secrets.token_hex(24)
        def compose(action):
            calls.append(action)
            if action == "stop":
                self.assertTrue(archive.exists())
                self.assertEqual(len(archive.read_text().splitlines()), 4)
                for item in items.values():
                    item["State"]["Running"] = False
            if action == "down":
                items.clear()
        def logs(container, tail):
            self.assertEqual(tail, "all")
            calls.append(container)
            self.assertTrue(all(item["State"]["Running"] for item in items.values()))
            yield f"2026-12-28T01:00:01.000Z INFO {secret}".encode()
        panel.compose.side_effect = compose
        with patch("lib.runtime._docker_lines", side_effect=logs):
            result = self.uninstall(panel, state)
        self.assertEqual(calls, ["sample-" + s for s in runtime.SERVICES] + ["stop", "down"])
        self.assertEqual(result["state"], "uninstalled")
        self.assertNotIn(secret, archive.read_text())
        self.assertEqual({row["event"] for row in map(json.loads, archive.read_text().splitlines())}, {"redacted"})

    def test_archive_streams_all_retained_history_and_preserves_previous_bytes(self):
        _, items, _ = self.removal_fixture()
        path = self.base / "logs/services.jsonl"
        previous = b'{"at":"2026-12-26T00:00:00Z","event":"redacted"}\n'
        path.write_bytes(previous)
        launch = subprocess.Popen
        child = """
import sys
for i in range(480):
    print(f"2026-12-28T00:00:00.{i:09d}Z INFO confidential-value", flush=True)
sys.stdout.write("2026-12-28T00:00:01.000Z ERROR " + "x" * 200000 + "never-expose")
"""

        def logs(argv, **kwargs):
            self.assertEqual(argv[:-1], ["docker", "logs", "--timestamps", "--tail", "all"])
            return launch([sys.executable, "-c", child], **kwargs)
        with patch("lib.runtime.subprocess.Popen", side_effect=logs):
            runtime.archive_events(items, path.parent)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertTrue(path.read_bytes().startswith(previous))
        entries = list(map(json.loads, path.read_text().splitlines()[1:]))
        self.assertEqual(len(entries), 481 * len(items))
        for name in runtime.SERVICES:
            self.assertEqual(sum(e["service"] == name for e in entries), 481)
        self.assertEqual([e["at"] for e in entries], sorted(e["at"] for e in entries))
        self.assertNotIn("confidential-value", path.read_text())
        self.assertNotIn("never-expose", path.read_text())
        self.assertEqual(entries[-1]["level"], "error")

    def test_archive_failure_cannot_truncate_existing_history(self):
        panel, _, state = self.removal_fixture()
        path = self.base / "logs/services.jsonl"
        path.write_bytes(b'{"event":"redacted"}\n')
        before = path.read_bytes()

        def failed(*args):
            yield {"at": "2026-12-28T01:00:01.000Z", "level": "info", "event": "redacted"}
            raise c.Failure("log_read_failed")
        with patch("lib.runtime.events", side_effect=failed), self.assertRaisesRegex(c.Failure, "log_read_failed"):
            self.uninstall(panel, state)
        panel.compose.assert_not_called()
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(list(path.parent.iterdir()), [path])

    def test_upgrade_preflight_fails_before_stopping_and_creating_snapshot(self):
        panel, items, _ = self.removal_fixture()
        panel.rel = self.rel
        panel.images = Mock()
        target = Mock(rel=dict(self.rel, version="2026.12.28"))
        items["api"]["HostConfig"]["LogConfig"]["Type"] = "none"
        with patch("lib.snapshots.cold_snapshot") as backup, \
                self.assertRaisesRegex(c.Failure, "log_driver_unsupported"):
            snapshots.transition(panel, target, True)
        backup.assert_not_called()
        panel.compose.assert_not_called()
        self.assertFalse((self.base / "transaction.json").exists())

    def test_logs_unavailable_during_recovery_preserve_pending_transaction(self):
        panel, items, state = self.removal_fixture()
        items["postgres"]["HostConfig"]["LogConfig"]["Type"] = "none"
        tx = {"before": "original", "target": "2026.12.28", "running": True}
        c.save(self.base / "transaction.json", tx)
        with patch("lib.snapshots.checked_snapshot", return_value=(Mock(), self.tar)), \
                patch("lib.snapshots.Runtime", return_value=panel), \
                patch("lib.snapshots.swap_data") as replace, \
                self.assertRaisesRegex(c.Failure, "log_driver_unsupported"):
            snapshots.recover(self.base, state)
        panel.compose.assert_not_called()
        replace.assert_not_called()
        self.assertEqual(c.read(self.base / "transaction.json"), tx)

    def test_heartbeat_is_required_even_when_containers_run(self):
        panel = object.__new__(runtime.Runtime)
        panel.rel = self.rel
        item = {"State": {"StartedAt": "2026-12-27T10:00:00.000Z"}}
        panel.inventory = Mock(return_value={name: item for name in runtime.SERVICES})
        panel.check_service = Mock()
        panel.sql = Mock(return_value="t\nt\nt\nf")
        with self.assertRaisesRegex(c.Failure, "worker_heartbeat_missing"):
            panel.health()

    def test_backup_owner_scope_and_archive_corruption(self):
        c.atomic(self.base / "snapshot.key", secrets.token_bytes(32))
        sid = snapshots.snapshot_id()
        folder = self.base / "snapshots" / sid
        folder.mkdir()
        archive = folder / "data.tar"
        archive.write_bytes(b"old")
        st = dict(self.rel, owner=secrets.token_hex(16))
        meta = dict(st, instance=self.base.name, backup_id=sid, database_major=16, sha256=c.digest(archive))
        with patch("lib.snapshots.private_file"), patch("lib.snapshots.trusted_dir"):
            c.save(folder / "metadata.json", {"payload": meta, "mac": snapshots.verify_key(self.base, meta)})
            with self.assertRaisesRegex(c.Failure, "snapshot_incompatible"):
                snapshots.checked_snapshot(self.base, dict(st, owner="other"), sid)
            archive.write_bytes(b"changed")
            with self.assertRaisesRegex(c.Failure, "snapshot_corrupt"):
                snapshots.checked_snapshot(self.base, st, sid)
            meta["sha256"] = c.digest(archive)
            c.save(folder / "metadata.json", {"payload": meta, "mac": "0" * 64})
            with self.assertRaisesRegex(c.Failure, "snapshot_metadata_invalid"):
                snapshots.checked_snapshot(self.base, st, sid)

    def test_failed_upgrade_calls_recover_or_reports_inconsistent(self):
        current, candidate = Mock(), Mock()
        current.base = self.base
        current.rel = self.rel
        candidate.rel = dict(self.rel, version="2026.12.27-rc.2")
        candidate.up.side_effect = c.Failure("api_release_mismatch")
        sid = snapshots.snapshot_id()
        with patch("lib.snapshots.cold_snapshot", return_value=sid), patch("lib.snapshots.recover") as recovery:
            recovery.return_value = current
            with self.assertRaisesRegex(c.Failure, "upgrade_rolled_back") as failure:
                snapshots.transition(current, candidate, True)
            self.assertTrue(failure.exception.fields["rolled_back"])
            self.assertEqual(failure.exception.fields["backup_id"], sid)
            self.assertTrue(recovery.called)
            (self.base / "transaction.json").unlink()
            recovery.side_effect = c.Failure("database_check_failed")
            with self.assertRaisesRegex(c.Failure, "recovery_required") as failure:
                snapshots.transition(current, candidate, True)
            self.assertFalse(failure.exception.fields["rolled_back"])
            self.assertTrue((self.base / "transaction.json").exists())

    def test_downgrade_requires_snapshot(self):
        panel, previous = Mock(), Mock()
        panel.rel = self.rel
        previous.rel = dict(self.rel, version="2026.12.26")
        with self.assertRaisesRegex(c.Failure, "upgrade_version_required"):
            snapshots.transition(panel, previous, True)
        panel.stop.assert_not_called()

    def test_cli_policy(self):
        self.assertTrue({"discover", "claim", "backup", "restore", "uninstall", "recover"} <= set(lifecycle.ACTIONS))
        compose = (BUNDLE / "compose.yaml").read_text()
        self.assertEqual(compose.count("ports:"), 1)
        self.assertIn("127.0.0.1:", compose)
        self.assertIn("pull_policy: never", compose)
        self.assertIn("XRAYC_REFRESH_COOKIE_SECURE: \"true\"", compose)
        for unwanted in ("network_mode: host", "/var/run/docker.sock", "privileged:", "/:/hostfs", "XRAYC_NODE_TOKEN"):
            self.assertNotIn(unwanted, compose)


if __name__ == "__main__":
    unittest.main()
