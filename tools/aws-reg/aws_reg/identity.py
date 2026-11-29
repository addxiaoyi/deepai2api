"""邮箱与身份：iCloud / DuckDuckGo / 自有域 catch-all。

用户明确要"用 iCloud 或者 duck"，所以这里做三种来源：

| 来源 | 形态 | 说明 |
| --- | --- | --- |
| `icloud` | `alias@icloud.com` | 需要 iCloud+ 的自定义域或 hide-my-email 别名 |
| `duck` | `xxx@duck.com` | DuckDuckGo Email Protection 转发到真实邮箱 |
| `catchall` | `xxx@your.domain` | 自有域 catch-all + IMAP（最可控） |

共同点：**都必须能收到 AWS 的验证信**。纯一次性邮箱（mailinator 等）AWS 会拒。
"""

from __future__ import annotations

import random
import re
import string
from dataclasses import dataclass

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[a-zA-Z]{2,}$")

FIRST = ("alex", "jordan", "taylor", "casey", "riley", "morgan", "jamie", "avery", "quinn", "rowan")
LAST = ("chen", "patel", "garcia", "kim", "novak", "silva", "haddad", "okafor", "meyer", "rossi")
SYMBOLS = "!@#$%^&*?"

PROVIDERS = {
    "icloud": "icloud.com",
    "duck": "duck.com",
}


@dataclass(slots=True)
class Identity:
    first: str
    last: str
    email: str
    password: str
    provider: str = "catchall"

    @property
    def full_name(self) -> str:
        return f"{self.first.capitalize()} {self.last.capitalize()}"

    def as_dict(self) -> dict[str, str]:
        return {
            "first": self.first,
            "last": self.last,
            "email": self.email,
            "password": self.password,
            "provider": self.provider,
            "fullName": self.full_name,
        }

    def public(self) -> dict[str, str]:
        return {"email": self.email, "fullName": self.full_name, "provider": self.provider}


def make_password(rng: random.Random | None = None, length: int = 16) -> str:
    """AWS 密码要求：≥8 位、含大小写+数字+符号。"""
    rng = rng or random.Random()
    head = rng.choice(string.ascii_uppercase) + "".join(rng.choices(string.ascii_lowercase, k=length - 6))
    tail = "".join(rng.choices(string.digits, k=3)) + rng.choice(SYMBOLS)
    return head + tail


def make_identity(
    *,
    provider: str = "catchall",
    domain: str = "",
    local_part: str = "",
    rng: random.Random | None = None,
) -> Identity:
    """生成一个身份。`domain` 为空时用 provider 的默认域。"""
    rng = rng or random.Random()
    first = rng.choice(FIRST)
    last = rng.choice(LAST)
    kind = (provider or "catchall").strip().lower()
    if kind in PROVIDERS:
        resolved = domain or PROVIDERS[kind]
    else:
        kind = "catchall"
        resolved = domain
    if not resolved:
        raise ValueError("catchall 需要 --domain（自有域名）")
    local = local_part.strip() or f"{first}.{last}{rng.randint(10, 99)}"
    email = f"{local}@{resolved}"
    if not EMAIL_RE.match(email):
        raise ValueError(f"邮箱不合法：{email}")
    return Identity(first=first, last=last, email=email.lower(), password=make_password(rng), provider=kind)


def parse_identities(text: str) -> list[Identity]:
    """一行一个：`email:password` 或 `email:password:first,last`。"""
    rows: list[Identity] = []
    for line in str(text or "").splitlines():
        raw = line.strip()
        if not raw or raw.startswith("#"):
            continue
        parts = raw.split(":")
        if len(parts) < 2:
            continue
        email, password = parts[0].strip(), parts[1].strip()
        first, last = ("alex", "chen")
        if len(parts) > 2 and "," in parts[2]:
            first, last = [p.strip() for p in parts[2].split(",", 1)]
        domain = email.split("@")[-1]
        provider = "icloud" if domain.endswith("icloud.com") else ("duck" if domain == "duck.com" else "catchall")
        rows.append(Identity(first=first, last=last, email=email, password=password, provider=provider))
    return rows


def redact_email(email: str) -> str:
    """日志用：`abc***@domain`。"""
    text = str(email or "")
    if "@" not in text:
        return "***"
    local, domain = text.split("@", 1)
    return f"{local[:3]}***@{domain}"
