"""1024SMS：短效接码（自动拿号 + 收码 + 退号）。

    from sms1024 import Sms1024Client, Sms1024Provider

    client = Sms1024Client("sk-...")
    print(client.balance())

    provider = Sms1024Provider("sk-...")
    handle = provider.acquire(service="apple", country="usa")
    code = provider.wait_code(handle)
    provider.release(handle, ok=True)
"""

from __future__ import annotations

__version__ = "0.1.0"

from .client import DEFAULT_BASE, Order, Quote, Sms1024Client, Sms1024Error  # noqa: F401
from .provider import DEFAULT_COUNTRY, Sms1024Provider, load_config  # noqa: F401

__all__ = [
    "__version__",
    "DEFAULT_BASE",
    "DEFAULT_COUNTRY",
    "Order",
    "Quote",
    "Sms1024Client",
    "Sms1024Error",
    "Sms1024Provider",
    "load_config",
]
