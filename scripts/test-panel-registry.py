#!/usr/bin/env python3
"""注册仓库回查测试。全程只读合成 HTTPS 回应和临时 OCI 夹具，无真实网络、Docker 或发布。
测试过程使用独立临时签名身份，确保签名机离线核对回执和正式验签门禁能连通。
"""
from __future__ import annotations

import base64
from contextlib import redirect_stderr
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch, Mock
from urllib.parse import parse_qs, urlsplit

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent / "panel"))

import package
import registry
import verify
from images import digest_of, image_specs, inspect_images

VERSION = "2026.12.28"
REGISTRY = "registry.example.test:5443/xrayc"
URL = "https://downloads.example.test/panel/" + VERSION


def add(stream, name, body):
    member = tarfile.TarInfo(name)
    member.size = len(body)
    stream.addfile(member, io.BytesIO(body))


def fixture(folder, arch, *, damaged=False, other_arch=False):
    """模拟 Docker 29 的单平台镜像和包含构建证明的 index。"""
    folder.mkdir(parents=True)
    metadata = {}
    index, manifest = [], []
    remote = {}
    with tarfile.open(folder / "images.tar", "w") as tar:
        def blob(doc, kind, corrupt=False):
            data = registry.canonical(doc)
            key = digest_of(data)
            name = "blobs/sha256/" + key[7:]
            add(tar, name, data[:-1] + b"x" if corrupt else data)
            return {"digest": key, "mediaType": kind, "size": len(data)}, name, data

        for role in verify.ROLES:
            tag = f"{VERSION}-{arch}"
            ref = f"xrayc/panel-{role}:{tag}"
            api = f"/v2/xrayc/panel-{role}/manifests/"
            layer, layer_path, _ = blob([arch, role], "application/vnd.oci.image.layer.v1.tar",
                                        damaged and role == "web")
            config, config_path, _ = blob({
                "os": "linux", "architecture": "s390x" if other_arch else arch,
                "config": {"Env": []}, "rootfs": {"diff_ids": [layer["digest"]]},
            }, "application/vnd.oci.image.config.v1+json")
            kind = registry.MANIFEST[0]
            leaf, _, raw = blob({"schemaVersion": 2, "mediaType": kind, "config": config, "layers": [layer]},
                                kind)
            desc = dict(leaf)
            if role != "postgres":
                remote[api + leaf["digest"]] = (kind, raw)
                leaf["platform"] = {"architecture": arch, "os": "linux"}
                proof, _, _ = blob({"schemaVersion": 2, "config": {"digest": digest_of(raw)},
                                    "layers": []}, kind)
                proof["platform"] = {"architecture": "unknown", "os": "unknown"}
                proof["annotations"] = {"vnd.docker.reference.type": "attestation-manifest",
                                        "vnd.docker.reference.digest": leaf["digest"]}
                kind = registry.INDEX[0]
                desc, _, raw = blob({"schemaVersion": 2, "mediaType": kind, "manifests": [leaf, proof]}, kind)
            remote[api + tag] = (kind, raw)
            desc["annotations"] = {"io.containerd.image.name": "docker.io/" + ref,
                                   "org.opencontainers.image.ref.name": tag}
            index.append(desc)
            manifest.append({"RepoTags": [ref], "Config": config_path, "Layers": [layer_path]})
            metadata[role] = {"ref": ref, "id": desc["digest"],
                              "version": {"app": VERSION, "web": "2.11.9", "postgres": "16.16"}[role]}
        add(tar, "index.json", registry.canonical({"schemaVersion": 2, "manifests": index}))
        add(tar, "manifest.json", registry.canonical(manifest))
    (folder / "images.json").write_bytes(registry.canonical(metadata))
    return remote


class Response:
    def __init__(self, kind, raw, status=200):
        self.body = raw
        self.headers = {"Docker-Content-Digest": digest_of(raw), "Content-Type": kind}
        self.status = status

    def getheader(self, name, default):
        return self.headers.get(name, default)

    def read(self, count):
        return self.body[:count]


