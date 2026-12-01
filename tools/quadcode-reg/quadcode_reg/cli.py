"""CLI：

    python -m quadcode_reg probe-site              # 注册流程事实（不联网）
    python -m quadcode_reg probe-app --port 47823   # 应用本地 API 探活
    python -m quadcode_reg discover --ports 47823,47824
    python -m quadcode_reg signup --email a@b.c --password '…' --promo CODE
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from . import app as A
from . import login as N
from . import asar as S
from . import reverse as R

ROOT = Path(__file__).resolve().parents[2]


def _pool(db_path: str):
    """复用 protoreg 的 sqlite 池（同一个表结构）。"""
    import sys as _sys

    protoreg_root = ROOT / "tools" / "protoreg"
    if str(protoreg_root) not in _sys.path:
        _sys.path.insert(0, str(protoreg_root))
    from protoreg.store import Pool

    return Pool(db_path)

SITE_FACTS = {
    "site": "https://quadcode.ai",
    "signup": {
        "trigger": "首页 'Start for free' 按钮（脚本按钮，无直链）",
        "fields": [
            "input[autocomplete='given-name']   First name",
            "input[autocomplete='family-name']  Last name",
            "input[type='email'][autocomplete='email']",
            "input[autocomplete='new-password']",
            "input[placeholder*='Promo code' i]  可选",
        ],
        "submit": "button[type=submit] 文案 Continue（Turnstile 校验中显示 Verifying security check…）",
        "captcha": "Cloudflare Turnstile（input[name=cf-turnstile-response]）",
        "success": "跳转 https://quadcode.ai/profile/overview",
    },
    "app": {
        "ping": f"GET http://127.0.0.1:{A.DEFAULT_PORT}/ping",
        "instances": f"GET http://127.0.0.1:{A.DEFAULT_PORT}/instances",
        "mcp_sse": "http://127.0.0.1:<port>/sse",
        "ws": "ws://<host>:<port>/?token=<token>",
        "login": "浏览器登录后经 127.0.0.1 一次性回调把 token 交给应用",
    },
    "credits": "新账号免费起步；促销码在注册时或 /profile/plans 兑换",
}


def cmd_probe_site(args: argparse.Namespace) -> int:
    print(json.dumps(SITE_FACTS, ensure_ascii=False, indent=2))
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    """公开探活（不需要 token）。"""
    try:
        print(json.dumps(N.check(), ensure_ascii=False, indent=2))
        return 0
    except N.ApiError as exc:
        print(json.dumps({"ok": False, "kind": exc.kind, "error": str(exc)}, ensure_ascii=False))
        return 1


def cmd_login(args: argparse.Namespace) -> int:
    """协议登录：POST /engine/v1/login {login, password} → bearer。"""
    try:
        session = N.login(args.email, args.password)
    except N.ApiError as exc:
        payload = {"ok": False, "kind": exc.kind, "status": exc.status, "error": str(exc)[:240]}
        if args.db:
            pool = _pool(args.db)
            try:
                pool.fail("quadcode", args.email, exc.kind, str(exc))
            finally:
                pool.close()
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 1

    out: dict = {"ok": session.ok, "login": session.login, "status": session.status}
    if args.key:
        out["token"] = session.token
    else:
        out["tokenPreview"] = (session.token[:10] + "…") if session.token else ""

    if session.ok and args.profile:
        try:
            out["profile"] = N.profile(session.token)
        except N.ApiError as exc:
            out["profileError"] = {"kind": exc.kind, "error": str(exc)[:160]}

    if args.db and session.ok:
        pool = _pool(args.db)
        try:
            record = N.pool_record(session)
            record["password"] = args.password
            created = pool.add(record)
            out["pool"] = {"added": created, **pool.counts()}
        finally:
            pool.close()

    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if session.ok else 1


def cmd_probe_app(args: argparse.Namespace) -> int:
    base = args.base or A.base_url(args.host, args.port)
    out: dict[str, object] = {"base": base}
    try:
        out["ping"] = A.ping(base, timeout=float(args.timeout))
        out["alive"] = True
    except A.AppError as exc:
        out.update({"alive": False, "kind": exc.kind, "error": str(exc)[:200]})
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 1
    try:
        rows = A.instances(base, timeout=float(args.timeout))
        out["instances"] = [row.as_dict() for row in rows]
    except A.AppError as exc:
        out.update({"instancesError": str(exc)[:200], "instancesKind": exc.kind})
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_discover(args: argparse.Namespace) -> int:
    ports = [int(p) for p in str(args.ports or A.DEFAULT_PORT).split(",") if p.strip()]
    found = A.discover(ports, host=args.host)
    print(json.dumps({"ports": ports, "found": found}, ensure_ascii=False, indent=2))
    return 0 if found else 1


def cmd_signup(args: argparse.Namespace) -> int:
    keyreg_root = ROOT / "tools" / "keyreg"
    cmd = [sys.executable, "-m", "keyreg", "signup", "--target", "quadcode",
           "--email", args.email, "--password", args.password]
    if args.promo:
        cmd += ["--promo", args.promo]
    if args.mail:
        cmd += ["--mail", args.mail]
    if args.headful:
        cmd.append("--headful")
    if args.json:
        cmd.append("--json")
    return subprocess.call(cmd, cwd=str(keyreg_root))


def cmd_asar(args: argparse.Namespace) -> int:
    """看 / 解 app.asar（Electron 容器）。"""
    try:
        if args.summary or args.list:
            info = S.summary(args.asar, top=args.top)
            if args.list:
                info["entries"] = [row.path for row in S.entries(args.asar)][: args.top]
            print(json.dumps(info, ensure_ascii=False, indent=2))
            return 0
        written = S.extract(args.asar, args.out, suffixes=tuple(filter(None, (args.suffix or "").split(","))))
        print(json.dumps({"ok": True, "out": args.out, "files": len(written), "sample": written[:10]}, ensure_ascii=False, indent=2))
        return 0
    except S.AsarError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1


def cmd_scan(args: argparse.Namespace) -> int:
    """在解出来的代码里找后端契约。"""
    text = R.render(R.scan(args.dir))
    if args.json:
        R.write_report(R.scan(args.dir), args.json)
        print(json.dumps({"ok": True, "report": args.json}, ensure_ascii=False))
        return 0
    print(text)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="quadcode_reg", description="Quadcode 注册机 + 应用本地 API 客户端")
    sub = parser.add_subparsers(dest="command", required=True)

    p1 = sub.add_parser("probe-site", help="注册流程事实（不联网）")
    p1.set_defaults(func=cmd_probe_site)

    pc = sub.add_parser("check", help="公开探活 /engine/v1/check")
    pc.set_defaults(func=cmd_check)

    pl = sub.add_parser("login", help="协议登录（POST /engine/v1/login）")
    pl.add_argument("--email", required=True, help="登录名（邮箱）")
    pl.add_argument("--password", required=True)
    pl.add_argument("--profile", action="store_true", help="登录后拉 /my/profile 验证 token")
    pl.add_argument("--key", action="store_true", help="输出完整 token（默认只给前缀）")
    pl.add_argument("--db", default="", help="入池的 sqlite 路径（protoreg 库）")
    pl.set_defaults(func=cmd_login)

    p2 = sub.add_parser("probe-app", help="探本地应用（ping + instances）")
    p2.add_argument("--base", default="")
    p2.add_argument("--host", default="127.0.0.1")
    p2.add_argument("--port", type=int, default=A.DEFAULT_PORT)
    p2.add_argument("--timeout", type=float, default=4.0)
    p2.set_defaults(func=cmd_probe_app)

    p3 = sub.add_parser("discover", help="按端口找运行中的应用")
    p3.add_argument("--ports", default=str(A.DEFAULT_PORT))
    p3.add_argument("--host", default="127.0.0.1")
    p3.set_defaults(func=cmd_discover)

    p5 = sub.add_parser("asar", help="列出/解包 Electron 的 app.asar")
    p5.add_argument("asar")
    p5.add_argument("--out", default="out/asar")
    p5.add_argument("--suffix", default="", help="只解这些后缀，逗号分隔，如 .js,.json")
    p5.add_argument("--list", action="store_true")
    p5.add_argument("--summary", action="store_true")
    p5.add_argument("--top", type=int, default=25)
    p5.set_defaults(func=cmd_asar)

    p6 = sub.add_parser("scan", help="逆向扫描：主机/路径/本机口/鉴权")
    p6.add_argument("dir")
    p6.add_argument("--json", default="")
    p6.set_defaults(func=cmd_scan)

    p4 = sub.add_parser("signup", help="注册（委派 keyreg:target=quadcode）")
    p4.add_argument("--email", required=True)
    p4.add_argument("--password", required=True)
    p4.add_argument("--promo", default="")
    p4.add_argument("--mail", default="", help="mailhub 配置 JSON")
    p4.add_argument("--headful", action="store_true")
    p4.add_argument("--json", action="store_true")
    p4.set_defaults(func=cmd_signup)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
