"""号池快照：备份 / 恢复。

号池、Key、配置全在 `data/` 里，没有任何版本控制。一次误删就全没了。

    python scripts/pool-backup.py create [--label before-import]
    python scripts/pool-backup.py list
    python scripts/pool-backup.py restore <name> [--yes]
    python scripts/pool-backup.py prune --keep 10

备份内容（只挑状态，不含日志/导出）：
    data/*.json            网关状态、Key、配置
    data/pools/*.json     各线号池
    data/mailhub.json     邮箱配置（含密码，所以目录 0700、文件 0600）
    data/captchahub.json  验证码配置

不备份：data/logs、data/exports、data/backups 自身。
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
BACKUPS = DATA / "backups"

INCLUDE_ROOT_FILES = ("*.json", "*.txt", "*.sqlite3", "*.db")
# 这些目录是纯噪音：日志、导出、历史快照、截图
EXCLUDE_NAMES = {
    "backups", "logs", "exports", "introspect", "__pycache__",
    # 浏览器 profile（Firefox 缓存、widevinecdm.dll 之类）不是状态，别备份
    "profile", "cache", "cache2", "startupCache", "storage", "gmp-widevinecdm",
}
EXCLUDE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".log", ".zip"}


def collect() -> list[Path]:
    """data/ 下所有状态文件：JSON / SQLite / TXT。

    号池分散在不同形态里：
      data/gateway-state.json   DeepAI 主线的账号与 Key
      data/aws/accounts.sqlite3 AWS 注册机号池
      data/apple/accounts.txt   Apple 账号（email----password----totp）
      data/<line>/...           各线自己的目录
    """
    files: list[Path] = []
    for pattern in INCLUDE_ROOT_FILES:
        files.extend(sorted(DATA.glob(pattern)))
    for child in sorted(DATA.iterdir()):
        if not child.is_dir() or child.name in EXCLUDE_NAMES:
            continue
        files.extend(sorted(child.rglob("*")))
    return [
        path
        for path in files
        if path.is_file()
        and not any(part in EXCLUDE_NAMES for part in path.parts)
        and path.suffix.lower() not in EXCLUDE_SUFFIXES
    ]


def cmd_create(args: argparse.Namespace) -> int:
    files = collect()
    if not files:
        print("data/ 里没有可备份的文件", file=sys.stderr)
        return 1

    stamp = time.strftime("%Y%m%d-%H%M%S")
    label = f"-{args.label}" if args.label else ""
    target = BACKUPS / f"{stamp}{label}"
    target.mkdir(parents=True, exist_ok=True)
    target.chmod(0o700)

    manifest = {"createdAt": time.strftime("%Y-%m-%dT%H:%M:%S"), "label": args.label or "", "files": []}
    total = 0
    for path in files:
        rel = path.relative_to(DATA)
        dest = target / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)
        dest.chmod(0o600)
        size = dest.stat().st_size
        total += size
        manifest["files"].append({"path": str(rel), "bytes": size})

    (target / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"备份完成：{target.name}")
    print(f"  {len(files)} 个文件，{total / 1024:.1f} KB")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    if not BACKUPS.is_dir():
        print("还没有备份")
        return 0
    rows = sorted((p for p in BACKUPS.iterdir() if p.is_dir()), reverse=True)
    if not rows:
        print("还没有备份")
        return 0
    print(f"{'名称':<34}{'文件':>6}{'大小':>10}  标签")
    for row in rows:
        manifest_path = row / "manifest.json"
        count = size = 0
        label = ""
        if manifest_path.exists():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            count = len(manifest.get("files", []))
            size = sum(item.get("bytes", 0) for item in manifest.get("files", []))
            label = manifest.get("label", "")
        print(f"{row.name:<34}{count:>6}{size / 1024:>9.1f}K  {label}")
    return 0


def cmd_restore(args: argparse.Namespace) -> int:
    source = BACKUPS / args.name
    if not source.is_dir():
        print(f"找不到备份：{source}", file=sys.stderr)
        return 1
    manifest_path = source / "manifest.json"
    if not manifest_path.exists():
        print("这个备份没有 manifest.json，不敢恢复", file=sys.stderr)
        return 1

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    print(f"将从 {source.name} 恢复 {len(manifest['files'])} 个文件到 data/")
    if not args.yes:
        answer = input("确认？(yes/no) ").strip().lower()
        if answer not in {"yes", "y"}:
            print("已取消")
            return 1

    # 先给当前状态打一个 pre-restore 快照，恢复错了还能回去
    pre = BACKUPS / f"{time.strftime('%Y%m%d-%H%M%S')}-pre-restore"
    pre.mkdir(parents=True, exist_ok=True)
    pre.chmod(0o700)
    for path in collect():
        rel = path.relative_to(DATA)
        dest = pre / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)
    print(f"已先备份当前状态：{pre.name}")

    for item in manifest["files"]:
        src = source / item["path"]
        dest = DATA / item["path"]
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
    print("恢复完成。重启网关生效。")
    return 0


def cmd_prune(args: argparse.Namespace) -> int:
    if not BACKUPS.is_dir():
        print("还没有备份")
        return 0
    rows = sorted((p for p in BACKUPS.iterdir() if p.is_dir()), reverse=True)
    removed = 0
    for row in rows[args.keep :]:
        shutil.rmtree(row)
        removed += 1
    print(f"保留最近 {args.keep} 个，删掉 {removed} 个")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="pool-backup")
    sub = parser.add_subparsers(dest="action", required=True)

    create = sub.add_parser("create")
    create.add_argument("--label", default="")
    create.set_defaults(func=cmd_create)

    listing = sub.add_parser("list")
    listing.set_defaults(func=cmd_list)

    restore = sub.add_parser("restore")
    restore.add_argument("name")
    restore.add_argument("--yes", action="store_true")
    restore.set_defaults(func=cmd_restore)

    prune = sub.add_parser("prune")
    prune.add_argument("--keep", type=int, default=10)
    prune.set_defaults(func=cmd_prune)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