class Registry(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.private_dir = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.private_dir.cleanup)
        cls.key = Path(cls.private_dir.name) / "private.pem"
        cls.public = cls.key.with_name("public.pem")
        subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:3072",
                        "-out", str(cls.key)], check=True, capture_output=True)
        cls.key.chmod(0o600)
        cls.public.write_bytes(subprocess.check_output(["openssl", "pkey", "-pubout", "-in", str(cls.key)]))

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.src = self.root / "in"
        self.out = self.root / "verified"
        self.signed = self.root / "signed"
        self.paths = []
        self.registry = {}
        for arch in verify.ARCHES:
            self.registry.update({k: Response(*v) for k, v in fixture(self.src / arch, arch).items()})
        self.first = self.registry[f"/v2/xrayc/panel-app/manifests/{VERSION}-amd64"]

    def connect(self, authority, timeout, context):
        self.assertEqual(authority, "registry.example.test:5443")
        self.assertTrue(context.check_hostname)
        test = self

        class Connection:
            def request(self, method, path, headers):
                test.assertEqual(method, "GET")
                test.assertIn(registry.INDEX[0], headers["Accept"])
                test.assertNotIn("Authorization", headers)
                test.paths.append(path)

            def getresponse(self):
                return test.registry[test.paths[-1]]

            def close(self):
                pass
        return Connection()

    def stage(self):
        with patch("registry.http.client.HTTPSConnection", self.connect):
            return registry.check(self.src, self.out, VERSION, REGISTRY)

    def reject(self, code):
        with self.assertRaisesRegex(verify.Reject, code):
            self.stage()
        self.assertFalse(self.out.exists())

    def publish(self):
        with patch("registry.http.client.HTTPSConnection", side_effect=AssertionError("offline signing")):
            return package.build(self.out, self.signed, VERSION, self.key, "2026-12-28", URL, published=True)

    def test_real_receipt_path_and_signed_import(self):
        before = {f: f.read_bytes() for f in self.src.rglob("*") if f.is_file()}
        self.assertTrue(self.stage()["verified"])
        self.assertEqual(len(self.paths), 10)
        self.assertEqual(len(set(self.paths)), 10)
        self.assertTrue(all(f.read_bytes() == data for f, data in before.items()))
        result = self.publish()
        self.assertEqual(result["publication"], "published")
        for arch in verify.ARCHES:
            dst = self.root / ("untar-" + arch)
            ok = verify.verify(verify.Source(str(self.signed)), self.public, VERSION, dst, arch,
                               expected_key_id=result["key_id"], require_published=True)
            self.assertTrue(ok["verified"])
            self.assertFalse((dst / "registry.json").exists())
            descriptor = json.loads((dst / "release.json").read_bytes())
            for role in verify.ROLES:
                image = descriptor["images"][role]
                self.assertEqual(image["ref"], f"{REGISTRY}/panel-{role}:{VERSION}-{arch}")
                path = f"/v2/xrayc/panel-{role}/manifests/{VERSION}-{arch}"
                self.assertEqual(image["registry_digest"], digest_of(self.registry[path].body))
                self.assertNotEqual(image["config_digest"], image["registry_digest"])

    def test_no_redirect_or_credential_retry(self):
        for status in (301, 302, 307, 401, 404):
            self.first.status = status
            self.reject("registry_get_failed")
        self.assertEqual(len(self.paths), 5)

    def ghcr_responses(self):
        challenge = Response("application/json", b"{}", 401)
        challenge.headers["WWW-Authenticate"] = (
            'Bearer realm="https://ghcr.io/token",service="ghcr.io",'
            'scope="repository:example/xrayc/panel-app:pull"'
        )
        token = Response("application/json", b'{"token":"synthetic-ephemeral"}')
        return challenge, token, self.first

    def ghcr_get(self, responses, *, auth=False, authority="ghcr.io"):
        def connect(host, timeout, context):
            self.assertEqual(host, "ghcr.io")
            self.assertTrue(context.check_hostname)
            connection = Mock()
            connection.request.side_effect = lambda method, path, headers: self.calls.append(
                (method, path, headers))
            connection.getresponse.return_value = next(seq)
            return connection
        self.calls = []
        seq = iter(responses)
        with patch("registry.http.client.HTTPSConnection", connect):
            return registry.read_manifest(authority, "example/xrayc/panel-app", "1.0.0-amd64",
                                          registry.ssl.create_default_context(), github_token=auth)

    def test_ghcr_pull_only_and_credentials_never_in_evidence(self):
        # 全部为测试进程内临时假值。即使存在同名环境变量，匿名路径也不得读取。
        actor, fake = "example[bot]", "synthetic-ephemeral-input"
        encoded = base64.b64encode(f"{actor}:{fake}".encode()).decode()
        with patch.dict(os.environ, GITHUB_ACTOR=actor, GITHUB_TOKEN=fake):
            for use_auth in (False, True):
                data = self.ghcr_get(self.ghcr_responses(), auth=use_auth)
                self.assertEqual(len(self.calls), 3)
                self.assertTrue(all(method == "GET" for method, _, _ in self.calls))
                original, auth, retry = self.calls
                self.assertNotIn("Authorization", original[2])
                self.assertEqual(urlsplit(auth[1]).path, "/token")
                self.assertEqual(parse_qs(urlsplit(auth[1]).query),
                                 {"service": ["ghcr.io"], "scope": ["repository:example/xrayc/panel-app:pull"]})
                self.assertEqual(auth[2].get("Authorization"), "Basic " + encoded if use_auth else None)
                self.assertEqual(original[1], retry[1])
                self.assertEqual(retry[2]["Authorization"], "Bearer synthetic-ephemeral")
                self.assertEqual(set(data), {"digest", "body_base64", "media_type", "request"})
                for value in (fake, encoded, "synthetic-ephemeral"):
                    self.assertNotIn(value, json.dumps(data))
                    self.assertTrue(all(value not in url for _, url, _ in self.calls))
                registry.checked_manifest(data, "example/xrayc/panel-app", "1.0.0-amd64")

    def test_ghcr_reject_unexpected_token_authority_and_scope(self):
        for old, new in [("https://ghcr.io", "https://ghcr.io.host.test"),
                         ("https://", "http://"), ("token", "token?service=spoof"),
                         ("pull", "pull,push"), ("panel-app", "panel-web"),
                         ("Bearer", "Basic"), ('service="ghcr.io"', 'service="other"')]:
            challenge, _, _ = self.ghcr_responses()
            value = challenge.headers["WWW-Authenticate"]
            challenge.headers["WWW-Authenticate"] = value.replace(old, new)
            with self.assertRaisesRegex(verify.Reject, "ghcr_challenge_rejected"):
                self.ghcr_get([challenge], auth=True)
            self.assertEqual(len(self.calls), 1)

    def test_ghcr_no_redirect_no_infinite_retries(self):
        challenge, token, _ = self.ghcr_responses()
        redirect = Response("application/json", b"{}", 302)
        redirect.headers["Location"] = "https://other.example.test/"
        for sequence, code in [([challenge, redirect], "ghcr_token_request_failed"),
                               ([challenge, token, challenge], "registry_get_failed"),
                               ([challenge, token, redirect], "registry_get_failed"),
                               ([challenge, Response("application/json", b'{"token":"a\\nb"}')],
                                "invalid_ghcr_token_response")]:
            with self.assertRaisesRegex(verify.Reject, code):
                self.ghcr_get(sequence)
            self.assertEqual(len(self.calls), len(sequence))

    def test_ghcr_no_credential_use_on_other_hosts_or_custom_ca(self):
        with self.assertRaisesRegex(verify.Reject, "github_credentials_wrong_registry"):
            self.ghcr_get([], auth=True, authority="ghcr.io.other.test")
        self.assertFalse(self.calls)
        with self.assertRaisesRegex(verify.Reject, "github_credentials_custom_ca"):
            registry.check(self.src, self.out, VERSION, "ghcr.io/example", self.public, github_token=True)
        with patch.dict(os.environ, GITHUB_ACTOR="example", GITHUB_TOKEN=""):
            with self.assertRaisesRegex(verify.Reject, "github_credentials_unavailable"):
                self.ghcr_get(self.ghcr_responses(), auth=True)
            self.assertEqual(len(self.calls), 1)

    def test_ghcr_reflected_credentials_and_invalid_cli_do_not_leak(self):
        challenge, token, _ = self.ghcr_responses()
        actor, fake = "example", "synthetic-reflected-input"
        basic = base64.b64encode(f"{actor}:{fake}".encode())
        with patch.dict(os.environ, GITHUB_ACTOR=actor, GITHUB_TOKEN=fake):
            for reflected in (b"synthetic-ephemeral", fake.encode(), basic):
                bad = Response(registry.MANIFEST[0], reflected)
                with self.assertRaisesRegex(verify.Reject, "^unsafe_registry_response$"):
                    self.ghcr_get([challenge, token, bad], auth=True)
        errors = io.StringIO()
        with patch.object(sys, "argv", ["registry.py", "--github-token=" + fake]), redirect_stderr(errors):
            with self.assertRaises(SystemExit):
                registry.main()
        self.assertEqual(json.loads(errors.getvalue()), {"verified": False, "error": "invalid_arguments"})

    def test_reject_missing_or_forged_response_digest(self):
        del self.first.headers["Docker-Content-Digest"]
        self.reject("invalid_registry_headers")
        self.first.headers["Docker-Content-Digest"] = "sha256:" + "1" * 64
        self.reject("registry_digest_mismatch")

    def test_reject_implicit_or_unsafe_registry_and_candidate_version(self):
        for prefix in ("https://registry.example.test/r", "example.test", "host:0/r",
                       "example.test/../x", "a:b@example.test/x", "registry.example.test:65536/r",
                       "example.test/x?a", "example.test//"):
            with self.assertRaises(verify.Reject):
                registry.prefix(prefix)
        with self.assertRaisesRegex(verify.Reject, "release_version_required"):
            registry.check(self.src, self.out, VERSION + "-rc.1", REGISTRY)

    def test_reject_unexpected_platform_and_ambiguous_index(self):
        doc = json.loads(self.first.body)
        doc["manifests"][0]["platform"]["architecture"] = "arm64"
        self.first.body = registry.canonical(doc)
        self.first.headers["Docker-Content-Digest"] = digest_of(self.first.body)
        self.reject("registry_platform_mismatch")
        doc["manifests"][0]["platform"]["architecture"] = "amd64"
        doc["manifests"].append(doc["manifests"][0].copy())
        self.first.body = registry.canonical(doc)
        self.first.headers["Docker-Content-Digest"] = digest_of(self.first.body)
        self.reject("registry_platform_mismatch")

    def test_reject_wrong_index_child_despite_self_consistent_http_header(self):
        descriptor = json.loads(self.first.body)["manifests"][0]
        self.registry["/v2/xrayc/panel-app/manifests/" + descriptor["digest"]] = Response(
            registry.MANIFEST[0], b'{"schemaVersion":2}')
        self.reject("registry_child_mismatch")

    def test_reject_other_digest_and_wrong_layer_bytes(self):
        path = f"/v2/xrayc/panel-postgres/manifests/{VERSION}-amd64"
        self.registry[path] = self.registry[path.replace("amd64", "arm64")]
        self.reject("unconfirmed_registry_digest")
        self.src = self.root / "second"
        for arch in verify.ARCHES:
            self.registry.update({k: Response(*v) for k, v in fixture(self.src / arch, arch, damaged=True).items()})
        self.reject("oci_layer_digest_mismatch")

    def test_reject_spoofed_architecture_in_real_config(self):
        self.src = self.root / "bad"
        for arch in verify.ARCHES:
            rows = fixture(self.src / arch, arch, other_arch=True)
            self.registry.update({k: Response(*v) for k, v in rows.items()})
        self.reject("image_platform_mismatch")

    def test_publication_rechecks_original_receipt(self):
        self.stage()
        record = self.out / "amd64/registry.json"
        data = json.loads(record.read_text())
        data["images"]["app"][0]["request"] = "/v2/xrayc/other/manifests/1"
        record.write_text(json.dumps(data))
        with self.assertRaisesRegex(verify.Reject, "registry_reference_mismatch"):
            self.publish()
        self.assertFalse(self.signed.exists())
        record.unlink()
        with self.assertRaisesRegex(verify.Reject, "missing_registry_evidence"):
            self.publish()
        self.assertFalse(self.signed.exists())

    def test_refuse_overwrite_genuine_release(self):
        self.out.mkdir()
        stamp = self.out / "marker"
        stamp.write_text("unchanged")
        with self.assertRaisesRegex(verify.Reject, "output_already_exists"):
            self.stage()
        self.assertEqual(stamp.read_text(), "unchanged")

    def test_refuse_prepopulated_local_digest(self):
        row = self.src / "amd64/images.json"
        images = json.loads(row.read_bytes())
        images["app"]["registry_digest"] = images["app"]["id"]
        row.write_text(json.dumps(images))
        self.reject("registry_digest_already_set")

    def test_offline_manifest_must_match_root_descriptor(self):
        self.stage()
        folder = self.out / "arm64"
        specs = image_specs(folder, "arm64", VERSION)
        specs["app"]["registry_digest"] = specs["app"]["id"] = "sha256:" + "3" * 64
        with (folder / "images.tar").open("rb") as stream:
            with self.assertRaisesRegex(verify.Reject, "docker_image_id_mismatch"):
                inspect_images(stream, specs, "arm64")


if __name__ == "__main__":
    unittest.main()
