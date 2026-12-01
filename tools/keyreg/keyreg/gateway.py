"""网关解析：给一个"声明地址"，找它**真正能用的** API base。

为什么需要：第三方榜单/文档里的 `api_base_url` 经常是错的或过期的。

实测到的三种错法（都是真实遇到的）：

| 现象 | 含义 | 例子 |
| --- | --- | --- |
| DNS/连接失败 | 域名本身不对 | `api.oneaiapikey.com` 连不上 |
| 404 | 主机对、路径不对 | 少 `/v1` 或多 `/v1` |
| 401/403 | **主机+路径都对**，只是要鉴权 | `api.inferway.ai/v1/models` → 401 |

所以判定规则很简单：**`/models` 回 200 或 401 就算找对了**（404 试下一个，DNS 失败换域名）。

候选生成顺序（先可信、后猜测）：声明值 → 补/去 `/v1` → 去 `api.` 前缀 → 由 docs 域名推 `api.<docs域名>`。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable
from urllib.parse import urlparse

import httpx

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

OK_STATUS = (200, 401)  # 200=公开可用；401=存在但要鉴权
BLOCKED_STATUS = (403,)  # 403=主机在但被 WAF 拦，不能算"找到了"


@dataclass(slots=True)
class Probe:
    base: str
    status: int = 0
    models: int = 0
    error: str = ""

    @property
    def usable(self) -> bool:
        return self.status in OK_STATUS

    @property
    def public(self) -> bool:
        return self.status == 200

    @property
    def blocked(self) -> bool:
        return self.status in BLOCKED_STATUS

    def as_dict(self) -> dict[str, Any]:
        return {
            "base": self.base,
            "status": self.status,
            "models": self.models,
            "usable": self.usable,
            "blocked": self.blocked,
            "error": self.error,
        }


@dataclass(slots=True)
class Resolution:
    declared: str = ""
    base: str = ""
    status: int = 0
    models: int = 0
    tried: list[Probe] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status in OK_STATUS

    def as_dict(self) -> dict[str, Any]:
        return {
            "declared": self.declared,
            "base": self.base,
            "status": self.status,
            "models": self.models,
            "ok": self.ok,
            "tried": [p.as_dict() for p in self.tried],
        }


def _add(out: list[str], url: str) -> None:
    value = str(url or "").strip().rstrip("/")
    if value.startswith("http") and value not in out:
        out.append(value)


def candidates(declared: str, *, docs: str = "") -> list[str]:
    """按"先可信、后猜测"的顺序生成候选 base。"""
    out: list[str] = []
    _add(out, declared)

    parsed = urlparse(declared or "")
    host = parsed.hostname or ""
    if host:
        bare = host[4:] if host.startswith("api.") else host
        _add(out, f"https://{host}/v1")
        _add(out, f"https://{host}")
        _add(out, f"https://api.{bare}/v1")
        _add(out, f"https://{bare}/api/v1")
        _add(out, f"https://{bare}/v1")

    doc_host = urlparse(docs or "").hostname or ""
    if doc_host:
        bare_doc = doc_host[5:] if doc_host.startswith("docs.") else doc_host
        _add(out, f"https://api.{bare_doc}/v1")
        _add(out, f"https://{bare_doc}/api/v1")
        _add(out, f"https://{bare_doc}/v1")

    return out


def probe(base: str, *, timeout: float = 9.0, transport: Any = None, tries: int = 2) -> Probe:
    """打 `GET {base}/models`，用状态码判断网关对不对（连不上会重试一次）。"""
    kwargs: dict[str, Any] = {"timeout": timeout, "trust_env": False, "follow_redirects": True}
    if transport is not None:
        kwargs["transport"] = transport
    with httpx.Client(**kwargs) as client:
        response = None
        last_error = ""
        for _ in range(max(1, tries)):
            try:
                response = client.get(f"{base}/models", headers={"User-Agent": UA, "Accept": "application/json"})
                break
            except httpx.HTTPError as exc:
                last_error = str(exc)[:80]
                continue
        if response is None:
            return Probe(base=base, error=last_error)
        count = 0
        try:
            payload = response.json()
            rows = payload.get("data") if isinstance(payload, dict) else None
            if rows is None and isinstance(payload, dict):
                rows = payload.get("models")
            if isinstance(rows, list):
                count = len(rows)
        except ValueError:
            pass
        return Probe(base=base, status=response.status_code, models=count)


def resolve(
    declared: str,
    *,
    docs: str = "",
    timeout: float = 9.0,
    transport: Any = None,
    max_tries: int = 7,
) -> Resolution:
    """逐个试候选，命中 200/401/403 就停。"""
    result = Resolution(declared=declared)
    for base in candidates(declared, docs=docs)[:max_tries]:
        got = probe(base, timeout=timeout, transport=transport)
        result.tried.append(got)
        if got.usable:
            result.base = got.base
            result.status = got.status
            result.models = got.models
            return result
    if result.tried:
        last = result.tried[-1]
        result.base = last.base
        result.status = last.status
    return result


def resolve_many(items: Iterable[dict[str, Any]], *, timeout: float = 9.0, transport: Any = None) -> list[dict[str, Any]]:
    """批量：items = [{name, base, docs?}]，返回带解析结果的列表。"""
    out: list[dict[str, Any]] = []
    for item in items:
        res = resolve(str(item.get("base") or ""), docs=str(item.get("docs") or ""), timeout=timeout, transport=transport)
        row = {"name": item.get("name", ""), **res.as_dict()}
        out.append(row)
    return out


def usable(result: Resolution) -> bool:
    return result.ok
