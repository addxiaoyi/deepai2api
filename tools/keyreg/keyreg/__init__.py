"""keyreg — 免费额度账号 → API Key（浏览器 + 会话态注册机）。"""

from __future__ import annotations

__version__ = "0.1.0"

from .targets import (  # noqa: F401
    TARGETS,
    KeyRegError,
    KeyRequest,
    Target,
    capability,
    dig,
    run_signup,
    target,
)

__all__ = [
    "__version__",
    "KeyRegError",
    "KeyRequest",
    "TARGETS",
    "Target",
    "capability",
    "dig",
    "run_signup",
    "target",
]
