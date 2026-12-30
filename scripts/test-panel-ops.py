#!/usr/bin/env python3
"""在临时目录验证面板与普通安装的运维密钥生命周期，无外部连接或 Docker 启停。
实际使用磁盘和快照归档。单机非 root 测试仅将权限检查的 uid 映射成当前用户。
"""
import base64
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BUNDLE = ROOT / "deploy/panel"
sys.path.insert(0, str(BUNDLE))
from lib import common, runtime, snapshots


class OpsCredentials(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.base = self.tmp / "panel"
        self.key = self.base / "data/secrets/ops-key"
        self.bundle = self.tmp / "bundle"

        # 不需要测试机具有 root 权限，保留真实的文件、链接数与权限校验。
        check_file = common.private_file

        def check_local(path, uid=0):
            check_file(path, os.geteuid())

        for name in ("common", "runtime", "snapshots"):
            for attr, option in [("trusted_dir", {"return_value": None}), ("private_file", {"side_effect": check_local})]:
                handle = patch(f"lib.{name}.{attr}", **option)
                handle.start()
                self.addCleanup(handle.stop)
        handle = patch("lib.common.platform.machine", return_value="aarch64")
        handle.start()
        self.addCleanup(handle.stop)
        handle = patch("lib.common.os.chown")
        handle.start()
        self.addCleanup(handle.stop)

    def release(self, version, *, legacy=False):
        folder = self.bundle / version
        (folder / "lib").mkdir(parents=True)
        for name in common.LAUNCHERS:
            shutil.copyfile(BUNDLE / name, folder / name)
        if legacy:
            (folder / "compose.yaml").write_text("services: {}\n")
        tar = folder / "images.tar"
        tar.write_bytes(b"synthetic images")
        common.save(folder / "release.json", {
            "product_id": "xrayc", "contract_version": 1, "architecture": common.arch(),
            "version": version, "migration_version": "202610060003", "images_tar_sha256": common.digest(tar),
            "images": {role: {"id": "sha256:" + str(i) * 64, "ref": f"example.test/{role}:v1"}
                       for i, role in enumerate(("app", "web", "postgres"))},
        })
        return folder

    def setup_runtime(self, *, legacy=False):
        state = common.new_instance(self.base, self.release("1.0.0", legacy=legacy), None, None)
        (self.base / "data/postgres/PG_VERSION").write_text("16\n")
        state["phase"] = "installed"
        common.save(self.base / "state.json", state)
        return runtime.Runtime(self.base, state)

    def test_new_instance_and_key_validation(self):
        with patch.dict(os.environ, DATABASE_MAX_CONNECTIONS="7", DATABASE_ACQUIRE_TIMEOUT_SECONDS="bad"):
            panel = self.setup_runtime()
        self.assertEqual(panel.env["DATABASE_MAX_CONNECTIONS"], "7")
        self.assertNotIn("DATABASE_ACQUIRE_TIMEOUT_SECONDS", panel.env)
        self.assertNotIn("XRAYC_OPS_ENCRYPTION_KEY", panel.env)
        self.assertTrue(panel.needs_ops_key)
        panel.validate_data()
        raw = self.key.read_bytes()
        self.assertEqual(len(base64.urlsafe_b64decode(raw + b"=")), 32)
        self.assertEqual(self.key.stat().st_mode & 0o777, 0o400)
        panel.upgrade_key(panel, create=True)
        self.assertTrue(self.key.read_bytes() == raw)
        self.key.unlink()
        with self.assertRaisesRegex(common.Failure, "ops_key_missing"):
            panel.upgrade_key(panel, create=True)
        with self.assertRaisesRegex(common.Failure, "ops_key_missing"):
            panel.validate_data()
        common.atomic(self.key, b"x" * 31)
        with self.assertRaisesRegex(common.Failure, "ops_key_invalid"):
            panel.validate_data()
        self.key.unlink()
        self.key.symlink_to(self.base / "data/secrets/api-jwt")
        with self.assertRaisesRegex(common.Failure, "unsafe_private_file"):
            panel.upgrade_key(panel)

    def test_legacy_upgrade_and_snapshots_keep_matched_secrets(self):
        old = self.setup_runtime(legacy=True)
        self.key.unlink()
        old.validate_data()
        before = {f.name: f.read_bytes() for f in self.key.parent.iterdir()}
        rel = common.keep_release(self.base, self.release("1.0.1"))
        new = runtime.Runtime(self.base, dict(old.state, version=rel["version"]))
        new.upgrade_key(old)
        self.assertFalse(self.key.exists())
        # 先备份旧版本，再进行第一次升级；出错后恢复原始数据树。
        snap = snapshots.cold_snapshot(old)
        new.upgrade_key(old, create=True)
        new.validate_data()
        for name, value in before.items():
            self.assertTrue((self.key.parent / name).read_bytes() == value)
        new_key = self.key.read_bytes()
        updated = snapshots.cold_snapshot(new)
        original, archive = snapshots.checked_snapshot(self.base, new.state, snap)
        snapshots.swap_data(self.base, archive)
        original.validate_data()
        self.assertFalse(self.key.exists())
        recovered, archive = snapshots.checked_snapshot(self.base, old.state, updated)
        snapshots.swap_data(self.base, archive)
        recovered.validate_data()
        self.assertTrue(self.key.read_bytes() == new_key)

    def test_shared_compose_settings(self):
        for rel in ("deploy/panel/compose.yaml", "deploy/install/aio.compose.yml",
                    "deploy/install/backend.compose.yml", "docker-compose.yml"):
            text = (ROOT / rel).read_text()
            self.assertEqual(text.count("DATABASE_MAX_CONNECTIONS:"), 4)
            self.assertEqual(text.count("DATABASE_ACQUIRE_TIMEOUT_SECONDS:"), 4)
            self.assertEqual(text.count("DATABASE_IDLE_TIMEOUT_SECONDS:"), 4)
            if rel == "docker-compose.yml":
                self.assertEqual(text.count("XRAYC_OPS_ENCRYPTION_KEY:"), 4)
            else:
                self.assertEqual(text.count("XRAYC_OPS_ENCRYPTION_KEY_FILE: /run/ops-key"), 2)
                self.assertEqual(text.count("/secrets/ops-key:/run/ops-key:ro"), 2)

    def run_install(self, command, *, success=True):
        script = 'source scripts/lib/install/common.sh\n' + command
        runner = self.tmp / "invoke.sh"
        runner.write_text(script)
        reply = subprocess.run(["bash", str(runner)], cwd=ROOT, capture_output=True,
                               env={"PATH": os.environ["PATH"], "D": str(self.tmp)})
        self.assertEqual(reply.returncode == 0, success)
        return reply

    def test_install_helper_reuses_and_refuses_dangerous_replacement(self):
        self.run_install('ensure_install_ops_key "$D/root"')
        key = self.tmp / "root/secrets/ops-key"
        generated = key.read_bytes()
        self.assertEqual(len(base64.b64decode(generated)), 32)
        self.run_install('ensure_install_ops_key "$D/root"')
        self.assertTrue(generated == key.read_bytes())
        copy = self.tmp / "copy"
        common.atomic(copy, secrets.token_urlsafe(32).encode())
        use_copy = 'XRAYC_INSTALL_OPS_KEY_FILE="$D/copy" ensure_install_ops_key "$D/root"'
        self.run_install(use_copy, success=False)
        self.assertTrue(generated == key.read_bytes())
        key.unlink()
        (self.tmp / "root/docker-compose.yml").write_text("XRAYC_OPS_ENCRYPTION_KEY_FILE: /run/ops-key")
        self.run_install('ensure_install_ops_key "$D/root"', success=False)
        self.assertFalse(key.exists())
        self.run_install(use_copy)
        self.assertTrue(copy.read_bytes() == key.read_bytes())
        key.unlink()
        key.symlink_to(copy)
        self.run_install(use_copy, success=False)

    def test_aio_and_backend_preserve_old_credentials_across_reinstall(self):
        # 仅在临时副本中重定向两个角色的前缀；Docker、端口检查和联网全部用空函数隔离。
        for role in ("aio", "backend"):
            src = ROOT / "scripts/lib/install" / (role + ".sh")
            dest = self.tmp / src.relative_to(ROOT)
            dest.parent.mkdir(exist_ok=True, parents=True)
            body = src.read_text().replace("/opt/xrayc-" + role, '"$D"/' + role)
            self.assertNotIn("/opt/", body)
            dest.write_text(body)
            template = Path("deploy/install") / (role + ".compose.yml")
            (self.tmp / template.parent).mkdir(exist_ok=True, parents=True)
            shutil.copyfile(ROOT / template, self.tmp / template)
            directory = self.tmp / role
            directory.mkdir()
            original = secrets.token_urlsafe(32).encode()
            common.atomic(directory / ".env", original)
            command = f"""
              source "$D/scripts/lib/install/{role}.sh"
              require_docker() {{ :; }}
              port_guard() {{ :; }}
              docker() {{ :; }}
              wait_http_200() {{ :; }}
              PANEL_DOMAIN=panel.example.test
              install_{role}
            """
            first = self.run_install(command)
            key = (directory / "secrets/ops-key").read_bytes()
            second = self.run_install(command)
            self.assertTrue((directory / ".env").read_bytes() == original)
            self.assertTrue((directory / "secrets/ops-key").read_bytes() == key)
            output = first.stdout + first.stderr + second.stdout + second.stderr
            self.assertFalse(original in output or key.rstrip() in output)


if __name__ == "__main__":
    unittest.main()
