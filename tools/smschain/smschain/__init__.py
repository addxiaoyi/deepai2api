"""把多个短信通道串成一条链：主力挂了自动换备用。"""

from __future__ import annotations

__version__ = "0.1.0"

from .chain import ChainError, ProviderChain, build_chain  # noqa: F401

__all__ = ["__version__", "ChainError", "ProviderChain", "build_chain"]
