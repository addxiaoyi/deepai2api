"""Mailbox providers for the OpenAI-compatible line workers.

The dashboard sends a verification / welcome mail; a catch-all domain over IMAP is
the only shape that survives a batch. Order of preference: imap → fixed → mailtm.
"""

from __future__ import annotations

import email
import imaplib
import os
import random
import re
import string
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from .errors import LineError, Transport
from .net import build_client, request

TEMPMAIL_API = "https://api.tempmail.lol/v2"
MAILTM_API = "https://api.mail.tm"

_create_lock = threading.Lock()
_last_create = 0.0
CREATE_INTERVAL = 1.5

VERIFY_HINTS = ("verif", "confirm", "activat", "proxyscrape", "welcome")


def _pace() -> None:
    global _last_create
    with _create_lock:
        wait = CREATE_INTERVAL - (time.time() - _last_create)
        if wait > 0:
            time.sleep(wait)
        _last_create = time.time()


def _post_with_retry(client: Any, url: str, *, json_body: dict, tries: int = 4) -> Any:
    response = None
    for attempt in range(tries):
        _pace()
        response = request(client, "POST", url, json=json_body)
        if response.status_code != 429:
            return response
        time.sleep(2.5 * (attempt + 1))
    return response


@dataclass(slots=True)
class Mailbox:
    address: str
    provider: str
    token: str = ""
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class Message:
    subject: str = ""
    sender: str = ""
    body: str = ""
    html: str = ""
    received: str = ""


