#!/usr/bin/env python3
"""离线包兼容与增量分层回归。只用临时身份、合成映像和工作目录。
独立按清单切片和复用已有层重组 tar，再与旧解压流程的每一字节对比。
"""
from __future__ import annotations

import base64
import gzip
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
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parent / "panel"))
import light_pack
import package
import verify

BEFORE = "2026.12.28"
AFTER = "2026.12.29"


def fixture(root, arch, version, *, legacy=False, corrupt=False, padding=b""):
    directory = root / arch
    directory.mkdir(parents=True)
    docker, metadata, oci = [], {}, []
    with tarfile.open(directory / "images.tar", "w") as tar:
        def add(name, data):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))

        def blob(raw, broken=False):
            digest = hashlib.sha256(raw).hexdigest()
            name = "blobs/sha256/" + digest
            add(name, raw[:-1] + b"!" if broken else raw)
            return name, {"digest": "sha256:" + digest, "size": len(raw)}

        # 基础层多次引用，内容跨越 I/O 边界且没有按 tar 块长对齐。
        shared, sd = blob(gzip.compress((b"base" * 111), mtime=0))
        if padding:
            blob(padding)
        for role, release in zip(verify.ROLES, (version, "2.11.9", "16.16")):
            ref = "test/panel-%s:%s-%s" % (role, version, arch)
            # 只修改第二版的 Web 层，其余两种镜像的层保持不变。
            name = (arch + role + (version if role == "web" else "")).encode()
            row = name + (b"." * (verify.MIB + 17) if role == "app" else b"0123")
            layer, ld = blob(row, broken=corrupt and role == "app")
            config, cfg = blob(package.canonical({
                "os": "linux", "architecture": arch,
                "rootfs": {"type": "layers", "diff_ids": [sd["digest"], ld["digest"]]},
                "config": {"Env": []},
            }))
            _, desc = blob(package.canonical({"schemaVersion": 2, "config": cfg, "layers": [sd, ld]}))
            desc["annotations"] = {"io.containerd.image.name": "docker.io/" + ref}
            oci.append(desc)
            docker.append({"Config": config, "RepoTags": [ref], "Layers": [shared, layer]})
            metadata[role] = {"id": cfg["digest"] if legacy else desc["digest"], "ref": ref, "version": release}
        add("manifest.json", package.canonical(docker))
        if not legacy:
            add("index.json", package.canonical({"schemaVersion": 2, "manifests": oci}))
            add("oci-layout", b'{"imageLayoutVersion":"1.0.0"}')
    (directory / "images.json").write_bytes(package.canonical(metadata))


