"""Muse 线：协议网关（聊天 + 生图 + 生视频任务）。"""

from __future__ import annotations

from .client import MuseClient, MuseError
from .pool import MuseAccount, MusePool, MusePoolError
from .registrar import MuseRegistrar, MuseSignupError, register_into_pool

__all__ = [
    "MuseClient",
    "MuseError",
    "MusePool",
    "MuseAccount",
    "MusePoolError",
    "MuseRegistrar",
    "MuseSignupError",
    "register_into_pool",
]

__version__ = "0.1.0"
