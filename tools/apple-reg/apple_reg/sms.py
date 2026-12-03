"""短信通道：Apple ID 创建强制要手机号，这里把"拿号 + 收码"抽象出来。

四种来源（与 mailbox 的思路一致）：

``manual``        人已经有一个号码，`--phone` 直接给，码从 `--phone-code` 或交互输入
``5sim``          https://5sim.net  API（GET /v1/user/buy/activation/...）
``sms-activate``  https://sms-activate.org API（getNumber / getStatus）
``sms-man``       https://sms-man.com API

统一接口：

    number = provider.acquire(service="apple")   # 拿一个可用号码
    code   = provider.wait_code(number)          # 轮询短信码
    provider.release(number, ok=True)            # 释放（失败退号）

所有 provider 都在 `KeyError`/HTTP 失败时抛 `SmsError(kind=...)`，
批量里按 kind 决定换号还是停。
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any

import httpx

APPLE_SERVICE_ALIASES = {
    "5sim": "apple",
    "sms-activate": "ot",
    "sms-man": "apple",
}


class SmsError(RuntimeError):
    def __init__(self, message: str, *, kind: str = "sms_error", detail: Any = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.detail = detail


class SmsProvider:
    name = "base"

    def acquire(self, *, service: str = "apple", country: str = "") -> str:
        raise NotImplementedError

    def wait_code(self, number: str, *, timeout: float = 300.0, poll: float = 5.0) -> str:
        raise NotImplementedError

    def release(self, number: str, *, ok: bool = True) -> None:
        return None

    def close(self) -> None:
        return None


class ManualProvider(SmsProvider):
    """号码和码都从外部给（人工 / 已有号）。"""

    name = "manual"

    def __init__(self, number: str = "", code: str = "") -> None:
        self.number = number.strip()
        self.code = code.strip()

    def acquire(self, *, service: str = "apple", country: str = "") -> str:
        if not self.number:
            raise SmsError("manual 模式要 --phone", kind="sms_no_number")
        return self.number

    def wait_code(self, number: str, *, timeout: float = 300.0, poll: float = 5.0) -> str:
        if self.code:
            return self.code
        raise SmsError("manual 模式要 --phone-code（或交互输入）", kind="sms_no_code")


class FiveSimProvider(SmsProvider):
    """5sim.net：`GET /v1/user/buy/activation/{country}/{operator}/{product}`。"""

    name = "5sim"
    BASE = "https://5sim.net/v1"

    def __init__(self, api_key: str, *, country: str = "england", operator: str = "any", transport: Any = None) -> None:
        self.api_key = api_key
        self.country = country
        self.operator = operator
        self.client = httpx.Client(
            timeout=40,
            trust_env=False,
            headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
            **({"transport": transport} if transport is not None else {}),
        )
        self._ids: dict[str, str] = {}

    def acquire(self, *, service: str = "apple", country: str = "") -> str:
        product = APPLE_SERVICE_ALIASES.get(self.name, service)
        where = country or self.country
        response = self.client.get(f"{self.BASE}/user/buy/activation/{where}/{self.operator}/{product}")
        if response.status_code >= 400:
            raise SmsError(f"5sim 拿号失败（HTTP {response.status_code}）", kind="sms_unavailable", detail=response.text[:200])
        payload = response.json() if response.content else {}
        number = str(payload.get("phone") or "")
        if not number:
            raise SmsError("5sim 没有返回号码", kind="sms_unavailable", detail=payload)
        self._ids[number] = str(payload.get("id") or "")
        return number

    def wait_code(self, number: str, *, timeout: float = 300.0, poll: float = 5.0) -> str:
        order_id = self._ids.get(number, "")
        deadline = time.time() + timeout
        while time.time() < deadline:
            response = self.client.get(f"{self.BASE}/user/check/{order_id}")
            if response.status_code < 400 and response.content:
                payload = response.json()
                sms = payload.get("sms") or []
                for item in sms:
                    code = re.search(r"\b(\d{4,8})\b", str(item.get("text") or item.get("code") or ""))
                    if code:
                        return code.group(1)
            time.sleep(poll)
        raise SmsError("5sim 等码超时", kind="sms_timeout")

    def release(self, number: str, *, ok: bool = True) -> None:
        order_id = self._ids.get(number, "")
        if not order_id:
            return
        path = "finish" if ok else "cancel"
        try:
            self.client.get(f"{self.BASE}/user/{path}/{order_id}")
        except httpx.HTTPError:
            pass

    def close(self) -> None:
        self.client.close()


class SmsActivateProvider(SmsProvider):
    """sms-activate.org：`?api_key=…&action=getNumber&service=ot&country=0`。"""

    name = "sms-activate"
    BASE = "https://api.sms-activate.org/stubs/handler_api.php"

    def __init__(self, api_key: str, *, country: str = "0", transport: Any = None) -> None:
        self.api_key = api_key
        self.country = country
        self.client = httpx.Client(timeout=40, trust_env=False, **({"transport": transport} if transport is not None else {}))
        self._ids: dict[str, str] = {}

    def _call(self, **params: Any) -> str:
        query = {"api_key": self.api_key, **params}
        response = self.client.get(self.BASE, params=query)
        return (response.text or "").strip()

    def acquire(self, *, service: str = "apple", country: str = "") -> str:
        product = APPLE_SERVICE_ALIASES.get(self.name, service)
        text = self._call(action="getNumber", service=product, country=country or self.country)
        if not text.startswith("ACCESS_NUMBER"):
            raise SmsError(f"sms-activate 拿号失败：{text[:80]}", kind="sms_unavailable")
        _, order_id, number = text.split(":", 2)
        self._ids[number] = order_id
        return number

    def wait_code(self, number: str, *, timeout: float = 300.0, poll: float = 5.0) -> str:
        order_id = self._ids.get(number, "")
        deadline = time.time() + timeout
        while time.time() < deadline:
            text = self._call(action="getStatus", id=order_id)
            if text.startswith("STATUS_OK"):
                return text.split(":", 1)[1].strip()
            time.sleep(poll)
        raise SmsError("sms-activate 等码超时", kind="sms_timeout")

    def release(self, number: str, *, ok: bool = True) -> None:
        order_id = self._ids.get(number, "")
        if not order_id:
            return
        try:
            self._call(action="setStatus", status="6" if ok else "8", id=order_id)
        except httpx.HTTPError:
            pass

    def close(self) -> None:
        self.client.close()


def build_provider(
    name: str = "manual",
    *,
    api_key: str = "",
    number: str = "",
    code: str = "",
    country: str = "",
    base: str = "",
    transport: Any = None,
    chain: list[dict[str, Any]] | None = None,
) -> SmsProvider:
    """按名字造 provider；key 缺了直接给明确错误。

    `chain` 给了就造一条链（主力 + 备用），拿不到号自动换下一家。
    """
    if chain:
        import pathlib as _pl
        import sys as _sys

        _pkg = _pl.Path(__file__).resolve().parents[2] / "smschain"
        if _pkg.is_dir() and str(_pkg) not in _sys.path:
            _sys.path.insert(0, str(_pkg))
        from smschain import build_chain

        def factory(pname: str, entry: dict[str, Any]) -> SmsProvider:
            return build_provider(
                pname,
                api_key=str(entry.get("api_key") or ""),
                country=str(entry.get("country") or ""),
                base=str(entry.get("base") or ""),
                transport=transport,
            )

        return build_chain(chain, factory)

    provider = (name or "manual").strip().lower()
    if provider in ("manual", "none", ""):
        return ManualProvider(number=number, code=code)
    key = api_key or os.environ.get("SMS_API_KEY", "")
    if not key:
        raise SmsError(f"{provider} 需要 API key（--sms-key 或 SMS_API_KEY）", kind="sms_no_key")
    if provider == "5sim":
        return FiveSimProvider(key, country=country or "england", transport=transport)
    if provider in ("sms-activate", "smsactivate"):
        return SmsActivateProvider(key, country=country or "0", transport=transport)
    if provider in ("sms-activate-compat", "compat", "grizzlysms", "tiger-sms", "smshub"):
        import pathlib as _pl
        import sys as _sys

        _pkg = _pl.Path(__file__).resolve().parents[2] / "smscompat"
        if _pkg.is_dir() and str(_pkg) not in _sys.path:
            _sys.path.insert(0, str(_pkg))
        from smscompat import PRESETS, SmsActivateCompatProvider

        resolved = base or PRESETS.get(provider, "")
        if not resolved:
            raise SmsError(
                f"{provider} 需要 --sms-base（例如 https://api.grizzlysms.com）",
                kind="sms_no_base",
            )
        return SmsActivateCompatProvider(key, base=resolved, country=country or "0")

    if provider in ("1024sms", "sms1024"):
        # 1024SMS 的 provider 在独立包里，避免给 apple-reg 增加硬依赖
        import pathlib as _pl
        import sys as _sys

        _pkg = _pl.Path(__file__).resolve().parents[2] / "sms1024"
        if _pkg.is_dir() and str(_pkg) not in _sys.path:
            _sys.path.insert(0, str(_pkg))
        try:
            from sms1024 import Sms1024Provider
        except ImportError as exc:  # pragma: no cover
            raise SmsError(
                "1024sms 需要 tools/sms1024（把它加到 PYTHONPATH）",
                kind="sms_unknown_provider",
            ) from exc
        return Sms1024Provider(key, country=country or "usa", transport=transport)
    raise SmsError(f"未知短信通道：{name}", kind="sms_unknown_provider")


def probe(provider: SmsProvider, *, service: str = "apple") -> dict[str, Any]:
    """试拿一个号（会消耗额度，`--probe` 时才调）。"""
    try:
        number = provider.acquire(service=service)
        return {"ok": True, "provider": provider.name, "number": number[:6] + "****"}
    except SmsError as exc:
        return {"ok": False, "provider": provider.name, "kind": exc.kind, "error": str(exc)[:160]}
