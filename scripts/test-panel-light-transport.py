#!/usr/bin/env python3
"""轻量下载的协议、签名边界与故障隔离。全部使用本地临时文件及模拟 HTTP 响应。
验证不支持分段时不会读取整个响应、新旧归档一致，任何失败都不执行安装程序。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock
import zipfile
import zlib

sys.dont_write_bytecode = True
scripts = Path(__file__).resolve().parent
sys.path.insert(0, str(scripts / "panel"))

import build_light
import light
import light_transport as transport
import package
import verify

fixture = runpy.run_path(str(scripts / "test-panel-light-pack.py"))["fixture"]
ORIGIN = "https://dist.example.test/releases/2026.12.29"
ARCH = "amd64"
VERSION = "2026.12.29"


class Partial(io.BytesIO):
    def __init__(self, start, end, archive):
        super().__init__(archive[start:end+1])
        self.status = 206
        self.headers = {"Content-Range": f"bytes {start}-{end}/{len(archive)}",
                        "Content-Length": str(end-start+1)}

    def getheader(self, key, default=None):
        return self.headers.get(key, default)


class LightProtocol(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name).resolve()
        cls.source = cls.root / "new"
        cls.output = cls.root / "out"
        cls.previous = cls.root / "old"
        for a in verify.ARCHES:
            fixture(cls.source, a, VERSION)
            fixture(cls.previous, a, "2026.12.28")
        key = cls.root / "sign.pem"
        cls.pub = cls.root / "key.pem"
        subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt",
                        "rsa_keygen_bits:3072", "-out", str(key)], check=True, capture_output=True)
        key.chmod(0o600)
        cls.pub.write_bytes(subprocess.check_output(["openssl", "pkey", "-in", str(key), "-pubout"]))
        package.build(cls.source, cls.output, VERSION, key, "2026-12-28", ORIGIN, light=True)
        cls.raw = verify.json_object((cls.output / verify.MANIFEST).read_bytes())
        cls.bytes = (cls.output / verify.package_name(ARCH)).read_bytes()
        cls.key_id = verify.public_id(cls.pub.read_bytes())

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.doc = verify.json_object((self.output / verify.MANIFEST).read_bytes())
        self.meta = self.doc["light"][ARCH]
        self.opt = argparse.Namespace(root=self.work, instance=None, seed=[], docker_cache=False,
                                      max_download=None, action="prepare")
        self.conn = Mock()
        self.calls = []

        def getresponse():
            headers = self.conn.request.call_args.kwargs["headers"]
            self.assertEqual(headers["Accept-Encoding"], "identity")
            start, end = map(int, headers["Range"].removeprefix("bytes=").split("-"))
            self.calls.append((start, end))
            return Partial(start, end, self.bytes)

        self.conn.getresponse.side_effect = getresponse
        self.summary = dict(full_package_bytes=len(self.bytes), metadata_bytes=987,
                            download_bytes=987, downloaded_layers=0, layer_download_bytes=0)
        p = patch.object(transport.http.client, "HTTPSConnection", return_value=self.conn)
        p.start()
        self.addCleanup(p.stop)

    def assemble(self):
        with tempfile.TemporaryFile() as raw:
            light.transfer(self.opt, verify.Source(ORIGIN), self.doc, ARCH, raw, None, self.summary)
            if self.opt.action != "plan":
                transport.materialize(raw, self.work / "payload", self.doc, ARCH)

    def test_cold_transfer_all_layers_matches_old_offline_verifier(self):
        self.assemble()
        self.assertEqual(len(self.calls), 4)
        old = self.work / "full"
        verify.unpack(self.output / verify.package_name(ARCH), old, self.doc, ARCH)
        for name in verify.PACKAGE_FILES:
            self.assertEqual((old / name).read_bytes(), (self.work / "payload" / name).read_bytes())
        self.assertEqual(self.summary["download_bytes"], self.summary["planned_download_bytes"])

    def test_update_web_only_requests_exactly_one_range(self):
        self.opt.seed = [self.previous / ARCH / "images.tar"]
        self.assemble()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.summary["reused_by"], {"seed": 3})
        start, end = self.calls[0]
        self.assertEqual(end-start+1, self.summary["layer_download_bytes"])

    def test_repeated_install_has_no_data_requests(self):
        self.opt.seed = [self.source / ARCH / "images.tar"]
        self.assemble()
        self.conn.request.assert_not_called()
        self.assertEqual(self.summary["layer_download_bytes"], 0)

    def test_plan_and_budget_do_not_touch_installation(self):
        self.opt.action = "plan"
        self.assemble()
        self.assertGreater(self.summary["planned_download_bytes"], 987)
        self.opt.action = "upgrade"
        self.opt.max_download = self.summary["planned_download_bytes"] - 1
        with self.assertRaisesRegex(verify.Reject, "download_limit_exceeded"):
            self.assemble()
        self.conn.request.assert_not_called()
        self.assertFalse((self.work / "payload").exists())

    def test_missing_or_invalid_index_never_falls_back(self):
        with self.assertRaisesRegex(verify.Reject, "light_index_unavailable"):
            transport.decode_index({}, ARCH)
        self.meta["layers"][1]["offset"] = self.meta["layers"][0]["offset"]
        with self.assertRaisesRegex(verify.Reject, "invalid_layer_extent"):
            self.assemble()
        self.conn.request.assert_not_called()

    def test_reject_offsets_into_scripts(self):
        self.meta["layers"][0]["tar_offset"] = 512
        with self.assertRaises((verify.Reject, transport.tarfile.TarError)):
            self.assemble()
        self.conn.request.assert_not_called()

    def test_reject_expanding_metadata(self):
        self.meta["skeleton"] = base64.b64encode(zlib.compress(b"a"*5_000_000)).decode()
        with self.assertRaisesRegex(verify.Reject, "invalid_skeleton"):
            self.assemble()

    def test_reject_full_response_redirect_and_wrong_range_before_body(self):
        for status, headers in [(200, {}), (302, {}), (416, {}), (206, {"Location": "/moved"}),
                                (206, {"Content-Range": "bytes 0-2/9"}),
                                (206, {"Content-Encoding": "gzip"}), (206, {"Content-Length": "0"})]:
            row = self.meta["layers"][0]
            res = Partial(row["offset"], row["offset"]+row["length"]-1, self.bytes)
            res.status = status
            res.headers.update(headers)
            res.read = Mock(side_effect=AssertionError("body must not be read"))
            self.conn.getresponse.side_effect = lambda: res
            with self.assertRaisesRegex(verify.Reject, "range"):
                self.assemble()
            res.read.assert_not_called()

    def test_truncation_and_corruption_never_publish_payload(self):
        row = self.meta["layers"][0]
        res = Partial(row["offset"], row["offset"]+row["length"]-1, self.bytes)
        res.truncate(1)
        self.conn.getresponse.side_effect = lambda: res
        with self.assertRaisesRegex(verify.Reject, "incomplete_range"):
            self.assemble()
        self.assertFalse((self.work / "payload").exists())
        self.meta["layers"][0]["digest"] = "sha256:" + "a"*64
        self.conn.getresponse.side_effect = lambda: Partial(row["offset"], row["offset"]+row["length"]-1, self.bytes)
        with self.assertRaisesRegex(verify.Reject, "layer_digest_mismatch"):
            self.assemble()
        self.assertFalse((self.work / "payload").exists())

    def test_candidate_and_wrong_pin_rejected_before_network(self):
        pub = self.pub.read_bytes()
        for pin, why in [(self.key_id, "not_published"), ("sha256:" + "b"*64, "unexpected_public_key")]:
            with tempfile.TemporaryDirectory() as tmp, self.assertRaisesRegex(verify.Reject, why):
                transport.manifest(verify.Source(str(self.output)), VERSION, ARCH, pub, pin, Path(tmp))
        self.conn.request.assert_not_called()

    def test_cli_never_executes_after_download_error(self):
        self.opt.source = ORIGIN
        self.opt.action = "upgrade"
        self.opt.public_key = self.pub
        self.opt.key_id = self.key_id
        self.opt.version = VERSION
        self.opt.dest = None
        self.opt.mode = "light"
        with patch.object(light, "target_architecture", return_value=ARCH), \
                patch.object(light.platform, "system", return_value="Linux"), \
                patch.object(light.sys, "version_info", (3,12)), \
                patch.object(light, "local_instance", return_value=None), \
                patch.object(light, "manifest", return_value=(self.doc,987)), \
                patch.object(light, "launch") as execute:
            self.conn.getresponse.side_effect = TimeoutError()
            with self.assertRaises(TimeoutError):
                light.execute(self.opt, {})
            execute.assert_not_called()
            self.conn.close.assert_called_once()

    def test_bootstrap_contains_no_private_state(self):
        dest=self.work / "client.pyz"
        size, digest = build_light.bundle(dest)
        self.assertLess(size, 100000)
        self.assertEqual(digest, hashlib.sha256(dest.read_bytes()).hexdigest())
        with zipfile.ZipFile(dest) as archive:
            self.assertEqual(set(archive.namelist()), {"__main__.py", "verify.py", "light_cache.py",
                                                       "light_transport.py", "light.py"})
        with self.assertRaises(FileExistsError):
            build_light.bundle(dest)


if __name__ == "__main__":
    unittest.main()