class LightPack(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        cls.key = cls.root / "temporary.pem"
        cls.pub = cls.root / "public.pem"
        subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:3072",
                        "-out", str(cls.key)], capture_output=True, check=True)
        cls.key.chmod(0o600)
        cls.pub.write_bytes(subprocess.check_output(["openssl", "pkey", "-in", str(cls.key), "-pubout"]))
        cls.original = cls.root / "original"
        cls.current = cls.root / "current"
        for arch in verify.ARCHES:
            fixture(cls.original, arch, BEFORE)
        package.build(cls.original, cls.current, BEFORE, cls.key, "2026-12-28", None)
        cls.manifest = json.loads((cls.current / verify.MANIFEST).read_bytes())

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=self.root)
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)

    def assemble(self, output, manifest, arch, cache):
        index = manifest["light"][arch]
        self.assertEqual(index["format"], "oci-ranges-v1")
        self.assertEqual(len(index["layers"]), 4)
        skeleton = zlib.decompress(base64.b64decode(index["skeleton"], validate=True))
        self.assertLessEqual(len(skeleton), light_pack.MAX_SKELETON)
        clip = (output / verify.package_name(arch)).read_bytes()
        complete = gzip.decompress(clip)
        self.assertEqual(len(complete), index["tar_size"])
        self.assertEqual(hashlib.sha256(clip).hexdigest(), manifest["checksums"][arch])
        reconstructed = bytearray()
        pos = fetched = previous_end = 0
        for layer in index["layers"]:
            gap = layer["tar_offset"] - len(reconstructed)
            self.assertGreater(gap, 0)
            reconstructed.extend(skeleton[pos:pos+gap])
            pos += gap
            start = layer["offset"]
            self.assertGreater(start, previous_end)
            previous_end = start + layer["length"]
            self.assertLess(previous_end, len(clip))
            key = layer["digest"]
            if key not in cache:
                # 模拟严格 HTTP Range。独立片段无需上一段的字典和压缩头。
                body = clip[start:previous_end]
                self.assertEqual(body[-4:], b"\0\0\xff\xff")
                decoder = zlib.decompressobj(-15)
                data = decoder.decompress(body + b"\x03\0") + decoder.flush()
                self.assertTrue(decoder.eof)
                self.assertFalse(decoder.unused_data or decoder.unconsumed_tail)
                cache[key] = data
                fetched += 1
            self.assertEqual(len(cache[key]), layer["size"])
            self.assertEqual("sha256:" + hashlib.sha256(cache[key]).hexdigest(), key)
            reconstructed.extend(cache[key])
        reconstructed.extend(skeleton[pos:])
        self.assertEqual(len(reconstructed), index["tar_size"])
        self.assertTrue(reconstructed == complete)
        return fetched

    def test_two_platforms_rebuild_and_standard_gzip_compatibility(self):
        self.assertLessEqual((self.current / verify.MANIFEST).stat().st_size, verify.MIB)
        self.assertEqual(len(list(self.current.iterdir())), 5)
        for arch in verify.ARCHES:
            with self.subTest(arch=arch):
                self.assertEqual(self.assemble(self.current, self.manifest, arch, {}), 4)
                dest = self.work / arch
                verify.verify(verify.Source(str(self.current)), self.pub, BEFORE, dest, arch)
                self.assertTrue((self.original / arch / "images.tar").read_bytes() ==
                                (dest / "images.tar").read_bytes())

    def test_bootstrap_is_signed_and_old_verifier_accepts_both_architectures(self):
        dest = self.work / "with-client"
        package.build(self.original, dest, BEFORE, self.key, "2026-12-28", None,
                      bootstrap_version="1.0.0")
        raw = (dest / verify.MANIFEST).read_bytes()
        self.assertEqual(len(list(dest.iterdir())), 7)
        data = (dest / "xrayc-panel-light.pyz").read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        self.assertEqual(json.loads(raw)["light_bootstrap"],
                         {"version": "1.0.0", "sha256": digest, "size": len(data)})
        self.assertEqual((dest / "xrayc-panel-light.sha256").read_bytes(),
                         f"{digest}  xrayc-panel-light.pyz\n".encode())
        for arch in verify.ARCHES:
            verify.verify(verify.Source(str(dest)), self.pub, BEFORE, self.work / arch, arch)

    def test_web_change_needs_only_one_shared_layout_blob(self):
        for arch in verify.ARCHES:
            fixture(self.work / "src", arch, AFTER)
        nxt = self.work / "next"
        package.build(self.work / "src", nxt, AFTER, self.key, "2026-12-29", None, light=True)
        meta = json.loads((nxt / verify.MANIFEST).read_bytes())
        for arch in verify.ARCHES:
            with self.subTest(arch=arch):
                # 旧版即使没有索引也可从已有 images.tar 重用层。
                with tarfile.open(self.original / arch / "images.tar", "r") as src:
                    layer_names = {n for img in json.load(src.extractfile("manifest.json")) for n in img["Layers"]}
                    cache = {"sha256:" + n.split("/")[-1]: src.extractfile(n).read() for n in layer_names}
                self.assertEqual(self.assemble(nxt, meta, arch, cache), 1)

    def test_index_is_part_of_the_signed_manifest(self):
        copy = self.work / "tampered"
        copy.mkdir()
        edited = json.loads((self.current / verify.MANIFEST).read_bytes())
        edited["light"]["amd64"]["layers"][0]["offset"] += 1
        (copy / verify.MANIFEST).write_bytes(package.canonical(edited))
        (copy / verify.SIGNATURE).write_bytes((self.current / verify.SIGNATURE).read_bytes())
        with self.assertRaisesRegex(verify.Reject, "signature_rejected"):
            verify.verify(verify.Source(str(copy)), self.pub, BEFORE, self.work / "target", "amd64")
        self.assertFalse((self.work / "target").exists())

    def test_legacy_without_oci_keeps_offline_only_unless_required(self):
        fixture(self.work / "src", "amd64", BEFORE, legacy=True)
        dest = self.work / "offline"
        package.build(self.work / "src", dest, BEFORE, self.key, "2026-12-28", None)
        self.assertNotIn("light", json.loads((dest / verify.MANIFEST).read_bytes()))
        verify.verify(verify.Source(str(dest)), self.pub, BEFORE, self.work / "verified", "amd64")
        with self.assertRaisesRegex(verify.Reject, "light_oci_required"):
            package.build(self.work / "src", self.work / "requested", BEFORE, self.key, "2026-12-28",
                          None, light=True)
        self.assertFalse((self.work / "requested").exists())

    def test_damaged_or_oversized_metadata_never_signed(self):
        for reason, options in [
            ("light_layer_digest_mismatch", {"corrupt": True}),
            ("light_skeleton_too_large", {"padding": b"\0" * light_pack.MAX_SKELETON}),
            ("manifest_too_large", {"padding": os.urandom(verify.MIB)}),
        ]:
            with self.subTest(reason=reason):
                source = self.work / reason
                fixture(source, "arm64", BEFORE, **options)
                dest = self.work / "never"
                with self.assertRaisesRegex(verify.Reject, reason):
                    package.build(source, dest, BEFORE, self.key, "2026-12-28", None, light=True)
                self.assertFalse(dest.exists())

    def test_layer_count_matches_client_limit(self):
        with patch.object(light_pack, "MAX_LAYERS", 3):
            with self.assertRaisesRegex(verify.Reject, "too_many_light_layers"):
                package.build(self.original, self.work / "excess", BEFORE, self.key, "2026-12-28", None)
        self.assertFalse((self.work / "excess").exists())


if __name__ == "__main__":
    unittest.main()
