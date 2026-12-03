"""CLI：probe / wait / parse。

    python -m mailhub probe --provider imap --host imap.qq.com --user u --pass p
    python -m mailhub wait  --provider imap ... --kind aws --keywords aws,amazon
    python -m mailhub parse --file mail.eml --kind xai     # 离线调试解析（不联网）
"""

from __future__ import annotations

import argparse
import json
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mailhub", description="统一邮箱层")
    sub = parser.add_subparsers(dest="command", required=True)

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