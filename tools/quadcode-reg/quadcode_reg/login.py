"""Neteragen/Quadcode 账号协议层 —— 逆向出来的真实契约。

## 来源

`usr/metacore/api/qc_api_swagger.json`（AppImage 里带的 OpenAPI 3.0 规范，
110 条路径），并在 `https://api.neteragen.ai` 上逐条验证：

| 请求 | 实测结果 | 结论 |
| --- | --- | --- |
| `GET /engine/v1/check` | 200 `{"data":{"message":"API v1 is working!!!"}}` | 公开探活 |
| `GET /engine/v1/health` | 200 `{"status":"ok"}` | 公开探活 |
| `GET /engine/v1/my/profile` | 401 | **需要 bearer** |
| `GET /engine/v1/gpu/list` | 401 | 需要 bearer |
| `POST /engine/v1/login` `{}` | 400 `login and password are required` | 端点存在 |
| `POST /engine/v1/login` `{login,password}`（假号） | 401 `Invalid credentials` | **登录契约 = login + password** |
| `POST /v1/promo-codes/validate` | 401 | 需要 bearer；body `{code, service_type, amount}` |

所以：**号池可以走协议登录**（不用浏览器），拿到 bearer 后就能调 `/engine/v1/*`。
只有**注册**那一步卡在 Cloudflare Turnstile（提交按钮在 `cf-turnstile-response` 为空时是 disabled）。

鉴权方案（swagger）：`bearerAuth`（普通用户）、`adminAuth` + `adminCookieAuth`（后台，cookie 名 `admin_session_token`）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import httpx

API_BASE = "https://api.neteragen.ai"
UA = "quadcode_reg/0.1"


class ApiError(RuntimeError):
    def __init__(self, message: str, *, kind: str = "neteragen_error", status: int = 0, detail: Any = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.status = status
        self.detail = detail


@dataclass(slots=True)
class Session:
    login: str = ""
    token: str = ""
    status: int = 0
    profile: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return bool(self.token)

    def as_dict(self) -> dict[str, Any]:
        return {"login": self.login, "hasToken": bool(self.token), "status": self.status, "profile": self.profile}


def _client(base: str = API_BASE, *, timeout: float = 25.0, transport: Any = None) -> httpx.Client:
    # trust_env=False：本机 ALL_PROXY/NO_PROXY 里有 httpx 解析不了的值（':1]'），
    # 而且这条线本来就该直连；要代理就显式传。
    kwargs: dict[str, Any] = {"timeout": timeout, "trust_env": False, "follow_redirects": True}
    if transport is not None:
        kwargs["transport"] = transport
    return httpx.Client(base_url=base.rstrip("/"), headers={"User-Agent": UA, "Accept": "application/json"}, **kwargs)


def _payload(response: httpx.Response) -> dict[str, Any]:
    try:
        data = response.json()
        return data if isinstance(data, dict) else {"data": data}
    except ValueError:
        return {"raw": (response.text or "")[:200]}


def check(*, transport: Any = None) -> dict[str, Any]:
    """公开探活：`/engine/v1/check`。"""
    with _client(transport=transport) as http:
        response = http.get("/engine/v1/check")
    if response.status_code >= 400:
        raise ApiError(f"/engine/v1/check 返回 {response.status_code}", kind="neteragen_unhealthy", status=response.status_code)
    return _payload(response)


def login(login_name: str, password: str, *, transport: Any = None, base: str = API_BASE) -> Session:
    """`POST /engine/v1/login`。成功时把 bearer 放进 `Session.token`。

    失败分类：
      * 400 `login and password are required` → 参数缺失
      * 401 `Invalid credentials` → 账号或密码错（注册机会遇到，属正常）
      * 429 / 5xx → 上游限流或故障
    """
    with _client(base, transport=transport) as http:
        response = http.post("/engine/v1/login", json={"login": login_name, "password": password})
    data = _payload(response)
    message = str((data.get("data") or {}).get("message") or data.get("message") or "")[:160]

    if response.status_code == 400:
        raise ApiError(f"登录参数被拒：{message}", kind="neteragen_bad_request", status=400, detail=data)
    if response.status_code == 401:
        raise ApiError(f"账号或密码错误：{message or 'Invalid credentials'}", kind="neteragen_invalid_credentials", status=401, detail=data)
    if response.status_code == 429:
        raise ApiError("登录被限流", kind="neteragen_rate_limited", status=429, detail=data)
    if response.status_code >= 400:
        raise ApiError(f"登录失败（HTTP {response.status_code}）：{message}", kind="neteragen_login_failed", status=response.status_code, detail=data)

    body = data.get("data") if isinstance(data.get("data"), dict) else data
    token = ""
    for key in ("token", "access_token", "session_token", "accessToken"):
        value = body.get(key) if isinstance(body, dict) else None
        if isinstance(value, str) and value:
            token = value
            break
    return Session(login=login_name, token=token, status=response.status_code, profile=body if isinstance(body, dict) else {})


def profile(token: str, *, transport: Any = None, base: str = API_BASE, extra_query: dict[str, str] | None = None) -> dict[str, Any]:
    """`GET /engine/v1/my/profile`（swagger 支持 version/platform/platform_version 查询参数）。"""
    if not token:
        raise ApiError("需要 bearer token", kind="neteragen_no_token")
    params = {"version": "0.18765", "platform": "linux", "platform_version": "6"}
    params.update(extra_query or {})
    with _client(base, transport=transport) as http:
        response = http.get("/engine/v1/my/profile", headers={"Authorization": f"Bearer {token}"}, params=params)
    if response.status_code in (401, 403):
        raise ApiError("token 无效或过期", kind="neteragen_unauthorized", status=response.status_code)
    if response.status_code >= 400:
        raise ApiError(f"/my/profile 返回 {response.status_code}", kind="neteragen_profile_failed", status=response.status_code)
    return _payload(response)


def validate_promo(token: str, code: str, *, service_type: str = "LLM", amount: float = 10.0, transport: Any = None) -> dict[str, Any]:
    """`POST /v1/promo-codes/validate`（body 要 `code/service_type/amount`）。"""
    if not token:
        raise ApiError("需要 bearer token", kind="neteragen_no_token")
    with _client(transport=transport) as http:
        response = http.post(
            "/v1/promo-codes/validate",
            headers={"Authorization": f"Bearer {token}"},
            json={"code": code, "service_type": service_type, "amount": amount},
        )
    if response.status_code in (401, 403):
        raise ApiError("token 无效", kind="neteragen_unauthorized", status=response.status_code)
    if response.status_code == 400:
        return {"ok": False, **_payload(response)}
    if response.status_code >= 400:
        raise ApiError(f"校验促销码失败（{response.status_code}）", kind="neteragen_promo_failed", status=response.status_code)
    return {"ok": True, **_payload(response)}


def pool_record(session: Session) -> dict[str, Any]:
    """登录成功 → 池记录（这条线的 apiBase 是云网关，不是应用本地口）。"""
    return {
        "site": "quadcode",
        "email": session.login,
        "password": "",
        "apiKey": session.token,
        "apiBase": API_BASE,
        "models": "",
        "group": "default",
        "label": f"quadcode:{session.login}",
    }