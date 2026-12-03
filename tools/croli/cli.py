"""Croli CLI 入口（`python -m croli` / `python tools/croli/cli.py` 都走这里）。

真正的实现在 import_cli.py —— 单独留一个 cli.py 是因为项目里的闭环自检
（scripts/check-loop.mjs）按 `tools/<line>/{cli.py,__main__.py}` 找入口。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from import_cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
