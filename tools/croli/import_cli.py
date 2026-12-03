"""Croli 注册机 CLI。

    python tools/croli/import_cli.py import --pool data/croli-pool.json [--auth-file X] [--label Y]
    python tools/croli/import_cli.py status --pool data/croli-pool.json
    python tools/croli/import_cli.py balance --pool data/croli-pool.json

为什么是「导入」而不是「注册」：
    Croli 的账号创建走 Clerk 网页 + 邮箱验证，没有公开注册接口。
    这里能做的是把本机官方客户端的登录态换成网关 Key（csk_）并入池。
    叫注册机是沿用项目里其他线的叫法，实际能力是「账号接入」。

输出约定：
    成功时 stdout 只有一行 JSON（`--pretty` 时缩进），其余日志走 stderr。
    这样网关侧可以直接 JSON.parse(stdout)，不用去正则抠。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# 让 `python tools/croli/import_cli.py` 能 import 到同级的 croli 包
sys.path.insert(0, str(Path(__file__).resolve().parent))

from croli.importer import CroliImportError, import_desktop_account  # noqa: E402
from croli.registrar import CroliRegistrarError, add_account, import_local_accounts, make_account, mask_key  # noqa: E402


def _emit(payload: dict, pretty: bool = False) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=2 if pretty else None)
    sys.stdout.write(text + "\n")


def cmd_import(args: argparse.Namespace) -> int:
    result = import_local_accounts(
        args.pool,
        auth_files=[args.auth_file] if args.auth_file else None,
    )
    _emit({"ok": True, **result}, args.pretty)
    return 0 if result.get("imported", 0) > 0 or result.get("skipped", 0) > 0 else 1


def cmd_add(args: argparse.Namespace) -> int:
    """单账号导入（面板用：指定一个 auth.json + 自定义标签）。"""
    imported = import_desktop_account(auth_file=args.auth_file or "")
    account = make_account(imported, label=args.label or "")
    saved = add_account(args.pool, account)
    _emit(
        {
            "ok": True,
            **saved,
            "account": {**saved.get("account", {}), "apiKey": mask_key(saved.get("account", {}).get("apiKey", ""))},
        },
        args.pretty,
    )
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    from croli.provider import CroliPool

    pool = CroliPool(args.pool)
    stats = pool.stats()
    rows = [
        {
            "label": row.get("label"),
            "uid": row.get("uid"),
            "status": row.get("status"),
            "state": row.get("state"),
            "healthy": row.get("healthy"),
            "requests": row.get("requests", 0),
            "key": mask_key(row.get("apiKey", "")),
        }
        for row in pool.accounts()
    ]
    _emit({"ok": True, "pool": args.pool, "stats": stats, "accounts": rows}, args.pretty)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="croli", description="Croli 账号接入与号池管理")
    parser.add_argument("--pretty", action="store_true", help="缩进输出")
    sub = parser.add_subparsers(dest="command", required=True)

    p_import = sub.add_parser("import", help="批量导入本机 Croli 账号")
    p_import.add_argument("--pool", default="data/croli-pool.json")
    p_import.add_argument("--auth-file", default="")
    p_import.set_defaults(func=cmd_import)

    p_add = sub.add_parser("add", help="导入单个账号并打标签")
    p_add.add_argument("--pool", default="data/croli-pool.json")
    p_add.add_argument("--auth-file", default="")
    p_add.add_argument("--label", default="")
    p_add.set_defaults(func=cmd_add)

    p_status = sub.add_parser("status", help="看号池")
    p_status.add_argument("--pool", default="data/croli-pool.json")
    p_status.set_defaults(func=cmd_status)

    args = parser.parse_args(argv)

    try:
        return args.func(args)
    except (CroliImportError, CroliRegistrarError) as exc:
        code = getattr(exc, "code", "FAILED")
        _emit({"ok": False, "code": code, "error": str(exc)}, args.pretty)
        return 2
    except FileNotFoundError as exc:
        _emit({"ok": False, "code": "AUTH_FILE_MISSING", "error": str(exc)}, args.pretty)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
