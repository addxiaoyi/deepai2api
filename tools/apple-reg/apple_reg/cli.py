"""CLI：Apple ID → DeepAI Key，并推进网关号池。

    python -m apple_reg run --accounts-file apple-accounts.txt --out out --push-url http://127.0.0.1:8787 --push-token $TOKEN
    python -m apple_reg run --account "mail@icloud.com----pass----TOTPSECRET" --headful
    python -m apple_reg totp --account mail@icloud.com        # 看当前 6 位码
    python -m apple_reg verify --api-key <key>
    python -m apple_reg doctor
    python -m apple_reg list / export / push
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from . import accounts as accounts_mod
from . import apple as apple_api
from . import totp as totp_mod
from .errors import AppleError
from .store import Store
import os


def _sms_chain() -> list[dict]:
    """从 APPLE_SMS_CHAIN 读短信通道链（JSON 数组）。"""
    raw = os.environ.get("APPLE_SMS_CHAIN", "").strip()
    if not raw:
        return []
    try:
        rows = json.loads(raw)
    except ValueError:
        return []
    return [row for row in rows if isinstance(row, dict) and row.get("provider")]


def _emit(event: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(event, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _load_accounts(args: argparse.Namespace) -> list[accounts_mod.AppleAccount]:
    rows: list[accounts_mod.AppleAccount] = []
    for inline in args.account or []:
        parsed = accounts_mod.parse_line(inline)
        if parsed:
            rows.append(parsed)
        else:
            raise AppleError(f"账号格式不对：{accounts_mod.redact(inline)[:60]}（应为 email----password----totp）")
    if args.accounts_file:
        path = Path(args.accounts_file)
        if not path.exists():
            raise AppleError(f"账号文件不存在：{path}")
        rows.extend(accounts_mod.parse_accounts(path.read_text(encoding="utf-8")))
    if getattr(args, "from_store", False):
        store = _store(args)
        try:
            for row in store.accounts():
                if row.get("api_key"):
                    continue
                rows.append(
                    accounts_mod.AppleAccount(
                        email=row["email"],
                        password=row.get("password") or "",
                        totp_secret=row.get("totp_secret") or "",
                        note=row.get("note") or "",
                    )
                )
        finally:
            store.close()
    if not rows:
        raise AppleError("没有账号：用 --account / --accounts-file / --from-store")
    # 去重
    unique: dict[str, accounts_mod.AppleAccount] = {}
    for account in rows:
        unique[account.email.lower()] = account
    return list(unique.values())


def _store(args: argparse.Namespace) -> Store:
    return Store(Path(args.out or "out") / "accounts.sqlite3")


def _push(args: argparse.Namespace, record: dict[str, Any]) -> bool:
    """回推网关号池：DeepAI 的账号池吃 `POST /api/admin/accounts`。"""
    if not (args.push_url and args.push_token):
        return False
    import httpx

    payload = {
        "apiKey": record.get("api_key", ""),
        "username": record.get("email", ""),
        "email": record.get("email", ""),
        "password": record.get("password", ""),
        "label": f"apple:{record.get('email', '')}",
        "auth": "apple",
    }
    try:
        with httpx.Client(timeout=30, trust_env=False) as client:
            response = client.post(
                f"{args.push_url.rstrip('/')}/api/admin/accounts",
                json=payload,
                headers={"Authorization": f"Bearer {args.push_token}", "Accept": "application/json"},
            )
        if response.status_code >= 400:
            _emit({"type": "push_error", "email": record.get("email"), "status": response.status_code, "body": (response.text or "")[:200]})
            return False
        _emit({"type": "pushed", "email": record.get("email")})
        return True
    except Exception as exc:  # noqa: BLE001
        _emit({"type": "push_error", "email": record.get("email"), "message": str(exc)[:200]})
        return False


def cmd_run(args: argparse.Namespace) -> int:
    store = _store(args)
    created = 0
    failed = 0
    pushed = 0
    try:
        accounts = _load_accounts(args)
        for index, account in enumerate(accounts):
            if args.json:
                _emit({"type": "attempt", "index": index, "email": account.email, "hasTotp": account.has_totp})
            else:
                print(f"[{index + 1}/{len(accounts)}] {account.email}（2FA={'有' if account.has_totp else '无'}）", flush=True)
            try:
                record = apple_api.run_apple_flow(
                    account,
                    headless=not args.headful,
                    proxy=(args.proxy or [""])[0] if args.proxy else "",
                    timeout=float(args.timeout),
                    log=(lambda m: _emit({"type": "log", "message": m})) if args.json else (lambda m: print(f"  {m}", flush=True)),
                )
            except AppleError as exc:
                failed += 1
                store.add({**account.as_dict(), "status": "failed", "last_error": exc.kind})
                store.mark_error(account.email, exc.kind, str(exc))
                if args.json:
                    _emit({"type": "failed", "email": account.email, "kind": exc.kind, "reason": str(exc)[:200]})
                    if not exc.retryable:
                        _emit({"type": "fatal", "email": account.email, "kind": exc.kind})
                else:
                    print(f"  ✗ {exc.kind}: {exc}", flush=True)
                continue
            except Exception as exc:  # noqa: BLE001
                failed += 1
                store.mark_error(account.email, "error", str(exc))
                if args.json:
                    _emit({"type": "failed", "email": account.email, "kind": "error", "reason": str(exc)[:200]})
                continue

            is_new = store.add(record)
            created += 1 if is_new else 0
            if args.json:
                _emit({"type": "account", "email": record["email"], "apiKey": record["api_key"][:8] + "…"})
            else:
                print(f"  ✓ api_key {record['api_key'][:8]}…", flush=True)
            if _push(args, record):
                pushed += 1
            time.sleep(max(0.0, args.pause))
        summary = {"requested": len(accounts), "created": created, "failed": failed, "pushed": pushed, "engine": "apple"}
        if args.json:
            _emit({"type": "done", "summary": summary})
        else:
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0 if created or pushed else 1
    finally:
        store.close()


def cmd_add(args: argparse.Namespace) -> int:
    """只把 Apple ID 记进池（status=pending），之后用 run --from-store 批量登录。"""
    store = _store(args)
    added = 0
    updated = 0
    try:
        accounts = _load_accounts(args)
        for account in accounts:
            is_new = store.add({**account.as_dict(), "status": "pending"})
            added += 1 if is_new else 0
            updated += 0 if is_new else 1
            if args.json:
                _emit({"type": "added" if is_new else "updated", **account.masked()})
    finally:
        store.close()
    summary = {"added": added, "updated": updated, "accounts": added + updated}
    if args.json:
        _emit({"type": "done", "summary": summary})
    else:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if added or updated else 1

def cmd_signup(args: argparse.Namespace) -> int:
    """用**协议**创建新的 Apple ID（不是登录已有号）。

    Apple 的创建流程强制绑手机号 + 机器人令牌，所以先跑 `capability()`：
    缺什么就明确报出来，而不是发一堆无效请求把自己 IP 打脏。
    """
    from . import signup as signup_api
    from . import sms as sms_api

    if args.probe:
        print(json.dumps(signup_api.probe(proxy=(args.proxy or [""])[0] if args.proxy else ""), ensure_ascii=False, indent=2))
        return 0

    cookies: dict[str, str] = {}
    if args.cookies:
        try:
            cookies = json.loads(args.cookies)
        except ValueError:
            print(json.dumps({"ok": False, "error": "--cookies 要是 JSON 对象"}, ensure_ascii=False))
            return 2
    bot_headers: dict[str, str] = {}
    if args.bot_headers:
        try:
            bot_headers = json.loads(args.bot_headers)
        except ValueError:
            bot_headers = {}

    spec = signup_api.SignupRequest(
        email=(args.email or "").strip(),
        password=args.password or "",
        phone=(args.phone or "").strip(),
        first_name=args.first_name or "Alex",
        last_name=args.last_name or "Chen",
        cookies=cookies,
        scnt=args.scnt or "",
        bot_headers=bot_headers,
    )

    provider = None
    sms_ready = False
    try:
        provider = sms_api.build_provider(
            args.sms_provider or "manual",
            api_key=args.sms_key or "",
            number=spec.phone,
            code=args.phone_code or "",
            country=args.sms_country or "",
            base=getattr(args, "sms_base", "") or "",
            chain=_sms_chain(),
        )
        sms_ready = True
    except sms_api.SmsError as exc:
        if args.json:
            _emit({"type": "log", "message": f"短信通道不可用：{exc}"})

    cap = signup_api.capability(spec, sms_configured=sms_ready)
    if not cap.ready:
        payload = {"ok": False, "capability": cap.as_dict(), "reason": "缺少运行条件"}
        if args.json:
            _emit({"type": "capability", **cap.as_dict()})
            _emit({"type": "done", "summary": payload})
        else:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 2

    try:
        with signup_api.AppleSignup(
            spec,
            proxy=(args.proxy or [""])[0] if args.proxy else "",
            log=(lambda m: _emit({"type": "log", "message": m})) if args.json else (lambda m: print(f"  {m}", flush=True)),
        ) as client:
            result = client.run(
                sms=(lambda: provider.wait_code(spec.phone)) if provider else None,
            )
    except signup_api.AppleSignupError as exc:
        payload = {"ok": False, "kind": exc.kind, "error": str(exc)[:300], "detail": exc.detail}
        if args.json:
            _emit({"type": "failed", "kind": exc.kind, "reason": str(exc)[:200]})
            _emit({"type": "done", "summary": payload})
        else:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 1
    finally:
        if provider is not None:
            try:
                provider.close()
            except Exception:  # noqa: BLE001
                pass

    if args.json:
        _emit({"type": "created", "email": result["email"], "steps": len(result["steps"])})
        _emit({"type": "done", "summary": result})
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cmd_import(args: argparse.Namespace) -> int:
    """把"已经能用的凭据"直接入池：api_key 或 desktop-auth code。

    为什么需要这条路：Apple 登录页有客户端 SRP + 反自动化，headless 下可能过不去。
    这时人手动登录一次（30 秒），把拿到的 code 或 api_key 交给这里，
    号池/反代/面板立刻就能用 —— 自动化卡住不该挡住整条线。
    """
    store = _store(args)
    pushed = 0
    created = 0
    try:
        api_key = (args.api_key or "").strip()
        if not api_key and args.code:
            payload = apple_api.exchange_code(args.code.strip(), (args.verifier or "").strip())
            api_key = str(payload.get("api_key") or "")
            if args.json:
                _emit({"type": "exchanged", "apiKey": api_key[:8] + "…"})
        if not api_key:
            print(json.dumps({"ok": False, "error": "要给 --api-key 或 --code(+--verifier)"}, ensure_ascii=False))
            return 2

        check = apple_api.verify_key(api_key)
        if not check["ok"]:
            print(json.dumps({"ok": False, "verify": check}, ensure_ascii=False, indent=2))
            return 1

        email = (args.email or "").strip()
        if not email:
            profile = check.get("profile") or {}
            email = str(profile.get("email") or profile.get("username") or "imported@deepai").strip()
        password = totp_secret = ""
        if args.accounts_file:
            path = Path(args.accounts_file)
            if path.exists():
                for account in accounts_mod.parse_accounts(path.read_text(encoding="utf-8")):
                    if not email or account.email.lower() == email.lower():
                        password, totp_secret = account.password, account.totp_secret
                        email = account.email
                        break

        record = {
            "email": email.lower(),
            "password": password,
            "totp_secret": totp_secret,
            "api_key": api_key,
            "auth": "apple",
            "status": "active",
            "note": "imported",
        }
        created = 1 if store.add(record) else 0
        if args.json:
            _emit({"type": "account", "email": record["email"], "apiKey": api_key[:8] + "…", "verified": True})
        else:
            print(f"✓ {record['email']} 已入池（{api_key[:8]}…）", flush=True)
        if _push(args, record):
            pushed += 1
        summary = {"created": created, "pushed": pushed, "email": record["email"]}
        if args.json:
            _emit({"type": "done", "summary": summary})
        else:
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    finally:
        store.close()


def cmd_totp(args: argparse.Namespace) -> int:
    secret = (args.secret or "").strip()
    wanted = str(args.account or "").strip().lower()

    if not secret and args.accounts_file:
        path = Path(args.accounts_file)
        if path.exists():
            for account in accounts_mod.parse_accounts(path.read_text(encoding="utf-8")):
                if not wanted or account.email.lower() == wanted:
                    if account.totp_secret:
                        secret = account.totp_secret
                        break

    if not secret and wanted:
        # 再退一步：从 worker 自己的库里找（add 过的号）
        store = _store(args)
        try:
            for row in store.accounts():
                if row["email"].lower() == wanted and row.get("totp_secret"):
                    secret = row["totp_secret"]
                    break
        finally:
            store.close()
    if not secret:
        print(json.dumps({"ok": False, "error": "要给 --secret 或 --accounts-file + --account"}, ensure_ascii=False))
        return 2
    code = totp_mod.totp(secret)
    left = totp_mod.remaining()
    payload = {"ok": True, "code": code, "remaining": left, "secretMasked": secret[:4] + "…" + secret[-4:] if len(secret) > 10 else "…"}
    print(json.dumps(payload, ensure_ascii=False))
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    if not args.api_key:
        store = _store(args)
        try:
            keys = store.keys()
        finally:
            store.close()
        if not keys:
            print(json.dumps({"ok": False, "error": "没有 api_key（用 --api-key 或先跑 run）"}, ensure_ascii=False))
            return 2
        args.api_key = keys[0]
    info = apple_api.verify_key(args.api_key, proxy=(args.proxy or [""])[0] if args.proxy else "")
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0 if info.get("ok") else 1


def cmd_doctor(args: argparse.Namespace) -> int:
    report: dict[str, Any] = {}
    try:
        import camoufox  # noqa: F401

        report["camoufox"] = "installed"
    except ImportError:
        report["camoufox"] = "missing（pip install 'camoufox[geoip]'）"
    # TOTP 自检：用 RFC 6238 的向量
    try:
        vector = totp_mod.totp("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ", at=59, digits=8)
        report["totp"] = "ok" if vector == "94287082" else f"FAIL（{vector}）"
    except Exception as exc:  # noqa: BLE001
        report["totp"] = f"error: {exc}"
    try:
        with __import__("httpx").Client(timeout=15, trust_env=False) as client:
            response = client.get("https://deepai.org/deepai_code/desktop_auth/")
            report["desktopAuth"] = {"status": response.status_code, "len": len(response.text or "")}
    except Exception as exc:  # noqa: BLE001
        report["desktopAuth"] = f"unreachable: {exc}"
    store = _store(args)
    try:
        report["store"] = store.counts()
        report["failures"] = store.failure_summary()
    finally:
        store.close()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    store = _store(args)
    try:
        rows = store.accounts()
        counts = store.counts()
    finally:
        store.close()
    for row in rows:
        row.pop("password", None)
        row.pop("totp_secret", None)
        row["api_key"] = (row.get("api_key") or "")[:8] + "…" if row.get("api_key") else ""
    print(json.dumps({"counts": counts, "accounts": rows}, ensure_ascii=False, indent=2))
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    store = _store(args)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    ext = {"keys": "txt", "jsonl": "jsonl", "csv": "csv"}[args.format]
    target = Path(args.export_out) if args.export_out else Path(args.out or "out") / "exports" / f"apple-{stamp}.{ext}"
    try:
        rows = store.export(target, kind=args.format)
    finally:
        store.close()
    print(json.dumps({"file": str(target), "rows": rows, "format": args.format}, ensure_ascii=False))
    return 0


def cmd_push(args: argparse.Namespace) -> int:
    store = _store(args)
    try:
        rows = store.with_key()
    finally:
        store.close()
    pushed = 0
    for row in rows:
        if _push(args, row):
            pushed += 1
    print(json.dumps({"pushed": pushed, "total": len(rows)}, ensure_ascii=False))
    return 0 if pushed else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="apple_reg", description="Apple ID → DeepAI Key（社交登录路线）")
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--out", default="out", help="数据目录")
        p.add_argument("--proxy", action="append")
        p.add_argument("--json", action="store_true")

    run = sub.add_parser("run", help="登录 Apple ID 并换 DeepAI Key")
    common(run)
    run.add_argument("--accounts-file", default="", help="一行一个 email----password----totp")
    run.add_argument("--account", action="append", help="内联账号（可重复）")
    run.add_argument("--headful", action="store_true")
    run.add_argument("--timeout", type=float, default=240.0)
    run.add_argument("--pause", type=float, default=3.0, help="每个号之间等几秒")
    run.add_argument("--from-store", action="store_true", help="登录池里还没拿到 Key 的号")
    run.add_argument("--push-url", default="")
    run.add_argument("--push-token", default="")
    run.set_defaults(func=cmd_run)

    add = sub.add_parser("add", help="只把 Apple ID 记进池（不登录）")
    common(add)
    add.add_argument("--accounts-file", default="")
    add.add_argument("--account", action="append")
    add.set_defaults(func=cmd_add)

    su = sub.add_parser("signup", help="用协议创建新 Apple ID（需手机号 + 短信通道）")
    common(su)
    su.add_argument("--email", default="")
    su.add_argument("--password", default="")
    su.add_argument("--phone", default="")
    su.add_argument("--first-name", dest="first_name", default="Alex")
    su.add_argument("--last-name", dest="last_name", default="Chen")
    su.add_argument("--cookies", default="", help='会话 cookie JSON，如 {"scnt":"…","aasp":"…"}')
    su.add_argument("--scnt", default="", help="Apple 的 scnt 会话令牌")
    su.add_argument("--bot-headers", dest="bot_headers", default="", help="机器人评估头 JSON")
    su.add_argument("--sms-provider", dest="sms_provider", default="manual", choices=["manual", "5sim", "sms-activate"])
    su.add_argument("--sms-key", dest="sms_key", default="")
    su.add_argument(
        "--sms-base",
        dest="sms_base",
        default=__import__("os").environ.get("SMS_API_BASE", ""),
        help="sms-activate 兼容平台的 base（grizzlysms / tiger-sms / smshub …）",
    )
    su.add_argument("--sms-country", dest="sms_country", default="")
    su.add_argument("--phone-code", dest="phone_code", default="")
    su.add_argument("--probe", action="store_true", help="只探活端点，不建号")
    su.set_defaults(func=cmd_signup)

    imp = sub.add_parser("import", help="用 api_key 或 desktop-auth code 直接入池（人工登录一次）")
    common(imp)
    imp.add_argument("--api-key", default="")
    imp.add_argument("--code", default="", help="desktop_auth 回调 URL 里的 code")
    imp.add_argument("--verifier", default="", help="与 code 配套的 PKCE verifier")
    imp.add_argument("--email", default="")
    imp.add_argument("--accounts-file", default="")
    imp.add_argument("--push-url", default="")
    imp.add_argument("--push-token", default="")
    imp.set_defaults(func=cmd_import)

    totp = sub.add_parser("totp", help="算当前 6 位码（不需要 2fa.fun）")
    common(totp)
    totp.add_argument("--secret", default="")
    totp.add_argument("--account", default="")
    totp.add_argument("--accounts-file", default="")
    totp.set_defaults(func=cmd_totp)

    verify = sub.add_parser("verify", help="用 api_key 打一次 profile")
    common(verify)
    verify.add_argument("--api-key", default="")
    verify.set_defaults(func=cmd_verify)

    doctor = sub.add_parser("doctor", help="依赖 / TOTP 自检 / 站点探针")
    common(doctor)
    doctor.set_defaults(func=cmd_doctor)

    listing = sub.add_parser("list", help="库里的账号（脱敏）")
    common(listing)
    listing.set_defaults(func=cmd_list)

    export = sub.add_parser("export", help="导出 keys | jsonl | csv")
    common(export)
    export.add_argument("--format", choices=["keys", "jsonl", "csv"], default="keys")
    export.add_argument("--export-out", default="")
    export.set_defaults(func=cmd_export)

    push = sub.add_parser("push", help="把库里已有的 Key 回推网关")
    common(push)
    push.add_argument("--push-url", default="")
    push.add_argument("--push-token", default="")
    push.set_defaults(func=cmd_push)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except AppleError as exc:
        print(json.dumps({"ok": False, "kind": exc.kind, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
