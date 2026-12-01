"""薄 worker：网关探活 + 委派给 keyreg 注册。

    python -m oneai_reg probe                 # 探网关（401 = 正确）
    python -m oneai_reg signup --mail <json>  # 委派 keyreg signup --target oneai
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

BASE = "https://api.oneaiapikey.com/v1"
CONSOLE = "https://oneaiapikey.com/console/keys"


def cmd_probe(args: argparse.Namespace) -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "keyreg"))
    from keyreg import gateway as G  # type: ignore import-not-found

    res = G.resolve(args.base or BASE, timeout=float(args.timeout))
    print(json.dumps({"base": res.base, "status": res.status, "ok": res.ok, "models": res.models}, ensure_ascii=False, indent=2))
    return 0 if res.ok else 1


def cmd_signup(args: argparse.Namespace) -> int:
    keyreg_root = Path(__file__).resolve().parents[2] / "keyreg"
    cmd = [sys.executable, "-m", "keyreg", "signup", "--target", "oneai"]
    if args.mail:
        cmd += ["--mail", args.mail]
    if args.headful:
        cmd.append("--headful")
    if args.json:
        cmd.append("--json")
    return subprocess.call(cmd, cwd=str(keyreg_root))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="oneai_reg", description="One AI API Key 线")
    sub = parser.add_subparsers(dest="command", required=True)

    p1 = sub.add_parser("probe", help="解析并探活网关")
    p1.add_argument("--base", default="")
    p1.add_argument("--timeout", type=float, default=10.0)
    p1.set_defaults(func=cmd_probe)

    p2 = sub.add_parser("signup", help="注册 + 建 Key（委派 keyreg）")
    p2.add_argument("--mail", default="", help="mailhub 配置 JSON")
    p2.add_argument("--headful", action="store_true")
    p2.add_argument("--json", action="store_true")
    p2.set_defaults(func=cmd_signup)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
