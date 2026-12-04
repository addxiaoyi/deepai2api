"""Mailbox providers — where a signup address (and its verification mail) comes from.

DeepAI refuses throwaway domains it recognises ("Please use your own email
address."), so the tool treats the address as a rotating resource: allocate,
try, rotate on `EmailRejected`. Providers, cheapest first:

  tempmail_lol : public API, random domain per box, no account needed
  mailtm       : public API, one shared domain, boxes live ~7 days
  imap         : your own catch-all domain (most durable, survives blocklists)
  fixed        : one address you already control, plus-addressed per account
"""

from __future__ import annotations

import email
import imaplib
import random
import re
import string
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from .errors import SignupError, Transport
from .net import build_client, request

TEMPMAIL_API = "https://api.tempmail.lol/v2"
MAILTM_API = "https://api.mail.tm"

# Box creation is the one call every worker thread makes at the same instant, and
# both public APIs answer 429 when that happens. Pace it globally and retry.
_create_lock = threading.Lock()
_last_create = 0.0
CREATE_INTERVAL = 1.5


def _pace() -> None:
    global _last_create
    with _create_lock:
        wait = CREATE_INTERVAL - (time.time() - _last_create)
        if wait > 0:
            time.sleep(wait)
        _last_create = time.time()


def _post_with_retry(client: httpx.Client, url: str, *, json_body: dict, tries: int = 4) -> httpx.Response:
    response = None
    for attempt in range(tries):
        _pace()
        response = request(client, "POST", url, json=json_body)
        if response.status_code != 429:
            return response
        time.sleep(2.5 * (attempt + 1))
    return response  # type: ignore[return-value]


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

    def allocate(self, local_part: str = "", domain: str = "") -> Mailbox:  # pragma: no cover - interface
        raise NotImplementedError

    def messages(self, box: Mailbox) -> list[Message]:  # pragma: no cover - interface
        raise NotImplementedError

    def close(self) -> None:
        return None

    def domains(self) -> list[str]:
        """Domains this provider can hand out right now, best first."""
        return []

    # ------------------------------------------------------------- utilities
    def wait_for_link(
        self,
        box: Mailbox,
        *,
        timeout: float = 180.0,
        pattern: str = r"https?://[^\s\"'<>]+",
        must_contain: tuple[str, ...] = ("verif", "confirm", "activate", "token"),
        poll: float = 6.0,
    ) -> str:
        deadline = time.time() + timeout
        seen: set[str] = set()
        while time.time() < deadline:
            for message in self.messages(box):
                blob = f"{message.body}\n{message.html}"
                for link in re.findall(pattern, blob):
                    if link in seen:
                        continue
                    seen.add(link)
                    lowered = link.lower()
                    if not must_contain or any(k in lowered for k in must_contain):
                        return link
            time.sleep(poll)
        return ""


class TempmailLol(Provider):
    """https://tempmail.lol — POST /inbox/create, GET /inbox?token="""

    name = "tempmail_lol"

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
            raise SignupError(
                f"tempmail.lol refused to create a box (HTTP {response.status_code})",
                detail=response.text[:200],
            )
        data = response.json()
        address = str(data.get("address", ""))
        if "@" not in address:
            raise SignupError("tempmail.lol returned no usable address", detail=str(data)[:200])
        return Mailbox(address=address, provider=self.name, token=str(data.get("token", "")))

    def messages(self, box: Mailbox) -> list[Message]:
        if not box.token:
            return []
        response = request(self.client, "GET", f"{TEMPMAIL_API}/inbox", params={"token": box.token})
        if response.status_code >= 400:
            return []
        data = response.json()
        out: list[Message] = []
        for item in data.get("emails") or []:
            out.append(
                Message(
                    subject=str(item.get("subject", "")),
                    sender=str(item.get("from", "")),
                    body=str(item.get("body", "")),
                    html=str(item.get("html", "")),
                    received=str(item.get("date", "")),
                )
            )
        return out

    def close(self) -> None:
        self.client.close()

    def domains(self) -> list[str]:
        return [self.domain] if self.domain else []


