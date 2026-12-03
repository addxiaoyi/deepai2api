"""CLI：kinds / status / solve / cache。

    python -m captchahub kinds
    python -m captchahub status
    python -m captchahub solve --kind aws_waf --url https://signin.aws.amazon.com/signup --headful
    python -m captchahub solve --kind turnstile --url https://x --sitekey 0x4AAA… --no-browser
    python -m captchahub cache --action stats|prune|clear
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

from .cache import TokenCache
from .hub import Hub
from .kinds import describe, mask_token
from .ohmy import OhMyCaptchaProvider
from .pigeonw import PigeonwProvider
from .providers import BrowserProvider, ExternalProvider, LocalSolverProvider, ManualProvider


def _providers(args: argparse.Namespace) -> list[Any]:
    rows: list[Any] = []
    if not args.no_browser:
        rows.append(BrowserProvider(headless=not args.headful, log=(lambda m: print(f"  {m}", flush=True))))
    if not args.no_ohmy:
        rows.append(OhMyCaptchaProvider(args.ohmy_url or ""))
    if not args.no_pigeonw:
        rows.append(PigeonwProvider(args.pigeonw_key or ""))
    if not args.no_local:
        rows.append(LocalSolverProvider(args.solver_url or ""))
    if not args.no_external:
        rows.append(ExternalProvider(args.key or "", base=args.base or ""))
    rows.append(ManualProvider(args.token or ""))
    return rows


def cmd_kinds(args: argparse.Namespace) -> int:
    print(json.dumps(describe(), ensure_ascii=False, indent=2))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    hub = Hub(providers=_providers(args))
    print(json.dumps(hub.status(), ensure_ascii=False, indent=2))
    return 0


def cmd_solve(args: argparse.Namespace) -> int:
    params = {
        "url": args.url,
        "sitekey": args.sitekey,
        "action": args.action,
        "proxy": args.proxy or "",
        "user_agent": args.user_agent or "",
    }
    hub = Hub(providers=_providers(args), cache=None if args.no_cache else TokenCache())
    outcome = hub.solve(args.kind, params, timeout=args.timeout, use_cache=not args.no_cache)
    payload = outcome.as_dict()
    payload["token"] = outcome.token
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if outcome.ok else 1


def cmd_cache(args: argparse.Namespace) -> int:
    cache = TokenCache(args.file or None)
    if args.action == "clear":
        cache.clear()
        payload = {"ok": True, "action": "clear", **cache.stats()}
    elif args.action == "prune":
        removed = cache.prune()
        payload = {"ok": True, "action": "prune", "removed": removed, **cache.stats()}
    else:
        payload = {"ok": True, "action": "stats", **cache.stats()}
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="captchahub", description="统一人机验证层")
    sub = parser.add_subparsers(dest="command", required=True)

    def provider_flags(p: argparse.ArgumentParser) -> None:
        p.add_argument("--no-browser", action="store_true", help="不用真浏览器")
        p.add_argument("--no-ohmy", action="store_true", help="不用本地 OhMyCaptcha")
        p.add_argument(
            "--ohmy-url",
            dest="ohmy_url",
            default=os.environ.get("OHMYCAPTCHA_URL", "http://127.0.0.1:8901"),
            help="OhMyCaptcha 地址（默认 http://127.0.0.1:8901）",
        )
        p.add_argument("--no-pigeonw", action="store_true", help="不用 Pigeonw 备用打码")
        p.add_argument(
            "--pigeonw-key",
            dest="pigeonw_key",
            default=os.environ.get("PIGEONW_KEY", ""),
            help="Pigeonw API 令牌（也可写进 data/captchahub.json）",
        )
        p.add_argument("--no-local", action="store_true", help="不用本地 Turnstile solver")
        p.add_argument("--no-external", action="store_true", help="不用外部打码服务")
        p.add_argument("--headful", action="store_true", help="浏览器有窗口（WAF 更容易过）")
        p.add_argument("--solver-url", dest="solver_url", default=os.environ.get("CAPTCHA_SOLVER_URL", ""))
        p.add_argument("--key", default=os.environ.get("CAPTCHA_KEY", ""), help="外部服务 clientKey")
        p.add_argument("--base", default=os.environ.get("CAPTCHA_BASE", ""), help="外部服务基址")
        p.add_argument("--token", default=os.environ.get("CAPTCHA_TOKEN", ""), help="手工 token")

    p1 = sub.add_parser("kinds", help="列出支持的验证码种类")
    p1.set_defaults(func=cmd_kinds)

    p2 = sub.add_parser("status", help="provider 与缓存状态")
    provider_flags(p2)
    p2.set_defaults(func=cmd_status)

    p3 = sub.add_parser("solve", help="解一次")
    provider_flags(p3)
    p3.add_argument("--kind", required=True)
    p3.add_argument("--url", required=True)
    p3.add_argument("--sitekey", default="")
    p3.add_argument("--action", default="")
    p3.add_argument("--proxy", default="")
    p3.add_argument("--user-agent", dest="user_agent", default="")
    p3.add_argument("--timeout", type=float, default=120.0)
    p3.add_argument("--no-cache", action="store_true")
    p3.set_defaults(func=cmd_solve)

    p4 = sub.add_parser("cache", help="缓存管理")
    p4.add_argument("--action", choices=["stats", "prune", "clear"], default="stats")
    p4.add_argument("--file", default="")
    p4.set_defaults(func=cmd_cache)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
