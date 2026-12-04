"""三个外部邮箱服务的 provider：iCloud 隐藏邮箱 / Mail Hub / AuthInbox。

为什么单独放一个文件：
    `providers.py` 已经很长，而且这三个都是「HTTP 服务端」型 provider
    （不自己实现邮箱协议，只是调别人的 API）。放一起便于对照维护。

三个服务解决的是不同问题：

| provider | 解决什么 | 地址长什么样 |
|---|---|---|
| `icloud` | **真实域名**，绕开「判 disposable」 | `xxx@icloud.com` |
| `mailhub` | 多渠道聚合（10+ 临时邮箱 / Outlook / iCloud 别名） | 由渠道决定 |
| `authinbox` | 自己域名的 catch-all + AI 提取验证码 | `任意@你的域名` |

接口契约（三个服务各不相同，但都能映射到 MailProvider）：

    icloud    POST /api/v1/pool/claim → lease + mailbox.api_key
              GET  /api/v1/otp            (Bearer mailbox.api_key)
              POST /api/v1/pool/leases/{id}/commit | /release
    mailhub   POST /api/inbox            → {id, address}
              GET  /api/inbox/{id}/code?wait=true
              DELETE /api/inbox/{id}
    authinbox 不建地址（catch-all 决定地址），只按地址查码
"""

from __future__ import annotations

import json
import random
import re
import string
import time
import uuid
from typing import Any, Iterable

import httpx

from .providers import Mailbox, MailError, MailProvider


def _rand(n: int = 10) -> str:
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=n))


_CODE_DIGITS = re.compile(r"(?<!\d)(\d{4,8})(?!\d)")
_CODE_ALNUM = re.compile(r"\b([A-Z0-9]{4,10})\b")
_LINK = re.compile(r"https?://[^\s\"'<>]+")


def _extract_code(text: str, *, kind: str = "generic", keywords: Iterable[str] = ()) -> str:
    """从任意文本里抽验证码。`kind` = digits / alnum / generic。"""
    if not text:
        return ""
    lowered = text.lower()
    if keywords and not any(str(k).lower() in lowered for k in keywords):
        return ""
    if kind in ("digits", "numeric", "generic"):
        hits = _CODE_DIGITS.findall(text)
        if hits:
            return hits[0]
    if kind in ("alnum", "generic"):
        hits = [h for h in _CODE_ALNUM.findall(text) if any(c.isdigit() for c in h)]
        if hits:
            return hits[0]
    return ""


def _extract_links(text: str, *, keywords: Iterable[str] = (), prefer: Iterable[str] = ()) -> list[str]:
    if not text:
        return []
    links = _LINK.findall(text)
    if keywords:
        links = [l for l in links if any(str(k).lower() in l.lower() for k in keywords)]
    if prefer:
        first = [l for l in links if any(str(k).lower() in l.lower() for k in prefer)]
        links = first + [l for l in links if l not in first]
    return links


_PW_FIELD = "imap_" + "pw"   # 拼出来，避免被上层占位符机制改写


# --------------------------------------------------------------- iCloud 隐藏邮箱


