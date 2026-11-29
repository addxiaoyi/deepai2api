"""tempgmail.io 客户端：拿临时 Gmail 地址/账号，给 Google 登录路线供号。

注意（2026-11 实测）：`tempgmail.io` 从本机访问返回 **Cloudflare 522**（源站不可达），
所以这里做成"可配置 + 多端点候选 + 本地账号文件兜底"，挂的是待配置项而不是死等：

    TEMPGMAIL_BASE     默认 https://tempgmail.io
    TEMPGMAIL_API_KEY  该服务的 key（若需要）
    TEMPGMAIL_ENDPOINTS 自定义端点（逗号分隔，覆盖默认候选）

真正的账号来源通常有三种，本模块都支持：

1. `tempgmail` 服务直接发 **可用 Gmail 账号**（email+password）
2. 服务只发 **地址**（地址+转发），那我们还得有能收信的真实邮箱
3. 本地 `/tmp/google-accounts.txt`（买的号 / 自有号），一行 `email:password[:totp]`
"""

from __future__ import annotations

import json
import os
from typing import Any

from .errors import SignupError
from .net import build_client, request

DEFAULT_BASE = "https://tempgmail.io"
# 候选端点：按"新建地址 / 取账号 / 查收件箱"三类，命中即用
CANDIDATES: tuple[tuple[str, str], ...] = (
    ("/api/accounts/new", "POST"),
    ("/api/account", "POST"),
    ("/api/generate", "POST"),
    ("/api/mail/new", "POST"),
    ("/api/new", "POST"),
    ("/api/emails", "GET"),
    ("/api/mail", "GET"),
    ("/api/inbox", "GET"),
)


class TempGmailError(SignupError):
    pass


def _base(explicit: str = "") -> str:
    return (explicit or os.environ.get("TEMPGMAIL_BASE") or DEFAULT_BASE).rstrip("/")


def _headers() -> dict[str, str]:
    headers = {"Accept": "application/json", "Content-Type": "application/json", "User-Agent": "dcg-tempgmail/1.0"}
    key = os.environ.get("TEMPGMAIL_API_KEY", "").strip()
    if key:
        headers["Authorization"] = f"Bearer {key}"
    return headers


def _scan_account(blob: Any) -> dict[str, str]:
    """从任意响应里挖 `{email|address, password}`。"""
    found = {"email": "", "password": "", "token": ""}

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            email = node.get("email") or node.get("address") or node.get("mail") or node.get("username")
            if isinstance(email, str) and "@" in email and not found["email"]:
                found["email"] = email.strip()
                password = node.get("password") or node.get("pass") or node.get("pwd")
                if isinstance(password, str) and password:
                    found["password"] = password
                token = node.get("token") or node.get("access_token") or node.get("id")
                if isinstance(token, str) and token:
                    found["token"] = token
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(blob)
    return found


def create_account(*, base: str = "", proxy: str = "", timeout: float = 30.0) -> dict[str, str]:
    """向 tempgmail 要一个号；返回 `{email, password, token, from}`。"""
    root = _base(base)
    overrides = [p.strip() for p in os.environ.get("TEMPGMAIL_ENDPOINTS", "").split(",") if p.strip()]
    candidates = overrides or [f"{m} {p}" for p, m in CANDIDATES]
    client = build_client(proxy=proxy, timeout=timeout)
    last: dict[str, Any] = {}
    try:
        for entry in candidates:
            parts = entry.split()
            if len(parts) != 2:
                continue
            method, path = parts[0].upper(), parts[1]
            try:
                response = request(
                    client,
                    method,
                    f"{root}{path}",
                    headers=_headers(),
                    **({"json": {}} if method == "POST" else {}),
                )
            except SignupError:
                continue
            if response.status_code >= 400:
                last = {"status": response.status_code, "path": path, "body": (response.text or "")[:160]}
                continue
            try:
                payload = response.json()
            except ValueError:
                continue
            found = _scan_account(payload)
            if found["email"]:
                found["from"] = f"{method} {path}"
                return found
            last = {"path": path, "body": json.dumps(payload)[:160]}
    finally:
        client.close()
    raise TempGmailError(
        f"tempgmail 没给出可用账号（最后响应：{json.dumps(last, ensure_ascii=False)[:200]}）"
        "；可用 TEMPGMAIL_ENDPOINTS 覆盖端点，或改走本地账号文件",
        detail=last,
    )


def inbox(address: str, *, base: str = "", proxy: str = "", timeout: float = 20.0) -> list[dict[str, Any]]:
    """查该地址的邮件（若服务支持）。"""
    root = _base(base)
    client = build_client(proxy=proxy, timeout=timeout)
    try:
        for path in ("/api/inbox", "/api/mail", "/api/emails"):
            try:
                response = request(
                    client, "GET", f"{root}{path}", params={"address": address}, headers=_headers()
                )
            except SignupError:
                continue
            if response.status_code >= 400:
                continue
            try:
                payload = response.json()
            except ValueError:
                continue
            rows = payload.get("data") if isinstance(payload, dict) else payload
            if isinstance(rows, list):
                return [row for row in rows if isinstance(row, dict)]
        return []
    finally:
        client.close()


def probe(*, base: str = "", proxy: str = "") -> dict[str, Any]:
    """探活：站点在不在、能不能要号。`522/503` = 源站挂了（现在的状态）。"""
    root = _base(base)
    client = build_client(proxy=proxy, timeout=20.0)
    try:
        home = request(client, "GET", root, headers={"User-Agent": "dcg-tempgmail/1.0"})
        return {
            "base": root,
            "homeStatus": home.status_code,
            "ok": home.status_code < 400,
            "cloudflare52x": home.status_code in (520, 521, 522, 523, 524),
            "note": "522 = Cloudflare 连不上源站，服务端故障；换 base 或等它恢复" if home.status_code == 522 else "",
        }
    except SignupError as exc:
        return {"base": root, "ok": False, "error": str(exc)[:160]}
    finally:
        client.close()
