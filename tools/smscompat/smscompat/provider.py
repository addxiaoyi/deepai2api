"""SMS-Activate 兼容协议的通用 provider。

一大票接码平台都实现同一套 `handler_api.php`：

    GET {base}/stubs/handler_api.php?api_key=...&action=getNumber&service=...&country=...
        → ACCESS_NUMBER:order_id:number
    GET ...&action=getStatus&id=order_id
        → STATUS_WAIT_CODE | STATUS_OK:123456 | STATUS_CANCEL
    GET ...&action=setStatus&status=6|8&id=order_id    （6=完成，8=退号）
    GET ...&action=getBalance → ACCESS_BALANCE:12.34

已验证（用假 key 探活）：

    grizzlysms   https://api.grizzlysms.com   → NO_KEY
    tiger-sms    https://api.tiger-sms.com    → 401
    smshub       https://smshub.org           → 403（Cloudflare，需带 UA）

所以与其为每家写一遍，不如写一个「换 base 就能用」的。

服务 id 各家不一样（Apple 可能是 `apple` / `ot` / `go`），用 `services` 映射覆盖。
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import httpx


class CompatError(RuntimeError):
    def __init__(self, message: str, *, kind: str = "sms_error", detail: Any = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.detail = detail


# 已知兼容平台的默认 base（可在配置里覆盖）
PRESETS = {
    "grizzlysms": "https://api.grizzlysms.com",
    "tiger-sms": "https://api.tiger-sms.com",
    "smshub": "https://smshub.org",
    "sms-activate": "https://api.sms-activate.org",
    "sms-activate.io": "https://api.sms-activate.io",
}

# 注册机的服务名 → 常见 service id。各平台不一致，允许覆盖。
DEFAULT_SERVICES = {
    "apple": "ot",
    "icloud": "ot",
    "poe": "poe",
    "aws": "am",
    "amazon": "am",
    "amd": "ms",
    "microsoft": "ms",
    "google": "go",
    "gmail": "go",
    "openai": "oi",
    "claude": "cl",
    "telegram": "tg",
    "twitter": "tw",
}


class SmsActivateCompatProvider:
    """一套代码服务所有 handler_api 兼容平台。"""

    def __init__(
        self,
        api_key: str,
        *,
        base: str = "",
        country: str = "0",
        services: dict[str, str] | None = None,
        transport: Any = None,
        timeout: float = 40.0,
    ) -> None:
        base = (base or "").rstrip("/")
        if not base:
            raise CompatError("sms-activate 兼容平台需要一个 base URL", kind="sms_no_base")
        self.api_key = api_key
        self.base = base
        self.country = country or "0"
        self.services = {**DEFAULT_SERVICES, **(services or {})}
        self.client = httpx.Client(
            timeout=timeout,
            trust_env=False,
            headers={"User-Agent": "dcg-smscompat/1.0", "Accept": "text/plain, application/json"},
            **({"transport": transport} if transport is not None else {}),
        )
        self._ids: dict[str, str] = {}

    @property
    def name(self) -> str:
        host = self.base.split("//")[-1].split("/")[0]
        return f"sms-activate-compat({host})"

    def close(self) -> None:
        self.client.close()

    # ---------------------------------------------------------------- 内部

    def _call(self, **params: Any) -> str:
        query = {"api_key": self.api_key, **params}
        try:
            response = self.client.get(f"{self.base}/stubs/handler_api.php", params=query)
        except httpx.HTTPError as exc:
            raise CompatError(f"连不上 {self.base}：{exc}", kind="sms_network") from exc
        text = (response.text or "").strip()
        if response.status_code >= 400 and not text:
            raise CompatError(f"HTTP {response.status_code}", kind="sms_http", detail=response.status_code)
        return text

    def service_id(self, service: str) -> str:
        key = str(service or "").strip().lower()
        return self.services.get(key, key)

    # ---------------------------------------------------------------- 接口

    def balance(self) -> dict[str, Any]:
        text = self._call(action="getBalance")
        if text.startswith("ACCESS_BALANCE:"):
            value = text.split(":", 1)[1].strip()
            try:
                return {"ok": True, "balance": float(value), "currency": ""}
            except ValueError:
                return {"ok": True, "balance": value}
        return {"ok": False, "error": text[:120]}

    def acquire(self, *, service: str = "apple", country: str = "") -> str:
        product = self.service_id(service)
        text = self._call(action="getNumber", service=product, country=country or self.country)
        if not text.startswith("ACCESS_NUMBER"):
            raise CompatError(f"拿号失败：{text[:100]}", kind="sms_unavailable", detail=text)
        parts = text.split(":", 2)
        if len(parts) != 3:
            raise CompatError(f"拿号返回格式不对：{text[:100]}", kind="sms_bad_response")
        _, order_id, number = parts
        self._ids[number] = order_id
        return number

    def wait_code(self, number: str, *, timeout: float = 300.0, poll: float = 5.0) -> str:
        order_id = self._ids.get(number, "")
        if not order_id:
            raise CompatError(f"没有 {number} 的订单号", kind="sms_unknown_number")
        deadline = time.time() + timeout
        while time.time() < deadline:
            text = self._call(action="getStatus", id=order_id)
            if text.startswith("STATUS_OK"):
                return text.split(":", 1)[1].strip()
            if text in ("STATUS_CANCEL", "NO_ACTIVATION"):
                raise CompatError(f"订单 {order_id} 已取消：{text}", kind="sms_cancelled", detail=text)
            time.sleep(poll)
        raise CompatError(f"{number} 等码超时（{int(timeout)}s）", kind="sms_timeout")

    def release(self, number: str, *, ok: bool = True) -> None:
        order_id = self._ids.pop(number, "")
        if not order_id:
            return
        try:
            # 6 = 完成（保留号给评价期），8 = 退号退款
            self._call(action="setStatus", status="6" if ok else "8", id=order_id)
        except CompatError:
            pass

    def replace(self, number: str) -> str:
        """退掉旧号再拿新号（协议没有原生 replace）。"""
        self.release(number, ok=False)
        return self.acquire(service="apple")


def load_config(repo_root: str | Path | None = None) -> dict[str, Any]:
    root = Path(repo_root or Path.cwd())
    for candidate in (root / "data" / "smscompat.json", Path("data/smscompat.json")):
        try:
            if candidate.is_file():
                return json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
    return {}
