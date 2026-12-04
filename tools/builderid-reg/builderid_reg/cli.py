"""Builder ID 注册命令行：`python -m builderid_reg --email a@b.com`。

邮箱层复用本项目的 mailhub（`mailhub.providers.build`），不在这里另写 IMAP。
代理直接从 `data/proxies.txt` 取第一条，跟注册机共用同一份清单。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

# cli.py 在 <repo>/tools/builderid-reg/builderid_reg/cli.py：
# parents[0]=包目录，parents[1]=builderid-reg，parents[2]=tools，parents[3]=repo
_ROOT = Path(__file__).resolve().parents[3]
if not (_ROOT / "tools").exists():
    # 被单独拷出来跑时，退回当前工作目录
    _ROOT = Path.cwd()
# 包目录是 tools/builderid-reg（不是 tools），两个都插，省得调用方再设 PYTHONPATH
_PKG_ROOT = Path(__file__).resolve().parents[1]
# builderid_reg 自己、以及 mailhub（它住在 tools/mailhub/mailhub）都要能 import
for _entry in (str(_PKG_ROOT), str(_ROOT / "tools"), str(_ROOT / "tools" / "mailhub")):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)


def _build_mail(args: argparse.Namespace):
    """按 --provider / --pool 造 mailhub provider。

    配置缺省时用 mailhub 的默认值（读环境变量），这样跟其它线保持一致。
    """
    cfg: dict = {"provider": args.provider}
    if args.mail_address:
        cfg["address"] = args.mail_address
    if args.pool_db:
        cfg["pool"] = {"db": args.pool_db, "provider": args.provider, "owner": args.pool_owner}
    elif os.environ.get("MAILHUB_POOL_DB"):
        cfg["pool"] = {"db": os.environ["MAILHUB_POOL_DB"], "provider": args.provider, "owner": args.pool_owner}

    try:
        from mailhub.providers import build
    except ImportError as exc:
        print(json.dumps({"ok": False, "code": "NO_MAILHUB", "error": f"mailhub 不可用：{exc}"}, ensure_ascii=False))
        return None

    return build(cfg)


def _read_proxy(repo_root: Path) -> str:
    """取 data/proxies.txt 的第一条。

    跟注册机共用同一份清单 —— autopilot 每轮都会刷它，
    所以这里拿到的就是「当前健康」的那批。
    """
    path = repo_root / "data" / "proxies.txt"
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                return line
    except OSError:
        pass
    return ""


def cmd_run(args: argparse.Namespace) -> int:
    from builderid_reg.driver import build_driver
    from builderid_reg.registrar import BuilderIdError, BuilderIdRegistrar

    mail = _build_mail(args)
    if mail is None:
        return 2

    proxy = args.proxy or _read_proxy(_ROOT)
    driver_kwargs = {
        "browser": args.browser,
        "headless": not args.headed,
        "region": args.region,
        "proxy": proxy,
    }
    driver = build_driver(args.driver, **driver_kwargs)

    try:
        driver.__enter__() if hasattr(driver, "__enter__") else None
        registrar = BuilderIdRegistrar(driver, mail=mail, region=args.region, timeout=args.timeout)
        result = registrar.register(email=args.email, name=args.name)
    except BuilderIdError as exc:
        print(json.dumps({"ok": False, "step": exc.step, "code": exc.code, "error": str(exc)}, ensure_ascii=False))
        return 2
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": str(exc)[:200]}, ensure_ascii=False))
        return 3
    finally:
        if hasattr(driver, "close"):
            driver.close()

    # token/密码不该留在日志里：只给邮箱、地区和流程
    print(json.dumps({"ok": True, "email": result["email"], "region": result["region"], "name": result["name"], "steps": result["steps"]}, ensure_ascii=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="builderid_reg", description="AWS Builder ID 自动注册")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("register", help="跑一次注册")
    run.add_argument("--email", default="", help="邮箱（空则用 mailhub 池里的）")
    run.add_argument("--name", default="", help="姓名，缺省取邮箱前缀")
    run.add_argument("--region", default="us", choices=["us", "de", "jp"])
    run.add_argument("--provider", default="imap", help="mailhub provider：imap / outlook / duckmail / ...")
    run.add_argument("--mail-address", default="", help="不进池时直接给的邮箱")
    run.add_argument("--pool-db", default="", help="邮箱池路径，缺省用 MAILHUB_POOL_DB")
    run.add_argument("--pool-owner", default="builderid", help="邮箱租约的 owner 标记")
    run.add_argument("--proxy", default="", help="代理 URL，缺省读 data/proxies.txt 第一条")
    run.add_argument("--driver", default="playwright", choices=["static", "playwright"])
    run.add_argument("--browser", default="chromium")
    run.add_argument("--headed", action="store_true", help="显示浏览器窗口")
    run.add_argument("--timeout", type=float, default=300.0)
    run.set_defaults(func=cmd_run)

    steps = sub.add_parser("steps", help="看流程步骤")
    steps.add_argument("--region", default="us")

    def show_steps(args: argparse.Namespace) -> int:
        from builderid_reg.registrar import build_steps

        print(json.dumps({"ok": True, "region": args.region, "steps": build_steps(args.region)}, ensure_ascii=False))
        return 0

    steps.set_defaults(func=show_steps)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
