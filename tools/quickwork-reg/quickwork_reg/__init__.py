"""quickwork_reg — AWS Quick 会话池（逆向结论：只有 SSO，没有注册入口）。"""

from __future__ import annotations

__version__ = "0.1.0"

from .session import (  # noqa: F401
    Capability,
    QuickError,
    Session,
    capability,
    outpost_url,
    parse_sessions,
    probe_cloud,
    probe_session,
    signup,
)
from .store import Store  # noqa: F401

__all__ = [
    "__version__",
    "Capability",
    "QuickError",
    "Session",
    "Store",
    "capability",
    "outpost_url",
    "parse_sessions",
    "probe_cloud",
    "probe_session",
    "signup",
]
