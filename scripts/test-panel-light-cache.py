#!/usr/bin/env python3
"""本地层复用测试。临时归档、模拟实例与 Docker CLI 回应，绝不连接真实引擎。
覆盖旧完整安装、主版本回退、已有坏层、链接和目录、Docker 镜像白名单。
"""
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/panel"))
import light_cache as cache
from verify import Reject

VERSION = "2026.12.28"
PANEL_REF = "ghcr.io/suiyuebaobao/xrayc/panel-web:2026.12.28-arm64"


def digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def layer(raw, offset):
    return {"digest": digest(raw), "size": len(raw), "tar_offset": offset,
            "offset": 1024, "length": len(raw) + 10}


def archive(*pairs):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:") as out:
        for row, blob in pairs:
            item = tarfile.TarInfo("blobs/sha256/" + row["digest"][7:])
            item.size = len(blob)
            out.addfile(item, io.BytesIO(blob))
    return data.getvalue()


def private(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())
    path.chmod(0o600)
    return path


class LayerReuse(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.root = self.home / "panels"
        self.base = self.root / "sample"
        self.state = {"product_id": "xrayc", "contract_version": 1, "instance": "sample",
                      "owner": "f" * 32, "version": VERSION, "directory": str(self.base),
                      "phase": "installed", "architecture": "arm64"}
        private(self.base / "state.json", self.state)
        self.release = self.base / "releases" / VERSION
        self.current = self.release / "images.tar"
        self.x = layer(b"first", 3)
        self.y = layer(b"second", 19)
        self.z = layer(b"third", 41)
        self.target = io.BytesIO(b"." * 64)
        self.image_id = digest(b"application-config")
        self.source_id = digest(b"base-config")
        self.images = {"web": {"ref": PANEL_REF, "id": self.image_id,
                               "source_repository": "docker.io/library/caddy",
                               "source_digest": self.source_id}}
        private(self.release / "release.json", dict(self.state, images=self.images))

    def find(self, rows=None, **opts):
        return cache.reuse(self.target, rows or [self.x, self.y], root=self.root, instance="sample", **opts)

    def test_current_then_history_then_seed(self):
        private(self.current, archive((self.x, b"first")))
        older = private(self.base / "releases/2026.12.27-rc.4/images.tar",
                        archive((self.x, b"first"), (self.y, b"second")))
        private(self.base / "releases/2026.12.26/images.tar", archive((self.y, b"second")))
        seed = private(self.home / "seed.tar", archive((self.y, b"second"), (self.z, b"third")))
        snapshots = [(p, p.read_bytes(), p.stat().st_mtime_ns) for p in (self.current, older, seed)]
        progress = []
        with patch.object(cache, "_matching_bytes", wraps=cache._matching_bytes) as use:
            hits = self.find([self.x, self.y, self.z], seeds=[seed],
                             progress=lambda *event: progress.append(event))
            self.assertEqual(use.call_count, 3)
        self.assertEqual(hits, {self.x["digest"]: "instance", self.y["digest"]: "instance",
                                self.z["digest"]: "seed"})
        self.assertEqual([e[2] for e in progress], [5, 6, 5])
        self.assertEqual(self.target.getvalue()[3:8], b"first")
        self.assertEqual(self.target.getvalue()[19:25], b"second")
        self.assertEqual(self.target.getvalue()[41:46], b"third")
        for p, data, modified in snapshots:
            self.assertEqual((p.read_bytes(), p.stat().st_mtime_ns), (data, modified))

    def test_corrupt_layer_is_not_reused_even_if_same_name_and_size(self):
        private(self.current, archive((self.x, b"other"), (self.y, b"truncated")))
        self.assertEqual(self.find(), {})
        self.assertEqual(self.target.getvalue(), b"." * 64)
        seed = private(self.home / "seed.tar", archive((self.x, b"first")))
        self.assertEqual(self.find(seeds=seed), {self.x["digest"]: "seed"})

    def test_no_cache_and_multiple_seed_sources(self):
        with patch("light_cache.subprocess.run") as runner:
            self.assertFalse(cache.reuse(self.target, [self.x]))
            one = private(self.home / "known.tar", archive((self.x, b"first")))
            two = private(self.home / "other.tar", archive((self.y, b"second")))
            self.assertEqual(cache.reuse(self.target, [self.x, self.y], seeds=[one, one, two]),
                             {self.x["digest"]: "seed", self.y["digest"]: "seed"})
            runner.assert_not_called()

    def test_missing_seed_link_and_invalid_paths(self):
        seed = private(self.home / "known.tar", archive((self.x, b"first")))
        link = self.home / "redirect"
        link.symlink_to(self.home)
        self.current.symlink_to(seed)
        for path in [self.home / "missing", self.current, link / "known.tar", seed / "../known.tar"]:
            with self.subTest(path=path.name), self.assertRaises(Reject) as e:
                cache.reuse(self.target, [self.x], seeds=[path])
            self.assertNotIn(str(self.home), str(e.exception))
        with self.assertRaises(Reject):
            self.find()
        with self.assertRaises(Reject):
            cache.reuse(self.target, [self.x], root=self.root, instance="../sample")

    def test_reject_writable_state_and_other_instance(self):
        private(self.current, archive((self.x, b"first")))
        (self.base / "state.json").chmod(0o666)
        with self.assertRaisesRegex(Reject, "unsafe_cache_path"):
            self.find()
        for field, bad in [("instance", "other"), ("directory", "/another/dir"), ("contract_version", True),
                           ("owner", "unowned"), ("version", "../../other")]:
            private(self.base / "state.json", dict(self.state, **{field: bad}))
            with self.assertRaisesRegex(Reject, "foreign_instance"):
                self.find()
        private(self.base / "state.json", self.state)
        private(self.base / "transaction.json", {})
        with self.assertRaisesRegex(Reject, "recovery_required"):
            self.find()

    def test_uninstalled_data_retains_layers(self):
        private(self.base / "state.json", dict(self.state, phase="uninstalled"))
        private(self.current, archive((self.x, b"first")))
        self.assertEqual(self.find(), {self.x["digest"]: "instance"})

    def test_reject_seed_aliasing_destination(self):
        source = private(self.home / "seed.tar", archive((self.x, b"first")))
        with source.open("r+b") as out, self.assertRaisesRegex(Reject, "cache_is_destination"):
            cache.reuse(out, [self.x], seeds=[source])

    def test_cache_space_exhaustion_preserves_source(self):
        data = archive((self.x, b"first"))
        private(self.current, data)
        with patch("light_cache.tempfile.SpooledTemporaryFile",
                   side_effect=OSError(errno.ENOSPC, "private-path")), \
                self.assertRaisesRegex(Reject, "^cache_space_exhausted$"):
            self.find()
        self.assertEqual(self.target.getvalue(), b"." * 64)
        self.assertEqual(self.current.read_bytes(), data)

    def test_special_and_truncated_members_are_skipped(self):
        payload = io.BytesIO()
        with tarfile.open(fileobj=payload, mode="w:") as tar:
            link = tarfile.TarInfo("blobs/sha256/" + self.x["digest"][7:])
            link.type = tarfile.SYMTYPE
            link.linkname = "../../outside"
            tar.addfile(link)
        private(self.current, payload.getvalue())
        self.assertFalse(self.find())
        private(self.current, archive((self.x, b"first"))[:514])
        self.assertFalse(self.find())
        self.assertEqual(self.target.getvalue(), b"." * 64)

    def test_large_seed_stream(self):
        raw = b"X" * (cache.MIB * 3 + 1)
        row = layer(raw, 10)
        with self.current.open("wb") as f:
            f.write(archive((row, raw)))
        self.current.chmod(0o600)
        self.assertEqual(self.find([row]), {row["digest"]: "instance"})
        self.assertEqual(self.target.getvalue()[10:], raw)

    def test_cache_trust_before_docker(self):
        private(self.current, archive((self.x, b"first")))
        with patch("light_cache.subprocess.run") as runner:
            self.find([self.x], docker_cache=True, images=self.images)
            runner.assert_not_called()

    def test_docker_exact_ids_only_and_no_inherited_settings(self):
        calls = []
        official = "docker.io/library/caddy@" + self.source_id

        def engine(args, *, env, stdout, **kwargs):
            self.assertEqual(env["DOCKER_HOST"], "unix:///var/run/docker.sock")
            self.assertNotIn("OTHER_ENV", env)
            self.assertEqual(args[:2], ["docker", "image"])
            calls.append((args[2], args[-1]))
            if args[2] == "inspect":
                ident = {PANEL_REF: self.image_id, official: self.source_id}[args[-1]]
                return subprocess.CompletedProcess(args, 0, ident.encode() + b"\n")
            self.assertEqual(args[2], "save")
            layer_data = {self.image_id: (self.x, b"first"), self.source_id: (self.y, b"second")}
            stdout.write(archive(layer_data[args[-1]]))
            stdout.flush()
            return subprocess.CompletedProcess(args, 0)

        with patch.dict(os.environ, {"OTHER_ENV": "untrusted"}), \
                patch("light_cache.platform.system", return_value="Linux"), \
                patch("light_cache.subprocess.run", side_effect=engine):
            hits = self.find(docker_cache=True, images=self.images)
        self.assertEqual(hits, {self.x["digest"]: "docker", self.y["digest"]: "docker"})
        self.assertEqual(calls, [("inspect", PANEL_REF), ("save", self.image_id),
                                 ("inspect", official), ("save", self.source_id)])

    def test_docker_ignores_unrelated_and_conflicting_tags(self):
        unrelated = {"web": dict(self.images["web"], ref="other/foreign-business:latest",
                                 source_repository="other/foreign-business")}
        with patch("light_cache.platform.system", return_value="Linux"), \
                patch("light_cache.subprocess.run") as runner:
            self.assertFalse(cache.reuse(self.target, [self.x], images=unrelated, docker_cache=True))
            runner.assert_not_called()
            runner.return_value = subprocess.CompletedProcess([], 0, digest(b"conflict").encode())
            self.assertFalse(self.find(docker_cache=True))
            self.assertTrue(all(c.args[0][2] == "inspect" for c in runner.call_args_list))

    def test_docker_disabled_on_non_linux(self):
        with patch("light_cache.platform.system", return_value="Darwin"), \
                patch("light_cache.subprocess.run") as runner, self.assertRaisesRegex(Reject, "docker_cache_requires_linux"):
            cache.reuse(self.target, [self.x], docker_cache=True, images=self.images)
        runner.assert_not_called()

    def test_bad_offsets_and_duplicate_digests_rejected(self):
        for row in [dict(self.x, tar_offset=-1), dict(self.x, size=True), dict(self.x, digest="sha256:invalid")]:
            with self.assertRaisesRegex(Reject, "invalid_cache_layer"):
                cache.reuse(self.target, [row])
        with self.assertRaisesRegex(Reject, "invalid_cache_layer"):
            cache.reuse(self.target, [self.x, self.x])


if __name__ == "__main__":
    unittest.main()
