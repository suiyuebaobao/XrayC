#!/usr/bin/env python3
"""离线清单与独立验签器回归。只用临时密钥和合成 Docker / OCI 元数据。
不执行 Docker，不连接服务器，也不将这些测试夹具当作 Linux 安装验收。
"""
from __future__ import annotations

import hashlib
import io
import json
from copy import deepcopy
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
PANEL = Path(__file__).resolve().parent / "panel"
sys.path.insert(0, str(PANEL))
import package
import verify
from images import digest_of

VERSION = "2026.12.27-rc.1"
STABLE = "2026.12.28"
RELEASE_URL = "https://downloads.example.test/xrayc/" + STABLE


def add(tar, name, data):
    item = tarfile.TarInfo(name)
    item.size = len(data)
    tar.addfile(item, io.BytesIO(data))


def blob(tar, value):
    raw = json.dumps(value).encode()
    digest = digest_of(raw)
    name = "blobs/sha256/" + digest[7:]
    add(tar, name, raw)
    return digest, name


def test_images(path, arch, oci=False, env=None):
    path.mkdir()
    records, index, images = [], [], {}
    with tarfile.open(path / "images.tar", "w") as archive:
        for role, version in zip(verify.ROLES, [VERSION, "2.11.9", "16.16"]):
            ref = f"xrayc/panel-{role}:{VERSION}-{arch}"
            layer, layer_name = blob(archive, [role])
            config, name = blob(archive, {
                "architecture": arch, "os": "linux", "config": {"Env": env or []},
                "rootfs": {"diff_ids": [layer]},
            })
            ident = config
            if oci:
                ident, _ = blob(archive, {"config": {"digest": config}, "layers": [{"digest": layer}]})
                child, _ = blob(archive, {"manifests": [{"digest": ident}]})
                index.append({"digest": child, "annotations": {"io.containerd.image.name": "docker.io/" + ref}})
                ident = child
            images[role] = {"ref": ref, "id": ident, "version": version}
            records.append({"RepoTags": [ref], "Config": name, "Layers": [layer_name]})
        if oci:
            add(archive, "index.json", json.dumps({"manifests": index}).encode())
        add(archive, "manifest.json", json.dumps(records).encode())
    (path / "images.json").write_text(json.dumps(images))


