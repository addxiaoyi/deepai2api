"""`python -m croli` 的入口。

真正的 CLI 在 `tools/croli/import_cli.py` —— 但闭环自检按
`tools/<line>/<module>/{cli.py,__main__.py}` 找入口，所以这里补一个。
"""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from import_cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
