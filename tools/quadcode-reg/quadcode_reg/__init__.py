"""quadcode_reg — Quadcode AI 注册机 + 桌面应用本地 API 客户端。"""

from __future__ import annotations

__version__ = "0.1.0"

from .login import API_BASE, ApiError, Session, check, pool_record, profile, validate_promo  # noqa: F401
from .login import login as api_login  # noqa: F401  注意：不能再叫 login，会盖住子模块名
from .app import (  # noqa: F401
    DEFAULT_PORT,
    AppError,
    Instance,
    account_record,
    base_url,
    discover,
    instances,
    parse_instance,
    ping,
)

__all__ = [
    "__version__",
    "API_BASE",
    "ApiError",
    "Session",
    "check",
    "api_login",
    "pool_record",
    "profile",
    "validate_promo",
    "DEFAULT_PORT",
    "AppError",
    "Instance",
    "account_record",
    "base_url",
    "discover",
    "instances",
    "parse_instance",
    "ping",
]
