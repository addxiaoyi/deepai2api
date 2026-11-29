"""Command line surface: run | doctor | mail | list | export."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from .browser import _proxy_dict
from .google import GoogleAccount, GoogleError, parse_accounts, run_google_flow, verify_key
from . import tempgmail
from .config import Config
from .errors import SignupError
from .push import push_account
from .runner import Runner, doctor
from .store import Store


def _flatten(values: list[str] | None) -> list[str]:
    out: list[str] = []
    for value in values or []:
        out.extend(part.strip() for part in value.split(",") if part.strip())
    return out


def _config_from(args: argparse.Namespace, extra: dict | None = None) -> Config:
    overrides: dict = {
        "engine": getattr(args, "engine", None),
        "count": getattr(args, "count", None),
        "concurrency": getattr(args, "concurrency", None),
        "attempts": getattr(args, "attempts", None),
        "retry_rounds": getattr(args, "retry_rounds", None),
        "output_dir": Path(args.out) if getattr(args, "out", None) else None,
        "mail_provider": getattr(args, "mail_provider", None),
        "mail_domain": getattr(args, "mail_domain", None),
    }
    if getattr(args, "email", None):
        overrides["mail_provider"] = "fixed"
        overrides["mail_address"] = args.email
    if getattr(args, "headful", False):
        overrides["headless"] = False
    if getattr(args, "no_verify", False):
        overrides["verify_email"] = False
    if getattr(args, "proxy", None):
        overrides["proxies"] = _flatten(args.proxy)
    if getattr(args, "no_proxy", False):
        overrides["proxies"] = []
    overrides.update(extra or {})
    return Config.load(getattr(args, "config", None), overrides)


def cmd_run(args: argparse.Namespace) -> int:
    cfg = _config_from(
        args,
        {
            "mail_domains": _flatten(getattr(args, "mail_domains", None)) or None,
            "mail_auto_domains": False if getattr(args, "no_auto_domains", False) else None,
        },
    )
    store = Store(cfg.db_path)

    def on_event(event: dict) -> None:
        if args.json:
            print(json.dumps(event, ensure_ascii=False), flush=True)
        if event.get("type") != "account":
            return
        account = event["account"]
        if not (args.push_url and args.push_token):
            return
        try:
            push_account(args.push_url, args.push_token, account)
            if args.json:
                print(
                    json.dumps({"type": "pushed", "email": account["email"], "at": event.get("at")}),
                    flush=True,
                )
            else:
                print(f"[push] 已入池 {account['email']}", flush=True)
        except SignupError as exc:
            detail = {"type": "push_error", "email": account["email"], "message": str(exc)}
            if args.json:
                print(json.dumps(detail, ensure_ascii=False), flush=True)
            else:
                print(f"[push] 推送失败 {account['email']}: {exc}", file=sys.stderr, flush=True)

    try:
        runner = Runner(cfg, store, on_event=on_event, quiet=args.json)
        try:
            summary = runner.run(args.count)
        finally:
            runner.close()
        if args.json:
            return 0 if summary["created"] else 1
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0 if summary["created"] else 1
    finally:
        store.close()


def cmd_doctor(args: argparse.Namespace) -> int:
    cfg = _config_from(args)
    report = doctor(cfg)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    checks = report["checks"]
    fatal = any("unreachable" in str(v) or str(v).startswith("failed") for v in checks.values())
    return 1 if fatal else 0


def cmd_mail(args: argparse.Namespace) -> int:
    from .mailbox import build_provider

    cfg = _config_from(args)
    proxy = cfg.proxies[0] if cfg.proxies else ""
    provider = build_provider(cfg.mail, proxy=proxy)
    try:
        box = provider.allocate()
        print(json.dumps({"provider": box.provider, "address": box.address}, ensure_ascii=False))
        if args.wait:
            deadline = time.time() + args.wait
            while time.time() < deadline:
                for message in provider.messages(box):
                    print(f"--- {message.sender} | {message.subject}")
                    print((message.body or message.html)[:400])
                time.sleep(6)
    finally:
        provider.close()
    return 0


def cmd_browser_check(args: argparse.Namespace) -> int:
    """Launch Camoufox with the same options the engine uses and report the identity."""
    cfg = _config_from(args)
    from camoufox.sync_api import Camoufox
    from camoufox.fingerprints import Screen

    proxy = cfg.proxies[0] if cfg.proxies else ""
    launch: dict = {
        "headless": not args.headful,
        "humanize": 2.2,
        "os": ["windows"],
        "locale": [cfg.language],
        "geoip": bool(cfg.geoip and proxy),
        "block_webrtc": True,
        "fingerprint_preset": True,
        "screen": Screen(min_width=1280, min_height=720, max_width=1920, max_height=1080),
        "window": (1366, 768),
        "pin_cpu_cores": True,
        "enable_cache": True,
    }
    if proxy:
        launch["proxy"] = _proxy_dict(proxy)
    cfg.output_dir.mkdir(parents=True, exist_ok=True)

    probe_js = """() => ({
      ua: navigator.userAgent,
      platform: navigator.platform,
      languages: navigator.languages,
      timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
      webdriver: navigator.webdriver,
      hardwareConcurrency: navigator.hardwareConcurrency,
      deviceMemory: navigator.deviceMemory || null,
      screen: [screen.width, screen.height, devicePixelRatio],
      canvas: (() => {
        const c = document.createElement('canvas');
        const g = c.getContext('2d');
        g.fillText('deepai-reg', 2, 12);
        return c.toDataURL().slice(-48);
      })(),
    })"""

    with Camoufox(**launch) as browser:
        contexts = list(getattr(browser, "contexts", []) or [])
        context = contexts[0] if contexts else browser.new_context()
        page = context.new_page()
        page.goto("https://deepai.org/", wait_until="domcontentloaded", timeout=90_000)
        identity = page.evaluate(probe_js)
        title = page.title()
        page.screenshot(path=str(cfg.output_dir / "browser-check.png"), full_page=False)

    print(
        json.dumps(
            {"title": title, "identity": identity, "screenshot": str(cfg.output_dir / "browser-check.png")},
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_domains(args: argparse.Namespace) -> int:
    """Scorecard for the WebUI chart; also handy as `deepai_reg domains`."""
    from .mail_pool import DomainPool

    cfg = _config_from(args)
    pool = DomainPool(cfg.db_path)
    try:
        rows = pool.rows(getattr(args, "mail_provider", "") or "")
    finally:
        pool.close()
    if args.json:
        print(json.dumps({"ok": True, "domains": rows}, ensure_ascii=False), flush=True)
        return 0
    if not rows:
        print("还没有域名战绩；跑一轮注册就会积累。")
        return 0
    total_ok = sum(r["ok_count"] for r in rows)
    print(f"{'域名':<34}{'provider':<15}{'成功':>6}{'失败':>6}")
    for row in rows:
        print(f"{row['domain']:<34}{row['provider']:<15}{row['ok_count']:>6}{row['bad_count']:>6}")
    print(f"{'合计':<49}{total_ok:>6}")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    cfg = _config_from(args)
    store = Store(cfg.db_path)
    try:
        rows = store.rows(args.limit)
        print(json.dumps({"total": store.count(), "rows": rows}, ensure_ascii=False, indent=2))
    finally:
        store.close()
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    cfg = _config_from(args)
    store = Store(cfg.db_path)
    try:
        if args.format == "csv":
            target = Path(args.out_file or cfg.output_dir / "accounts.csv")
            count = store.export_csv(target)
        else:
            target = Path(args.out_file or cfg.output_dir / "accounts.jsonl")
            count = store.export_jsonl(target)
        print(json.dumps({"file": str(target), "rows": count}, ensure_ascii=False))
    finally:
        store.close()
    return 0


def _google_accounts(args: argparse.Namespace) -> list[GoogleAccount]:
    """账号来源：--accounts-file 优先，其次 tempgmail，再退到 --email/--password。"""
    from pathlib import Path as _Path

    if getattr(args, "accounts_file", ""):
        path = _Path(args.accounts_file)
        if not path.exists():
            raise SignupError(f"账号文件不存在：{path}")
        return parse_accounts(path.read_text(encoding="utf-8"))
    if getattr(args, "tempgmail", False):
        try:
            fresh = tempgmail.create_account(proxy=(args.proxy or [""])[0] if getattr(args, "proxy", None) else "")
        except SignupError as exc:
            raise SignupError(f"tempgmail 取号失败：{exc}") from exc
        if not fresh.get("password"):
            raise SignupError("tempgmail 只给了地址、没给密码，无法登录 Google")
        return [GoogleAccount(email=fresh["email"], password=fresh["password"])]
    if getattr(args, "email", "") and getattr(args, "password", ""):
        return [GoogleAccount(email=args.email, password=args.password)]
    raise SignupError("没有 Google 账号来源：用 --accounts-file / --tempgmail / --email+--password")


def _totp(secret: str) -> str:
    try:
        import pyotp  # type: ignore import-not-found
    except ImportError as exc:
        raise SignupError("要过 2FA 得装 pyotp：pip install pyotp") from exc
    return pyotp.TOTP(secret.replace(" ", "")).now()


def cmd_google_run(args: argparse.Namespace) -> int:
    cfg = _config_from(args)
    try:
        accounts = _google_accounts(args)
    except SignupError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 2
    store = Store(cfg.db_path)
    proxy = (args.proxy or [""])[0] if getattr(args, "proxy", None) else ""
    output = getattr(args, "accounts_out", "") or ""
    made: list[dict] = []
    failed = 0
    try:
        for account in accounts:
            try:
                record = run_google_flow(
                    account,
                    headless=not getattr(args, "headful", False),
                    proxy=proxy,
                    timeout=float(getattr(args, "timeout", 180)),
                    totp=_totp,
                    log=lambda m: print(f"  [google] {m}", flush=True),
                )
            except GoogleError as exc:
                failed += 1
                print(json.dumps({"ok": False, "email": account.email, "kind": exc.kind, "error": str(exc)[:200]}, ensure_ascii=False), flush=True)
                store.record_failure(email=account.email, reason=f"{exc.kind}: {exc}"[:400]) if hasattr(store, "record_failure") else None
                continue
            except SignupError as exc:
                failed += 1
                print(json.dumps({"ok": False, "email": account.email, "error": str(exc)[:200]}, ensure_ascii=False), flush=True)
                continue
            store.add(record)
            made.append(record)
            print(json.dumps({"ok": True, "email": record["email"], "api_key": record["api_key"][:8] + "…", "auth": "google"}, ensure_ascii=False), flush=True)
            if cfg.push_url and cfg.push_token:
                try:
                    push_account(cfg.push_url, cfg.push_token, record)
                except SignupError as exc:
                    print(json.dumps({"ok": False, "email": record["email"], "push": str(exc)[:160]}, ensure_ascii=False), flush=True)
        if output:
            Path(output).write_text(
                "\n".join(json.dumps(record, ensure_ascii=False) for record in made) + ("\n" if made else ""),
                encoding="utf-8",
            )
    finally:
        store.close()
    summary = {"requested": len(accounts), "created": len(made), "failed": failed, "engine": "google"}
    print(json.dumps(summary, ensure_ascii=False), flush=True)
    return 0 if made else 1


def cmd_google_verify(args: argparse.Namespace) -> int:
    if not args.api_key:
        print(json.dumps({"ok": False, "error": "要 --api-key"}, ensure_ascii=False))
        return 2
    proxy = (args.proxy or [""])[0] if getattr(args, "proxy", None) else ""
    info = verify_key(args.api_key, proxy=proxy)
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0 if info.get("ok") else 1


def cmd_google_doctor(args: argparse.Namespace) -> int:
    proxy = (args.proxy or [""])[0] if getattr(args, "proxy", None) else ""
    report: dict = {"tempgmail": tempgmail.probe(proxy=proxy)}
    try:
        import camoufox  # noqa: F401

        report["camoufox"] = "installed"
    except ImportError:
        report["camoufox"] = "missing (pip install 'camoufox[geoip]')"
    try:
        import pyotp  # noqa: F401

        report["pyotp"] = "installed"
    except ImportError:
        report["pyotp"] = "missing (2FA 账号需要：pip install pyotp)"
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="deepai-reg",
        description="Bulk DeepAI account factory: protocol engine, Camoufox fallback, gateway export.",
    )
    parser.add_argument("--config", help="YAML config path (default: ./config.yaml)")
    sub = parser.add_subparsers(dest="command", required=True)

    def shared(p: argparse.ArgumentParser) -> None:
        p.add_argument("-o", "--out", help="output directory (default: out)")
        p.add_argument("--proxy", action="append", help="proxy, repeatable or comma separated")
        p.add_argument("--no-proxy", action="store_true", help="ignore env proxies")
        p.add_argument("--mail-provider", choices=["tempmail_lol", "mailtm", "imap", "fixed"])
        p.add_argument("--mail-domain")
        p.add_argument("--email", help="single fixed address (uses plus-addressing)")

    run = sub.add_parser("run", help="create accounts")
    shared(run)
    run.add_argument("-n", "--count", type=int, default=1)
    run.add_argument("--engine", choices=["protocol", "browser", "auto"], default="auto")
    run.add_argument("--concurrency", type=int, default=2)
    run.add_argument("--attempts", type=int, default=3)
    run.add_argument("--retry-rounds", type=int, default=None, help="re-run the failed units N extra rounds")
    run.add_argument("--headful", action="store_true", help="show the Camoufox window")
    run.add_argument("--no-verify", action="store_true", help="skip mailbox polling")
    run.add_argument("--mail-domains", action="append", help="domain rotation pool, repeatable or comma separated")
    run.add_argument("--no-auto-domains", action="store_true", help="stop learning which domains work")
    run.add_argument("--json", action="store_true", help="emit NDJSON events on stdout (used by the gateway)")
    run.add_argument("--push-url", help="gateway base URL; each new account is POSTed into its pool")
    run.add_argument("--push-token", help="gateway admin token for --push-url")
    run.set_defaults(func=cmd_run)

    doc = sub.add_parser("doctor", help="check deps, proxy egress, endpoints, mailbox")
    shared(doc)
    doc.set_defaults(func=cmd_doctor)

    mail = sub.add_parser("mail", help="allocate one mailbox (and optionally tail it)")
    shared(mail)
    mail.add_argument("--wait", type=int, default=0, help="seconds to tail the inbox")
    mail.set_defaults(func=cmd_mail)

    check = sub.add_parser("browser-check", help="launch Camoufox and print the identity it presents")
    shared(check)
    check.add_argument("--headful", action="store_true")
    check.set_defaults(func=cmd_browser_check)

    google = sub.add_parser("google", help="Google 登录路线（DeepAI 只认社交登录号）")
    google_sub = google.add_subparsers(dest="google_command", required=True)

    g_run = google_sub.add_parser("run", help="用 Google 账号登录并换 api_key")
    g_run.add_argument("--accounts-file", default="", help="一行一个 email:password[:totp]")
    g_run.add_argument("--tempgmail", action="store_true", help="向 tempgmail.io 要号（服务可用时）")
    g_run.add_argument("--email", default="")
    g_run.add_argument("--password", default="")
    g_run.add_argument("--proxy", action="append")
    g_run.add_argument("--headful", action="store_true")
    g_run.add_argument("--timeout", type=float, default=180.0)
    g_run.add_argument("--out", default="", help="数据目录（默认 ./out）")
    g_run.add_argument("--accounts-out", default="", help="把成功的记录写成 JSONL")
    g_run.set_defaults(func=cmd_google_run)

    g_verify = google_sub.add_parser("verify", help="用 api_key 打一次 profile")
    g_verify.add_argument("--api-key", default="")
    g_verify.add_argument("--proxy", action="append")
    g_verify.set_defaults(func=cmd_google_verify)

    g_doc = google_sub.add_parser("doctor", help="检查 camoufox / pyotp / tempgmail 可用性")
    g_doc.add_argument("--proxy", action="append")
    g_doc.set_defaults(func=cmd_google_doctor)

    listing = sub.add_parser("list", help="show stored accounts")
    shared(listing)
    listing.add_argument("--limit", type=int, default=20)
    listing.set_defaults(func=cmd_list)

    domains = sub.add_parser("domains", help="mail-domain scorecard (ok/bad per domain)")
    shared(domains)
    domains.add_argument("--json", action="store_true")
    domains.set_defaults(func=cmd_domains)

    export = sub.add_parser("export", help="write JSONL/CSV for the gateway")
    shared(export)
    export.add_argument("--format", choices=["jsonl", "csv"], default="jsonl")
    export.add_argument("--file", dest="out_file")
    export.set_defaults(func=cmd_export)

    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:  # pragma: no cover - non-standard streams
        pass
    args = build_parser().parse_args(argv)
    return int(args.func(args) or 0)
