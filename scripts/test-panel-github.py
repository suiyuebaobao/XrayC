#!/usr/bin/env python3
"""离线验证 GitHub 发布工作流的输入锁定、版本留存、权限与 Pages 容量门禁。
使用内存应答，不创建仓库、推送容器或部署公开站点。
"""
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parent / "panel"))
import github_delivery as delivery
from verify import Reject

VERSION = "2026.12.28"


class Delivery(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.archive = self.root / "archive.json"
        self.archive.write_text("{}")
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
        with patch.object(delivery, "PAGE_LIMIT", 2), patch.object(delivery, "pins"), \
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