class Packaging(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = tempfile.TemporaryDirectory()
        cls.root = Path(cls.base.name)
        cls.private = cls.root / "signing.pem"
        cls.public = cls.root / "pub.pem"
        subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:3072",
                        "-out", str(cls.private)], check=True, capture_output=True)
        cls.private.chmod(0o600)
        cls.public.write_bytes(subprocess.check_output(["openssl", "pkey", "-pubout", "-in", str(cls.private)]))
        cls.scripts = cls.root / "scripts"
        (cls.scripts / "lib").mkdir(parents=True)
        for name in verify.LAUNCHERS:
            (cls.scripts / name).write_text("# synthetic\n")
        # 模拟源树混有敏感文件，交付包应只选取白名单。
        for name in (".env", "key.pem", "lib/debug.py", "logs.txt"):
            (cls.scripts / name).write_text("dummy-not-in-package")
        cls.source = cls.root / "input"
        cls.source.mkdir()
        test_images(cls.source / "amd64", "amd64")
        test_images(cls.source / "arm64", "arm64", oci=True)
        cls.bundle = cls.root / "release"
        cls.summary = package.build(cls.source, cls.bundle, VERSION, cls.private, "2026-12-27",
                                    None, launchers=cls.scripts)

    @classmethod
    def tearDownClass(cls):
        cls.base.cleanup()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=self.root)
        self.addCleanup(self.tmp.cleanup)
        self.local = Path(self.tmp.name)
        self.src = self.local / "upload"
        self.src.mkdir()
        for f in self.bundle.iterdir():
            (self.src / f.name).write_bytes(f.read_bytes())
        self.blob = self.src / verify.package_name("arm64")
        self.manifest = self.src / verify.MANIFEST
        self.dest = self.local / "install"

    def validate(self, arch="arm64", version=VERSION, key_id=None):
        return verify.verify(verify.Source(str(self.src)), self.public, version, self.dest, arch, key_id)

    def resign(self, edit=None):
        doc = json.loads(self.manifest.read_bytes())
        doc["checksums"]["arm64"] = hashlib.sha256(self.blob.read_bytes()).hexdigest()
        doc["artifact_sizes"]["arm64"] = self.blob.stat().st_size
        if edit:
            edit(doc)
        raw = package.canonical(doc)
        sig = subprocess.check_output(["openssl", "dgst", "-sha256", "-sign", str(self.private)], input=raw)
        self.manifest.write_bytes(raw)
        (self.src / verify.SIGNATURE).write_bytes(sig)
        (self.src / verify.CHECKSUMS).write_bytes(verify.checksum_list(raw, sig, doc["checksums"]))

    def test_signed_architectures_and_preinstalled_verifier(self):
        doc = json.loads(self.manifest.read_bytes())
        self.assertEqual(doc["supported_platforms"], ["linux/amd64", "linux/arm64"])
        self.assertEqual(doc["publication"], "candidate")
        self.assertTrue(doc["dependencies"]["docker_init"])
        self.assertEqual(doc["artifact_urls"], {"arm64": None, "amd64": None})
        self.assertEqual(set(f.name for f in self.src.iterdir()),
                         {verify.package_name(a) for a in verify.ARCHES} |
                         {verify.MANIFEST, verify.SIGNATURE, verify.CHECKSUMS})
        # 多架构清单允许只上传一份目标架构归档。
        (self.src / verify.package_name("amd64")).unlink()
        result = self.validate(key_id=self.summary["key_id"])
        self.assertTrue(result["verified"])
        payload = {p.relative_to(self.dest).as_posix() for p in self.dest.rglob("*") if p.is_file()}
        self.assertEqual(payload, verify.PACKAGE_FILES)
        self.assertTrue(all(not p.stat().st_mode & 0o077 for p in self.dest.rglob("*")))
        inner = json.loads((self.dest / "release.json").read_bytes())
        self.assertEqual(inner["images"], doc["images"]["arm64"])
        self.assertEqual(inner["migration_version"], doc["migration_version"])
        self.assertIsNone(inner["images"]["app"]["registry_digest"])
        self.assertNotEqual(inner["images"]["app"]["config_digest"], inner["images"]["app"]["id"])
        client = self.local / "preinstalled.py"
        client.write_bytes((PANEL / "verify.py").read_bytes())
        output = subprocess.check_output([
            sys.executable, "-I", str(client), "--source", str(self.bundle), "--version", VERSION,
            "--public-key", str(self.public), "--arch", "amd64", "--dest", str(self.local / "amd"),
        ])
        self.assertEqual(json.loads(output)["architecture"], "amd64")

    def test_key_identity_and_version(self):
        with self.assertRaisesRegex(verify.Reject, "unexpected_public_key"):
            self.validate(key_id="sha256:" + "0" * 64)
        with self.assertRaisesRegex(verify.Reject, "wrong_version"):
            self.validate(version="2026.12.27-rc.2")
        with self.assertRaisesRegex(verify.Reject, "unsupported_architecture"):
            self.validate(arch="riscv64")
        self.assertFalse(self.dest.exists())

    def test_uploaded_key_needs_a_separately_pinned_identity(self):
        key = self.src / "provided.pem"
        key.write_bytes(self.public.read_bytes())
        origin = verify.Source(str(self.src))
        with self.assertRaisesRegex(verify.Reject, "independent_trust_required"):
            verify.verify(origin, key, VERSION, self.dest, "arm64")
        result = verify.verify(origin, key, VERSION, self.dest, "arm64", self.summary["key_id"])
        self.assertTrue(result["verified"])

    def test_verify_signature_before_parsing_manifest(self):
        self.manifest.write_bytes(b"{")
        with self.assertRaisesRegex(verify.Reject, "signature_rejected"):
            self.validate()
        self.assertFalse(self.dest.exists())

    def test_corrupt_signature(self):
        sig = self.src / verify.SIGNATURE
        sig.write_bytes(b"x" * sig.stat().st_size)
        with self.assertRaisesRegex(verify.Reject, "signature_rejected"):
            self.validate()

    def test_corrupt_checksum_list_and_bundle(self):
        sums = self.src / verify.CHECKSUMS
        previous = sums.read_bytes()
        sums.write_bytes(previous + b"\n")
        with self.assertRaisesRegex(verify.Reject, "checksum_file_mismatch"):
            self.validate()
        sums.write_bytes(previous)
        data = bytearray(self.blob.read_bytes())
        data[8] ^= 1
        self.blob.write_bytes(data)
        with self.assertRaisesRegex(verify.Reject, "checksum_mismatch"):
            self.validate()
        self.blob.write_bytes(data[:-1])
        with self.assertRaisesRegex(verify.Reject, "truncated_file"):
            self.validate()
        self.assertFalse(self.dest.exists())

    def test_reject_even_signed_bad_paths_links_duplicates(self):
        for name, kind in [("../leak", tarfile.REGTYPE), ("/leak", tarfile.REGTYPE),
                           ("panelctl.py", tarfile.SYMTYPE), ("images.tar", tarfile.LNKTYPE),
                           ("panelctl.py", tarfile.REGTYPE)]:
            with self.subTest(name=name, kind=kind):
                with tarfile.open(self.blob, "w:gz") as bundle:
                    member = tarfile.TarInfo(name)
                    member.type = kind
                    bundle.addfile(member)
                    if name == "panelctl.py" and kind == tarfile.REGTYPE:
                        bundle.addfile(member)
                self.resign()
                with self.assertRaisesRegex(verify.Reject, "unsafe_archive_member"):
                    self.validate()
                self.assertFalse(self.dest.exists())

    def test_signed_architecture_substitution(self):
        self.blob.write_bytes((self.src / verify.package_name("amd64")).read_bytes())
        def swap(doc):
            doc["artifacts"]["arm64"]["images_tar_sha256"] = doc["artifacts"]["amd64"]["images_tar_sha256"]
            doc["artifacts"]["arm64"]["images_tar_bytes"] = doc["artifacts"]["amd64"]["images_tar_bytes"]
        self.resign(swap)
        with self.assertRaisesRegex(verify.Reject, "release_mismatch"):
            self.validate()
        self.assertFalse(self.dest.exists())

    def test_preexisting_directory_is_untouched(self):
        self.dest.mkdir()
        marker = self.dest / "existing"
        marker.write_text("original")
        with self.assertRaisesRegex(verify.Reject, "destination_exists"):
            self.validate()
        self.assertEqual(marker.read_text(), "original")

    def test_candidate_never_passes_the_production_gate(self):
        with self.assertRaisesRegex(verify.Reject, "not_published"):
            verify.verify(verify.Source(str(self.src)), self.public, VERSION, self.dest, "arm64",
                          require_published=True)
        self.assertFalse(self.dest.exists())

    def test_real_entrypoint_can_import_verified_files_without_docker(self):
        output = self.local / "actual-launchers"
        package.build(self.source, output, VERSION, self.private, "2026-12-27", None)
        result = verify.verify(verify.Source(str(output)), self.public, VERSION, self.dest, "amd64")
        self.assertEqual(result["publication"], "candidate")
        cmd = [sys.executable, "-I", str(self.dest / "panelctl.py"), "--help"]
        help_text = subprocess.check_output(cmd, env={"PATH": ""}, text=True)
        self.assertIn("upgrade", help_text)
        self.assertIn("claim", help_text)

    def test_https_source_is_caller_bound_and_no_redirect(self):
        for bad in ("http://example.test", "https://user@example.test", "https://example.test/#x",
                    "https://example.test/../x", "https://example.test/file?query",
                    "https://example.test:65536/x", "https://example.test//xrayc",
                    "https://example.test/%2f", "https://example.test/?"):
            with self.assertRaisesRegex(verify.Reject, "untrusted_url"):
                verify.Source(bad)
        with self.assertRaisesRegex(verify.Reject, "redirect_rejected"):
            verify.NoRedirect().redirect_request()
        base = "https://example.test/panels/" + VERSION
        with patch.object(verify.Source, "open", lambda _, name: (self.src / name).open("rb")):
            with self.assertRaisesRegex(verify.Reject, "wrong_download_origin"):
                verify.verify(verify.Source(base), self.public, VERSION, self.dest, "arm64")
            self.resign(lambda d: d["artifact_urls"].update(arm64=base + "/" + self.blob.name))
            result = verify.verify(verify.Source(base), self.public, VERSION, self.dest, "arm64")
            self.assertTrue(result["verified"])

    def test_no_redirect_or_content_transformation(self):
        for status, suffix, encoding in [(206, "", "identity"), (200, "/other", "identity"), (200, "", "gzip")]:
            with self.subTest(case=(status, suffix, encoding)), patch.object(verify, "build_opener") as opener:
                req = opener.return_value.open.return_value
                req.status = status
                req.geturl.return_value = RELEASE_URL + "/file" + suffix
                req.headers = {"Content-Encoding": encoding}
                with self.assertRaisesRegex(verify.Reject, "non_direct_download"):
                    verify.Source(RELEASE_URL).open("file")
                req.close.assert_called_once()

    def production_metadata(self):
        # 只供检查签过名的清单字段。真实 registry 回查与可解包制品由 registry 测试单独覆盖。
        d = json.loads(self.manifest.read_bytes())
        d.update(publication="published", version=STABLE)
        for a in verify.ARCHES:
            d["artifact_urls"][a] = RELEASE_URL + "/" + verify.package_name(a)
            for role, row in d["images"][a].items():
                row["repository"] = "registry.example.test/xrayc/panel-" + role
                row["ref"] = row["repository"] + ":" + STABLE + "-" + a
                row["registry_digest"] = digest_of(f"synthetic-manifest-{a}-{role}".encode())
                if role == "app":
                    row["version"] = STABLE
        return d

    def test_release_checks_both_oses_hosts_roles_and_digests(self):
        template = self.production_metadata()
        identity = self.summary["key_id"]
        verify.validate(template, STABLE, "arm64", identity)
        for mutate, reason in (
            (lambda d: d.update(product_id="other"), "unknown_product_or_contract"),
            (lambda d: d.update(contract_version=True), "unknown_product_or_contract"),
            (lambda d: d["artifact_urls"].update(amd64="http://other.example.test/" + STABLE + "/" +
                                                 verify.package_name("amd64")), "untrusted_url"),
            (lambda d: d["artifact_urls"].update(amd64="https://other.example.test/" + STABLE + "/" +
                                                 verify.package_name("amd64")), "invalid_artifact_url"),
            (lambda d: d["artifact_urls"].update(amd64=RELEASE_URL + "/" + self.blob.name),
             "invalid_artifact_url"),
            (lambda d: d["images"]["amd64"].pop("web"), "invalid_image_set"),
            (lambda d: d["images"]["amd64"]["web"].update(registry_digest=None), "missing_registry_digest"),
            (lambda d: d["images"]["amd64"]["web"].update(registry_digest="sha256:" + "0" * 64),
             "missing_registry_digest"),
            (lambda d: d["images"]["amd64"]["app"].update(repository="xrayc/panel-app"),
             "invalid_repository"),
            (lambda d: d["images"]["arm64"]["app"].update(version=VERSION), "image_version_mismatch"),
            (lambda d: d["images"]["amd64"]["app"].update(ref="xrayc/panel-app:latest"), "invalid_image"),
        ):
            doc = deepcopy(template)
            mutate(doc)
            with self.subTest(reason=reason), self.assertRaisesRegex(verify.Reject, reason):
                verify.validate(doc, STABLE, "arm64", identity)

    def test_formal_signer_must_differ_from_rc_and_require_an_independent_pin(self):
        meta = self.production_metadata()
        self.resign(lambda d: d.update(meta))
        with self.assertRaisesRegex(verify.Reject, "pinned_identity_required"):
            verify.verify(verify.Source(str(self.src)), self.public, STABLE,
                          self.dest, "arm64", require_published=True)
        with patch.object(verify, "CANDIDATE_KEY_ID", self.summary["key_id"]):
            with self.assertRaisesRegex(verify.Reject, "candidate_signer_not_allowed"):
                verify.verify(verify.Source(str(self.src)), self.public, STABLE,
                              self.dest, "arm64", self.summary["key_id"], require_published=True)
        with patch.object(package, "CANDIDATE_KEY_ID", self.summary["key_id"]):
            with self.assertRaisesRegex(verify.Reject, "candidate_signer_not_allowed"):
                package.build(self.source, self.dest, STABLE, self.private, "2026-12-28", RELEASE_URL,
                              launchers=self.scripts, published=True)
        self.assertFalse(self.dest.exists())

    def test_release_url_must_name_the_requested_version(self):
        for base in ("https://example.test/latest", RELEASE_URL + "/current"):
            with self.assertRaisesRegex(verify.Reject, "invalid_artifact_url"):
                package.build(self.source, self.dest, STABLE, self.private, "2026-12-28", base,
                              launchers=self.scripts, published=True)
        self.assertFalse(self.dest.exists())

    def test_refuse_bad_docker_metadata_and_image_secrets(self):
        for tag, why in [("tag", "image_tag_mismatch"), ("id", "docker_image_id_mismatch"),
                         ("arch", "image_platform_mismatch"), ("env", "image_contains_secret_environment")]:
            with self.subTest(tag=tag):
                images = self.local / tag / "arm64"
                images.parent.mkdir()
                test_images(images, "amd64" if tag == "arch" else "arm64",
                            env=["EXAMPLE_PASSWORD=dummy"] if tag == "env" else [])
                meta = images / "images.json"
                if tag == "tag":
                    meta.write_text(meta.read_text().replace(VERSION + "-arm64", "latest"))
                elif tag == "id":
                    data = json.loads(meta.read_text())
                    data["web"]["id"] = "sha256:" + "0" * 64
                    meta.write_text(json.dumps(data))
                elif tag == "arch":
                    # 保持归档标签一致，只让真正的配置平台位与声称的平台不同。
                    meta.write_text(meta.read_text().replace("amd64", "arm64"))
                    with tarfile.open(images / "images.tar") as src, tarfile.open(images / "copy.tar", "w") as dst:
                        for member in src:
                            content = src.extractfile(member).read()
                            if member.name == "manifest.json":
                                content = content.replace(b"amd64", b"arm64")
                            add(dst, member.name, content)
                    (images / "copy.tar").replace(images / "images.tar")
                with self.assertRaisesRegex(verify.Reject, why):
                    package.build(images.parent, self.dest, VERSION, self.private, "2026-12-27",
                                  None, launchers=self.scripts)
                self.assertFalse(self.dest.exists())

    def test_manifest_install_contract(self):
        import re
        doc = json.loads(self.manifest.read_bytes())
        url = doc["environment_schema"]["properties"]["public_url"]
        self.assertEqual(url["maxLength"], 261)
        self.assertTrue(re.fullmatch(url["pattern"], "https://panel.example.test"))
        for bad in ["https://127.0.0.1", "http://panel.example.test", "https://demo.example.test:443",
                    "https://invalid-.test", "https://example.test/path", "https://user@example.test"]:
            self.assertFalse(re.fullmatch(url["pattern"], bad))
        self.assertTrue(doc["operations"]["uninstall_preserves_data"])
        self.assertEqual(doc["operations"]["required_options"]["restore"], ["--backup"])
        self.assertEqual(doc["operations"]["ready"], {"ok": True, "state": "running", "healthy": True})

    def test_reject_permission_and_publication_mistakes(self):
        key = self.local / "loose.pem"
        key.write_bytes(b"unused")
        key.chmod(0o644)
        with self.assertRaisesRegex(verify.Reject, "unsafe_private_key_permissions"):
            package.build(self.source, self.dest, VERSION, key, "2026-12-27", None, launchers=self.scripts)
        with self.assertRaisesRegex(verify.Reject, "incomplete_published_release"):
            package.build(self.source, self.dest, VERSION, self.private, "2026-12-27", None,
                          launchers=self.scripts, published=True)
        self.assertFalse(self.dest.exists())


if __name__ == "__main__":
    unittest.main()
