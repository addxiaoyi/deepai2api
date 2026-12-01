"""CLI：specs / validate / run / pool / export / exporters。

    python -m protoreg specs
    python -m protoreg validate --site agnes
    python -m protoreg run --site agnes --email a@b.c --password pw --mail '{...}'
    python -m protoreg pool
    python -m protoreg export --format new-api --out out/newapi.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import engine as E
from . import exporters as X
from . import pull as L
from . import sync as Y
from . import push as P
from . import spec as S
from .store import Pool

ROOT = Path(__file__).resolve().parent.parent
SPECS_DIR = ROOT / "specs"
EXPORTERS_DIR = ROOT / "exporters"
DEFAULT_DB = "out/protoreg.sqlite3"


def _specs() -> dict[str, S.SiteSpec]:
    return S.load_dir(SPECS_DIR)


def _exporters() -> dict[str, X.Exporter]:
    return X.load_exporters(EXPORTERS_DIR)


def _mail_code(config: dict[str, Any], *, kind: str = "generic", keywords: tuple[str, ...] = ()) -> Any:
    if not config:
        return None
    try:
        import sys as _sys
        from pathlib import Path as _Path

        root = _Path(__file__).resolve().parents[2] / "mailhub"
        if str(root) not in _sys.path:
            _sys.path.insert(0, str(root))
        import mailhub  # type: ignore import-not-found

        provider = mailhub.build(config)
        box = provider.acquire()
        return lambda: provider.wait_code(box, kind=kind, keywords=keywords, timeout=300.0)
    except Exception:  # noqa: BLE001
        return None


def cmd_specs(args: argparse.Namespace) -> int:
    rows = [spec.as_dict() for spec in _specs().values()]
    print(json.dumps(rows, ensure_ascii=False, indent=2))
    return 0 if rows else 1


def cmd_validate(args: argparse.Namespace) -> int:
    specs = _specs()
    if args.site:
        if args.site not in specs:
            print(json.dumps({"ok": False, "error": f"未知站点：{args.site}"}, ensure_ascii=False))
            return 2
        specs = {args.site: specs[args.site]}
    report = [E.dry_run(spec) for spec in specs.values()]
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if all(not row["issues"] and not row["pendingVars"] for row in report) else 1


def cmd_exporters(args: argparse.Namespace) -> int:
    rows = [row.as_dict() for row in _exporters().values()]
    print(json.dumps(rows, ensure_ascii=False, indent=2))
    return 0 if rows else 1


def cmd_run(args: argparse.Namespace) -> int:
    specs = _specs()
    spec = specs.get(args.site)
    if spec is None:
        print(json.dumps({"ok": False, "error": f"未知站点：{args.site}（可选：{', '.join(specs)}）"}, ensure_ascii=False))
        return 2

    config = {}
    if args.mail:
        try:
            config = json.loads(args.mail)
        except ValueError:
            print(json.dumps({"ok": False, "error": "--mail 要是 JSON"}, ensure_ascii=False))
            return 2

    code_provider = (lambda: args.code) if args.code else _mail_code(config)
    captcha_solver = (lambda: args.captcha_token) if args.captcha_token else None

    try:
        result = E.run(
            spec,
            email=args.email,
            password=args.password,
            code_provider=code_provider,
            captcha_solver=captcha_solver,
            proxy=args.proxy,
            timeout=float(args.timeout),
            log=None if args.json else (lambda m: print(f"  {m}", flush=True)),
        )
    except E.RunError as exc:
        print(json.dumps({"ok": False, "kind": exc.kind, "error": str(exc)[:300], "detail": exc.detail}, ensure_ascii=False))
        if args.db:
            pool = Pool(args.db)
            try:
                pool.fail(args.site, args.email, exc.kind, str(exc))
            finally:
                pool.close()
        return 1

    if args.db:
        pool = Pool(args.db)
        try:
            pool.add(
                {
                    "site": spec.id,
                    "email": args.email,
                    "password": args.password,
                    "apiKey": result.key,
                    "apiBase": spec.api_base,
                    "models": ",".join(spec.pool.get("models") or []),
                    "group": spec.pool.get("group", "default"),
                }
            )
            counts = pool.counts()
        finally:
            pool.close()
    else:
        counts = {}

    payload = {**result.as_dict(), "site": spec.id, "email": args.email, "pool": counts}
    if args.json:
        payload["apiKey"] = result.key
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(json.dumps({k: v for k, v in payload.items() if k != "apiKey"}, ensure_ascii=False, indent=2))
    return 0 if result.ok else 1


def cmd_pool(args: argparse.Namespace) -> int:
    pool = Pool(args.db)
    try:
        counts = pool.counts()
        rows = pool.rows(args.site)
    finally:
        pool.close()
    for row in rows:
        row["password"] = "***" if row.get("password") else ""
        row["api_key"] = (row["api_key"][:10] + "…") if row.get("api_key") else ""
    print(json.dumps({"counts": counts, "accounts": rows}, ensure_ascii=False, indent=2))
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    exporters = _exporters()
    exporter = exporters.get(args.format)
    if exporter is None:
        print(json.dumps({"ok": False, "error": f"未知格式：{args.format}（可选：{', '.join(exporters)}）"}, ensure_ascii=False))
        return 2
    pool = Pool(args.db)
    try:
        records = pool.records(args.site, only_keyed=True)
    finally:
        pool.close()
    if not records:
        print(json.dumps({"ok": False, "error": "池里没有带 Key 的账号"}, ensure_ascii=False))
        return 1
    target = args.out or f"out/export-{exporter.id}.json"
    written = X.export(exporter, records, target)
    print(json.dumps({"ok": True, "format": exporter.id, "rows": len(records), "file": str(written)}, ensure_ascii=False))
    return 0


def cmd_push(args: argparse.Namespace) -> int:
    """把池里带 Key 的账号推成 new-api 渠道。"""
    pool = Pool(args.db)
    try:
        records = pool.records(args.site, only_keyed=True)
    finally:
        pool.close()
    if not records:
        print(json.dumps({"ok": False, "error": "池里没有带 Key 的账号"}, ensure_ascii=False))
        return 1

    channels = [
        P.channel_from_record(record, type_id=args.type, group=args.group, priority=args.priority, weight=args.weight)
        for record in records
    ]

    if args.dry_run:
        print(json.dumps({"ok": True, "dryRun": True, "channels": channels}, ensure_ascii=False, indent=2))
        return 0

    try:
        pusher = P.NewApiPusher(
            args.url,
            args.token,
            user_id=args.user_id,
            timeout=float(args.timeout),
            log=None if args.json else (lambda m: print(f"  {m}", flush=True)),
        )
        results = pusher.push_many(channels, skip_existing=args.skip_existing)
    except P.PushError as exc:
        print(json.dumps({"ok": False, "kind": exc.kind, "error": str(exc)[:240], "detail": exc.detail}, ensure_ascii=False))
        return 1

    summary = {
        "total": len(results),
        "created": sum(1 for r in results if r.action == "created"),
        "exists": sum(1 for r in results if r.action == "exists"),
        "failed": sum(1 for r in results if r.action == "failed"),
    }
    payload = {"ok": summary["failed"] == 0, "summary": summary, "results": [r.as_dict() for r in results]}
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if summary["failed"] == 0 else 1


def cmd_pull(args: argparse.Namespace) -> int:
    """从 new-api 拉现有渠道 → 本地池（接管已有部署）。"""
    try:
        pusher = P.NewApiPusher(args.url, args.token, user_id=args.user_id, timeout=float(args.timeout))
        puller = L.NewApiPuller(pusher)
        records = puller.records(type_id=args.type, site_filter=args.site)
    except P.PushError as exc:
        print(json.dumps({"ok": False, "kind": exc.kind, "error": str(exc)[:240], "detail": exc.detail}, ensure_ascii=False))
        return 1

    if not records:
        print(json.dumps({"ok": True, "records": 0, "note": "没拉到渠道（或都被 type/site 过滤掉了）"}, ensure_ascii=False))
        return 0

    if args.dry_run:
        preview = [
            {
                "site": row["site"],
                "email": row["email"],
                "apiBase": row["apiBase"],
                "group": row["group"],
                "models": row["models"],
                "keyPreview": (row["apiKey"][:8] + "…") if row.get("apiKey") else "",
            }
            for row in records
        ]
        print(json.dumps({"ok": True, "dryRun": True, "records": len(preview), "items": preview}, ensure_ascii=False, indent=2))
        return 0

    pool = Pool(args.db)
    try:
        stats = L.pull_into(pool, records)
        counts = pool.counts()
    finally:
        pool.close()
    print(json.dumps({"ok": True, **stats, "pool": counts}, ensure_ascii=False, indent=2))
    return 0


def cmd_sync(args: argparse.Namespace) -> int:
    """本地池 ↔ new-api 对账；--apply 时才收敛。"""
    pool = Pool(args.db)
    try:
        local = pool.records(args.site, only_keyed=False)
    finally:
        pool.close()

    try:
        pusher = P.NewApiPusher(args.url, args.token, user_id=args.user_id, timeout=float(args.timeout))
        puller = L.NewApiPuller(pusher)
        remote = puller.records(type_id=args.type, site_filter=args.site)
        remote_ids = {
            str(row.get("name") or ""): int(row.get("id") or 0)
            for row in puller.channels(type_id=args.type)
        }
    except P.PushError as exc:
        print(json.dumps({"ok": False, "kind": exc.kind, "error": str(exc)[:240], "detail": exc.detail}, ensure_ascii=False))
        return 1

    plan = Y.plan(local, remote)
    payload: dict[str, Any] = {"ok": True, "clean": plan.clean, "applied": False, "plan": plan.as_dict()}

    if not args.apply:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if plan.clean else 1

    if args.prefer_remote and args.prefer_local:
        print(json.dumps({"ok": False, "error": "--prefer-remote 与 --prefer-local 只能选一个"}, ensure_ascii=False))
        return 2

    pool = Pool(args.db)
    try:
        # 默认只补"远端有本地没有"的；key 冲突需要显式指定谁为准
        to_pull = list(plan.pull) + (list(plan.changed) if args.prefer_remote else [])
        pulled = Y.apply_pull(pool, to_pull) if to_pull else {"added": 0, "updated": 0}
        pushed = {"created": 0, "updated": 0, "exists": 0, "failed": 0}
        if args.push_missing and plan.push:
            results = pusher.push_many([P.channel_from_record(row) for row in plan.push], skip_existing=True)
            pushed["created"] += sum(1 for r in results if r.action == "created")
            pushed["exists"] += sum(1 for r in results if r.action == "exists")
            pushed["failed"] += sum(1 for r in results if r.action == "failed")
        if args.prefer_local:
            for row in plan.changed:
                # 注意：plan.changed 是"远端记录 + localKey/remoteKey"，apiKey 仍是远端的旧值。
                # 要用本地 key 覆盖远端，必须显式替换成 localKey（踩过一次：PUT 把旧 key 写回去了）
                channel = P.channel_from_record(Y.channel_over_local(row))
                channel_id = remote_ids.get(str(channel.get("name") or ""), 0)
                if channel_id:
                    # 换 key 必须 PUT：POST 只会 409
                    result = pusher.update_channel(channel_id, channel)
                else:
                    result = pusher.create_channel(channel)
                pushed[result.action if result.action in pushed else "failed"] += 1
        counts = pool.counts()
    finally:
        pool.close()

    payload.update({"applied": True, "pulled": pulled, "pushed": pushed, "pool": counts})
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="protoreg", description="通用协议注册机 + 号池（spec 驱动）")
    sub = parser.add_subparsers(dest="command", required=True)

    p1 = sub.add_parser("specs", help="列出所有站点 spec")
    p1.set_defaults(func=cmd_specs)

    p2 = sub.add_parser("validate", help="离线校验 spec（不联网）")
    p2.add_argument("--site", default="")
    p2.set_defaults(func=cmd_validate)

    p3 = sub.add_parser("exporters", help="列出导出格式")
    p3.set_defaults(func=cmd_exporters)

    p4 = sub.add_parser("run", help="按 spec 跑一次注册")
    p4.add_argument("--site", required=True)
    p4.add_argument("--email", required=True)
    p4.add_argument("--password", required=True)
    p4.add_argument("--code", default="", help="手工邮箱验证码")
    p4.add_argument("--mail", default="", help="mailhub 配置 JSON（自动收码）")
    p4.add_argument("--captcha-token", dest="captcha_token", default="")
    p4.add_argument("--proxy", default="")
    p4.add_argument("--timeout", type=float, default=30.0)
    p4.add_argument("--db", default=DEFAULT_DB)
    p4.add_argument("--json", action="store_true")
    p4.set_defaults(func=cmd_run)

    p5 = sub.add_parser("pool", help="看池子")
    p5.add_argument("--site", default="")
    p5.add_argument("--db", default=DEFAULT_DB)
    p5.set_defaults(func=cmd_pool)

    p7 = sub.add_parser("push", help="把池里的账号推成 new-api 渠道")
    p7.add_argument("--url", required=True, help="new-api 地址，如 http://127.0.0.1:3000")
    p7.add_argument("--token", required=True, help="管理员 access_token")
    p7.add_argument("--user-id", dest="user_id", default="", help="部分版本需要 New-Api-User")
    p7.add_argument("--site", default="")
    p7.add_argument("--type", type=int, default=1, help="渠道类型，1=OpenAI 兼容")
    p7.add_argument("--group", default="")
    p7.add_argument("--priority", type=int, default=0)
    p7.add_argument("--weight", type=int, default=1)
    p7.add_argument("--skip-existing", dest="skip_existing", action="store_true")
    p7.add_argument("--dry-run", dest="dry_run", action="store_true")
    p7.add_argument("--timeout", type=float, default=30.0)
    p7.add_argument("--db", default=DEFAULT_DB)
    p7.add_argument("--json", action="store_true")
    p7.set_defaults(func=cmd_push)

    p8 = sub.add_parser("pull", help="从 new-api 反向拉渠道到本地池")
    p8.add_argument("--url", required=True)
    p8.add_argument("--token", required=True)
    p8.add_argument("--user-id", dest="user_id", default="")
    p8.add_argument("--site", default="", help="只收某个 site 前缀（渠道名形如 site:email）")
    p8.add_argument("--type", type=int, default=1, help="渠道类型，1=OpenAI 兼容；-1 表示不过滤")
    p8.add_argument("--dry-run", dest="dry_run", action="store_true")
    p8.add_argument("--timeout", type=float, default=30.0)
    p8.add_argument("--db", default=DEFAULT_DB)
    p8.add_argument("--json", action="store_true")
    p8.set_defaults(func=cmd_pull)

    p9 = sub.add_parser("sync", help="本地池 ↔ new-api 对账（默认只报告）")
    p9.add_argument("--url", required=True)
    p9.add_argument("--token", required=True)
    p9.add_argument("--user-id", dest="user_id", default="")
    p9.add_argument("--site", default="")
    p9.add_argument("--type", type=int, default=1)
    p9.add_argument("--apply", action="store_true", help="把差异收敛（远端为准）")
    p9.add_argument("--push-missing", dest="push_missing", action="store_true", help="本地独有的推到远端")
    p9.add_argument("--prefer-remote", dest="prefer_remote", action="store_true", help="key 冲突时以远端为准")
    p9.add_argument("--prefer-local", dest="prefer_local", action="store_true", help="key 冲突时以本地为准（推到远端）")
    p9.add_argument("--timeout", type=float, default=30.0)
    p9.add_argument("--db", default=DEFAULT_DB)
    p9.add_argument("--json", action="store_true")
    p9.set_defaults(func=cmd_sync)

    p6 = sub.add_parser("export", help="导出成 new-api / sub2api / plain")
    p6.add_argument("--format", required=True)
    p6.add_argument("--site", default="")
    p6.add_argument("--out", default="")
    p6.add_argument("--db", default=DEFAULT_DB)
    p6.set_defaults(func=cmd_export)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
