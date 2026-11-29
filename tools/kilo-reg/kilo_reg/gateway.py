"""Kilo Code 网关（`https://ai-gateway.kilo.ai/api/v1`）——OpenAI 兼容。

## 实测结论（2026-11-28）

| 项 | 结果 |
| --- | --- |
| 模型列表 | `GET /models` → **464 个**，OpenAI 形状 |
| 匿名调用 | `POST /chat/completions {"model":"kilo-auto/free"}` → **200**（自动路由到 nvidia/liquid 免费模型） |
| 无 Key 打付费模型 | 401 `{"code":"PAID_MODEL_AUTH_REQUIRED"}` |
| 错 Key | 401 `{"code":"INVALID_TOKEN"}` |
| 镜像 | `https://kilo.ai/api/gateway/v1` 行为一致 |
| 免费限制 | 约 **200 请求/小时/IP** |

所以这条线**不需要注册机就能反代**：`*:free` 走匿名池，付费模型才需要
`app.kilo.ai → Your Profile` 的 JWT（Bearer），组织请求再加 `X-KiloCode-OrganizationId`。

号池结构（付费侧）：`{label, apiKey(JWT), orgId?, credits, lastError}`。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Iterable

import httpx

DEFAULT_BASE = "https://ai-gateway.kilo.ai/api/v1"
MIRROR_BASE = "https://kilo.ai/api/gateway/v1"

# 免费模型判定：`:free` 后缀 + kilo 自家的 auto 路由
FREE_MARKERS = (":free", "kilo-auto/free")

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"


class KiloError(RuntimeError):
    def __init__(self, message: str, *, kind: str = "", detail: Any = None) -> None:
        super().__init__(message)
        self.kind = kind or "kilo_error"
        self.detail = detail


@dataclass(slots=True)
class KiloTarget:
    base: str = DEFAULT_BASE
    key: str = ""
    org_id: str = ""
    proxy: str = ""
    timeout: float = 60.0


def is_free(model_id: str) -> bool:
    text = str(model_id or "").lower()
    return any(marker in text for marker in FREE_MARKERS)


def pick_free(models: Iterable[str], *, limit: int = 0) -> list[str]:
    rows = [m for m in models if is_free(m)]
    return rows[:limit] if limit else rows


def _client(target: KiloTarget, transport: Any = None) -> httpx.Client:
    kwargs: dict[str, Any] = {"timeout": target.timeout, "trust_env": False}
    if target.proxy:
        kwargs["proxy"] = target.proxy
    if transport is not None:
        kwargs["transport"] = transport
    client = httpx.Client(**kwargs)
    client.headers.update({"User-Agent": UA, "Accept": "application/json", "Content-Type": "application/json"})
    if target.key:
        client.headers["Authorization"] = f"Bearer {target.key}"
    if target.org_id:
        client.headers["X-KiloCode-OrganizationId"] = target.org_id
    return client


def list_models(target: KiloTarget | None = None, *, transport: Any = None) -> dict[str, Any]:
    """拉模型列表并切出免费子集。"""
    spec = target or KiloTarget()
    with _client(spec, transport) as client:
        response = client.get(f"{spec.base.rstrip('/')}/models")
    if response.status_code >= 400:
        raise KiloError(f"拉模型失败（HTTP {response.status_code}）", kind="kilo_models_failed", detail=response.text[:200])
    payload = response.json() if response.content else {}
    rows = payload.get("data") if isinstance(payload, dict) else []
    ids = [str(row.get("id")) for row in rows or [] if isinstance(row, dict) and row.get("id")]
    return {
        "base": spec.base,
        "count": len(ids),
        "free": pick_free(ids),
        "models": ids,
    }


def chat(
    target: KiloTarget,
    *,
    model: str = "kilo-auto/free",
    prompt: str = "say ok",
    max_tokens: int = 8,
    transport: Any = None,
) -> dict[str, Any]:
    """打一次 chat/completions，返回状态与文本（用于健康探针）。"""
    body = {"model": model, "messages": [{"role": "user", "content": prompt}], "max_tokens": max_tokens}
    with _client(target, transport) as client:
        response = client.post(f"{target.base.rstrip('/')}/chat/completions", json=body)
    text = response.text or ""
    out: dict[str, Any] = {
        "base": target.base,
        "model": model,
        "status": response.status_code,
        "ok": response.status_code < 400,
    }
    try:
        payload = json.loads(text) if text else {}
    except ValueError:
        payload = {}
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            out["error"] = {"code": error.get("code", ""), "message": str(error.get("message", ""))[:200]}
        choices = payload.get("choices")
        if isinstance(choices, list) and choices:
            out["reply"] = str((choices[0].get("message") or {}).get("content", ""))[:120]
            out["routed"] = payload.get("model", "")
    if not out["ok"]:
        out["body"] = text[:240]
    return out


def classify(status: int, payload: Any) -> str:
    """把网关错误码翻成批处理动作。"""
    text = json.dumps(payload or {}, ensure_ascii=False).lower()
    if "paid_model_auth_required" in text or "sign in" in text:
        return "kilo_paid_requires_key"
    if "invalid_token" in text or "authentication_required" in text:
        return "kilo_invalid_key"
    if status == 402 or "insufficient" in text or "credit" in text:
        return "kilo_out_of_credits"
    if status == 403:
        return "kilo_org_blocked"
    if status == 429:
        return "kilo_rate_limited"
    if status == 413:
        return "kilo_payload_too_large"
    if status >= 500:
        return "kilo_upstream_error"
    return "kilo_error"


def verify_key(target: KiloTarget, *, transport: Any = None) -> dict[str, Any]:
    """用付费模型探一次，判断 Key 是否真的能用。"""
    probe = chat(target, model="kilo-auto/efficient", prompt="ping", max_tokens=4, transport=transport)
    if probe["ok"]:
        return {"ok": True, "kind": "", "model": probe["model"], "routed": probe.get("routed", "")}
    kind = classify(probe["status"], probe.get("error") or probe.get("body"))
    return {"ok": False, "kind": kind, "status": probe["status"], "detail": probe.get("error") or probe.get("body")}


def probe(target: KiloTarget | None = None, *, transport: Any = None) -> dict[str, Any]:
    """只读探活：模型列表 + 匿名免费调用 + 镜像可用性。"""
    spec = target or KiloTarget()
    report: dict[str, Any] = {"base": spec.base, "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    try:
        models = list_models(spec, transport=transport)
        report["models"] = {"count": models["count"], "free": models["free"][:10]}
    except KiloError as exc:
        report["models"] = {"error": str(exc)[:160]}
    report["anonymous"] = chat(spec, model="kilo-auto/free", transport=transport)
    if spec.base.rstrip("/") != MIRROR_BASE.rstrip("/"):
        mirror = KiloTarget(base=MIRROR_BASE, timeout=min(20.0, spec.timeout))
        report["mirror"] = chat(mirror, model="kilo-auto/free", transport=transport)
    return report


def key_lines(keys: Iterable[str], *, org_id: str = "") -> list[str]:
    """导出格式：`key` 或 `key|org`。"""
    rows: list[str] = []
    for key in keys:
        text = str(key or "").strip()
        if not text:
            continue
        rows.append(f"{text}|{org_id}" if org_id else text)
    return rows