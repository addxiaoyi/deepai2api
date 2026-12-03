"""Croli 客户端包。

只在这里导出对外稳定入口，且**故意不 import signing**：
    signing 依赖系统凭据存储和 cryptography，缺依赖时会抛错；如果包入口
    import 它就等于把「装不上 cryptography 就连 CLI 都起不来」这个限制
    强加给所有调用方。signing 由 client.py 按需引入，需要签名的路径
    自然会带上依赖检查，不需要的路径（比如只做池文件管理的脚本）不受影响。
"""

from __future__ import annotations

from .client import CroliClient, CroliError

__all__ = ["CroliClient", "CroliError"]
__version__ = "0.1.0"
