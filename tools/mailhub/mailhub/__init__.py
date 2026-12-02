"""mailhub — 统一邮箱层（IMAP / Outlook Graph / Cloudflare Worker / DuckMail / 手工）。

设计目标：**任何注册机只依赖这一个接口**，换邮箱来源不改 worker。

    from mailhub import build
    provider = build({"provider": "imap", "host": "...", "user": "...", "password": "..."})
    box  = provider.acquire("aws01")
    code = provider.wait_code(box, kind="aws", keywords=["aws", "amazon"], timeout=300)
"""

from __future__ import annotations

__version__ = "0.1.0"

from .parse import (  # noqa: F401
    PATTERNS,
    Message,
    best_code,
    decode_message,
    extract_code,
    extract_link,
    looks_like,
    mask,
    strip_html,
)
from .transfur import TransfurProvider  # noqa: F401
from .providers import (  # noqa: F401
    CloudflareProvider,
    DuckMailProvider,
    ImapProvider,
    Mailbox,
    MailError,
    MailProvider,
    ManualProvider,
    OutlookProvider,
    build,
    parse_outlook_line,
    probe,
)

__all__ = [
    "__version__",
    "PATTERNS",
    "CloudflareProvider",
    "DuckMailProvider",
    "ImapProvider",
    "MailError",
    "MailProvider",
    "Mailbox",
    "ManualProvider",
    "Message",
    "OutlookProvider",
    "best_code",
    "build",
    "decode_message",
    "extract_code",
    "extract_link",
    "looks_like",
    "mask",
    "parse_outlook_line",
    "probe",
    "strip_html",
]