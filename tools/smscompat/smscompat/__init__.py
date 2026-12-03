"""SMS-Activate 兼容协议的通用 provider（换 base 就能接一家新平台）。"""

from __future__ import annotations

__version__ = "0.1.0"

from .provider import (  # noqa: F401
    DEFAULT_SERVICES,
    PRESETS,
    CompatError,
    SmsActivateCompatProvider,
    load_config,
)

__all__ = [
    "__version__",
    "CompatError",
    "DEFAULT_SERVICES",
    "PRESETS",
    "SmsActivateCompatProvider",
    "load_config",
]