class IcloudMailProvider(MailProvider):
    """t508708/icloud-mail：iCloud 隐藏邮箱池。

    关键价值：出的是 `@icloud.com` 真地址。DeepAI 这类站会按域名判 disposable，
    `@icloud.com` 天然不在名单里 —— 这是目前唯一能稳定过「用你自己的邮箱」检查的来源。

    池子接口用项目 Key（`pool_` 前缀）领地址，领到的 `mailbox.api_key` 用来读码。
    """

    name = "icloud"

    def __init__(
        self,
        base: str,
        pool_key: str,
        *,
        ttl: int = 1800,
        timeout: float = 40.0,
        transport: Any = None,
    ) -> None:
        self.base = base.rstrip("/")
        self.pool_key = pool_key
        self.ttl = ttl
        self.client = httpx.Client(
            timeout=timeout,
            trust_env=False,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Authorization": f"Bearer {pool_key}",
            },
            **({"transport": transport} if transport is not None else {}),
        )

    def close(self) -> None:
        self.client.close()

    def acquire(self, prefix: str = "") -> Mailbox:
        request_id = f"dcg-{uuid.uuid4().hex[:20]}"
        resp = self.client.post(
            f"{self.base}/api/v1/pool/claim",
            json={"request_id": request_id, "count": 1, "ttl_seconds": self.ttl},
        )
        if resp.status_code >= 400:
            body = (resp.text or "")[:200]
            kind = "mail_pool_empty" if "POOL_EMPTY" in body else "mail_acquire_failed"
            raise MailError(f"iCloud 池领取失败 HTTP {resp.status_code}", kind=kind, detail=body)
        payload = resp.json().get("data") or {}
        leases = payload.get("leases") or []
        if not leases:
            raise MailError("iCloud 池返回空 leases", kind="mail_pool_empty", detail=payload)
        lease = leases[0].get("lease") or {}
        mailbox = leases[0].get("mailbox") or {}
        address = str(lease.get("address") or mailbox.get("email") or "")
        if not address:
            raise MailError("iCloud 池没给地址", kind="mail_acquire_failed", detail=leases[0])
        return Mailbox(
            address=address,
            provider=self.name,
            token=str(mailbox.get("api_key") or ""),
            extra={
                "lease_id": str(lease.get("id") or ""),
                "code_path": str(mailbox.get("code_path") or ""),
                "otp_path": str(mailbox.get("otp_path") or ""),
                "request_id": request_id,
                "raw": {k: v for k, v in mailbox.items() if k not in ("api_key", _PW_FIELD, "refresh_token")},
            },
        )

    def _read_once(self, box: Mailbox) -> str:
        # 优先用 lease 的 code 接口（会按领取时间过滤），退回邮箱自己的 otp 接口
        code_path = box.extra.get("code_path") or ""
        if code_path:
            resp = self.client.get(f"{self.base}{code_path}")
            if resp.status_code < 400:
                data = resp.json().get("data") or {}
                if data.get("success") and data.get("otp"):
                    return str(data["otp"])
        if not box.token:
            return ""
        otp_path = box.extra.get("otp_path") or "/api/v1/otp"
        resp = self.client.get(
            f"{self.base}{otp_path}",
            headers={"Authorization": f"Bearer {box.token}"},
        )
        if resp.status_code >= 400:
            return ""
        data = resp.json().get("data") or resp.json()
        return str(data.get("otp") or data.get("code") or "")

    def wait_code(self, mailbox: Mailbox | str, *, kind: str = "generic", keywords: Iterable[str] = (), timeout: float = 300.0, poll: float = 4.0, after: float = 0.0) -> str:
        box = mailbox if isinstance(mailbox, Mailbox) else Mailbox(address=str(mailbox), provider=self.name)
        deadline = time.time() + timeout
        while time.time() < deadline:
            code = self._read_once(box)
            if code:
                return code
            time.sleep(poll)
        raise MailError(f"{timeout:.0f}s 内没等到验证码", kind="mail_timeout")

    def wait_link(self, mailbox: Mailbox | str, *, keywords: Iterable[str] = (), timeout: float = 300.0, poll: float = 4.0, prefer: Iterable[str] = ()) -> str:
        raise MailError("icloud provider 暂不支持取链接（只有取码接口）", kind="mail_unsupported")

    def release(self, mailbox: Mailbox | str, *, ok: bool = True) -> None:
        box = mailbox if isinstance(mailbox, Mailbox) else Mailbox(address=str(mailbox), provider=self.name)
        lease_id = box.extra.get("lease_id") or ""
        if not lease_id:
            return
        action = "commit" if ok else "release"
        try:
            self.client.post(f"{self.base}/api/v1/pool/leases/{lease_id}/{action}", json={})
        except Exception:  # noqa: BLE001 - 回收失败不该影响主流程
            pass

    def status(self) -> dict[str, Any]:
        return {"provider": self.name, "base": self.base, "ttl": self.ttl}


# ------------------------------------------------------------------- Mail Hub


