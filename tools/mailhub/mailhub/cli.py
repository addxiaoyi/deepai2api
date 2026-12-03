"""CLI：probe / wait / parse。

    python -m mailhub probe --provider imap --host imap.qq.com --user u --pass p
    python -m mailhub wait  --provider imap ... --kind aws --keywords aws,amazon
    python -m mailhub parse --file mail.eml --kind xai     # 离线调试解析（不联网）
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .parse import best_code, decode_message, extract_code, extract_link
from .extract import best_code as best_code_v2, extract_link as extract_link_v2, extract_candidates
from .providers import MailError, build, probe


def _config(args: argparse.Namespace) -> dict:
    return {
        "provider": args.provider,
        "host": args.host,
        "user": args.user,
        "password": args.password,
        "domain": args.domain,
        "base": args.base,
        "admin_auth": args.admin_auth,
        "api_key": args.api_key,
        "accounts_file": args.accounts_file,
        "address": args.address,
        "code": args.code,
    }


def cmd_probe(args: argparse.Namespace) -> int:
    try:
        provider = build(_config(args))
    except MailError as exc:
        print(json.dumps({"ok": False, "kind": exc.kind, "error": str(exc)}, ensure_ascii=False))
        return 2
    try:
        report = probe(provider)
    finally:
        provider.close()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("ok") else 1


def cmd_wait(args: argparse.Namespace) -> int:
    try:
        provider = build(_config(args))
    except MailError as exc:
        print(json.dumps({"ok": False, "kind": exc.kind, "error": str(exc)}, ensure_ascii=False))
        return 2
    keywords = [k.strip() for k in str(args.keywords or "").split(",") if k.strip()]
    try:
        box = provider.acquire(args.prefix or "")
        code = provider.wait_code(
            box,
            kind=args.kind,
            keywords=keywords,
            timeout=float(args.timeout),
            poll=float(args.poll),
        )
    except MailError as exc:
        print(json.dumps({"ok": False, "kind": exc.kind, "error": str(exc)[:240]}, ensure_ascii=False))
        return 1
    finally:
        provider.close()
    print(json.dumps({"ok": True, "address": box.address, "kind": args.kind, "code": code}, ensure_ascii=False))
    return 0


def cmd_parse(args: argparse.Namespace) -> int:
    path = Path(args.file)
    if not path.exists():
        print(json.dumps({"ok": False, "error": f"文件不存在：{path}"}, ensure_ascii=False))
        return 2
    message = decode_message(path.read_bytes())
    result = {
        "ok": True,
        "subject": message.subject,
        "sender": message.sender,
        "date": message.date,
        "parts": message.parts,
        "code": extract_code(message.body, args.kind),
        # 先走高置信度引擎（RegisterHub 移植），抽不到再回落到旧正则。
        # 两套并存是为了不改变既有行为 —— 新引擎失手时旧逻辑仍能兜住。
        "best": best_code_v2(subject=message.subject, text=message.body) or best_code(message, kind=args.kind),
        "link": extract_link_v2(subject=message.subject, text=message.body)
        or extract_link(message.body, prefer=["verify", "confirm"]),
        "candidates": [
            {"code": row.code, "confidence": round(row.confidence, 3), "kind": row.kind, "reason": row.reason}
            for row in extract_candidates(subject=message.subject, text=message.body)
        ],
        "preview": message.body[:240],
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cmd_pool(args: argparse.Namespace) -> int:
    """邮箱池：看状态 / 批量导入 / 回收过期租约。"""
    from .pool import MailPool, MailPoolError

    try:
        pool = MailPool(args.db)
    except MailPoolError as exc:
        print(json.dumps({"ok": False, "code": exc.code, "error": str(exc)}, ensure_ascii=False))
        return 2

    try:
        if args.pool_action == "stats":
            print(json.dumps({"ok": True, **pool.stats()}, ensure_ascii=False))
            return 0

        if args.pool_action == "list":
            rows = pool.list(status=args.status, limit=args.limit)
            print(json.dumps({"ok": True, "accounts": [{"address": r.address, "status": r.status, "failCount": r.fail_count} for r in rows]}, ensure_ascii=False))
            return 0

        if args.pool_action == "import":
            text = Path(args.file).read_text(encoding="utf-8") if args.file else ""
            rows = [line.strip() for line in text.splitlines() if line.strip() and not line.startswith("#")]
            result = pool.add_many(rows, provider=args.provider)
            print(json.dumps({"ok": True, **result}, ensure_ascii=False))
            return 0

        if args.pool_action == "reap":
            print(json.dumps({"ok": True, "reaped": pool.reap_expired()}, ensure_ascii=False))
            return 0

        if args.pool_action == "replenish":
            from .replenish import replenish

            # replenish 的默认就是 duckmail：只有它会「造新地址」，
            # imap/outlook 这些只是「读已有邮箱」，拿它们补货等于没补。
            provider_name = (args.provider or "").strip().lower()
            if provider_name in ("", "imap"):
                provider_name = "duckmail"
            if provider_name not in ("duckmail",):
                print(json.dumps({"ok": False, "code": "PROVIDER_CANNOT_MINT", "error": f"{provider_name} 不会造新地址，只有 duckmail 能补货"}, ensure_ascii=False))
                return 2

            from .providers import DuckMailProvider

            mailer = DuckMailProvider(api_key=os.environ.get("DUCKMAIL_API_KEY", ""))

            def mint() -> dict:
                box = mailer.acquire()
                return {"address": box.address, "password": box.password}

            try:
                result = replenish(args.db, mint=mint, target=args.target, batch=args.batch, provider=provider_name, dry_run=args.dry_run)
            finally:
                mailer.close()
            print(json.dumps(result, ensure_ascii=False))
            return 0 if result.get("ok") else 2
    finally:
        pool.close()

    print(json.dumps({"ok": False, "error": f"未知操作 {args.pool_action}"}, ensure_ascii=False))
    return 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mailhub", description="统一邮箱层")
    sub = parser.add_subparsers(dest="command", required=True)

    p_pool = sub.add_parser("pool", help="邮箱池：stats / list / import / reap")
    p_pool.add_argument("pool_action", choices=["stats", "list", "import", "reap", "replenish"])
    p_pool.add_argument("--db", default=os.environ.get("MAILHUB_POOL_DB", "data/mail-pool.db"))
    p_pool.add_argument("--file", default="")
    p_pool.add_argument("--provider", default="imap")
    p_pool.add_argument("--status", default="")
    p_pool.add_argument("--limit", type=int, default=50)
    p_pool.add_argument("--target", type=int, default=50, help="补货目标：池里至少保留多少个可用号")
    p_pool.add_argument("--batch", type=int, default=20, help="单次最多造多少个")
    p_pool.add_argument("--dry-run", action="store_true")
    p_pool.set_defaults(func=cmd_pool)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--provider", default="manual")
        p.add_argument("--host", default="")
        p.add_argument("--user", default="")
        p.add_argument("--password", default="")
        p.add_argument("--domain", default="")
        p.add_argument("--base", default="")
        p.add_argument("--admin-auth", dest="admin_auth", default="")
        p.add_argument("--api-key", dest="api_key", default="")
        p.add_argument("--accounts-file", dest="accounts_file", default="")
        p.add_argument("--address", default="")
        p.add_argument("--code", default="")

    p1 = sub.add_parser("probe", help="拿一个地址验证通道是否可用")
    common(p1)
    p1.set_defaults(func=cmd_probe)

    p2 = sub.add_parser("wait", help="等一封验证码邮件")
    common(p2)
    p2.add_argument("--kind", default="generic")
    p2.add_argument("--keywords", default="")
    p2.add_argument("--prefix", default="")
    p2.add_argument("--timeout", type=float, default=300.0)
    p2.add_argument("--poll", type=float, default=5.0)
    p2.set_defaults(func=cmd_wait)

    p3 = sub.add_parser("parse", help="离线解析一封 .eml")
    p3.add_argument("--file", required=True)
    p3.add_argument("--kind", default="generic")
    p3.set_defaults(func=cmd_parse)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())