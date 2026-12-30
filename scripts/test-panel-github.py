#!/usr/bin/env python3
"""离线验证 GitHub 发布工作流的输入锁定、版本留存、权限与 Pages 容量门禁。
使用内存应答，不创建仓库、推送容器或部署公开站点。
"""
from pathlib import Path
import base64
import hashlib
import json
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parent / "panel"))
import github_delivery as delivery
import package
from verify import Reject

VERSION = "2026.12.28"
NEW = "2026.12.29"
PROGRAM = b"synthetic bootstrap, never executed"
PIN = {"version": "1.0.0", "size": len(PROGRAM), "sha256": hashlib.sha256(PROGRAM).hexdigest()}


class Delivery(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.archive = self.root / "archive.json"
        self.archive.write_text("{}")
        self.policy = {"product_id": "xrayc", "contract_version": 1, "require_published": True,
                       "verifier_sha256": delivery.sha(Path(delivery.__file__).with_name("verify.py")),
                       "key_id": "sha256:" + "0" * 64}
        for v in (VERSION, NEW):
            policy = dict(self.policy, public_key=f"release-{v}.pem")
            if v == NEW:
                policy["light_bootstrap"] = PIN
            (self.root / f"{v}.json").write_text(json.dumps(policy))
        p = patch.object(delivery, "PINS", self.root)
        p.start()
        self.addCleanup(p.stop)

    def test_first_version_requires_no_published_inventory(self):
        with patch.object(delivery.Source, "small", side_effect=HTTPError("https://example.test", 404, "", {}, None)):
            self.assertEqual(delivery.previous_versions(VERSION, "1"), {VERSION: "1"})
            self.archive.write_text('{"2026.12.20":"42"}')
            with self.assertRaisesRegex(Reject, "cannot_confirm_archive"):
                delivery.previous_versions(VERSION, "1")

    def test_reject_site_errors_and_missing_history(self):
        with patch.object(delivery.Source, "small", side_effect=HTTPError("https://example.test", 500, "", {}, None)):
            with self.assertRaisesRegex(Reject, "cannot_confirm_archive"):
                delivery.previous_versions(VERSION, "15")
        with patch.object(delivery.Source, "small", return_value=b'{"2026.12.20":"42"}'):
            with self.assertRaisesRegex(Reject, "would_drop_published_version"):
                delivery.previous_versions(VERSION, "15")
            self.archive.write_text('{"2026.12.20":"42"}')
            self.assertEqual(delivery.previous_versions(VERSION, "15"),
                             {"2026.12.20": "42", VERSION: "15"})
            with self.assertRaisesRegex(Reject, "version_already_published"):
                delivery.previous_versions("2026.12.20", "42")

    def test_pages_capacity_stops_before_deploy(self):
        def fill(_identity, _version, directory):
            directory.mkdir(parents=True)
            (directory / "oversized").write_bytes(b"123")
        with patch.object(delivery, "PAGE_LIMIT", 2), \
                patch.object(delivery, "check_site"), patch.object(delivery, "fetch", side_effect=fill), \
                patch.object(delivery, "previous_versions", return_value={VERSION: "1"}):
            with self.assertRaisesRegex(Reject, "site_too_large"):
                delivery.pages(VERSION, "1", self.root / "site")

    def test_missing_or_extra_asset_cannot_be_published(self):
        for extra in ([], ["private.env"]):
            names = list(delivery.ARTIFACTS) + extra if extra else list(delivery.ARTIFACTS)[:-1]
            with patch.object(delivery, "gh", return_value={"tag_name": "panel-" + VERSION,
                             "assets": [{"name": x} for x in names]}):
                with self.assertRaisesRegex(Reject, "wrong_asset_set"):
                    delivery.fetch("123", VERSION, self.root / "out")
                self.assertFalse((self.root / "out").exists())

    def test_separate_legacy_and_light_asset_sets(self):
        classic = delivery.ARTIFACTS
        light = (*classic, delivery.LIGHT, delivery.LIGHT_SUM)
        for v, names, ok in [(VERSION, classic, True), (NEW, light, True), (VERSION, light, False),
                             (NEW, classic, False), (NEW, light[:-1], False), (NEW, light[1:], False),
                             (NEW, light + ("extra",), False), (NEW, light + (delivery.LIGHT,), False)]:
            def gh(path, output=None):
                if output:
                    output.write(b"x")
                    return
                return {"tag_name": "panel-" + v,
                        "assets": [{"name": n, "id": i, "state": "uploaded", "size": 1}
                                   for i, n in enumerate(names, 1)]}
            dest = self.root / (v if ok else "rejected")
            with self.subTest(v=v, names=names), patch.object(delivery, "gh", gh):
                if ok:
                    delivery.fetch("21", v, dest)
                    self.assertEqual({p.name for p in dest.iterdir()}, set(names))
                else:
                    with self.assertRaisesRegex(Reject, "wrong_asset_set"):
                        delivery.fetch("21", v, dest)
                    self.assertFalse(dest.exists())

    def test_delivery_origin_is_pinned_per_release(self):
        self.assertEqual(delivery.pins(VERSION).get("pages_root", delivery.PAGES), delivery.PAGES)
        path = self.root / (NEW + ".json")
        policy = json.loads(path.read_bytes())
        for bad in (None, delivery.DOWNLOADS + "/extra", "https://example.test"):
            path.write_text(json.dumps(dict(policy, pages_root=bad)))
            with self.assertRaisesRegex(Reject, "unapproved_pages_root"):
                delivery.pins(NEW)
        policy["pages_root"] = delivery.DOWNLOADS
        path.write_text(json.dumps(policy))
        with self.assertRaisesRegex(Reject, "missing_source_pin"):
            delivery.pins(NEW)
        path.write_text(json.dumps(dict(policy, source_commit="1" * 40)))
        self.assertEqual(delivery.pins(NEW)["pages_root"], delivery.DOWNLOADS)
        with self.assertRaisesRegex(Reject, "wrong_pages_workflow"):
            delivery.pages(NEW, "1", self.root / "blocked")

    def test_invalid_light_policy(self):
        path = self.root / (NEW + ".json")
        policy = json.loads(path.read_bytes())
        for item in (None, {}, dict(PIN, size=True), dict(PIN, size=0), dict(PIN, size=delivery.MIB + 1),
                     dict(PIN, version="1.0.0-rc.1"), dict(PIN, sha256="g" * 64)):
            path.write_text(json.dumps(dict(policy, light_bootstrap=item)))
            with self.subTest(item=item), self.assertRaisesRegex(Reject, "invalid_bootstrap_policy"):
                delivery.pins(NEW)

    def test_bootstrap_policy_and_checksum_required(self):
        dest = self.root / "release"
        dest.mkdir()
        for name in delivery.release_files(delivery.pins(NEW)):
            (dest / name).touch()
        checksum = f"{PIN['sha256']}  {delivery.LIGHT}\n".encode()
        for data, sums, doc, reason in [
                (PROGRAM[:-1], checksum, {}, "unexpected_light_bootstrap"),
                (PROGRAM.upper(), checksum, {}, "unexpected_light_bootstrap"),
                (PROGRAM, checksum.rstrip(), {}, "invalid_bootstrap_checksum"),
                (PROGRAM, checksum + b"extra", {}, "invalid_bootstrap_checksum"),
                (PROGRAM, checksum, {}, "bootstrap_policy_mismatch"),
                (PROGRAM, checksum, dict(light_bootstrap=dict(PIN, version="1.0.1")), "bootstrap_policy_mismatch"),
                (PROGRAM, checksum, dict(light_bootstrap=PIN), "missing_light_index")]:
            (dest / delivery.MANIFEST).write_text(json.dumps(doc))
            (dest / delivery.LIGHT).write_bytes(data)
            (dest / delivery.LIGHT_SUM).write_bytes(sums)
            with self.subTest(reason=reason), patch.object(delivery, "verify"), \
                    self.assertRaisesRegex(Reject, reason):
                delivery.check_site(dest, NEW)

    def test_offline_and_light_payloads_must_match(self):
        fixture = runpy.run_path(str(Path(__file__).with_name("test-panel-light-pack.py")))["fixture"]
        doc = package.contract(NEW, "2026-12-28", self.policy["key_id"])
        launchers = package.launcher_files(delivery.ROOT / "deploy/panel")
        for arch in delivery.ARCHES:
            fixture(self.root, arch, NEW)
            package.write_bundle(self.root / arch, self.root, arch, doc, launchers, None, light=True)
            delivery.check_ranges(self.root, doc, arch)
            index = doc["light"][arch]
            layer = index["layers"][0]
            previous = layer["digest"]
            layer["digest"] = "sha256:" + "0" * 64
            with self.assertRaisesRegex(Reject, "light_layer_digest_mismatch"):
                delivery.check_ranges(self.root, doc, arch)
            layer["digest"] = previous
            # 修改控制文件内容，不动归档头、映像或下载摘要。
            skeleton = bytearray(zlib.decompress(base64.b64decode(index["skeleton"])))
            skeleton[skeleton.index(launchers["panelctl.py"])] ^= 1
            index["skeleton"] = base64.b64encode(zlib.compress(skeleton)).decode()
            with self.assertRaisesRegex(Reject, "light_payload_mismatch"):
                delivery.check_ranges(self.root, doc, arch)

    def test_github_inputs_cannot_be_published_as_downloads(self):
        with patch.object(delivery, "gh", return_value={"tag_name": "panel-input-" + VERSION, "draft": False}):
            for draft in [True, False]:
                with self.assertRaisesRegex(Reject, "wrong_release"):
                    delivery.fetch("7", VERSION, self.root / "test", draft)

    def test_script_does_not_publish_from_local_checkout(self):
        with patch.object(delivery, "pins"), patch.dict("os.environ", clear=True), \
                patch.object(sys, "argv", ["release", "images", "--version", VERSION,
                                            "--release-id", "12", "--output", str(self.root / "out")]):
            with self.assertRaisesRegex(Reject, "manual_workflow_only"):
                delivery.main()

    def test_input_tampering_fails_before_local_commands(self):
        (self.root / "amd64").mkdir()
        (self.root / "amd64/images.tar").write_bytes(b"changed")
        with self.assertRaisesRegex(Reject, "unexpected_build_input"):
            delivery.check_inputs(self.root, VERSION, {"file_checksums": {"amd64-images.tar": "0"*64}})

    def test_unexpected_tag_never_overwrites_remote(self):
        with patch.object(delivery, "check_inputs"), patch.object(delivery, "pins"), \
                patch.object(delivery, "layout", return_value={"app": "sha256:"+"0"*64}), \
                patch.dict("os.environ", {"GITHUB_ACTOR": "test", "GITHUB_TOKEN": "example"}), \
                patch.object(delivery, "skopeo") as copy:
            copy.return_value.returncode = 0
            copy.return_value.stdout = b"other"
            with self.assertRaisesRegex(Reject, "tag_already_used"):
                delivery.push(VERSION, self.root, self.root / "receipt", self.root)
            self.assertEqual([args.args[0] for args in copy.call_args_list], ["login", "inspect"])


if __name__ == "__main__":
    unittest.main()
