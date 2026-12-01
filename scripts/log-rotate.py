"""日志轮转：把 out/ 下的大日志切成 .1 .2 ... 并只保留最近 N 份。

现状：`out/gateway.log`、`out/webui.log` 是 PowerShell `-RedirectStandardOutput`
直接写文件的，没有任何轮转。跑久了就是几个 G，而且删掉之后必须重启进程
（Windows 上文件被占用，rename 会失败，所以这里用 copy+truncate）。

用法：
    python scripts/log-rotate.py                # 默认 >10MB 就切，保留 5 份
    python scripts/log-rotate.py --max-mb 50 --keep 3
    python scripts/log-rotate.py --dry-run

建议挂在计划任务里每天跑一次：
    schtasks /create /tn dcg-log-rotate /tr "python D:\\...\\scripts\\log-rotate.py" /sc daily /st 04:00
"""

from __future__ import annotations

import argparse
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "out"


def rotate(path: Path, max_bytes: int, keep: int, dry: bool) -> str | None:
    if not path.exists() or path.stat().st_size <= max_bytes:
        return None

    size_mb = path.stat().st_size / 1024 / 1024

    # 先把旧的 .N 往后推：.4 → .5，.3 → .4 …
    for index in range(keep - 1, 0, -1):
        older = path.with_suffix(path.suffix + f".{index}")
        newer = path.with_suffix(path.suffix + f".{index + 1}")
        if older.exists():
            if index + 1 > keep:
                if not dry:
                    older.unlink()
            elif not dry:
                shutil.move(str(older), str(newer))

    target = path.with_suffix(path.suffix + ".1")
    if dry:
        return f"[dry] {path.name} ({size_mb:.1f}MB) -> {target.name}"

    # copy + truncate：Windows 上进程还占着文件句柄，rename 会失败，
    # 但 copy 再 truncate 是安全的（进程继续往原文件写）。
    shutil.copy2(path, target)
    with path.open("r+b") as handle:
        handle.truncate(0)
    return f"{path.name} ({size_mb:.1f}MB) -> {target.name}"


def main() -> int:
    parser = argparse.ArgumentParser(prog="log-rotate")
    parser.add_argument("--max-mb", type=float, default=10.0)
    parser.add_argument("--keep", type=int, default=5)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--dir", default=str(OUT))
    args = parser.parse_args()

    directory = Path(args.dir)
    if not directory.is_dir():
        print(f"目录不存在：{directory}", file=sys.stderr)
        return 1

    max_bytes = int(args.max_mb * 1024 * 1024)
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    rotated = 0
    for path in sorted(directory.glob("*.log")) + sorted(directory.glob("*.err")):
        result = rotate(path, max_bytes, args.keep, args.dry_run)
        if result:
            print(f"{stamp} {result}")
            rotated += 1

    if not rotated:
        print(f"{stamp} 没有需要轮转的日志（阈值 {args.max_mb}MB）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
