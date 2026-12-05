"""sv7.cn（榴莲接码）iCloud 邮箱取件 provider。

为什么单独一个 provider：
    这是「买来的 iCloud 隐藏邮箱」——地址是消耗品，一个地址只能用一个账号。
    所以它需要**池化 + 用完自动标记 + 低水位补货**，和普通临时邮箱不同。

实测 API（2026-12）：

    GET https://sv7.cn/api/inbox/{token}
        → {"data":{"email":"xxx@icloud.com","mailbox_id":149070,"provider":"icloud-xianyu"},"success":true}

    GET https://sv7.cn/api/inbox/{token}/mails
        → {"data":{"count":0,"folder":"inbox","mails":[]},"success":true}

token 就是取件链接里 `/inbox/` 后面那一段。

池子文件格式（data/sv7-pool.json）：

    {
      "tokens": [
        {"token": "...", "email": "x@icloud.com", "status": "available",
         "added_at": "...", "used_at": null, "account": null}
      ]
    }

补货：把新买的链接丢进 `data/sv7-links/*.txt`（每行 `email----https://sv7.cn/inbox/TOKEN`），
provider 启动或 `replenish()` 时自动导入。
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import httpx

from .providers import Mailbox, MailError, MailProvider

DEFAULT_BASE = "https://sv7.cn"
DEFAULT_POOL = "data/sv7-pool.json"
DEFAULT_LINKS_DIR = "data/sv7-links"

_TOKEN_RE = re.compile(r"/inbox/([A-Za-z0-9_\-]+)")
_CODE_DIGITS = re.compile(r"(?<!\d)(\d{4,8})(?!\d)")
_CODE_ALNUM = re.compile(r"\b([A-Z0-9]{4,10})\b")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def parse_link(line: str) -> tuple[str, str]:
    """从 `email----https://sv7.cn/inbox/TOKEN` 或纯链接里解析出 (email, token)。"""
    line = line.strip()
    if not line or line.startswith("#"):
        return "", ""
    email = ""
    url = line
    if "----" in line:
        parts = [p.strip() for p in line.split("----", 1)]
        email, url = parts[0], parts[1]
    m = _TOKEN_RE.search(url)
    if not m:
        return "", ""
    return email, m.group(1)


class Sv7Pool:
    """地址池：available / used / 低水位告警。"""

    def __init__(self, path: str | Path = DEFAULT_POOL, links_dir: str | Path = DEFAULT_LINKS_DIR, *, low_water: int = 3) -> None:
        self.path = Path(path)
        self.links_dir = Path(links_dir)
        self.low_water = low_water
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def load(self) -> dict:
        if not self.path.exists():
            return {"tokens": []}
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return {"tokens": []}

    def save(self, data: dict) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def replenish(self) -> int:
        """从 links 目录导入新链接，返回新增数量。"""
        if not self.links_dir.exists():
            return 0
        data = self.load()
        known = {t["token"] for t in data["tokens"]}
        added = 0
        for f in sorted(self.links_dir.glob("*.txt")):
            for line in f.read_text(encoding="utf-8").splitlines():
                email, token = parse_link(line)
                if token and token not in known:
                    data["tokens"].append({
                        "token": token, "email": email, "status": "available",
                        "added_at": _now(), "used_at": None, "account": None,
                    })
                    known.add(token)
                    added += 1
        if added:
            self.save(data)
        return added

    def claim(self) -> dict | None:
        data = self.load()
        for item in data["tokens"]:
            if item.get("status") == "available":
                item["status"] = "in_use"
                item["claimed_at"] = _now()
                self.save(data)
                return item
        return None

    def mark_used(self, token: str, account: str = "") -> None:
        data = self.load()
        for item in data["tokens"]:
            if item["token"] == token:
                item["status"] = "used"
                item["used_at"] = _now()
                item["account"] = account
                break
        self.save(data)

    def mark_available(self, token: str) -> None:
        data = self.load()
        for item in data["tokens"]:
            if item["token"] == token and item.get("status") == "in_use":
                item["status"] = "available"
                item.pop("claimed_at", None)
                break
        self.save(data)

    def stats(self) -> dict:
        data = self.load()
        counts: dict[str, int] = {"available": 0, "in_use": 0, "used": 0}
        for item in data["tokens"]:
            key = item.get("status", "?")
            counts[key] = counts.get(key, 0) + 1
        counts["total"] = len(data["tokens"])
        counts["low_water"] = self.low_water
        counts["low"] = counts["available"] <= self.low_water
        return counts


class Sv7Provider(MailProvider):
    name = "sv7"

    def __init__(
        self,
        pool_path: str | Path = DEFAULT_POOL,
        links_dir: str | Path = DEFAULT_LINKS_DIR,
        *,
        base: str = DEFAULT_BASE,
        low_water: int = 3,
        timeout: float = 40.0,
        transport: Any = None,
    ) -> None:
        self.base = base.rstrip("/")
        self.pool = Sv7Pool(pool_path, links_dir, low_water=low_water)
        self.pool.replenish()
        self.client = httpx.Client(
            timeout=timeout,
            trust_env=False,
            headers={
                "Accept": "application/json",
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/142.0.0.0 Safari/537.36",
            },
            **({"transport": transport} if transport is not None else {}),
        )

    def close(self) -> None:
        self.client.close()

    def acquire(self, prefix: str = "") -> Mailbox:
        item = self.pool.claim()
        if not item:
            self.pool.replenish()
            item = self.pool.claim()
        if not item:
            raise MailError("sv7 地址池已空，请补货（把新链接丢进 data/sv7-links/）",
                            kind="mail_pool_empty")
        token = item["token"]
        email = item.get("email") or ""
        if not email:
            resp = self.client.get(f"{self.base}/api/inbox/{token}")
            if resp.status_code >= 400:
                self.pool.mark_available(token)
                raise MailError(f"sv7 解析地址失败 HTTP {resp.status_code}", kind="mail_acquire_failed")
            email = str((resp.json().get("data") or {}).get("email") or "")
        if not email:
            self.pool.mark_available(token)
            raise MailError("sv7 没返回 email", kind="mail_acquire_failed")
        return Mailbox(address=email, provider=self.name, token=token,
                       extra={"inbox_url": f"{self.base}/inbox/{token}"})

    def _mails(self, token: str) -> list[dict]:
        resp = self.client.get(f"{self.base}/api/inbox/{token}/mails")
        if resp.status_code >= 400:
            return []
        data = resp.json().get("data") or {}
        return data.get("mails") or []

    def _flatten(self, mail: dict) -> str:
        parts = []
        for key in ("subject", "from", "preview", "text", "html", "body", "content"):
            v = mail.get(key)
            if isinstance(v, str) and v:
                parts.append(v)
        return "\n".join(parts)

    def wait_code(self, mailbox: Mailbox | str, *, kind: str = "generic", keywords: Iterable[str] = (), timeout: float = 300.0, poll: float = 3.0, after: float = 0.0) -> str:
        box = mailbox if isinstance(mailbox, Mailbox) else Mailbox(address=str(mailbox), provider=self.name)
        token = box.token or ""
        if not token:
            raise MailError("sv7 mailbox 缺 token", kind="mail_bad_mailbox")
        deadline = time.time() + timeout
        while time.time() < deadline:
            for mail in self._mails(token):
                text = self._flatten(mail)
                if keywords and not any(str(k).lower() in text.lower() for k in keywords):
                    continue
                if kind in ("digits", "numeric", "generic"):
                    hit = _CODE_DIGITS.findall(text)
                    if hit:
                        return hit[0]
                if kind in ("alnum", "generic"):
                    hits = [h for h in _CODE_ALNUM.findall(text) if any(c.isdigit() for c in h)]
                    if hits:
                        return hits[0]
            time.sleep(poll)
        raise MailError(f"{timeout:.0f}s 内没等到验证码", kind="mail_timeout")

    def wait_link(self, mailbox: Mailbox | str, *, keywords: Iterable[str] = (), timeout: float = 300.0, poll: float = 3.0, prefer: Iterable[str] = ()) -> str:
        box = mailbox if isinstance(mailbox, Mailbox) else Mailbox(address=str(mailbox), provider=self.name)
        token = box.token or ""
        deadline = time.time() + timeout
        while time.time() < deadline:
            for mail in self._mails(token):
                text = self._flatten(mail)
                links = re.findall(r"https?://[^\s\"'<>]+", text)
                if keywords:
                    links = [l for l in links if any(str(k).lower() in l.lower() for k in keywords)]
                if prefer:
                    first = [l for l in links if any(str(k).lower() in l.lower() for k in prefer)]
                    links = first + [l for l in links if l not in first]
                if links:
                    return links[0]
            time.sleep(poll)
        raise MailError(f"{timeout:.0f}s 内没等到链接", kind="mail_timeout")

    def release(self, mailbox: Mailbox | str, *, ok: bool = True) -> None:
        box = mailbox if isinstance(mailbox, Mailbox) else Mailbox(address=str(mailbox), provider=self.name)
        if not box.token:
            return
        if ok:
            self.pool.mark_used(box.token, box.address)
        else:
            self.pool.mark_available(box.token)

    def status(self) -> dict[str, Any]:
        return {"provider": self.name, "base": self.base, **self.pool.stats()}