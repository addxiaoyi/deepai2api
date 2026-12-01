"""Quadcode 桌面应用的本地 API —— "应用程序自动化逆向" 的落地部分。

## 逆向出来的接口面（来源：官方 /for-agents/install.md 与 connect.md，逐条实测核对）

| 形态 | 地址 | 用途 |
| --- | --- | --- |
| HTTP | `GET http://127.0.0.1:47823/ping` | 存活检查，返回 `{"status":"ok"}` |
| HTTP | `GET http://127.0.0.1:47823/instances` | 列出实例，每项含 `name` / `port` / `host` / `token` / `ws_url` |
| MCP | `http://127.0.0.1:<port>/sse` | MCP over SSE（`claude mcp add --transport sse …`） |
| WS | `ws://<host>:<port>/?token=<token>` | 原生 socket：跑 IDE agent、跟进进度、回答权限询问 |
| 登录 | 一次性回环回调 | 浏览器登录后把 token 交回桌面应用（`127.0.0.1`） |

## 为什么这条线"反代"和别家不一样

别家是 `https://api.x.com/v1` 的云网关，拿 key 就能反代。
Quadcode 的模型能力**绑在桌面应用里**（credits 计费），所以：

* **号池**存的是"账号 + 会话"，不是"云端 API key"；
* **反代**指向 `127.0.0.1:<port>`（应用本地口），由应用决定用哪个模型、扣多少信用；
* 所以一条号对应一台运行中的应用实例，池里必须记 `appBase`。

这是"反代号池"在这里的真实形态，不是把 `/v1/chat/completions` 转一手。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Iterable
from urllib.parse import urlparse

import httpx

DEFAULT_PORT = 47823
UA = "quadcode_reg/0.1"


class AppError(RuntimeError):
    def __init__(self, message: str, *, kind: str = "quadcode_app_error", detail: Any = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.detail = detail


@dataclass(slots=True)
class Instance:
    name: str = ""
    host: str = "127.0.0.1"
    port: int = DEFAULT_PORT
    token: str = ""

    @property
    def base(self) -> str:
        return f"http://{self.host}:{self.port}"

    @property
    def sse_url(self) -> str:
        return f"{self.base}/sse"

    @property
    def ws_url(self) -> str:
        scheme = "wss" if self.host not in ("127.0.0.1", "localhost", "::1") else "ws"
        suffix = f"?token={self.token}" if self.token else ""
        return f"{scheme}://{self.host}:{self.port}/{suffix}"

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.name, "base": self.base, "sse": self.sse_url, "ws": self.ws_url}


def base_url(host: str = "127.0.0.1", port: int = DEFAULT_PORT) -> str:
    return f"http://{host}:{int(port)}"


def client(base: str, *, timeout: float = 5.0, transport: Any = None) -> httpx.Client:
    kwargs: dict[str, Any] = {"timeout": timeout, "trust_env": False, "follow_redirects": False}
    if transport is not None:
        kwargs["transport"] = transport
    return httpx.Client(base_url=str(base).rstrip("/"), headers={"User-Agent": UA, "Accept": "application/json"}, **kwargs)


def ping(base: str = "", *, timeout: float = 3.0, transport: Any = None) -> dict[str, Any]:
    """`GET /ping` —— refused 就说明应用没启动。"""
    target = base or base_url()
    try:
        with client(target, timeout=timeout, transport=transport) as http:
            response = http.get("/ping")
    except httpx.HTTPError as exc:
        raise AppError(f"{target} 连不上（应用没启动？）：{exc}", kind="quadcode_app_down") from exc
    if response.status_code >= 400:
        raise AppError(f"/ping 返回 {response.status_code}", kind="quadcode_app_bad_status", detail=(response.text or "")[:200])
    try:
        payload = response.json()
    except ValueError:
        payload = {"raw": (response.text or "")[:120]}
    if isinstance(payload, dict) and payload.get("status") not in (None, "ok"):
        raise AppError(f"/ping 状态异常：{payload.get('status')}", kind="quadcode_app_unhealthy", detail=payload)
    return payload if isinstance(payload, dict) else {"status": "ok"}


def instances(base: str = "", *, timeout: float = 5.0, transport: Any = None) -> list[Instance]:
    """`GET /instances` —— 每个运行中的实例（含 ws token）。"""
    target = base or base_url()
    try:
        with client(target, timeout=timeout, transport=transport) as http:
            response = http.get("/instances")
    except httpx.HTTPError as exc:
        raise AppError(f"拉实例失败：{exc}", kind="quadcode_app_down") from exc
    if response.status_code in (401, 403):
        raise AppError("实例列表要鉴权：先让用户在应用里登录", kind="quadcode_app_unauthorized")
    if response.status_code >= 400:
        raise AppError(f"/instances 返回 {response.status_code}", kind="quadcode_app_bad_status", detail=(response.text or "")[:200])
    try:
        payload = response.json()
    except ValueError as exc:
        raise AppError("/instances 不是 JSON", kind="quadcode_app_bad_body") from exc
    rows = payload.get("data") if isinstance(payload, dict) else payload
    if isinstance(payload, dict) and rows is None:
        rows = payload.get("instances")
    return [parse_instance(row) for row in (rows or []) if isinstance(row, dict)]


def parse_instance(row: dict[str, Any]) -> Instance:
    """把 `/instances` 的一项归一化。`ws_url` 里可能带着 host/port/token。"""
    ws = str(row.get("ws_url") or "")
    host = str(row.get("host") or "")
    port = int(row.get("port") or 0)
    token = str(row.get("token") or "")
    if ws:
        parsed = urlparse(ws)
        host = host or parsed.hostname or "127.0.0.1"
        port = port or (parsed.port or DEFAULT_PORT)
        if not token and parsed.query:
            for pair in parsed.query.split("&"):
                key, _, value = pair.partition("=")
                if key == "token":
                    token = value
    return Instance(name=str(row.get("name") or ""), host=host or "127.0.0.1", port=port or DEFAULT_PORT, token=token)


def discover(
    ports: Iterable[int] = (DEFAULT_PORT,),
    *,
    host: str = "127.0.0.1",
    probe: Callable[[str], dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """扫端口找运行中的应用（默认只看 47823，不扫全段）。"""
    check = probe or (lambda base: ping(base, timeout=1.5))
    found: list[dict[str, Any]] = []
    for port in ports:
        base = base_url(host, port)
        try:
            payload = check(base)
        except AppError:
            continue
        found.append({"base": base, "ping": payload})
    return found


def account_record(email: str, password: str, *, app_base: str = "", session: str = "") -> dict[str, Any]:
    """池记录：Quadcode 存的是账号 + 应用地址，不是云端 key。"""
    return {
        "site": "quadcode",
        "email": email,
        "password": password,
        "apiKey": session,
        "apiBase": app_base or base_url(),
        "models": "",
        "group": "default",
        "label": f"quadcode:{email}",
    }
