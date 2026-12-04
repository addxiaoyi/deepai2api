"""Builder ID 注册命令入口：`python tools/builderid-reg/cli.py register --email a@b.com`

项目的脚本约定是按 tools/<line>/cli.py 找入口（scripts/check-loop.mjs 也按这个查），
所以这里留一个薄壳，真正的实现在 builderid_reg.cli。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from builderid_reg.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
