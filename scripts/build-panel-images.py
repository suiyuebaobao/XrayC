#!/usr/bin/env python3
"""仅在 Linux 构建机运行。检查编译产物和上游架构摘要，构建并导出三个面板映像。

输入是 prepare-panel-binaries.sh 的独立输出。构建上下文只拷贝显式列出的资源，
不会把源码目录、开发环境、私有清单或签名密钥交给 Docker。此命令从不推送。
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "deploy/panel-images"
MACHINES = {"amd64": 62, "arm64": 183}
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[a-zA-Z0-9.-]+)?")
DIGEST = re.compile(r"sha256:[a-f0-9]{64}")


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def docker(*args, capture=False):
    cmd = ["docker", *args]
    if capture:
        return subprocess.check_output(cmd, text=True).strip()
    subprocess.run(cmd, check=True)


def info(ref: str, arch: str) -> dict:
    image = json.loads(docker("image", "inspect", ref, capture=True))[0]
    require(image["Os"] == "linux" and image["Architecture"] == arch, "映像平台与请求不匹配")
    require(DIGEST.fullmatch(image["Id"]), "无法读取实际映像标识")
    return image


def upstream(spec: dict, arch: str) -> str:
    digest = spec[arch]
    require(DIGEST.fullmatch(digest), "缺少上游固定摘要")
    ref = spec["repository"] + "@" + digest
    # 仅接受本地已有且按原始摘要可以定位的映像，否则按指定平台和摘要拉取。
    probe = subprocess.run(["docker", "image", "inspect", ref], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    if probe.returncode:
        docker("pull", "--platform", f"linux/{arch}", ref)
    info(ref, arch)
    return ref


def copy(src: Path, dst: Path, executable=False):
    require(src.is_file() and not src.is_symlink(), f"缺少可信构建文件 {src.name}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)
    dst.chmod(0o755 if executable else 0o644)


def prepare(src: Path, dest: Path, version: str, arch: str):
    """版本和 ELF 架构分别验证，防止将 ARM 文件错误标注为 amd64。"""
    for name in ("xrayc-api", "xrayc-worker"):
        path = src / arch / name
        with path.open("rb") as stream:
            data = stream.read(20)
        require(data.startswith(b"\x7fELF\x02\x01") and int.from_bytes(data[18:20], "little") == MACHINES[arch],
                f"{name} 架构不符")
        # 优化后的机器码可能拆分字符串。API /health 和 Worker 的数据库心跳核对实际发行版本。
        copy(path, dest / "app/bin" / name, True)
    for rel, pattern in (("migrations", "*.sql"), ("scripts/lib/deploy-access-agent", "*.sh")):
        paths = sorted((ROOT / rel).glob(pattern))
        require(paths, "缺少迁移或接入节点安装脚本")
        for path in paths:
            copy(path, dest / "app" / rel / path.name, path.suffix == ".sh")
    script = "scripts/deploy-access-agent.sh"
    copy(ROOT / script, dest / "app" / script, True)
    copy(ROOT / "deploy/caddy/Caddyfile", dest / "web/Caddyfile")
    web = src / "web"
    require((web / "index.html").is_file() and
            json.loads((web / "release.json").read_text())["release_id"] == version, "Web 版本不符")
    for path in web.rglob("*"):
        rel = path.relative_to(web)
        require(not path.is_symlink() and not any(x.startswith(".") for x in rel.parts), "不接受 Web 隐藏文件或链接")
        if path.is_dir():
            continue
        require((str(rel) in {"release.json", "index.html"} or
                 path.suffix in {".js", ".css", ".svg", ".png", ".ico", ".webp", ".woff", ".woff2", ".ttf"}),
                f"Web 产物不在允许列表内 {rel}")
        copy(path, dest / "web/web" / rel)
    for role in ("app", "web"):
        copy(TEMPLATES / (role + ".Dockerfile"), dest / role / "Dockerfile")


def build(arch: str, version: str, src: Path, output: Path):
    specs = json.loads((TEMPLATES / "upstreams.json").read_text())
    destination = output / arch
    require(not destination.exists(), "禁止覆盖已有架构产物")
    output.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=output, prefix=".image-build-") as tmp:
        work = Path(tmp)
        prepare(src, work, version, arch)
        refs = {k: upstream(v, arch) for k, v in specs.items()}
        meta = {}
        for role in ("app", "web", "postgres"):
            tag = f"xrayc/panel-{role}:{version}-{arch}"
            if role == "postgres":
                docker("image", "tag", refs[role], tag)
            else:
                args = ["build", "--platform", f"linux/{arch}", "--tag", tag, "--build-arg",
                        f"PANEL_VERSION={version}", "--build-arg", f"BASE={refs[role]}"]
                if role == "app":
                    args += ["--build-arg", f"DB_TOOLS={refs['pg_client']}"]
                docker(*args, str(work / role))
            image = info(tag, arch)
            if role != "postgres":
                require(image["Config"]["Labels"]["org.opencontainers.image.version"] == version,
                        "构建版本标签不符")
            meta[role] = {"ref": tag, "id": image["Id"],
                          "version": version if role == "app" else specs[role]["version"].split("-")[0],
                          "source_repository": specs[role]["repository"], "source_digest": specs[role][arch]}
        artifacts = work / "out"
        artifacts.mkdir()
        docker("image", "save", "--output", str(artifacts / "images.tar"), *(v["ref"] for v in meta.values()))
        (artifacts / "images.json").write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
        artifacts.rename(destination)
        print("已导出", arch, version, destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--arch", action="append", choices=MACHINES, required=True)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    options = parser.parse_args()
    require(platform.system() == "Linux", "面板镜像只允许在 Linux 构建机制作")
    require(VERSION.fullmatch(options.version), "必须使用明确的版本号")
    require(len(set(options.arch)) == len(options.arch), "重复架构")
    os.umask(0o077)
    for arch in options.arch:
        build(arch, options.version, options.input.resolve(), options.output.resolve())


if __name__ == "__main__":
    main()
