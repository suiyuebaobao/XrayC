#!/usr/bin/env python3
"""C-SSH 验签并解包后调用的 XrayC 面板运维入口。输入只接受非敏感选项，仅输出一份 JSON。"""
import argparse
import http.client
import json
import os
from pathlib import Path
import platform
import subprocess
import sys

sys.dont_write_bytecode = True
BUNDLE = Path(__file__).resolve().parent
sys.path.insert(0, str(BUNDLE))

from lib.common import Failure, require
from lib.lifecycle import ACTIONS, execute


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Failure("invalid_arguments")


def arguments():
    parser = Parser(description="XrayC 管理面板实例控制", allow_abbrev=False)
    parser.add_argument("action", choices=ACTIONS)
    parser.add_argument("--root", type=Path, default=Path("/var/lib/xrayc-panels"))
    parser.add_argument("--instance")
    parser.add_argument("--port", type=int)
    parser.add_argument("--public-url")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--backup")
    parser.add_argument("--tail", type=int, default=50)
    return parser.parse_args()


def main():
    os.umask(0o077)
    result = {"ok": False}
    try:
        opts = arguments()
        result["action"] = opts.action
        require(platform.system() == "Linux" and sys.version_info >= (3, 10), "requires_linux_python310")
        require(os.geteuid() == 0, "requires_root")
        result.update(execute(opts, BUNDLE))
        result["ok"] = True
    except Failure as exc:
        result.update(error=exc.code, **exc.fields)
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException, subprocess.SubprocessError):
        result["error"] = "local_operation_failed"
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