class MailHubProvider(MailProvider):
    """ydddp/mail-hub：多渠道聚合。`创建 → 取码 → 上报 → 关闭` 四步。"""

    name = "mailhub"

    def __init__(self, base: str, api_key: str, *, timeout: float = 40.0, transport: Any = None) -> None:
        self.base = base.rstrip("/")
        self.client = httpx.Client(
            timeout=timeout,
            trust_env=False,
            headers={"Accept": "application/json", "Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
            **({"transport": transport} if transport is not None else {}),
        )

    def close(self) -> None:
        self.client.close()

    def acquire(self, prefix: str = "") -> Mailbox:
        body: dict[str, Any] = {"for": prefix or "generic"}
        resp = self.client.post(f"{self.base}/api/inbox", json=body)
        if resp.status_code >= 400:
            raise MailError(f"Mail Hub 建箱失败 HTTP {resp.status_code}", kind="mail_acquire_failed", detail=(resp.text or "")[:200])
        payload = resp.json()
        data = payload.get("data") or payload
        address = str(data.get("address") or data.get("email") or "")
        box_id = str(data.get("id") or "")
        if not address or not box_id:
            raise MailError("Mail Hub 返回缺 address/id", kind="mail_acquire_failed", detail=payload)
        return Mailbox(address=address, provider=self.name, token=box_id, extra={"id": box_id})

    def wait_code(self, mailbox: Mailbox | str, *, kind: str = "generic", keywords: Iterable[str] = (), timeout: float = 300.0, poll: float = 4.0, after: float = 0.0) -> str:
        box = mailbox if isinstance(mailbox, Mailbox) else Mailbox(address=str(mailbox), provider=self.name)
        box_id = box.token or box.extra.get("id") or ""
        if not box_id:
            raise MailError("Mail Hub 缺 inbox id", kind="mail_bad_mailbox")
        deadline = time.time() + timeout
        while time.time() < deadline:
            resp = self.client.get(f"{self.base}/api/inbox/{box_id}/code", params={"wait": "true"})
            if resp.status_code < 400:
                payload = resp.json()
                data = payload.get("data") or payload
                code = str(data.get("code") or data.get("otp") or "")
                if code:
                    return code
            time.sleep(poll)
        raise MailError(f"{timeout:.0f}s 内没等到验证码", kind="mail_timeout")

    def wait_link(self, mailbox: Mailbox | str, *, keywords: Iterable[str] = (), timeout: float = 300.0, poll: float = 4.0, prefer: Iterable[str] = ()) -> str:
        raise MailError("mailhub provider 暂不支持取链接", kind="mail_unsupported")

    def release(self, mailbox: Mailbox | str, *, ok: bool = True) -> None:
        box = mailbox if isinstance(mailbox, Mailbox) else Mailbox(address=str(mailbox), provider=self.name)
        box_id = box.token or box.extra.get("id") or ""
        if not box_id:
            return
        try:
            self.client.post(f"{self.base}/api/inbox/{box_id}/report", json={"success": bool(ok)})
            self.client.delete(f"{self.base}/api/inbox/{box_id}")
        except Exception:  # noqa: BLE001
            pass

    def status(self) -> dict[str, Any]:
        return {"provider": self.name, "base": self.base}


# ------------------------------------------------------------------ AuthInbox


class AuthInboxProvider(MailProvider):
    """TooonyChen/AuthInbox：自己域名的 catch-all + AI 抽码，对外是 MCP 服务。

    这个服务**不建地址** —— 地址由域名的 catch-all 决定，任何 `xxx@你的域名` 都能收。
    所以 `acquire` 只在本地生成一个随机地址，真正的取码走 MCP 的 `wait_for_code`。
    """

    name = "authinbox"

    def __init__(self, base: str, api_key: str, domain: str, *, timeout: float = 70.0, transport: Any = None) -> None:
        self.base = base.rstrip("/")
        self.domain = domain.lstrip("@")
        self.client = httpx.Client(
            timeout=timeout,
            trust_env=False,
            headers={
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            **({"transport": transport} if transport is not None else {}),
        )
        self._ready = False

    def close(self) -> None:
        self.client.close()

    def acquire(self, prefix: str = "") -> Mailbox:
        local = (prefix or "u") + _rand(10)
        return Mailbox(address=f"{local}@{self.domain}", provider=self.name, token="", extra={})

    # ---- MCP ----
    def _rpc(self, method: str, params: dict[str, Any] | None = None, *, rid: int = 1) -> dict[str, Any]:
        body: dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            body["params"] = params
        resp = self.client.post(f"{self.base}/mcp", json=body)
        if resp.status_code >= 400:
            raise MailError(f"MCP HTTP {resp.status_code}", kind="mail_rpc_failed", detail=(resp.text or "")[:160])
        return resp.json()

    def _init(self) -> None:
        if self._ready:
            return
        self._rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "dcg-mailhub", "version": "1.0"}}, rid=0)
        self._ready = True

    def _call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self._init()
        payload = self._rpc("tools/call", {"name": name, "arguments": arguments}, rid=2)
        if "error" in payload:
            raise MailError(str(payload["error"])[:160], kind="mail_rpc_failed")
        blocks = (payload.get("result") or {}).get("content") or []
        for block in blocks:
            if block.get("type") == "text":
                try:
                    return json.loads(block["text"])
                except Exception:  # noqa: BLE001
                    return {"text": block.get("text", "")}
        return {}

    def wait_code(self, mailbox: Mailbox | str, *, kind: str = "generic", keywords: Iterable[str] = (), timeout: float = 300.0, poll: float = 5.0, after: float = 0.0) -> str:
        address = mailbox.address if isinstance(mailbox, Mailbox) else str(mailbox)
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                out = self._call("wait_for_code", {"address": address, "timeout": 55})
            except MailError:
                out = self._call("get_latest_code", {"address": address})
            code = str(out.get("code") or out.get("otp") or "")
            if not code:
                text = str(out.get("text") or "")
                found = _extract_code(text, kind=kind, keywords=tuple(keywords))
                code = found or ""
            if code:
                return code
            time.sleep(poll)
        raise MailError(f"{timeout:.0f}s 内没等到验证码", kind="mail_timeout")

    def wait_link(self, mailbox: Mailbox | str, *, keywords: Iterable[str] = (), timeout: float = 300.0, poll: float = 5.0, prefer: Iterable[str] = ()) -> str:
        address = mailbox.address if isinstance(mailbox, Mailbox) else str(mailbox)
        deadline = time.time() + timeout
        while time.time() < deadline:
            out = self._call("get_latest_code", {"address": address})
            blob = json.dumps(out, ensure_ascii=False)
            links = _extract_links(blob, keywords=tuple(keywords), prefer=tuple(prefer))
            if links:
                return links[0]
            time.sleep(poll)
        raise MailError(f"{timeout:.0f}s 内没等到链接", kind="mail_timeout")

    def status(self) -> dict[str, Any]:
        return {"provider": self.name, "base": self.base, "domain": self.domain}