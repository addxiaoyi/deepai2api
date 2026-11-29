"""kilo_reg — Kilo Code 网关（OpenAI 兼容；匿名可用 :free 模型）。"""

from __future__ import annotations

__version__ = "0.1.0"

from .gateway import (  # noqa: F401
    DEFAULT_BASE,
    MIRROR_BASE,
    KiloError,
    KiloTarget,
    chat,
    classify,
    is_free,
    key_lines,
    list_models,
    pick_free,
    probe,
    verify_key,
)
from .store import Store  # noqa: F401

__all__ = [
    "__version__",
    "DEFAULT_BASE",
    "MIRROR_BASE",
    "KiloError",
    "KiloTarget",
    "Store",
    "chat",
    "classify",
    "is_free",
    "key_lines",
    "list_models",
    "pick_free",
    "probe",
    "verify_key",
]