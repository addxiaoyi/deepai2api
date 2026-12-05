"""统一邮箱层：一个接口，多种来源。

上游三个仓库（outlook-auto-register / grok-register / turb-gpt）各自实现了邮箱，
来源高度重合。这里抽成一套：

| provider | 凭据形态 | 取码方式 |
| --- | --- | --- |
| `imap` | host/user/pass | IMAP 轮询（catch-all 最稳） |
| `outlook` | `email----password----clientId----refreshToken`（4 或 6 段） | Graph → Outlook REST → IMAP 三级回退 |
| `cloudflare` | Worker base URL + admin 密码 | `/api/domains` `/admin/new_address` `/api/mails` |
| `duckmail` | base（默认 duckmail.sbs / mail.tm） | `/domains` `/accounts` `/token` `/messages` |
| `manual` | 一个现成邮箱 | 只等用户输入 |

统一接口：

    provider = build({"provider": "imap", "host": ..., ...})
    address  = provider.acquire("prefix")        # 拿一个可收信的地址
    code     = provider.wait_code(address, kind="aws", keywords=["aws"], timeout=300)
    provider.release(address, ok=True)
"""

from __future__ import annotations

import imaplib
import json
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

import httpx

from .parse import Message, best_code, decode_message, extract_link, looks_like, mask

# Microsoft 公共客户端（Thunderbird）——续 token 用
MS_CLIENT_ID = "9e5f94bc-e8a4-4e73-b8be-63364c29d753"
MS_TOKEN_URL = "https://login.microsoftonline.com/common/oauth2/v2.0/token"
GRAPH_SCOPE = "https://graph.microsoft.com/Mail.ReadWrite https://graph.microsoft.com/Mail.Send https://graph.microsoft.com/User.Read offline_access"
OUTLOOK_REST_SCOPE = "https://outlook.office.com/mail.readwrite https://outlook.office.com/mail.send offline_access"


