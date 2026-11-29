"""CLI：probe / models / free / chat / verify / import / export。

    python -m kilo_reg probe                 # 模型数 + 匿名免费可用性 + 镜像
    python -m kilo_reg free -n 20            # 列免费模型
    python -m kilo_reg chat --model kilo-auto/free
    python -m kilo_reg verify --key <JWT>    # 付费 Key 是否能用
    python -m kilo_reg import --keys-file keys.txt --out out
    python -m kilo_reg export --out out
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from . import gateway as gw
from .store import Store


def _emit(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _target(args: argparse.Namespace) -> gw.KiloTarget:
    return gw.KiloTarget(
        base=args.base or gw.DEFAULT_BASE,
        key=getattr(args, "key", "") or "",
        org_id=getattr(args, "org", "") or "",
        proxy=(args.proxy or [""])[0] if getattr(args, "proxy", None) else "",
        timeout=float(getattr(args, "timeout", 60) or 60),
    )


def _store(args: argparse.Namespace) -> Store:
    return Store(Path(getattr(args, "out", "out") or "out") / "kilo.sqlite3")


def cmd_probe(args: argparse.Namespace) -> int:
    report = gw.probe(_target(args))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    ok = bool(report.get("anonymous", {}).get("ok"))
    return 0 if ok else 1


def cmd_models(args: argparse.Namespace) -> int:
    info = gw.list_models(_target(args))
    if args.json:
        _emit({"type": "models", **info})
        return 0
    print(json.dumps({"base": info["base"], "count": info["count"], "free": info["free"]}, ensure_ascii=False, indent=2))
    return 0


def cmd_free(args: argparse.Namespace) -> int:
    info = gw.list_models(_target(args))
    rows = info["free"][: max(1, int(args.count or 20))]
    print(json.dumps({"count": len(info["free"]), "free": rows}, ensure_ascii=False, indent=2))
    return 0


def cmd_chat(args: argparse.Namespace) -> int:
    result = gw.chat(_target(args), model=args.model or "kilo-auto/free", prompt=args.prompt or "say ok")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


def cmd_verify(args: argparse.Namespace) -> int:
    if not args.key:
        print(json.dumps({"ok": False, "error": "需要 --key"}, ensure_ascii=False))
        return 2
    result = gw.verify_key(_target(args))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


def cmd_import(args: argparse.Namespace) -> int:
    store = _store(args)
    added = 0
    updated = 0
    try:
        rows: list[str] = []
        if args.keys_file:
            path = Path(args.keys_file)
            if not path.exists():
                raise gw.KiloError(f"文件不存在：{path}")
            rows = [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        rows.extend(args.key or [])
        if not rows:
            print(json.dumps({"ok": False, "error": "用 --key 或 --keys-file"}, ensure_ascii=False))
            return 2
        for row in rows:
            if row.startswith("#"):
                continue
            parts = [p.strip() for p in row.split("|")]
            record = {
                "label": args.label or f"kilo-{len(rows)}",
                "key": parts[0],
                "orgId": parts[1] if len(parts) > 1 else "",
                "status": "active",
                "note": "",
            }
            if not record["key"]:
                continue
            if store.add(record):
                added += 1
            else:
                updated += 1
            if args.json:
                _emit({"type": "added" if added else "updated", "label": record["label"], "orgId": record["orgId"]})
    finally:
        store.close()
    summary = {"added": added, "updated": updated}
    print(json.dumps(summary, ensure_ascii=False)) if not args.json else _emit({"type": "done", "summary": summary})
    return 0 if added or updated else 1


def cmd_list(args: argparse.Namespace) -> int:
    store = _store(args)
    try:
        rows = store.accounts()
        counts = store.counts()
    finally:
        store.close()
    for row in rows:
        row["key"] = (row["key"][:10] + "…") if row.get("key") else ""
    print(json.dumps({"counts": counts, "keys": rows}, ensure_ascii=False, indent=2))
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    store = _store(args)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = Path(args.export_out) if args.export_out else Path(args.out or "out") / "exports" / f"kilo-{stamp}.txt"
    try:
        rows = store.export(target)
    finally:
        store.close()
    print(json.dumps({"file": str(target), "rows": rows}, ensure_ascii=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="kilo_reg", description="Kilo Code 网关（OpenAI 兼容，匿名可用免费模型）")
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser, *, with_key: bool = False) -> None:
        p.add_argument("--base", default="")
        p.add_argument("--proxy", action="append")
        p.add_argument("--timeout", type=float, default=60.0)
        p.add_argument("--json", action="store_true")
        if with_key:
            p.add_argument("--key", default="")
            p.add_argument("--org", default="")

    probe = sub.add_parser("probe", help="探活：模型数 + 匿名免费 + 镜像")
    common(probe)
    probe.set_defaults(func=cmd_probe)

    models = sub.add_parser("models", help="列模型")
    common(models)
    models.set_defaults(func=cmd_models)

    free = sub.add_parser("free", help="列免费模型")
    common(free)
    free.add_argument("-n", "--count", type=int, default=20)
    free.set_defaults(func=cmd_free)

    chat = sub.add_parser("chat", help="打一次 chat/completions")
    common(chat, with_key=True)
    chat.add_argument("--model", default="kilo-auto/free")
    chat.add_argument("--prompt", default="say ok")
    chat.set_defaults(func=cmd_chat)

    verify = sub.add_parser("verify", help="验证付费 Key")
    common(verify, with_key=True)
    verify.set_defaults(func=cmd_verify)

    imp = sub.add_parser("import", help="导入 Key（可带 |orgId）")
    common(imp)
    imp.add_argument("--key", action="append")
    imp.add_argument("--keys-file", dest="keys_file", default="")
    imp.add_argument("--label", default="")
    imp.add_argument("--out", default="out")
    imp.set_defaults(func=cmd_import)

    listing = sub.add_parser("list", help="池里的 Key（打码）")
    common(listing)
    listing.add_argument("--out", default="out")
    listing.set_defaults(func=cmd_list)

    export = sub.add_parser("export", help="导出 Key")
    common(export)
    export.add_argument("--out", default="out")
    export.add_argument("--export-out", dest="export_out", default="")
    export.set_defaults(func=cmd_export)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except gw.KiloError as exc:
        print(json.dumps({"ok": False, "kind": exc.kind, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())