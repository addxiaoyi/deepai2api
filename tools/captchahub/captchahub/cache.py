"""验证码 token 缓存。

为什么必须缓存：Turnstile / hCaptcha / WAF 的 token 都**绑定 IP + UA**，
但同一个出口、同一个站点、同一个 sitekey 下，一次解出来的 token 往往能用几分钟到几小时。
批量注册时命中缓存 = 省掉绝大部分打码费用与时间。

键 = `kind|sitekey|url|proxy|ua`（全部归一化后哈希），值 = {token, at, ttl}。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def _norm(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def cache_key(kind: str, params: dict[str, Any]) -> str:
    raw = "|".join(
        [
            _norm(kind),
            _norm(params.get("sitekey", "")),
            _norm(params.get("url", "")),
            _norm(params.get("proxy", "")),
            _norm(params.get("user_agent", "")),
            _norm(params.get("action", "")),
        ]
    )
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


@dataclass(slots=True)
class Entry:
    token: str
    at: float
    ttl: float
    provider: str = ""

    @property
    def age(self) -> float:
        return max(0.0, time.time() - self.at)

    @property
    def expired(self) -> bool:
        return self.age >= self.ttl

    def as_dict(self) -> dict[str, Any]:
        return {"token": self.token, "at": self.at, "ttl": self.ttl, "provider": self.provider}


class TokenCache:
    """文件缓存，默认 `<data>/captcha-cache.json`；坏文件自动忽略。"""

    def __init__(self, path: str | Path | None = None, *, default_ttl: float = 600.0) -> None:
        self.path = Path(path) if path else Path(os.environ.get("CAPTCHA_CACHE", "data/captcha-cache.json"))
        self.default_ttl = default_ttl
        self._data: dict[str, dict[str, Any]] = {}
        self.loaded = False
        self._load()

    def _load(self) -> None:
        try:
            if self.path.exists():
                payload = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(payload, dict):
                    self._data = {k: v for k, v in payload.items() if isinstance(v, dict)}
                    self.loaded = True
        except Exception:  # noqa: BLE001
            self._data = {}
            self.loaded = False

    def _flush(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass

    def get(self, kind: str, params: dict[str, Any]) -> Entry | None:
        key = cache_key(kind, params)
        row = self._data.get(key)
        if not row:
            return None
        entry = Entry(
            token=str(row.get("token") or ""),
            at=float(row.get("at") or 0),
            ttl=float(row.get("ttl") or self.default_ttl),
            provider=str(row.get("provider") or ""),
        )
        if not entry.token or entry.expired:
            self._data.pop(key, None)
            return None
        return entry

    def put(self, kind: str, params: dict[str, Any], token: str, *, ttl: float = 0.0, provider: str = "") -> Entry:
        entry = Entry(token=str(token), at=time.time(), ttl=float(ttl or self.default_ttl), provider=provider)
        self._data[cache_key(kind, params)] = entry.as_dict()
        self._flush()
        return entry

    def drop(self, kind: str, params: dict[str, Any]) -> None:
        if self._data.pop(cache_key(kind, params), None) is not None:
            self._flush()

    def prune(self) -> int:
        removed = 0
        now = time.time()
        for key, row in list(self._data.items()):
            ttl = float(row.get("ttl") or self.default_ttl)
            at = float(row.get("at") or 0)
            if not row.get("token") or now - at >= ttl:
                self._data.pop(key, None)
                removed += 1
        if removed:
            self._flush()
        return removed

    def stats(self) -> dict[str, Any]:
        now = time.time()
        live = 0
        for row in self._data.values():
            ttl = float(row.get("ttl") or self.default_ttl)
            if now - float(row.get("at") or 0) < ttl:
                live += 1
        return {"path": str(self.path), "entries": len(self._data), "live": live, "defaultTtl": self.default_ttl}

    def clear(self) -> None:
        self._data = {}
        self._flush()