class MailError(RuntimeError):
    def __init__(self, message: str, *, kind: str = "mail_error", detail: Any = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.detail = detail


@dataclass(slots=True)
class Mailbox:
    address: str
    provider: str = ""
    password: str = ""
    token: str = ""
    extra: dict[str, str] = field(default_factory=dict)

    def public(self) -> dict[str, str]:
        return {"address": self.address, "provider": self.provider}


class MailProvider:
    name = "base"

    def acquire(self, prefix: str = "") -> Mailbox:
        raise NotImplementedError

    def wait_code(
        self,
        mailbox: Mailbox | str,
        *,
        kind: str = "generic",
        keywords: Iterable[str] = (),
        timeout: float = 300.0,
        poll: float = 5.0,
        after: float = 0.0,
    ) -> str:
        raise NotImplementedError

    def wait_link(
        self,
        mailbox: Mailbox | str,
        *,
        keywords: Iterable[str] = (),
        timeout: float = 300.0,
        poll: float = 5.0,
        prefer: Iterable[str] = (),
    ) -> str:
        raise NotImplementedError

    def release(self, mailbox: Mailbox | str, *, ok: bool = True) -> None:
        return None

    def close(self) -> None:
        return None

    def status(self) -> dict[str, Any]:
        return {"provider": self.name}


# ------------------------------------------------------------------ manual


class ManualProvider(MailProvider):
    name = "manual"

    def __init__(self, address: str = "", code: str = "") -> None:
        self.address = address.strip()
        self.code = code.strip()

    def acquire(self, prefix: str = "") -> Mailbox:
        if not self.address:
            raise MailError("manual 模式要指定地址", kind="mail_no_address")
        return Mailbox(address=self.address, provider=self.name)

    def wait_code(self, mailbox, *, kind="generic", keywords=(), timeout=300.0, poll=5.0, after=0.0) -> str:
        if self.code:
            return self.code
        raise MailError("manual 模式要外部提供验证码", kind="mail_no_code")


# -------------------------------------------------------------------- imap


class ImapProvider(MailProvider):
    name = "imap"

    def __init__(
        self,
        *,
        host: str,
        user: str,
        password: str,
        port: int = 993,
        mailbox: str = "INBOX",
        domain: str = "",
        catch_all: bool = True,
        since_seconds: float = 900.0,
    ) -> None:
        self.host = host
        self.user = user
        self.password = password
        self.port = port
        self.mailbox = mailbox
        self.domain = domain or (user.split("@")[-1] if "@" in user else "")
        self.catch_all = catch_all
        self.since_seconds = since_seconds

    def _connect(self) -> imaplib.IMAP4_SSL:
        client = imaplib.IMAP4_SSL(self.host, self.port, timeout=30)
        client.login(self.user, self.password)
        client.select(self.mailbox)
        return client

    def acquire(self, prefix: str = "") -> Mailbox:
        if not self.domain:
            raise MailError("imap 需要域名才能分配 catch-all 地址", kind="mail_no_domain")
        local = prefix.strip() or f"m{uuid.uuid4().hex[:10]}"
        return Mailbox(address=f"{local}@{self.domain}", provider=self.name, password=self.password)

    def _fetch(self, client: imaplib.IMAP4_SSL, *, limit: int = 12) -> list[Message]:
        since = time.strftime("%d-%b-%Y", time.localtime(time.time() - self.since_seconds))
        status, data = client.search(None, f'(SINCE "{since}")')
        if status != "OK":
            return []
        ids = (data[0] or b"").split()
        rows: list[Message] = []
        for message_id in reversed(ids[-limit:]):
            status, payload = client.fetch(message_id, "(RFC822)")
            if status != "OK" or not payload:
                continue
            raw = payload[0][1] if isinstance(payload[0], tuple) else b""
            if raw:
                rows.append(decode_message(raw))
        return rows

    def wait_code(self, mailbox, *, kind="generic", keywords=(), timeout=300.0, poll=5.0, after=0.0) -> str:
        deadline = time.time() + timeout
        last_error = ""
        while time.time() < deadline:
            client = None
            try:
                client = self._connect()
                for message in self._fetch(client):
                    if keywords and not looks_like(f"{message.subject} {message.sender} {message.body}", keywords):
                        continue
                    code = best_code(message, kind=kind, keywords=keywords)
                    if code:
                        return code
            except Exception as exc:  # noqa: BLE001
                last_error = str(exc)[:120]
            finally:
                if client is not None:
                    try:
                        client.close()
                        client.logout()
                    except Exception:  # noqa: BLE001
                        pass
            time.sleep(poll)
        raise MailError(f"IMAP 等码超时：{last_error}", kind="mail_timeout")

    def wait_link(self, mailbox, *, keywords=(), timeout=300.0, poll=5.0, prefer=()) -> str:
        deadline = time.time() + timeout
        while time.time() < deadline:
            client = None
            try:
                client = self._connect()
                for message in self._fetch(client):
                    link = extract_link(message.body, prefer=prefer)
                    if link:
                        return link
            except Exception:  # noqa: BLE001
                pass
            finally:
                if client is not None:
                    try:
                        client.close()
                        client.logout()
                    except Exception:  # noqa: BLE001
                        pass
            time.sleep(poll)
        raise MailError("IMAP 等链接超时", kind="mail_timeout")


# ----------------------------------------------------------------- outlook


def parse_outlook_line(line: str) -> dict[str, str]:
    """`email----password----clientId----refreshToken[----recovery]` → dict。"""
    parts = [p.strip() for p in re.split(r"-{2,}", str(line or "").strip()) if p.strip()]
    if len(parts) < 2:
        raise MailError(f"Outlook 账号格式不对：{mask(line)}", kind="mail_bad_account")
    return {
        "email": parts[0],
        "password": parts[1] if len(parts) > 1 else "",
        "client_id": parts[2] if len(parts) > 2 else MS_CLIENT_ID,
        "refresh_token": parts[3] if len(parts) > 3 else "",
        "recovery": parts[4] if len(parts) > 4 else "",
    }


class OutlookProvider(MailProvider):
    """Graph 优先，失败退 Outlook REST，再退 IMAP（新号 IMAP 常关）。"""

    name = "outlook"

    def __init__(
        self,
        accounts: Iterable[str] | Iterable[dict[str, str]],
        *,
        proxy: str = "",
        timeout: float = 40.0,
        transport: Any = None,
        imap_host: str = "outlook.office365.com",
    ) -> None:
        self.accounts: list[dict[str, str]] = []
        for row in accounts or []:
            self.accounts.append(parse_outlook_line(row) if isinstance(row, str) else dict(row))
        if not self.accounts:
            raise MailError("Outlook 池为空", kind="mail_empty_pool")
        self.imap_host = imap_host
        kwargs: dict[str, Any] = {"timeout": timeout, "trust_env": False}
        if proxy:
            kwargs["proxy"] = proxy
        if transport is not None:
            kwargs["transport"] = transport
        self.client = httpx.Client(**kwargs)
        self._cursor = 0
        self._tokens: dict[str, str] = {}

    def close(self) -> None:
        self.client.close()

    def acquire(self, prefix: str = "") -> Mailbox:
        if self._cursor >= len(self.accounts):
            raise MailError("Outlook 池已用尽", kind="mail_exhausted")
        account = self.accounts[self._cursor]
        self._cursor += 1
        return Mailbox(
            address=account["email"],
            provider=self.name,
            password=account.get("password", ""),
            token=account.get("refresh_token", ""),
            extra={"client_id": account.get("client_id", MS_CLIENT_ID)},
        )

    def refresh(self, refresh_token: str, *, client_id: str = MS_CLIENT_ID, scope: str = GRAPH_SCOPE) -> str:
        """refresh_token → access_token。"""
        cache_key = f"{client_id}:{refresh_token[:16]}"
        if cache_key in self._tokens:
            return self._tokens[cache_key]
        response = self.client.post(
            MS_TOKEN_URL,
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": client_id,
                "scope": scope,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        if response.status_code >= 400:
            raise MailError(
                f"刷新 Microsoft token 失败（HTTP {response.status_code}）",
                kind="mail_token_failed",
                detail=(response.text or "")[:200],
            )
        payload = response.json()
        token = str(payload.get("access_token") or "")
        if not token:
            raise MailError("刷新没有返回 access_token", kind="mail_token_failed", detail=payload)
        self._tokens[cache_key] = token
        return token

    def _graph_messages(self, token: str, *, top: int = 10) -> list[Message]:
        response = self.client.get(
            "https://graph.microsoft.com/v1.0/me/messages",
            params={"$top": top, "$select": "subject,from,receivedDateTime,body", "$orderby": "receivedDateTime desc"},
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        )
        if response.status_code >= 400:
            raise MailError(f"Graph 读信失败（HTTP {response.status_code}）", kind="mail_graph_failed", detail=response.text[:200])
        payload = response.json()
        rows: list[Message] = []
        for item in payload.get("value") or []:
            body = item.get("body") or {}
            content = str(body.get("content") or "")
            content_type = str(body.get("contentType") or "text").lower()
            rows.append(
                Message(
                    subject=str(item.get("subject") or ""),
                    sender=str((item.get("from") or {}).get("emailAddress", {}).get("address", "")),
                    date=str(item.get("receivedDateTime") or ""),
                    text=content if content_type == "text" else "",
                    html=content if content_type == "html" else "",
                )
            )
        return rows

    def _rest_messages(self, token: str, *, top: int = 10) -> list[Message]:
        response = self.client.get(
            "https://outlook.office.com/api/v2.0/me/messages",
            params={"$top": top, "$select": "Subject,From,ReceivedDateTime,Body"},
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        )
        if response.status_code >= 400:
            raise MailError(f"Outlook REST 读信失败（HTTP {response.status_code}）", kind="mail_rest_failed")
        payload = response.json()
        rows: list[Message] = []
        for item in payload.get("value") or []:
            body = item.get("Body") or {}
            content = str(body.get("Content") or "")
            content_type = str(body.get("ContentType") or "text").lower()
            rows.append(
                Message(
                    subject=str(item.get("Subject") or ""),
                    sender=str((item.get("From") or {}).get("EmailAddress", {}).get("Address", "")),
                    date=str(item.get("ReceivedDateTime") or ""),
                    text=content if content_type == "text" else "",
                    html=content if content_type == "html" else "",
                )
            )
        return rows

    def wait_code(self, mailbox, *, kind="generic", keywords=(), timeout=300.0, poll=6.0, after=0.0) -> str:
        box = mailbox if isinstance(mailbox, Mailbox) else Mailbox(address=str(mailbox), provider=self.name)
        if not box.token:
            raise MailError("Outlook 会话缺 refresh_token", kind="mail_bad_account")
        client_id = box.extra.get("client_id", MS_CLIENT_ID)
        deadline = time.time() + timeout
        last_error = ""
        while time.time() < deadline:
            try:
                token = self.refresh(box.token, client_id=client_id)
                messages = self._graph_messages(token)
            except MailError as exc:
                last_error = str(exc)[:120]
                try:
                    token = self.refresh(box.token, client_id=client_id, scope=OUTLOOK_REST_SCOPE)
                    messages = self._rest_messages(token)
                except MailError as exc2:
                    last_error = str(exc2)[:120]
                    messages = self._imap_messages(box)
            for message in messages:
                if keywords and not looks_like(f"{message.subject} {message.sender} {message.body}", keywords):
                    continue
                code = best_code(message, kind=kind, keywords=keywords)
                if code:
                    return code
            time.sleep(poll)
        raise MailError(f"Outlook 等码超时：{last_error}", kind="mail_timeout")

    def _imap_messages(self, box: Mailbox) -> list[Message]:
        provider = ImapProvider(host=self.imap_host, user=box.address, password=box.password or box.token)
        client = None
        try:
            client = provider._connect()
            return provider._fetch(client)
        except Exception:  # noqa: BLE001
            return []
        finally:
            if client is not None:
                try:
                    client.close()
                    client.logout()
                except Exception:  # noqa: BLE001
                    pass

    def wait_link(self, mailbox, *, keywords=(), timeout=300.0, poll=6.0, prefer=()) -> str:
        raise MailError("OutlookProvider 未实现 wait_link", kind="mail_unsupported")


# -------------------------------------------------------------- cloudflare


class CloudflareProvider(MailProvider):
    """cloudflare_temp_email 类 Worker：`/api/domains` `/admin/new_address` `/api/mails`。"""

    name = "cloudflare"

    def __init__(
        self,
        base: str,
        *,
        admin_auth: str = "",
        domain: str = "",
        timeout: float = 40.0,
        transport: Any = None,
    ) -> None:
        self.base = base.rstrip("/")
        self.admin_auth = admin_auth
        self.domain = domain
        self.client = httpx.Client(
            timeout=timeout,
            trust_env=False,
            headers={"Accept": "application/json", **({"x-admin-auth": admin_auth} if admin_auth else {})},
            **({"transport": transport} if transport is not None else {}),
        )

    def close(self) -> None:
        self.client.close()

    def _domain(self) -> str:
        if self.domain:
            return self.domain
        response = self.client.get(f"{self.base}/api/domains")
        if response.status_code >= 400:
            raise MailError("取域名失败", kind="mail_domain_failed", detail=response.text[:160])
        payload = response.json()
        rows = payload.get("results") if isinstance(payload, dict) else payload
        if isinstance(rows, list) and rows:
            first = rows[0]
            return str(first.get("domain") if isinstance(first, dict) else first)
        raise MailError("Worker 没有可用域名", kind="mail_domain_failed")

    def acquire(self, prefix: str = "") -> Mailbox:
        domain = self._domain()
        local = prefix.strip() or f"m{uuid.uuid4().hex[:10]}"
        address = f"{local}@{domain}"
        response = self.client.post(
            f"{self.base}/admin/new_address",
            json={"enablePrefix": True, "name": local, "domain": domain},
        )
        if response.status_code >= 400:
            raise MailError("创建地址失败", kind="mail_create_failed", detail=response.text[:160])
        payload = response.json() if response.content else {}
        token = str(payload.get("jwt") or payload.get("token") or "")
        return Mailbox(address=str(payload.get("address") or address), provider=self.name, token=token)

    def wait_code(self, mailbox, *, kind="generic", keywords=(), timeout=300.0, poll=5.0, after=0.0) -> str:
        box = mailbox if isinstance(mailbox, Mailbox) else Mailbox(address=str(mailbox), provider=self.name)
        deadline = time.time() + timeout
        while time.time() < deadline:
            headers = {"Authorization": f"Bearer {box.token}"} if box.token else {}
            response = self.client.get(f"{self.base}/api/mails", params={"limit": 10, "offset": 0}, headers=headers)
            if response.status_code < 400 and response.content:
                payload = response.json()
                rows = payload.get("results") if isinstance(payload, dict) else payload
                for item in rows or []:
                    if not isinstance(item, dict):
                        continue
                    raw = str(item.get("raw") or "")
                    message = decode_message(raw) if raw else Message(
                        subject=str(item.get("subject") or ""), text=str(item.get("text") or "")
                    )
                    if keywords and not looks_like(f"{message.subject} {message.sender} {message.body}", keywords):
                        continue
                    code = best_code(message, kind=kind, keywords=keywords)
                    if code:
                        return code
            time.sleep(poll)
        raise MailError("Cloudflare 邮箱等码超时", kind="mail_timeout")

    def wait_link(self, mailbox, *, keywords=(), timeout=300.0, poll=5.0, prefer=()) -> str:
        raise MailError("CloudflareProvider 未实现 wait_link", kind="mail_unsupported")


# ---------------------------------------------------------------- duckmail


class DuckMailProvider(MailProvider):
    """DuckMail / mail.tm：`/domains` → `/accounts` → `/token` → `/messages`。"""

    name = "duckmail"

    def __init__(self, base: str = "https://api.duckmail.sbs", *, api_key: str = "", timeout: float = 40.0, transport: Any = None) -> None:
        self.base = base.rstrip("/")
        self.api_key = api_key
        self.client = httpx.Client(
            timeout=timeout,
            trust_env=False,
            headers={"Accept": "application/json", **({"Authorization": f"Bearer {api_key}"} if api_key else {})},
            **({"transport": transport} if transport is not None else {}),
        )

    def close(self) -> None:
        self.client.close()

    def _domain(self) -> str:
        response = self.client.get(f"{self.base}/domains")
        if response.status_code >= 400:
            raise MailError("取域名失败", kind="mail_domain_failed", detail=response.text[:160])
        payload = response.json()
        rows = payload.get("hydra:member") if isinstance(payload, dict) else None
        if rows is None and isinstance(payload, dict):
            rows = payload.get("data") or payload.get("domains")
        if isinstance(rows, list) and rows:
            first = rows[0]
            return str(first.get("domain") if isinstance(first, dict) else first)
        raise MailError("没有可用域名", kind="mail_domain_failed")

    def acquire(self, prefix: str = "") -> Mailbox:
        domain = self._domain()
        attempts = [prefix.strip() or f"m{uuid.uuid4().hex[:10]}"]
        attempts.append(f"m{uuid.uuid4().hex[:12]}")  # 撞名/被拒时换随机名重试
        created = None
        address = ""
        password = ""
        for local in attempts:
            address = f"{local}@{domain}"
            password = uuid.uuid4().hex
            created = self.client.post(f"{self.base}/accounts", json={"address": address, "password": password})
            if created.status_code < 400:
                break
        assert created is not None
        if created.status_code >= 400:
            raise MailError("创建邮箱失败", kind="mail_create_failed", detail=created.text[:160])
        token_response = self.client.post(f"{self.base}/token", json={"address": address, "password": password})
        token = ""
        if token_response.status_code < 400 and token_response.content:
            payload = token_response.json()
            token = str(payload.get("token") or payload.get("access_token") or "")
        return Mailbox(address=address, provider=self.name, password=password, token=token)

    def wait_code(self, mailbox, *, kind="generic", keywords=(), timeout=300.0, poll=5.0, after=0.0) -> str:
        box = mailbox if isinstance(mailbox, Mailbox) else Mailbox(address=str(mailbox), provider=self.name)
        deadline = time.time() + timeout
        while time.time() < deadline:
            headers = {"Authorization": f"Bearer {box.token}"} if box.token else {}
            listing = self.client.get(f"{self.base}/messages", headers=headers)
            if listing.status_code < 400 and listing.content:
                payload = listing.json()
                rows = payload.get("hydra:member") if isinstance(payload, dict) else None
                if rows is None and isinstance(payload, dict):
                    rows = payload.get("data") or []
                for item in rows or []:
                    if not isinstance(item, dict):
                        continue
                    detail = self.client.get(f"{self.base}/messages/{item.get('id')}", headers=headers)
                    message = Message(
                        subject=str(item.get("subject") or ""),
                        text=(detail.json().get("text") if detail.status_code < 400 and detail.content else "") or "",
                        html=(detail.json().get("html") if detail.status_code < 400 and detail.content else "") or "",
                    )
                    if keywords and not looks_like(f"{message.subject} {message.sender} {message.body}", keywords):
                        continue
                    code = best_code(message, kind=kind, keywords=keywords)
                    if code:
                        return code
            time.sleep(poll)
        raise MailError("DuckMail 等码超时", kind="mail_timeout")

    def wait_link(self, mailbox, *, keywords=(), timeout=300.0, poll=5.0, prefer=()) -> str:
        raise MailError("DuckMailProvider 未实现 wait_link", kind="mail_unsupported")


# ------------------------------------------------------------------ build


def build(config: dict[str, Any] | None = None, *, transport: Any = None) -> MailProvider:
    """按配置造 provider。配置缺省时读环境变量。

    如果配置里带 ``pool``（或环境变量 ``MAILHUB_POOL_DB``），先包一层
    :class:`PooledProvider`：每次 acquire 从邮箱池领一个号，用完按结果释放。
    池为空就抛 POOL_EMPTY —— 比悄悄退回单邮箱、然后被平台判撞号要好。
    """
    cfg = dict(config or {})

    pool_cfg = cfg.get("pool")
    pool_db = ""
    if isinstance(pool_cfg, dict):
        pool_db = str(pool_cfg.get("db") or "").strip()
    elif isinstance(pool_cfg, str):
        pool_db = pool_cfg.strip()
    pool_db = pool_db or str(os.environ.get("MAILHUB_POOL_DB", "")).strip()

    if pool_db:
        from .pool import MailPool
        from .pooled import PooledProvider

        inner_name = (
            (pool_cfg.get("provider") if isinstance(pool_cfg, dict) else "")
            or cfg.get("provider")
            or os.environ.get("MAIL_PROVIDER")
            or "imap"
        )
        inner_name = str(inner_name).strip().lower()
        lease_owner = (
            (pool_cfg.get("owner") if isinstance(pool_cfg, dict) else "")
            or os.environ.get("MAILHUB_LEASE_OWNER", "")
            or f"pid-{os.getpid()}"
        )

        def factory(address: str, _name: str = inner_name) -> MailProvider:
            inner_cfg = {k: v for k, v in cfg.items() if k != "pool"}
            inner_cfg["provider"] = _name
            inner_cfg["address"] = address
            inner_cfg.setdefault("user", address)
            return build(inner_cfg, transport=transport)

        pool = MailPool(pool_db)
        return PooledProvider(pool, factory, owner=str(lease_owner))
    provider = str(cfg.get("provider") or os.environ.get("MAIL_PROVIDER") or "manual").strip().lower()

    if provider in ("manual", "none", ""):
        return ManualProvider(address=str(cfg.get("address") or ""), code=str(cfg.get("code") or ""))

    if provider in ("gmail", "googlemail"):
        # Gmail 就是 IMAP + 应用专用密码。单独给个名字是因为：
        #   · host/port 固定，用户只需要填邮箱和应用密码
        #   · 必须在 Google 账号里开两步验证后才能生成应用密码
        #   · 普通密码登录会被拒（Less secure apps 已经下线）
        user = str(cfg.get("user") or cfg.get("address") or os.environ.get("GMAIL_USER", "")).strip()
        password = str(
            cfg.get("password") or cfg.get("app_password") or os.environ.get("GMAIL_APP_PASSWORD", "")
        ).strip()
        return ImapProvider(
            host="imap.gmail.com",
            user=user,
            password=password,
            port=993,
            domain="gmail.com" if "@" not in user else user.split("@")[-1],
        )

    if provider == "imap":
        return ImapProvider(
            host=str(cfg.get("host") or os.environ.get("MAIL_IMAP_HOST", "")),
            user=str(cfg.get("user") or os.environ.get("MAIL_IMAP_USER", "")),
            password=str(cfg.get("password") or os.environ.get("MAIL_IMAP_PASS", "")),
            port=int(cfg.get("port") or os.environ.get("MAIL_IMAP_PORT", 993)),
            domain=str(cfg.get("domain") or os.environ.get("MAIL_DOMAIN", "")),
        )

    if provider == "outlook":
        rows = cfg.get("accounts") or []
        if isinstance(rows, str):
            rows = [line for line in rows.splitlines() if line.strip()]
        if not rows:
            path = cfg.get("accounts_file") or os.environ.get("OUTLOOK_ACCOUNTS_FILE", "")
            if path:
                with open(path, encoding="utf-8") as handle:
                    rows = [line.strip() for line in handle if line.strip() and not line.startswith("#")]
        return OutlookProvider(rows, transport=transport)

    if provider == "cloudflare":
        return CloudflareProvider(
            str(cfg.get("base") or os.environ.get("CF_MAIL_BASE", "")),
            admin_auth=str(cfg.get("admin_auth") or os.environ.get("CF_MAIL_ADMIN_AUTH", "")),
            domain=str(cfg.get("domain") or os.environ.get("CF_MAIL_DOMAIN", "")),
            transport=transport,
        )

    if provider == "transfur":
        # 延迟 import：避免 transfur.py 反过来 import 本模块时循环
        from .transfur import TransfurProvider

        domains = cfg.get("domains") or []
        if isinstance(domains, str):
            domains = [d.strip() for d in domains.split(",") if d.strip()]
        return TransfurProvider(
            domains=domains,
            pool_path=str(cfg.get("pool_path") or os.environ.get("TRANSFUR_DOMAIN_POOL", "")),
            inner=cfg.get("inner") or {},
            require_mx=cfg.get("require_mx", True) is not False,
            transport=transport,
        )

    if provider in ("icloud", "icloud-mail"):
        from .providers_extra import IcloudMailProvider
        return IcloudMailProvider(
            base=str(cfg.get("base") or os.environ.get("ICLOUD_BASE", "https://api.icloud.com")),
            pool_key=str(cfg.get("pool_key") or os.environ.get("ICLOUD_POOL_KEY", "")),
            transport=transport,
        )

    if provider in ("mailhub", "mail-hub"):
        from .providers_extra import MailHubProvider
        return MailHubProvider(
            base=str(cfg.get("base") or os.environ.get("MAILHUB_BASE", "http://localhost:3100")),
            api_key=str(cfg.get("api_key") or os.environ.get("MAILHUB_API_KEY", "")),
            transport=transport,
        )

    if provider == "authinbox":
        from .providers_extra import AuthInboxProvider
        return AuthInboxProvider(
            base=str(cfg.get("base") or os.environ.get("AUTHINBOX_BASE", "https://authinbox.workers.dev")),
            api_key=str(cfg.get("api_key") or os.environ.get("AUTHINBOX_API_KEY", "")),
            domain=str(cfg.get("domain") or os.environ.get("AUTHINBOX_DOMAIN", "")),
            transport=transport,
        )

    if provider in ("sv7", "liulian", "sv7-mail"):
        from .sv7 import Sv7Provider
        return Sv7Provider(
            pool_path=str(cfg.get("pool_path") or os.environ.get("SV7_POOL", "data/sv7-pool.json")),
            links_dir=str(cfg.get("links_dir") or os.environ.get("SV7_LINKS_DIR", "data/sv7-links")),
            base=str(cfg.get("base") or os.environ.get("SV7_BASE", "https://sv7.cn")),
            low_water=int(cfg.get("low_water") or os.environ.get("SV7_LOW_WATER", "3")),
            transport=transport,
        )

    if provider in ("duckmail", "mailtm"):
        return DuckMailProvider(
            str(cfg.get("base") or os.environ.get("DUCKMAIL_BASE", "https://api.duckmail.sbs")),
            api_key=str(cfg.get("api_key") or os.environ.get("DUCKMAIL_KEY", "")),
            transport=transport,
        )

    raise MailError(f"未知邮箱 provider：{provider}", kind="mail_unknown_provider")


def probe(provider: MailProvider, *, kind: str = "generic") -> dict[str, Any]:
    """探活：拿地址 → 等码（不等待，只报能力）。"""
    try:
        box = provider.acquire("probe")
        return {"ok": True, **provider.status(), "address": box.address}
    except MailError as exc:
        return {"ok": False, "provider": provider.name, "kind": exc.kind, "error": str(exc)[:160]}


def dump(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2)