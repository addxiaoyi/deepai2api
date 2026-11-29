"""CLI：probe / doctor / add / list / test / export。

    python -m quickwork_reg probe            # 云端 + 本地 outpost 探活
    python -m quickwork_reg add --token <t>  # 会话入池（可带 --outpost）
    python -m quickwork_reg test             # 逐条会话验证
    python -m quickwork_reg list / export
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from . import session as S
from .store import Store


def _emit(event: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(event, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _store(args: argparse.Namespace) -> Store:
    return Store(Path(args.out or "out") / "sessions.sqlite3")


def _load(args: argparse.Namespace) -> list[S.Session]:
    rows: list[S.Session] = []
    if args.token:
        rows.append(S.Session(token=args.token, outpost=args.outpost or S.OUTPOST_DEFAULT, label=args.label or "quick-1"))
    if args.sessions_file:
        path = Path(args.sessions_file)
        if not path.exists():
            raise S.QuickError(f"会话文件不存在：{path}")
        rows.extend(S.parse_sessions(path.read_text(encoding="utf-8")))
    if not rows:
        raise S.QuickError("没有会话：用 --token 或 --sessions-file")
    return rows


def cmd_probe(args: argparse.Namespace) -> int:
    report = {"cloud": S.probe_cloud(), "outpost": S.outpost_url()}
    try:
        with __import__("httpx").Client(timeout=6, trust_env=False) as client:
            response = client.get(f"{report['outpost']}/")
        report["outpostStatus"] = response.status_code
        report["outpostUp"] = True
    except Exception as exc:  # noqa: BLE001
        report["outpostUp"] = False
        report["outpostError"] = str(exc)[:140]
    report["signupAvailable"] = False
    report["verdict"] = (
        "quick.aws.com 是 ServiceNow SSO 入口（无注册）；本地 outpost "
        + ("在跑，可复用会话" if report["outpostUp"] else "没起，先打开 Quick 客户端")
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["outpostUp"] else 1


def cmd_doctor(args: argparse.Namespace) -> int:
    store = _store(args)
    try:
        counts = store.counts()
        failures = store.failures()
    finally:
        store.close()
    outpost_up = False
    try:
        with __import__("httpx").Client(timeout=5, trust_env=False) as client:
            client.get(f"{S.outpost_url()}/")
        outpost_up = True
    except Exception:  # noqa: BLE001
        outpost_up = False
    cap = S.capability([], outpost_up=outpost_up)
    print(
        json.dumps(
            {
                "store": counts,
                "failures": failures,
                "outpostUp": outpost_up,
                "capability": cap.as_dict(),
                "signup": "不可用（SSO 专属）",
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_add(args: argparse.Namespace) -> int:
    store = _store(args)
    added = 0
    updated = 0
    try:
        for session in _load(args):
            if store.add(session.as_dict()):
                added += 1
            else:
                updated += 1
            if args.json:
                _emit({"type": "added" if added else "updated", **session.public()})
    finally:
        store.close()
    summary = {"added": added, "updated": updated}
    print(json.dumps(summary, ensure_ascii=False)) if not args.json else _emit({"type": "done", "summary": summary})
    return 0 if added or updated else 1


def cmd_test(args: argparse.Namespace) -> int:
    store = _store(args)
    ok = 0
    bad = 0
    try:
        for row in store.sessions():
            session = S.Session(
                token=row["token"],
                outpost=row["outpost"] or S.OUTPOST_DEFAULT,
                label=row["label"] or "",
                email=row["email"] or "",
            )
            try:
                report = S.probe_session(session)
                store.mark(row["id"], ok=True)
                ok += 1
                if args.json:
                    _emit({"type": "session", "label": session.label, "routes": report["routes"]})
            except S.QuickError as exc:
                store.mark(row["id"], ok=False, reason=str(exc))
                store.fail(session.label, exc.kind, str(exc))
                bad += 1
                if args.json:
                    _emit({"type": "failed", "label": session.label, "kind": exc.kind, "reason": str(exc)[:160]})
    finally:
        store.close()
    summary = {"ok": ok, "failed": bad}
    if args.json:
        _emit({"type": "done", "summary": summary})
    else:
        print(json.dumps(summary, ensure_ascii=False))
    return 0 if ok else 1


def cmd_list(args: argparse.Namespace) -> int:
    store = _store(args)
    try:
        rows = store.sessions()
        counts = store.counts()
    finally:
        store.close()
    for row in rows:
        row["token"] = (row["token"][:8] + "…") if row.get("token") else ""
    print(json.dumps({"counts": counts, "sessions": rows}, ensure_ascii=False, indent=2))
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    store = _store(args)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = Path(args.export_out) if args.export_out else Path(args.out or "out") / "exports" / f"quickwork-{stamp}.txt"
    try:
        rows = store.export(target, kind=args.format)
    finally:
        store.close()
    print(json.dumps({"file": str(target), "rows": rows, "format": args.format}, ensure_ascii=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="quickwork_reg", description="AWS Quick 会话池（无注册入口，只有会话中继）")
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--out", default="out")
        p.add_argument("--json", action="store_true")

    probe = sub.add_parser("probe", help="云端 + 本地 outpost 探活（证明没有注册口）")
    probe.add_argument("--json", action="store_true")
    probe.set_defaults(func=cmd_probe)

    doc = sub.add_parser("doctor", help="池 / outpost / capability")
    common(doc)
    doc.set_defaults(func=cmd_doctor)

    add = sub.add_parser("add", help="会话入池")
    common(add)
    add.add_argument("--token", default="")
    add.add_argument("--outpost", default="")
    add.add_argument("--label", default="")
    add.add_argument("--sessions-file", default="")
    add.set_defaults(func=cmd_add)

    test = sub.add_parser("test", help="逐条会话验证 outpost + token")
    common(test)
    test.set_defaults(func=cmd_test)

    listing = sub.add_parser("list", help="池里的会话（token 打码）")
    common(listing)
    listing.set_defaults(func=cmd_list)

    export = sub.add_parser("export", help="导出 tokens | json")
    common(export)
    export.add_argument("--format", choices=["tokens", "json"], default="tokens")
    export.add_argument("--export-out", default="")
    export.set_defaults(func=cmd_export)

    # 明确暴露"没有注册"这个事实，而不是让调用方以为漏了命令
    reg = sub.add_parser("signup", help="（不存在）AWS Quick 走 SSO，无注册入口")
    common(reg)
    reg.set_defaults(func=lambda a: (_ for _ in ()).throw(S.QuickError("无注册入口", kind=S.KIND_SSO_ONLY)))
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except S.QuickError as exc:
        print(json.dumps({"ok": False, "kind": exc.kind, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
