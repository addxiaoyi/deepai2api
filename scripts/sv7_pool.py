"""sv7.cn 地址池管理 CLI。

用法：
    python scripts/sv7_pool.py import            # 从 data/sv7-links/*.txt 导入
    python scripts/sv7_pool.py stats             # 看池子
    python scripts/sv7_pool.py mark-used --email a@icloud.com
    python scripts/sv7_pool.py mark-all-used     # 把 available 全部标 used
    python scripts/sv7_pool.py add "a@icloud.com----https://sv7.cn/inbox/TOKEN"
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools" / "mailhub"))

from mailhub.sv7 import Sv7Pool  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["import", "stats", "mark-used", "mark-all-used", "add"])
    ap.add_argument("line", nargs="?", default="")
    ap.add_argument("--email", default="")
    ap.add_argument("--pool", default="data/sv7-pool.json")
    ap.add_argument("--links", default="data/sv7-links")
    args = ap.parse_args()

    pool = Sv7Pool(args.pool, args.links)

    if args.action == "import":
        n = pool.replenish()
        print(f"imported {n}")
    elif args.action == "add":
        Path(args.links).mkdir(parents=True, exist_ok=True)
        f = Path(args.links) / "manual.txt"
        with f.open("a", encoding="utf-8") as fh:
            fh.write(args.line.strip() + "\n")
        print(f"appended to {f}; imported {pool.replenish()}")
    elif args.action == "mark-used":
        data = pool.load()
        hit = 0
        for item in data["tokens"]:
            if item.get("email") == args.email or item["token"] == args.email:
                item["status"] = "used"
                hit += 1
        pool.save(data)
        print(f"marked {hit}")
    elif args.action == "mark-all-used":
        data = pool.load()
        hit = 0
        for item in data["tokens"]:
            if item.get("status") in ("available", "in_use"):
                item["status"] = "used"
                hit += 1
        pool.save(data)
        print(f"marked {hit}")

    print(pool.stats())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())