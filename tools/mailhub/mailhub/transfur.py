"""给 mailhub 加 transfur provider：自有域 catch-all。

TransFur.io 只提供 DNS，不提供邮箱本体。所以这里的做法是：

    TransFur 域名  ──MX──▶  自己的 IMAP / Cloudflare Worker  ──▶ 收信

`TransfurProvider` 负责「从域名池里挑一个域名 + 造任意前缀地址」，
真正的读信交给 `inner`（ImapProvider / CloudflareProvider / DuckMail）。

这样注册机拿到的就是 `任意前缀@你的自有域` —— 邮箱矩阵里大部分线
（尤其拒 Gmail、拒一次性邮箱的 allmodels / oneai）最想要的那种地址。
"""

from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Iterable

from .providers import Mailbox, MailError, MailProvider, build as build_provider


def _load_domain_pool(path: str) -> list[dict[str, Any]]:
    if not path:
        return []
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = payload.get("domains") if isinstance(payload, dict) else payload
    return [row for row in (rows or []) if isinstance(row, dict) and row.get("fqdn")]


class TransfurProvider(MailProvider):
    """自有域 catch-all：域名来自 TransFur 池，读信走 inner provider。"""

    name = "transfur"

    def __init__(
        self,
        *,
        domains: Iterable[str] = (),
        pool_path: str = "",
        inner: dict[str, Any] | None = None,
        inner_provider: MailProvider | None = None,
        require_mx: bool = True,
        transport: Any = None,
    ) -> None:
        rows = _load_domain_pool(pool_path)
        listed = [str(d).strip().lower() for d in domains if str(d).strip()]
        listed += [str(row["fqdn"]).strip().lower() for row in rows]

        # 只留配过 MX 的：没 MX 的域名收不到信，用了也是白等
        if require_mx:
            with_mx = {str(row["fqdn"]).strip().lower() for row in rows if row.get("mx")}
            if with_mx:
                listed = [d for d in listed if d in with_mx] or listed

        self.domains = list(dict.fromkeys(listed))
        self.pool_path = pool_path
        self._cursor = 0
        self._transport = transport
        self._inner_config = dict(inner or {})
        self._inner = inner_provider

        if self._inner is None and self._inner_config:
            self._inner = build_provider(self._inner_config, transport=transport)

    # ------------------------------------------------------------ 内部

    def _pick_domain(self) -> str:
        if not self.domains:
            raise MailError(
                "transfur 没有可用域名（先同步域名池，或确认域名配了 MX）",
                kind="mail_no_domain",
            )
        domain = self.domains[self._cursor % len(self.domains)]
        self._cursor += 1
        return domain

    def _reader(self) -> MailProvider:
        if self._inner is None:
            raise MailError(
                "transfur 需要一个 inner provider 才能读信（配 inner.provider = imap / cloudflare / duckmail）",
                kind="mail_no_inner",
            )
        return self._inner

    # ------------------------------------------------------------ 接口

    def acquire(self, prefix: str = "") -> Mailbox:
        domain = self._pick_domain()
        local = prefix.strip() or f"m{uuid.uuid4().hex[:10]}"
        address = f"{local}@{domain}"
        # 自有域是 catch-all，不需要在服务端建地址
        return Mailbox(address=address, provider=self.name)

    def wait_code(
        self,
        mailbox,
        *,
        kind: str = "generic",
        keywords: Iterable[str] = (),
        timeout: float = 300.0,
        poll: float = 5.0,
        after: float = 0.0,
    ) -> str:
        box = mailbox if isinstance(mailbox, Mailbox) else Mailbox(address=str(mailbox), provider=self.name)
        return self._reader().wait_code(box, kind=kind, keywords=keywords, timeout=timeout, poll=poll, after=after)

    def wait_link(
        self,
        mailbox,
        *,
        keywords: Iterable[str] = (),
        timeout: float = 300.0,
        poll: float = 5.0,
        prefer: Iterable[str] = (),
    ) -> str:
        box = mailbox if isinstance(mailbox, Mailbox) else Mailbox(address=str(mailbox), provider=self.name)
        return self._reader().wait_link(box, keywords=keywords, timeout=timeout, poll=poll, prefer=prefer)

    def release(self, mailbox, *, ok: bool = True) -> None:
        # catch-all 地址无需回收；inner 若是有状态的（duckmail）交给它
        try:
            self._inner.release(mailbox, ok=ok)
        except (MailError, AttributeError):
            pass

    def close(self) -> None:
        try:
            self._inner.close()
        except AttributeError:
            pass

    def status(self) -> dict[str, Any]:
        inner = {}
        try:
            inner = self._inner.status() if self._inner else {}
        except (MailError, AttributeError):
            inner = {}
        return {
            "provider": self.name,
            "domains": len(self.domains),
            "sample": self.domains[:3],
            "inner": inner,
        }
