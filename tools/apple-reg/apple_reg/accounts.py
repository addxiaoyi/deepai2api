"""Apple ID 账号：解析、归一化、脱敏。

线上买到的号/商家给的号格式五花八门，这里统一成一条记录：

    probe.user@icloud.com----EXAMPLE-PASSWORD-1----JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP
    email----password----totp_secret

也支持 `:`、制表符、空格、逗号分隔；`#` 开头是注释。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# 分隔符按优先级：四连字符（商家常用）→ 制表 → 竖线 → 逗号 → 冒号
SEPARATORS = ("----", "\t", "|", ",", ":", "  ")

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[a-zA-Z]{2,}$")


@dataclass(slots=True)
class AppleAccount:
    email: str
    password: str = ""
    totp_secret: str = ""
    note: str = ""
    extra: dict[str, str] = field(default_factory=dict)

    @property
    def domain(self) -> str:
        return self.email.split("@")[-1].lower() if "@" in self.email else ""

    @property
    def has_totp(self) -> bool:
        return len(self.totp_secret) >= 16

    def as_dict(self) -> dict[str, str]:
        return {
            "email": self.email,
            "password": self.password,
            "totp_secret": self.totp_secret,
            "note": self.note,
        }

    def masked(self) -> dict[str, str]:
        """给日志/面板看：只留邮箱与"有没有密码/2FA"。"""
        return {
            "email": self.email,
            "domain": self.domain,
            "hasPassword": bool(self.password),
            "hasTotp": self.has_totp,
            "note": self.note,
        }


def split_fields(line: str) -> list[str]:
    """按已知分隔符拆一行（保证不会把密码里的 `:` 拆坏：只拆首选分隔符）。"""
    for sep in SEPARATORS:
        if sep in line:
            parts = [part.strip() for part in line.split(sep)]
            # 四连字符/制表符最可靠，直接返回
            if sep in ("----", "\t", "|"):
                return [p for p in parts if p]
            # 逗号/冒号/双空格：只有第一段像邮箱时才认
            if parts and EMAIL_RE.match(parts[0]):
                return [p for p in parts if p]
    return [line.strip()]


TOTP_LIKE = re.compile(r"^[A-Z2-7]{16,}$")


def _looks_like_totp(value: str) -> bool:
    """base32 的 secret：全大写 A-Z2-7、长度 ≥16。密码里几乎不会长这样。"""
    return bool(TOTP_LIKE.match(re.sub(r"[\s\-]", "", value or "").upper()))


def parse_line(line: str) -> AppleAccount | None:
    """一行 → 账号。字段顺序固定是 email / password / totp，但也容忍空字段与顺序颠倒。"""
    raw = str(line or "").strip()
    if not raw or raw.startswith("#"):
        return None
    parts = split_fields(raw)
    if not parts:
        return None
    email = parts[0]
    if not EMAIL_RE.match(email):
        return None

    password = ""
    totp_secret = ""
    note = ""
    for value in parts[1:]:
        cleaned = value.strip()
        if not cleaned:
            continue
        if not totp_secret and _looks_like_totp(cleaned):
            totp_secret = re.sub(r"[\s\-]", "", cleaned).upper()
        elif not password:
            password = cleaned
        elif not note:
            note = cleaned
    return AppleAccount(email=email, password=password, totp_secret=totp_secret, note=note)


def parse_accounts(text: str) -> list[AppleAccount]:
    """多行解析，按邮箱去重（后者覆盖前者，方便"补密码/补 2FA"）。"""
    seen: dict[str, AppleAccount] = {}
    for line in str(text or "").splitlines():
        account = parse_line(line)
        if account is None:
            continue
        previous = seen.get(account.email.lower())
        if previous:
            account.password = account.password or previous.password
            account.totp_secret = account.totp_secret or previous.totp_secret
            account.note = account.note or previous.note
        seen[account.email.lower()] = account
    return list(seen.values())


def to_line(account: AppleAccount) -> str:
    """导回商家格式（方便备份/迁移）。"""
    return "----".join([account.email, account.password, account.totp_secret])


def redact(text: str) -> str:
    """日志里抹掉密码与 secret。

    账号行是 `email----password----totp`，密码里本身可能带 `-`，
    所以不能按"非连字符"截断——直接保留第一段，其余整段打码。
    """
    raw = str(text or "")
    if "----" in raw:
        head = raw.split("----", 1)[0]
        return f"{head}----***----***"
    out = re.sub(r"(secret=)[A-Z2-7]{8,}", r"\1***", raw, flags=re.I)
    return out