class MailTm(Provider):
    """https://mail.tm — create an account, read it with its JWT."""

    name = "mailtm"

    def __init__(self, *, domain: str = "", proxy: str = "", timeout: float = 30.0) -> None:
        self.domain = domain
        self.client = build_client(proxy=proxy, timeout=timeout)

    def _domain(self) -> str:
        if self.domain:
            return self.domain
        response = request(self.client, "GET", f"{MAILTM_API}/domains", params={"page": 1})
        if response.status_code >= 400:
            raise SignupError(f"mail.tm domain list failed (HTTP {response.status_code})")
        members = (response.json() or {}).get("hydra:member") or []
        active = [m for m in members if m.get("isActive")]
        if not active:
            raise SignupError("mail.tm has no active domain right now")
        return str(active[0]["domain"])

    def allocate(self, local_part: str = "", domain: str = "") -> Mailbox:
        domain = domain or self._domain()
        local = (local_part or "u" + "".join(random.choices(string.ascii_lowercase + string.digits, k=9)))
        local = re.sub(r"[^a-z0-9._-]", "", local.lower())[:32] or "u" + str(int(time.time()))
        address = f"{local}@{domain}"
        password = "M" + "".join(random.choices(string.ascii_letters + string.digits, k=14)) + "!7"
        created = _post_with_retry(
            self.client, f"{MAILTM_API}/accounts", json_body={"address": address, "password": password}
        )
        if created.status_code not in (200, 201):
            raise SignupError(
                f"mail.tm refused the box (HTTP {created.status_code})", detail=created.text[:200]
            )
        token = request(
            self.client, "POST", f"{MAILTM_API}/token", json={"address": address, "password": password}
        )
        if token.status_code >= 400:
            raise SignupError(f"mail.tm token failed (HTTP {token.status_code})")
        return Mailbox(
            address=address,
            provider=self.name,
            token=str(token.json().get("token", "")),
            meta={"password": password},
        )

    def messages(self, box: Mailbox) -> list[Message]:
        headers = {"Authorization": f"Bearer {box.token}"}
        listing = request(self.client, "GET", f"{MAILTM_API}/messages", headers=headers)
        if listing.status_code >= 400:
            return []
        payload = listing.json() or []
        if isinstance(payload, dict):  # error body / hydra wrapper
            payload = payload.get("hydra:member") or []
        out: list[Message] = []
        for item in payload:
            if not isinstance(item, dict) or "id" not in item:
                continue
            detail = request(
                self.client, "GET", f"{MAILTM_API}/messages/{item['id']}", headers=headers
            )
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
        """Whatever the API is currently serving — this is the auto-learn source."""
        try:
            response = request(self.client, "GET", f"{MAILTM_API}/domains", params={"page": 1})
            if response.status_code >= 400:
                return []
            members = (response.json() or {}).get("hydra:member") or []
            return [str(m["domain"]) for m in members if m.get("isActive")]
        except SignupError:
            return []


class ImapCatchAll(Provider):
    """Your own domain with a catch-all rule; we poll it over IMAPS."""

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
            raise SignupError("imap provider needs host, user, password and domain")
        self.host = host
        self.user = user
        self.password = password
        self.domain = domain
        self.prefix = prefix
        self.port = port
        self.timeout = timeout

    def allocate(self, local_part: str = "", domain: str = "") -> Mailbox:
        tag = local_part or "".join(random.choices(string.ascii_lowercase + string.digits, k=10))
        tag = re.sub(r"[^a-z0-9._-]", "", tag.lower())
        address = f"{self.prefix}{tag}@{self.domain}"
        return Mailbox(address=address, provider=self.name, token=tag)

    def messages(self, box: Mailbox) -> list[Message]:
        out: list[Message] = []
        box_handle: imaplib.IMAP4_SSL | None = None
        try:
            box_handle = imaplib.IMAP4_SSL(self.host, self.port)
            box_handle.login(self.user, self.password)
            box_handle.select("INBOX")
            query = f'(TO "{box.address}")'
            status, data = box_handle.search(None, "UNSEEN", query)
            if status != "OK":
                status, data = box_handle.search(None, query)
            ids = (data[0] or b"").split()
            for msg_id in ids[-10:]:
                status, payload = box_handle.fetch(msg_id, "(RFC822)")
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
                        except Exception:  # noqa: BLE001 - malformed MIME is normal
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
            if box_handle is not None:
                try:
                    box_handle.close()
                except Exception:  # noqa: BLE001 - close on a dead session raises
                    pass
                try:
                    box_handle.logout()
                except Exception:  # noqa: BLE001
                    pass
        return out


class FixedAddress(Provider):
    """One address you own; each account gets a fresh plus-tag."""

    name = "fixed"

    def __init__(self, *, address: str, proxy: str = "", timeout: float = 30.0, plus: bool = False) -> None:
        if "@" not in address:
            raise SignupError("fixed provider needs a full address (user@domain)")
        self.address = address
        self.plus = plus
        self.client = build_client(proxy=proxy, timeout=timeout) if proxy else None

    def allocate(self, local_part: str = "", domain: str = "") -> Mailbox:
        # 默认**不加**加号标签：DeepAI 会检测 `+tag` 并回
        # "Please use your own email address."（实测）。需要加号复用同址时传 plus=True。
        if not getattr(self, "plus", False):
            return Mailbox(address=self.address, provider=self.name, token="")
        user, host = self.address.split("@", 1)
        tag = local_part or "".join(random.choices(string.ascii_lowercase + string.digits, k=8))
        tag = re.sub(r"[^a-z0-9._-]", "", tag.lower())
        base = user.split("+", 1)[0]
        return Mailbox(address=f"{base}+{tag}@{host}", provider=self.name, token=tag)

    def messages(self, box: Mailbox) -> list[Message]:
        return []

    def close(self) -> None:
        if self.client is not None:
            self.client.close()

    def domains(self) -> list[str]:
        return [self.address.split("@", 1)[1]]


def build_provider(mail_cfg, *, proxy: str = "") -> Provider:
    name = (mail_cfg.provider or "tempmail_lol").strip().lower()
    if name == "tempmail_lol":
        return TempmailLol(domain=mail_cfg.domain, proxy=proxy)
    if name == "mailtm":
        return MailTm(domain=mail_cfg.domain, proxy=proxy)
    if name == "imap":
        return ImapCatchAll(
            host=mail_cfg.imap_host,
            user=mail_cfg.imap_user,
            password=mail_cfg.imap_password,
            domain=mail_cfg.domain,
            prefix=mail_cfg.prefix,
            port=mail_cfg.imap_port,
        )
    if name == "fixed":
        return FixedAddress(address=mail_cfg.address, proxy=proxy)
    raise SignupError(f"unknown mail provider: {mail_cfg.provider}")
