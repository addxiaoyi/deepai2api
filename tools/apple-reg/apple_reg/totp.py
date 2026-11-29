"""TOTP（RFC 6238）—— 纯标准库实现，不依赖 pyotp。

为什么要自己写：这条线要在"没有任何第三方依赖"的环境里跑（部署机上经常装不上包），
而算法本身只有 20 行。用 RFC 6238 的官方测试向量锁死正确性。

支持：
  * SHA1 / SHA256 / SHA512
  * 6 / 8 位
  * 30s / 60s 步长
  * 秘密可以是 base32（Google Authenticator 导出格式，带不带空格都行）

2fa.fun 那种"网页版验证器"本质也是这个算法，所以我们不需要它的 API：
拿到 secret 本地就能算。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import struct
import time

_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"


def normalize_secret(secret: str) -> str:
    """去掉空格/短横线，统一大写，补 padding 后返回（不补 padding 便于展示）。"""
    cleaned = re.sub(r"[\s\-_]", "", str(secret or "")).upper()
    # 容忍误抄的 0/1（用户从截图抄 base32 时常见）
    cleaned = cleaned.replace("0", "O").replace("1", "I")
    return cleaned


def _b32decode(secret: str) -> bytes:
    cleaned = normalize_secret(secret)
    if not cleaned:
        raise ValueError("TOTP secret 为空")
    pad = (-len(cleaned)) % 8
    try:
        return base64.b32decode(cleaned + "=" * pad, casefold=True)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"不是合法的 base32 secret：{exc}") from exc


def hotp(secret: str, counter: int, *, digits: int = 6, algorithm: str = "sha1") -> str:
    """RFC 4226 HOTP。"""
    key = _b32decode(secret)
    mac = hmac.new(key, struct.pack(">Q", int(counter)), getattr(hashlib, algorithm)).digest()
    offset = mac[-1] & 0x0F
    code = struct.unpack(">I", mac[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(code % (10**digits)).zfill(digits)


def totp(
    secret: str,
    *,
    at: float | None = None,
    step: int = 30,
    digits: int = 6,
    algorithm: str = "sha1",
) -> str:
    """当前（或指定时刻）的 TOTP 码。"""
    now = time.time() if at is None else float(at)
    return hotp(secret, int(now // step), digits=digits, algorithm=algorithm)


def remaining(
    *,
    at: float | None = None,
    step: int = 30,
) -> int:
    """这个码还剩几秒过期（≤5 秒时最好等下一轮，避免提交途中失效）。"""
    now = time.time() if at is None else float(at)
    return int(step - (now % step))


def wait_fresh(secret: str, *, step: int = 30, min_left: int = 6, timeout: float = 40.0) -> str:
    """拿一个"剩余寿命够长"的码：剩余不足 `min_left` 就等到下一轮。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if remaining(step=step) >= min_left:
            return totp(secret, step=step)
        time.sleep(1.0)
    return totp(secret, step=step)


def otpauth_url(secret: str, *, label: str = "", issuer: str = "Apple", digits: int = 6, step: int = 30) -> str:
    """生成 otpauth:// 链接（方便导入手机验证器或二维码）。"""
    from urllib.parse import quote

    tag = quote(f"{issuer}:{label}" if label else issuer)
    return f"otpauth://totp/{tag}?secret={normalize_secret(secret)}&issuer={quote(issuer)}&digits={digits}&period={step}"
