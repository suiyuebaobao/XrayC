#!/usr/bin/env python3
"""只打包四个已审核 Python 模块和启动入口。产物可脱离源码由 C-SSH 预置。
传输前用独立记录的摘要固定程序身份。任何签名密钥或本地状态都不会放入文件。
"""
import argparse
import hashlib
import io
from pathlib import Path
import zipfile


def bundle(destination):
    root = Path(__file__).resolve().parent
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as out:
        for name in ("verify.py", "light_cache.py", "light_transport.py", "light.py", "__main__.py"):
            data = (b"from light import main\nraise SystemExit(main())\n" if name == "__main__.py"
                    else (root / name).read_bytes())
            compile(data, name, "exec")
            entry = zipfile.ZipInfo(name)
            entry.external_attr = 0o644 << 16
            out.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    data = payload.getvalue()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("xb") as f:
        f.write(data)
    return len(data), hashlib.sha256(data).hexdigest()


def deliver(destination):
    """生成与引导程序同目录的独立校验文件，供发布链路复核。"""
    checksum = destination.with_suffix(".sha256")
    if checksum.exists() or checksum.is_symlink():
        raise FileExistsError(checksum)
    size, digest = bundle(destination)
    with checksum.open("xb") as out:
        out.write(f"{digest}  {destination.name}\n".encode("ascii"))
    return size, digest


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    n, digest = deliver(args.output)
    print("bytes=%d sha256=%s" % (n, digest))
