"""CLI：probe / doctor / gen / run / list / export。

    python -m aws_reg probe                     # 端点 + bundle + hCaptcha 探活
    python -m aws_reg gen --provider duck -n 3   # 生成身份（不注册）
    python -m aws_reg run --provider catchall --domain example.com \
        --captcha-token <hCaptcha token> --phone +1555… --sms-provider manual --phone-code 123456
    python -m aws_reg list / export
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from . import api
from . import browser as browser_mod
from . import captcha as captcha_mod
from . import classic as classic_mod
from . import identity
from . import otp as otp_mod
from .store import Store


def _emit(event: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(event, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _store(args: argparse.Namespace) -> Store:
    return Store(Path(args.out or "out") / "accounts.sqlite3")


def _sms(args: argparse.Namespace):
    """把 --sms-provider 变成 wait_code 回调；manual 直接用 --phone-code。"""
    if getattr(args, "phone_code", ""):
        code = args.phone_code
        return lambda: code
    return None


def cmd_probe(args: argparse.Namespace) -> int:
    report = api.probe(proxy=(args.proxy or [""])[0] if args.proxy else "")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    page = report["endpoints"].get("page") or {}
    return 0 if page.get("status", 0) < 400 else 1


def cmd_doctor(args: argparse.Namespace) -> int:
    store = _store(args)
    try:
        counts = store.counts()
        failures = store.failures()
    finally:
        store.close()
    report = {
        "store": counts,
        "failures": failures,
        "signupPage": api.SIGNUP_PAGE,
        "signupApi": api.SIGNUP_API,
        "captcha": "hCaptcha",
        "requirements": ["邮箱", "hCaptcha", "手机验证", "（多数场景）支付方式"],
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def cmd_gen(args: argparse.Namespace) -> int:
    rows = []
    for _ in range(max(1, int(args.count or 1))):
        ident = identity.make_identity(provider=args.provider, domain=args.domain or "")
        rows.append(ident.as_dict())
        if args.json:
            _emit({"type": "identity", **ident.public()})
    if not args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    return 0


def cmd_classic(args: argparse.Namespace) -> int:
    """真实注册页（signin.aws.amazon.com/signup，Next.js）的协议层。

    csrf 自动抓；`metadata1`（设备指纹）与 `captchaStatusToken`（AMS captcha）
    必须由 `browser` 子命令产出后注入。
    """
    if args.identities_file:
        path = Path(args.identities_file)
        if not path.exists():
            raise api.AwsError(f"身份文件不存在：{path}")
        idents = identity.parse_identities(path.read_text(encoding="utf-8"))
    elif args.email:
        idents = [identity.Identity(first="alex", last="chen", email=args.email, password=args.password or "", provider="custom")]
    else:
        idents = [identity.make_identity(provider=args.provider or "catchall", domain=args.domain or "")]
    if not idents:
        raise api.AwsError("没有身份：用 --email / --identities-file / --count")

    spec = classic_mod.ClassicRequest(
        email=idents[0].email,
        password=idents[0].password,
        account_name=args.account_name or "",
        captcha_status_token=args.captcha_status_token or "",
        metadata1=args.metadata1 or "",
    )

    with classic_mod.AwsClassic(
        spec,
        proxy=(args.proxy or [""])[0] if args.proxy else "",
        log=(lambda m: _emit({"type": "log", "message": m})) if args.json else (lambda m: print(f"  {m}", flush=True)),
    ) as client:
        warm = client.warm()
        cap = classic_mod.capability(spec, csrf=warm["csrf"])
        if args.probe:
            payload = {"ok": True, "warm": warm, "capability": cap}
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0
        if not cap["ready"]:
            payload = {"ok": False, "warm": warm, "capability": cap}
            if args.json:
                _emit({"type": "capability", **cap})
            else:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 2
        try:
            result = client.submit()
        except classic_mod.ClassicError as exc:
            payload = {"ok": False, "kind": exc.kind, "error": str(exc)[:240], "detail": exc.detail, "warm": warm}
            if args.json:
                _emit({"type": "failed", "kind": exc.kind, "reason": str(exc)[:200]})
            else:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 1
        payload = {"ok": True, "warm": warm, "submit": result}
        if args.json:
            _emit({"type": "created", "email": spec.email, "warm": warm})
        else:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0


def cmd_otp(args: argparse.Namespace) -> int:
    """单独测收信：等一个 AWS 验证码。"""
    provider = otp_mod.build_provider(
        code=args.otp or "",
        imap_host=args.imap_host or "",
        imap_user=args.imap_user or "",
        imap_pass=args.imap_pass or "",
        timeout=float(args.timeout or 120),
    )
    if provider is None:
        print(json.dumps({"ok": False, "error": "要给 --otp 或 --imap-host/--imap-user/--imap-pass"}, ensure_ascii=False))
        return 2
    try:
        code = provider()
    except otp_mod.OtpError as exc:
        print(json.dumps({"ok": False, "kind": exc.kind, "error": str(exc)[:240]}, ensure_ascii=False))
        return 1
    print(json.dumps({"ok": True, "code": code}, ensure_ascii=False))
    return 0


def _mail_config(args: argparse.Namespace) -> dict:
    """`--mail '{"provider":"imap",...}'` → dict；也支持 --mail-provider 简写。"""
    raw = getattr(args, "mail", "") or ""
    if raw:
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            print(json.dumps({"ok": False, "error": "--mail 要是 JSON 对象"}, ensure_ascii=False))
            return {}
    provider = getattr(args, "mail_provider", "") or ""
    if not provider:
        return {}
    return {
        "provider": provider,
        "host": getattr(args, "mail_host", "") or "",
        "user": getattr(args, "mail_user", "") or "",
        "password": getattr(args, "mail_pass", "") or "",
        "base": getattr(args, "mail_base", "") or "",
        "admin_auth": getattr(args, "mail_admin_auth", "") or "",
        "accounts_file": getattr(args, "mail_accounts_file", "") or "",
    }


def cmd_browser(args: argparse.Namespace) -> int:
    """半自动开号：自动填表 + 点验证码，人只补验证码/短信码。"""
    store = _store(args)
    try:
        if args.identities_file:
            path = Path(args.identities_file)
            if not path.exists():
                raise api.AwsError(f"身份文件不存在：{path}")
            idents = identity.parse_identities(path.read_text(encoding="utf-8"))
        else:
            idents = [
                identity.make_identity(provider=args.provider or "catchall", domain=args.domain or "")
                for _ in range(max(1, int(args.count or 1)))
            ]
        if not idents:
            raise api.AwsError("没有身份：用 --identities-file 或 --count")

        phone = ""
        if args.phone:
            phone = captcha_mod.normalize_phone(args.phone, default_region=args.phone_region or "CN")

        created = 0
        for ident in idents:
            say = (lambda m: _emit({"type": "log", "message": m})) if args.json else (lambda m: print(f"  {m}", flush=True))
            say(f"开始：{identity.redact_email(ident.email)} / {captcha_mod.mask_phone(phone)}")
            mail_cfg = _mail_config(args)
            try:
                provider = otp_mod.build_provider(
                    code=args.otp or "",
                    imap_host=args.imap_host or "",
                    imap_user=args.imap_user or "",
                    imap_pass=args.imap_pass or "",
                    mail_config=mail_cfg,
                    timeout=float(args.otp_timeout or 300),
                )
            except Exception as exc:  # noqa: BLE001
                if args.json:
                    _emit({"type": "log", "message": f"邮箱通道构建失败：{str(exc)[:120]}"})
                else:
                    print(f"  邮箱通道构建失败：{str(exc)[:120]}")
                provider = None
                mail_cfg = {}
            # 临时邮箱：必须用"刚分配到的那个地址"去注册，否则 OTP 永远收不到
            if mail_cfg:
                try:
                    hub = otp_mod._mailhub()
                    real = hub.build(mail_cfg)
                    box = real.acquire()  # 随机 local part：固定前缀会撞名/被拒
                    ident.email = box.address
                    provider = lambda: real.wait_code(
                        box,
                        kind="aws",
                        keywords=("aws", "amazon", "verify"),
                        timeout=float(args.otp_timeout or 300),
                    )
                    (lambda m: print(f"  {m}", flush=True))(
                        f"临时邮箱 {box.address}（{mail_cfg.get('provider')}）"
                    ) if not args.json else _emit(
                        {"type": "log", "message": f"临时邮箱 {box.address}（{mail_cfg.get('provider')}）"}
                    )
                except Exception as exc:  # noqa: BLE001
                    if args.json:
                        _emit({"type": "log", "message": f"临时邮箱不可用：{str(exc)[:120]}，回退手工 OTP"})
                    provider = None
            result = browser_mod.run_assisted(
                email=ident.email,
                password=ident.password,
                full_name=ident.full_name,
                phone=phone,
                account_name=args.account_name or "",
                otp_provider=provider,
                data_dir=args.data_dir or "data",
                line="aws",
                headless=bool(args.headless) and not bool(args.headful) or not args.headful,
                proxy=(args.proxy or [""])[0] if args.proxy else "",
                profile_dir=args.profile or "",
                timeout=float(args.timeout or 900),
                log=say,
            )
            dump_path = browser_mod.dump(
                result,
                Path(args.out or "out") / "browser" / f"{ident.email.split('@')[0]}-{int(time.time())}.json",
            )
            store.add(
                {
                    **ident.as_dict(),
                    "status": "active" if result.ok else result.stage,
                    "region": "",
                    "note": result.note[:120],
                }
            )
            if not result.ok:
                store.mark_error(ident.email, f"aws_browser_{result.stage}", result.note)
            else:
                created += 1
            if args.json:
                _emit({"type": "result", **result.public(), "dump": dump_path})
            else:
                print(json.dumps({**result.public(), "dump": dump_path}, ensure_ascii=False, indent=2))
        return 0 if created or not args.json else 1
    finally:
        store.close()


def cmd_captcha(args: argparse.Namespace) -> int:
    """取 hCaptcha token：浏览器自动抓 / 手工给 / 打印控制台调试片段。"""
    if args.debug_snippet:
        print(captcha_mod.debug_snippet())
        return 0
    if args.captcha_token:
        token = captcha_mod.manual(args.captcha_token)
        print(json.dumps({"ok": True, "source": "manual", "token": token, "len": len(token)}, ensure_ascii=False))
        return 0
    try:
        token = captcha_mod.from_browser(
            proxy=(args.proxy or [""])[0] if args.proxy else "",
            headless=not args.headful,
            timeout=float(args.timeout or 180),
            log=(lambda m: _emit({"type": "log", "message": m})) if args.json else (lambda m: print(f"  {m}", flush=True)),
        )
    except captcha_mod.CaptchaError as exc:
        print(json.dumps({"ok": False, "kind": exc.kind, "error": str(exc)[:240]}, ensure_ascii=False))
        return 1
    if args.json:
        _emit({"type": "captcha", "token": token, "len": len(token)})
    else:
        print(json.dumps({"ok": True, "source": "browser", "token": token, "len": len(token)}, ensure_ascii=False))
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    store = _store(args)
    created = 0
    failed = 0
    try:
        if args.identities_file:
            path = Path(args.identities_file)
            if not path.exists():
                raise api.AwsError(f"身份文件不存在：{path}")
            idents = identity.parse_identities(path.read_text(encoding="utf-8"))
        else:
            idents = [
                identity.make_identity(provider=args.provider or "catchall", domain=args.domain or "")
                for _ in range(max(1, int(args.count or 1)))
            ]
        if not idents:
            raise api.AwsError("没有身份：用 --identities-file 或 --count")

        phone = ""
        if args.phone:
            try:
                phone = captcha_mod.normalize_phone(args.phone, default_region=args.phone_region or "CN")
            except captcha_mod.CaptchaError as exc:
                print(json.dumps({"ok": False, "kind": exc.kind, "error": str(exc)}, ensure_ascii=False))
                return 2
        country = args.country or (captcha_mod.phone_country(phone) if phone else "US")

        for index, ident in enumerate(idents):
            spec = api.SignupRequest(
                email=ident.email,
                password=ident.password,
                full_name=ident.full_name,
                country=country,
                phone=phone,
                captcha_token=args.captcha_token or "",
            )
            cap = api.capability(spec, captcha_ready=bool(args.captcha_token), sms_ready=bool(args.phone_code))
            if not cap.ready:
                if args.json:
                    _emit({"type": "capability", "email": ident.email, **cap.as_dict()})
                else:
                    print(json.dumps({"ok": False, "email": ident.email, "capability": cap.as_dict()}, ensure_ascii=False, indent=2))
                failed += 1
                continue

            if args.json:
                _emit(
                    {
                        "type": "attempt",
                        "index": index,
                        "email": identity.redact_email(ident.email),
                        "phone": captcha_mod.mask_phone(phone),
                        "country": country,
                    }
                )
            try:
                with api.AwsSignup(
                    spec,
                    proxy=(args.proxy or [""])[0] if args.proxy else "",
                    log=(lambda m: _emit({"type": "log", "message": m})) if args.json else (lambda m: print(f"  {m}", flush=True)),
                ) as client:
                    result = client.run(sms=_sms(args))
            except api.AwsError as exc:
                failed += 1
                store.add({**ident.as_dict(), "status": "error"})
                store.mark_error(ident.email, exc.kind, str(exc))
                if args.json:
                    _emit({"type": "failed", "email": ident.email, "kind": exc.kind, "reason": str(exc)[:200]})
                else:
                    print(f"  ✗ {exc.kind}: {exc}", flush=True)
                continue

            store.add({**ident.as_dict(), "status": "active"})
            created += 1
            if args.json:
                _emit({"type": "account", "email": ident.email, "steps": len(result["steps"])})
            else:
                print(f"  ✓ {ident.email} 注册完成（{len(result['steps'])} 步）", flush=True)
            time.sleep(max(0.0, float(args.pause or 0)))
        summary = {"requested": len(idents), "created": created, "failed": failed}
        if args.json:
            _emit({"type": "done", "summary": summary})
        else:
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0 if created else 1
    finally:
        store.close()


def cmd_list(args: argparse.Namespace) -> int:
    store = _store(args)
    try:
        rows = store.accounts()
        counts = store.counts()
    finally:
        store.close()
    for row in rows:
        row.pop("password", None)
        row.pop("secret_key", None)
        row["access_key"] = (row.get("access_key") or "")[:8] + "…" if row.get("access_key") else ""
    print(json.dumps({"counts": counts, "accounts": rows}, ensure_ascii=False, indent=2))
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    store = _store(args)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    ext = {"credentials": "txt", "jsonl": "jsonl", "csv": "csv"}[args.format]
    target = Path(args.export_out) if args.export_out else Path(args.out or "out") / "exports" / f"aws-{stamp}.{ext}"
    try:
        rows = store.export(target, kind=args.format)
    finally:
        store.close()
    print(json.dumps({"file": str(target), "rows": rows, "format": args.format}, ensure_ascii=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="aws_reg", description="AWS 账号注册机（signup REST + hCaptcha + 手机验证）")
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--out", default="out")
        p.add_argument("--proxy", action="append")
        p.add_argument("--json", action="store_true")

    probe = sub.add_parser("probe", help="端点 / bundle / hCaptcha 探活")
    probe.add_argument("--proxy", action="append")
    probe.add_argument("--json", action="store_true")
    probe.set_defaults(func=cmd_probe)

    doc = sub.add_parser("doctor", help="池 / 失败分类 / 门槛")
    common(doc)
    doc.set_defaults(func=cmd_doctor)

    gen = sub.add_parser("gen", help="生成身份（不注册）")
    common(gen)
    gen.add_argument("-n", "--count", type=int, default=1)
    gen.add_argument("--provider", choices=["icloud", "duck", "catchall"], default="catchall")
    gen.add_argument("--domain", default="")
    gen.set_defaults(func=cmd_gen)

    run = sub.add_parser("run", help="跑一遍注册（缺门槛会明确报）")
    common(run)
    run.add_argument("-n", "--count", type=int, default=1)
    run.add_argument("--provider", choices=["icloud", "duck", "catchall"], default="catchall")
    run.add_argument("--domain", default="")
    run.add_argument("--country", default="US")
    run.add_argument("--phone", default="")
    run.add_argument("--phone-region", default="CN", help="纯数字手机号按哪个国家码补（默认 CN→+86）")
    run.add_argument("--phone-code", default="")
    run.add_argument("--captcha-token", default="")
    run.add_argument("--sms-provider", default="manual")
    run.add_argument("--identities-file", default="")
    run.add_argument("--pause", type=float, default=5.0)
    run.set_defaults(func=cmd_run)

    cl = sub.add_parser("classic", help="真实注册页协议（signin.aws.amazon.com/signup）")
    common(cl)
    cl.add_argument("--email", default="")
    cl.add_argument("--password", default="")
    cl.add_argument("--account-name", dest="account_name", default="")
    cl.add_argument("--metadata1", default="", help="设备指纹（从浏览器抓）")
    cl.add_argument("--captcha-status-token", dest="captcha_status_token", default="", help="AMS captcha token（从浏览器抓）")
    cl.add_argument("--provider", choices=["icloud", "duck", "catchall"], default="catchall")
    cl.add_argument("--domain", default="")
    cl.add_argument("--identities-file", default="")
    cl.add_argument("--probe", action="store_true", help="只抓 csrf/会话，看能力缺口")
    cl.set_defaults(func=cmd_classic)

    otp_parser = sub.add_parser("otp", help="单独测收信（IMAP 等 AWS 验证码）")
    otp_parser.add_argument("--otp", default="")
    otp_parser.add_argument("--imap-host", dest="imap_host", default="")
    otp_parser.add_argument("--imap-user", dest="imap_user", default="")
    otp_parser.add_argument("--imap-pass", dest="imap_pass", default="")
    otp_parser.add_argument("--timeout", type=float, default=120.0)
    otp_parser.set_defaults(func=cmd_otp)

    br = sub.add_parser("browser", help="半自动开号：自动填表+点验证码，人只补验证码/短信码")
    common(br)
    br.add_argument("-n", "--count", type=int, default=1)
    br.add_argument("--provider", choices=["icloud", "duck", "catchall"], default="catchall")
    br.add_argument("--domain", default="")
    br.add_argument("--phone", default="")
    br.add_argument("--phone-region", default="CN")
    br.add_argument("--headful", action="store_true", default=True)
    br.add_argument("--headless", action="store_true", help="无窗口（服务器/批量）")
    br.add_argument("--profile", default="", help="持久化浏览器 profile 目录")
    br.add_argument("--timeout", type=float, default=900.0)
    br.add_argument("--identities-file", default="")
    br.add_argument("--account-name", dest="account_name", default="")
    br.add_argument("--otp", default="", help="邮件验证码（手工一次性）")
    br.add_argument("--imap-host", dest="imap_host", default="")
    br.add_argument("--imap-user", dest="imap_user", default="")
    br.add_argument("--imap-pass", dest="imap_pass", default="")
    br.add_argument("--otp-timeout", dest="otp_timeout", type=float, default=300.0)
    br.add_argument("--data-dir", dest="data_dir", default="data", help="overlay 所在目录（默认 data）")
    br.add_argument("--mail", default="", help='统一邮箱层配置 JSON，如 {"provider":"imap","host":"…","user":"…","password":"…"}')
    br.add_argument("--mail-provider", dest="mail_provider", default="", choices=["", "imap", "outlook", "cloudflare", "duckmail", "manual"])
    br.add_argument("--mail-host", dest="mail_host", default="")
    br.add_argument("--mail-user", dest="mail_user", default="")
    br.add_argument("--mail-pass", dest="mail_pass", default="")
    br.add_argument("--mail-base", dest="mail_base", default="")
    br.add_argument("--mail-admin-auth", dest="mail_admin_auth", default="")
    br.add_argument("--mail-accounts-file", dest="mail_accounts_file", default="")
    br.set_defaults(func=cmd_browser)

    cap = sub.add_parser("captcha", help="取 hCaptcha token（浏览器自动 / 手工 / 打印调试片段）")
    cap.add_argument("--proxy", action="append")
    cap.add_argument("--captcha-token", default="")
    cap.add_argument("--headful", action="store_true")
    cap.add_argument("--timeout", type=float, default=180.0)
    cap.add_argument("--debug-snippet", action="store_true", help="打印浏览器控制台可粘的片段")
    cap.add_argument("--json", action="store_true")
    cap.set_defaults(func=cmd_captcha)

    listing = sub.add_parser("list", help="池里的账号（脱敏）")
    common(listing)
    listing.set_defaults(func=cmd_list)

    export = sub.add_parser("export", help="导出 credentials | jsonl | csv")
    common(export)
    export.add_argument("--format", choices=["credentials", "jsonl", "csv"], default="credentials")
    export.add_argument("--export-out", default="")
    export.set_defaults(func=cmd_export)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except api.AwsError as exc:
        print(json.dumps({"ok": False, "kind": exc.kind, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