class Provider:
    name = "base"
    # 能不能用「站点要求的域名」建邮箱。
    # imap / fixed 是自有域名，能用；mail.tm / tempmail 只有自家域名，
    # 传别人的域名过去会被拒（mail.tm 直接 422）。
    supports_custom_domain = True

    def allocate(self, local_part: str = "", domain: str = "") -> Mailbox:  # pragma: no cover
        raise NotImplementedError

    def messages(self, box: Mailbox) -> list[Message]:  # pragma: no cover
        raise NotImplementedError

    def close(self) -> None:
        return None

    def domains(self) -> list[str]:
        return []

    def wait_for_link(
        self,
        box: Mailbox,
        *,
        timeout: float = 180.0,
        pattern: str = r"https?://[^\s\"'<>]+",
        must_contain: tuple[str, ...] = (),
        poll: float = 5.0,
    ) -> str:
        deadline = time.time() + timeout
        seen: set[str] = set()
        while time.time() < deadline:
            for message in self.messages(box):
                blob = f"{message.subject}\n{message.body}\n{message.html}".replace("&amp;", "&")
                for link in re.findall(pattern, blob):
                    if link in seen:
                        continue
                    seen.add(link)
                    lowered = link.lower()
                    if must_contain and any(k in lowered for k in must_contain):
                        return link
                    if any(hint in f"{message.subject} {lowered}".lower() for hint in VERIFY_HINTS):
                        return link
            time.sleep(poll)
        return ""

    def wait_for_code(
        self,
        box: Mailbox,
        *,
        timeout: float = 180.0,
        digits: int = 6,
        poll: float = 5.0,
    ) -> str:
        """Some flows mail a numeric code instead of a link."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            for message in self.messages(box):
                blob = f"{message.subject}\n{message.body}\n{message.html}"
                match = re.search(rf"\b(\d{{{digits}}})\b", blob)
                if match:
                    return match.group(1)
            time.sleep(poll)
        return ""


class MailTm(Provider):
    name = "mailtm"
    supports_custom_domain = False

    def __init__(self, *, domain: str = "", proxy: str = "", timeout: float = 30.0) -> None:
        self.domain = domain
        self.client = build_client(proxy=proxy, timeout=timeout)

    def _domain(self) -> str:
        if self.domain:
            return self.domain
        response = request(self.client, "GET", f"{MAILTM_API}/domains", params={"page": 1})
        if response.status_code >= 400:
            raise LineError(f"mail.tm domain list failed (HTTP {response.status_code})")
        members = (response.json() or {}).get("hydra:member") or []
        active = [m for m in members if m.get("isActive")]
        if not active:
            raise LineError("mail.tm has no active domain right now")
        return str(active[0]["domain"])

    def allocate(self, local_part: str = "", domain: str = "") -> Mailbox:
        domain = domain or self._domain()
        # mail.tm 对用户名卡得紧：只认 a-z0-9，且长名字容易被判 "not valid"。
        # persona 生成的是 yukikeller89 这种 12 位名字，实测会被拒；
        # 统一裁到 10 位并去掉所有非字母数字，短了就补随机。
        local = re.sub(r"[^a-z0-9]", "", (local_part or "").lower())[:10]
        if len(local) < 4:
            local = "u" + "".join(random.choices(string.ascii_lowercase + string.digits, k=9))
        address = f"{local}@{domain}"
        password = "M" + "".join(random.choices(string.ascii_letters + string.digits, k=14)) + "!7"
        created = _post_with_retry(
            self.client, f"{MAILTM_API}/accounts", json_body={"address": address, "password": password}
        )
        if created.status_code not in (200, 201):
            raise LineError(
                f"mail.tm refused the box (HTTP {created.status_code})", detail=created.text[:200]
            )
        token = request(self.client, "POST", f"{MAILTM_API}/token", json={"address": address, "password": password})
        if token.status_code >= 400:
            # 把响应体带上：401 可能是密码不对，也可能是同 IP 建号太多被限，
            # 不带 body 的话两种原因长得一模一样，排障全靠猜。
            raise LineError(
                f"mail.tm token failed (HTTP {token.status_code})", detail=token.text[:200]
            )
        return Mailbox(address=address, provider=self.name, token=str(token.json().get("token", "")),
                       meta={"password": password})

    def messages(self, box: Mailbox) -> list[Message]:
        headers = {"Authorization": f"Bearer {box.token}"}
        listing = request(self.client, "GET", f"{MAILTM_API}/messages", headers=headers)
        if listing.status_code >= 400:
            return []
        out: list[Message] = []
        for item in listing.json() or []:
            detail = request(self.client, "GET", f"{MAILTM_API}/messages/{item['id']}", headers=headers)
            body = ""
            html = ""
            if detail.status_code < 400:
                payload = detail.json() or {}
                html = "\n".join(payload.get("html") or [])
                body = "\n".join(payload.get("text") or [])
            out.append(
                Message(
                    subject=str(item.get("subject", "")),
                    sender=str((item.get("from") or {}).get("address", "")),
                    body=body,
                    html=html,
                    received=str(item.get("createdAt", "")),
                )
            )
        return out

    def close(self) -> None:
        self.client.close()

    def domains(self) -> list[str]:
        return [self.domain] if self.domain else []


class ImapCatchAll(Provider):
    name = "imap"

    def __init__(
        self,
        *,
        host: str,
        user: str,
        password: str,
        domain: str,
        prefix: str = "",
        port: int = 993,
        timeout: float = 30.0,
    ) -> None:
        if not (host and user and password and domain):
            raise LineError("imap provider needs host, user, password and domain")
        self.host = host
        self.user = user
        self.password = password
        self.domain = domain
        self.prefix = prefix
        self.port = port

    def allocate(self, local_part: str = "", domain: str = "") -> Mailbox:
        tag = re.sub(r"[^a-z0-9._-]", "", (local_part or "").lower()) or "".join(
            random.choices(string.ascii_lowercase + string.digits, k=10)
        )
        return Mailbox(address=f"{self.prefix}{tag}@{domain or self.domain}", provider=self.name, token=tag)

    def messages(self, box: Mailbox) -> list[Message]:
        out: list[Message] = []
        handle: imaplib.IMAP4_SSL | None = None
        try:
            handle = imaplib.IMAP4_SSL(self.host, self.port)
            handle.login(self.user, self.password)
            handle.select("INBOX")
            query = f'(TO "{box.address}")'
            status, data = handle.search(None, "UNSEEN", query)
            if status != "OK":
                status, data = handle.search(None, query)
            ids = (data[0] or b"").split()
            for msg_id in ids[-10:]:
                status, payload = handle.fetch(msg_id, "(RFC822)")
                if status != "OK" or not payload or not isinstance(payload[0], tuple):
                    continue
                parsed = email.message_from_bytes(payload[0][1])
                body = ""
                html = ""
                if parsed.is_multipart():
                    for part in parsed.walk():
                        ctype = part.get_content_type()
                        try:
                            chunk = part.get_payload(decode=True) or b""
                        except Exception:  # noqa: BLE001
                            continue
                        text = chunk.decode(part.get_content_charset() or "utf-8", "replace")
                        if ctype == "text/html":
                            html += text
                        elif ctype == "text/plain":
                            body += text
                else:
                    chunk = parsed.get_payload(decode=True) or b""
                    body = chunk.decode(parsed.get_content_charset() or "utf-8", "replace")
                out.append(
                    Message(
                        subject=str(parsed.get("subject", "")),
                        sender=str(parsed.get("from", "")),
                        body=body,
                        html=html,
                        received=str(parsed.get("date", "")),
                    )
                )
        except (imaplib.IMAP4.error, OSError, Transport) as exc:
            raise Transport(f"imap poll failed: {exc}") from exc
        finally:
            if handle is not None:
                try:
                    handle.close()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    handle.logout()
                except Exception:  # noqa: BLE001
                    pass
        return out

    def domains(self) -> list[str]:
        return [self.domain] if self.domain else []


class FixedAddress(Provider):
    name = "fixed"

    def __init__(self, *, address: str, messages: list[Message] | None = None, proxy: str = "", timeout: float = 30.0) -> None:
        if "@" not in address:
            raise LineError("fixed provider needs a full address (user@domain)")
        self.address = address
        self.client = build_client(proxy=proxy, timeout=timeout) if proxy else None
        self._messages = list(messages or [])

    def allocate(self, local_part: str = "", domain: str = "") -> Mailbox:
        user, host = self.address.split("@", 1)
        tag = re.sub(r"[^a-z0-9._-]", "", (local_part or "").lower()) or "".join(
            random.choices(string.ascii_lowercase + string.digits, k=8)
        )
        base = user.split("+", 1)[0]
        return Mailbox(address=f"{base}+{tag}@{host}", provider=self.name, token=tag)

    def feed(self, messages: list[Message]) -> None:
        self._messages = list(messages)

    def messages(self, box: Mailbox) -> list[Message]:
        return list(self._messages)

    def close(self) -> None:
        if self.client is not None:
            self.client.close()

    def domains(self) -> list[str]:
        return [self.address.split("@", 1)[1]]


class TempmailLol(Provider):
    name = "tempmail_lol"
    supports_custom_domain = False

    def __init__(self, *, domain: str = "", proxy: str = "", timeout: float = 30.0) -> None:
        self.domain = domain
        self.client = build_client(proxy=proxy, timeout=timeout)

    def allocate(self, local_part: str = "", domain: str = "") -> Mailbox:
        payload: dict[str, str] = {}
        chosen = (domain or self.domain).strip()
        if chosen:
            payload["domain"] = chosen
        response = _post_with_retry(self.client, f"{TEMPMAIL_API}/inbox/create", json_body=payload)
        if response.status_code >= 400:
            raise LineError(f"tempmail.lol refused a box (HTTP {response.status_code})")
        data = response.json()
        address = str(data.get("address", ""))
        if "@" not in address:
            raise LineError("tempmail.lol returned no usable address")
        return Mailbox(address=address, provider=self.name, token=str(data.get("token", "")))

    def messages(self, box: Mailbox) -> list[Message]:
        if not box.token:
            return []
        response = request(self.client, "GET", f"{TEMPMAIL_API}/inbox", params={"token": box.token})
        if response.status_code >= 400:
            return []
        return [
            Message(
                subject=str(item.get("subject", "")),
                sender=str(item.get("from", "")),
                body=str(item.get("body", "")),
                html=str(item.get("html", "")),
                received=str(item.get("date", "")),
            )
            for item in (response.json() or {}).get("emails") or []
        ]

    def close(self) -> None:
        self.client.close()

    def domains(self) -> list[str]:
        return [self.domain] if self.domain else []


class PooledMail(Provider):
    """走本项目的邮箱池（DuckMail 等），不依赖外部临时邮箱。

    直接用 MailPool + 单个 DuckMail provider，**不走** mailhub.providers.build()
    的池模式 —— 那条路会按并发数预租一批号（实测一次租走 9 个），
    对「一次只注册一个」的 CLI 是纯浪费，而且失败时全变 leased。
    """

    name = "pool"
    supports_custom_domain = False

    def __init__(self, *, db: str = "", provider: str = "duckmail", timeout: float = 600.0) -> None:
        import sys as _sys
        from pathlib import Path as _Path

        tools_root = _Path(__file__).resolve().parents[2]
        for entry in (tools_root / "mailhub",):
            if str(entry) not in _sys.path:
                _sys.path.insert(0, str(entry))
        from mailhub.pool import MailPool  # noqa: PLC0415
        from mailhub.providers import build  # noqa: PLC0415

        self._pool = MailPool(db or "data/mail-pool.db")
        self._inner = build({"provider": provider})
        self._owner = f"linekit-{os.getpid()}"
        self._account = None
        self._codes: dict[str, str] = {}
        self.timeout = timeout

    def allocate(self, local_part: str = "", domain: str = "") -> Mailbox:
        account = self._pool.acquire(self._owner)
        if account is None:
            raise LineError("邮箱池里没有可用账号（补货或等租约过期）", kind="pool_empty")
        self._account = account
        return Mailbox(address=account.address, provider=self.name, token="", meta={"id": str(account.id)})

    def messages(self, box: Mailbox) -> list[Message]:
        code = self._codes.get(box.address, "")
        if not code:
            try:
                code = self._inner.wait_code(box.address, timeout=5.0)
            except Exception:  # noqa: BLE001 - 没邮件是常态
                code = ""
            if code:
                self._codes[box.address] = code
        return [Message(subject="verification code", body=code)] if code else []

    def close(self) -> None:
        account = self._account
        self._account = None
        if account is None:
            return
        try:
            # 一封码都没取到 → 号根本没被用上，中立归还，别记失败
            if self._codes:
                self._pool.release(account.id, ok=False)
            else:
                self._pool.requeue(account.id)
        except Exception:  # noqa: BLE001
            pass


def build_provider(mail_cfg: Any, *, proxy: str = "") -> Provider:
    name = (getattr(mail_cfg, "provider", "") or "imap").strip().lower()
    if name == "imap":
        return ImapCatchAll(
            host=mail_cfg.imap_host,
            user=mail_cfg.imap_user,
            password=mail_cfg.imap_password,
            domain=mail_cfg.domain,
            prefix=mail_cfg.prefix,
            port=mail_cfg.imap_port,
        )
    if name == "mailtm":
        return MailTm(domain=mail_cfg.domain, proxy=proxy)
    if name in ("pool", "duckmail"):
        return PooledMail(
            db=os.environ.get("MAILHUB_POOL_DB", "data/mail-pool.db"),
            provider="duckmail",
        )
    if name == "fixed":
        return FixedAddress(address=mail_cfg.address, proxy=proxy)
    if name == "tempmail_lol":
        return TempmailLol(domain=mail_cfg.domain, proxy=proxy)
    raise LineError(f"unknown mail provider: {name}")
