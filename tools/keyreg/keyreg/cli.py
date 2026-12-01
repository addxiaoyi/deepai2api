"""CLI：targets / capability / signup。

    python -m keyreg targets
    python -m keyreg capability openrouter
    python -m keyreg signup --target openrouter \
        --mail '{"provider":"duckmail","base":"https://api.duckmail.sbs"}' --headful
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import string
import sys

from . import gateway as G
from . import targets as Z


def _mailhub():
    try:
        import sys as _sys
        from pathlib import Path as _Path

        root = _Path(__file__).resolve().parents[2] / "mailhub"
        if str(root) not in _sys.path:
            _sys.path.insert(0, str(root))
        import mailhub  # type: ignore import-not-found

        return mailhub
    except Exception:  # noqa: BLE001
        return None


def _password(length: int = 16) -> str:
    alphabet = string.ascii_letters + string.digits
    body = "".join(secrets.choice(alphabet) for _ in range(length - 4))
    return body + "Aa9!"[:4]


def cmd_targets(args: argparse.Namespace) -> int:
    rows = [Z.capability(item) for item in Z.TARGETS]
    print(json.dumps(rows, ensure_ascii=False, indent=2))
    return 0


def cmd_capability(args: argparse.Namespace) -> int:
    try:
        info = Z.capability(args.target)
    except Z.KeyRegError as exc:
        print(json.dumps({"ok": False, "kind": exc.kind, "error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


def cmd_gateway(args: argparse.Namespace) -> int:
    """给一个声明地址，找出真正能用的 API base。"""
    res = G.resolve(args.base, docs=args.docs or "", timeout=float(args.timeout))
    print(json.dumps(res.as_dict(), ensure_ascii=False, indent=2))
    return 0 if res.ok else 1


def cmd_gateways(args: argparse.Namespace) -> int:
    """批量：从 JSON 读 [{name, base, docs}] 或内置榜单，逐个解析。"""
    items: list[dict] = []
    if args.file:
        from pathlib import Path as _Path

        path = _Path(args.file)
        if not path.exists():
            print(json.dumps({"ok": False, "error": f"文件不存在：{path}"}, ensure_ascii=False))
            return 2
        raw = json.loads(path.read_text(encoding="utf-8"))
        items = raw if isinstance(raw, list) else raw.get("providers", [])
    else:
        print(json.dumps({"ok": False, "error": "需要 --file <providers.json>"}, ensure_ascii=False))
        return 2

    rows = G.resolve_many(items, timeout=float(args.timeout))
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    else:
        for row in rows:
            flag = "✅" if row["status"] == 200 else "🔑" if row["status"] in (401, 403) else "✗"
            print(f"{flag} {str(row['name']).ljust(18)} {str(row['base']).ljust(46)} status={row['status']} models={row['models']}")
    return 0 if all(row["ok"] for row in rows) else 1


def cmd_signup(args: argparse.Namespace) -> int:
    hub = _mailhub()
    config = {}
    if args.mail:
        try:
            config = json.loads(args.mail)
        except ValueError:
            print(json.dumps({"ok": False, "error": "--mail 要是 JSON"}, ensure_ascii=False))
            return 2

    email = args.email or ""
    code_provider = None
    if config and hub is not None:
        try:
            provider = hub.build(config)
            box = provider.acquire()
            email = email or box.address
            keywords = [k.strip() for k in str(args.keywords or "").split(",") if k.strip()]
            code_provider = lambda: provider.wait_code(box, kind=args.code_kind, keywords=keywords, timeout=args.code_timeout)
            if not args.json:
                print(f"  临时邮箱：{box.address}", flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"  邮箱不可用：{str(exc)[:120]}", flush=True)

    if not email:
        print(json.dumps({"ok": False, "error": "需要 --email 或可用的 --mail 通道"}, ensure_ascii=False))
        return 2
    if args.otp:
        fixed = str(args.otp).strip()
        code_provider = lambda: fixed

    try:
        result = Z.run_signup(
            args.target,
            email=email,
            password=args.password or _password(),
            code_provider=code_provider,
            promo_code=args.promo or "",
            headless=not args.headful,
            timeout=float(args.timeout),
            log=(lambda m: print(f"  {m}", flush=True)) if not args.json else None,
        )
    except Z.KeyRegError as exc:
        print(json.dumps({"ok": False, "kind": exc.kind, "error": str(exc)[:240], "detail": exc.detail}, ensure_ascii=False))
        return 1

    if args.json:
        # 不打印 cookies
        payload = {k: v for k, v in result.items() if k != "cookies"}
        payload["cookieNames"] = sorted((result.get("cookies") or {}).keys())
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(json.dumps({k: v for k, v in result.items() if k != "cookies"}, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="keyreg", description="免费额度账号 → API Key 注册机（浏览器 + 会话态）")
    sub = parser.add_subparsers(dest="command", required=True)

    p1 = sub.add_parser("targets", help="列出目标")
    p1.set_defaults(func=cmd_targets)

    p2 = sub.add_parser("capability", help="看某个目标要什么")
    p2.add_argument("target")
    p2.set_defaults(func=cmd_capability)

    pg = sub.add_parser("gateway", help="解析单个声明网关，找真正可用的 base")
    pg.add_argument("--base", required=True)
    pg.add_argument("--docs", default="")
    pg.add_argument("--timeout", type=float, default=9.0)
    pg.set_defaults(func=cmd_gateway)

    pgs = sub.add_parser("gateways", help="批量解析（读 providers.json）")
    pgs.add_argument("--file", default="")
    pgs.add_argument("--timeout", type=float, default=9.0)
    pgs.add_argument("--json", action="store_true")
    pgs.set_defaults(func=cmd_gateways)

    p3 = sub.add_parser("signup", help="跑一遍注册 + 建 Key")
    p3.add_argument("--target", required=True)
    p3.add_argument("--email", default="")
    p3.add_argument("--password", default="")
    p3.add_argument("--mail", default="", help="mailhub 配置 JSON")
    p3.add_argument("--keywords", default="", help="验证信关键词，逗号分隔")
    p3.add_argument("--code-kind", dest="code_kind", default="generic")
    p3.add_argument("--code-timeout", dest="code_timeout", type=float, default=300.0)
    p3.add_argument("--otp", default="", help="手工验证码（调试）")
    p3.add_argument("--promo", default="", help="注册时附带的促销码（如 Quadcode 的赠额码）")
    p3.add_argument("--headful", action="store_true")
    p3.add_argument("--timeout", type=float, default=300.0)
    p3.add_argument("--json", action="store_true")
    p3.set_defaults(func=cmd_signup)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
