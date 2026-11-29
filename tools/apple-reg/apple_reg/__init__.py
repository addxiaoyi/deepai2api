"""apple_reg — Apple ID → DeepAI Key（社交登录路线）。"""

from __future__ import annotations

__version__ = "0.1.0"

from .accounts import AppleAccount, parse_accounts, parse_line  # noqa: F401
from .errors import AppleError  # noqa: F401

__all__ = ["__version__", "AppleAccount", "AppleError", "parse_accounts", "parse_line"]
