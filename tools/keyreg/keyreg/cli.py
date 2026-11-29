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

    p3 = sub.add_parser("signup", help="跑一遍注册 + 建 Key")
    p3.add_argument("--target", required=True)
    p3.add_argument("--email", default="")
    p3.add_argument("--password", default="")
    p3.add_argument("--mail", default="", help="mailhub 配置 JSON")
    p3.add_argument("--keywords", default="", help="验证信关键词，逗号分隔")
    p3.add_argument("--code-kind", dest="code_kind", default="generic")
    p3.add_argument("--code-timeout", dest="code_timeout", type=float, default=300.0)
    p3.add_argument("--otp", default="", help="手工验证码（调试）")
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
