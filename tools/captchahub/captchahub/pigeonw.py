"""Pigeonw（cloudflare.pigeonw.com）—— Cloudflare 系打码的备用通道。

为什么单独一个类：它的协议不是 YesCaptcha 的 POST /createTask，而是
Turnstile-Solver 那一套 **GET** 接口：

    GET /turnstile?url=&sitekey=&action=&cdata=&proxy=&timeout=
        → {"errorId":0,"taskId":"…"}
    GET /recaptcha_v3?url=&sitekey=&action=&proxy=&timeout=
    GET /recaptcha_enterprise?url=&sitekey=&action=&proxy=&timeout=
    GET /cf_clearance?url=&proxy=&timeout=      → 整页质询的 cf_clearance Cookie
    GET /result?id=<taskId>                     → {"status":"processing"|"ready", "solution":{…}}
    GET /balance

认证三选一：`Authorization: Bearer <token>` / `X-API-Key: <token>` / `?api_key=<token>`。

定位：**备用**。本地 OhMyCaptcha 排在它前面 —— 本机免费且不出网。
OhMyCaptcha 过不去（比如整页 cf_clearance、或本地没起）时才轮到它。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import httpx

from .kinds import (
    CF_CLEARANCE,
    HCAPTCHA,
    OK,
    PROVIDER_FAILED,
    PROVIDER_UNAVAILABLE,
    RECAPTCHA_V2,
    TIMEOUT,
    TURNSTILE,
    KindSpec,
)
from .providers import Provider, ProviderResult

DEFAULT_BASE = "https://cloudflare.pigeonw.com"

# 我们支持的 kind → (路径, 需要 action 吗)
ENDPOINTS: dict[str, tuple[str, bool]] = {
    TURNSTILE: ("/turnstile", False),
    CF_CLEARANCE: ("/cf_clearance", False),
}


def load_shared_config() -> dict[str, Any]:
    """从 data/captchahub.json 的 providers.pigeonw 读配置。"""
    for candidate in (
        os.environ.get("CAPTCHAHUB_CONFIG", ""),
        "data/captchahub.json",
    ):
        if not candidate:
            continue
        path = Path(candidate)
        if not path.is_file():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        row = (payload.get("providers") or {}).get("pigeonw")
        if isinstance(row, dict):
            return row
    return {}


class PigeonwProvider(Provider):
    """Turnstile-Solver 兼容的云端打码，主要当本地 solver 的备用。"""

    name = "pigeonw"
    kinds = (TURNSTILE, CF_CLEARANCE)

    def __init__(
        self,
        key: str = "",
        *,
        base: str = "",
        timeout: float = 30.0,
        transport: Any = None,
        config: dict[str, Any] | None = None,
    ) -> None:
        cfg = dict(config or load_shared_config())
        self.key = (key or cfg.get("key") or cfg.get("token") or os.environ.get("PIGEONW_KEY", "")).strip()
        self.base = (base or cfg.get("base") or os.environ.get("PIGEONW_BASE", "") or DEFAULT_BASE).rstrip("/")
        self.client = httpx.Client(
            timeout=timeout,
            trust_env=False,
            headers={
                "Accept": "application/json",
                # Python 内置 urllib 的默认 UA 会被 Cloudflare 拦，
                # 顺手给所有请求一个正常 UA
                "User-Agent": "dcg-captchahub/1.0",
                **({"Authorization": f"Bearer {self.key}"} if self.key else {}),
            },
            **({"transport": transport} if transport is not None else {}),
        )

    def close(self) -> None:
        self.client.close()

    def supports(self, kind: str) -> bool:
        return kind in ENDPOINTS

    # ---------------------------------------------------------------- 内部

    def _query(self, kind: str, spec: KindSpec, params: dict[str, Any]) -> dict[str, Any]:
        path, _ = ENDPOINTS[kind]
        query: dict[str, Any] = {"url": params.get("url", "")}
        if kind == TURNSTILE:
            query["sitekey"] = params.get("sitekey", "")
        for source, target in (("action", "action"), ("cdata", "cdata"), ("proxy", "proxy")):
            if params.get(source):
                query[target] = params[source]
        if params.get("timeout"):
            query["timeout"] = int(params["timeout"])
        return query

    def _extract(self, solution: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        """从 solution 里挖出 token / cookie。"""
        for field in ("token", "cf_clearance", "cookie", "gRecaptchaResponse"):
            value = solution.get(field)
            if isinstance(value, str) and value.strip():
                return value.strip(), solution
        # cf_clearance 有时把整串 cookie 放在 cookie 对象里
        cookie = solution.get("cookies")
        if isinstance(cookie, dict):
            for field in ("cf_clearance", "__cf_bm"):
                if cookie.get(field):
                    return str(cookie[field]), solution
        return "", solution

    # ---------------------------------------------------------------- 求解

    def solve(self, kind: str, spec: KindSpec, params: dict[str, Any], *, timeout: float = 120.0) -> ProviderResult:
        started = time.time()
        if not self.key:
            return ProviderResult(status=PROVIDER_UNAVAILABLE, detail="没有 Pigeonw 令牌", seconds=0.0)

        path, _ = ENDPOINTS[kind]
        try:
            created = self.client.get(f"{self.base}{path}", params=self._query(kind, spec, params))
        except httpx.HTTPError as exc:
            return ProviderResult(
                status=PROVIDER_UNAVAILABLE,
                detail=f"连不上 Pigeonw：{str(exc)[:100]}",
                seconds=time.time() - started,
            )

        if created.status_code >= 400:
            return ProviderResult(status=PROVIDER_FAILED, detail=created.text[:160], seconds=time.time() - started)

        payload = created.json() if created.content else {}
        if payload.get("errorId"):
            return ProviderResult(
                status=PROVIDER_FAILED,
                detail=f"{payload.get('errorCode')}: {payload.get('errorDescription')}",
                seconds=time.time() - started,
            )

        task_id = payload.get("taskId") or payload.get("task_id")
        if not task_id:
            return ProviderResult(status=PROVIDER_FAILED, detail=payload, seconds=time.time() - started)

        # 官方建议每 1 秒轮询一次
        deadline = time.time() + timeout
        while time.time() < deadline:
            time.sleep(1.0)
            try:
                polled = self.client.get(f"{self.base}/result", params={"id": task_id})
            except httpx.HTTPError:
                continue
            if polled.status_code >= 400:
                continue

            data = polled.json() if polled.content else {}
            if data.get("errorId"):
                return ProviderResult(
                    status=PROVIDER_FAILED,
                    detail=f"{data.get('errorCode')}: {data.get('errorDescription')}",
                    seconds=time.time() - started,
                )

            status = str(data.get("status") or "").lower()
            if status == "processing":
                continue

            solution = data.get("solution") or {}
            token, detail = self._extract(solution)
            if token:
                return ProviderResult(
                    token=token,
                    status=OK,
                    detail={"taskId": task_id, "solution": detail, "billingUnits": data.get("billing_units")},
                    seconds=time.time() - started,
                )
            if status in ("fail", "failed", "error"):
                return ProviderResult(
                    status=PROVIDER_FAILED,
                    detail=data.get("errorCode") or solution or data,
                    seconds=time.time() - started,
                )

        return ProviderResult(status=TIMEOUT, detail=f"{task_id} 超时（{int(timeout)}s）", seconds=time.time() - started)

    # ---------------------------------------------------------------- 其它

    def balance(self) -> dict[str, Any]:
        if not self.key:
            return {"ok": False, "error": "没有 Pigeonw 令牌"}
        try:
            response = self.client.get(f"{self.base}/balance")
        except httpx.HTTPError as exc:
            return {"ok": False, "error": str(exc)[:160]}
        if response.status_code >= 400:
            return {"ok": False, "error": response.text[:160]}
        payload = response.json() if response.content else {}
        if payload.get("errorId"):
            return {"ok": False, "error": payload.get("errorCode") or payload}
        return {"ok": True, "raw": payload}

    def health(self) -> dict[str, Any]:
        """没有专用 health 端点：拿 /balance 当探活（未配置就只看连通性）。"""
        try:
            response = self.client.get(f"{self.base}/api/public/settings")
        except httpx.HTTPError as exc:
            return {"ok": False, "error": str(exc)[:160]}
        return {"ok": response.status_code < 400, "status": response.status_code}
