"""`python -m muse` 入口。

目前没有子命令；占位保证闭环自检能找到 worker 入口，
后续加 register / status / lease 时直接在这里挂。
"""

from __future__ import annotations

import argparse
import json


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="muse")
    parser.add_argument("--json", action="store_true", help="输出一行 JSON")
    args = parser.parse_args(argv)
    payload = {"ok": True, "tool": "muse", "hint": "尚未提供子命令，直接用 Python API 或走网关 /muse/v1/"}
    if args.json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
