"""1024SMS 客户端：短效接码的完整下单流程。

接口（`https://1024sms.com/api/member/open/v1`，Bearer 鉴权）：

    GET  /balance                                   余额（USD）
    GET  /services                                  已开放服务
    GET  /countries?service=telegram                服务支持的国家
    GET  /routes?service=telegram&country=usa       线路、售价、库存、成功率
    POST /quotes      {service,country,route}       核价（报价 30 秒有效）
    POST /orders      {quote}   + Idempotency-Key   拿号
    GET  /orders/{id}                               订单状态 + 当前号码的验证码
    GET  /orders                                    订单列表（50/页，before 翻页）
    POST /orders/{id}/cancel   {attemptId}          取消（上游确认后退款）
    POST /orders/{id}/replace  {attemptId}          换号（先取消旧号再拿新号）

要点：

* **必须先 `/quotes` 再 `/orders`** —— 报价里带着本次交易的锁价，直接下单会被拒
* `/orders` 必须带 `Idempotency-Key`，否则重复请求会重复扣款
* 金额单位是 USD，与网页账户余额一致
* 轮询建议 5 秒一次

设计：只做 HTTP，不做业务判断。业务判断（要不要换号、要不要退款）在 provider 里。
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import httpx

DEFAULT_BASE = "https://1024sms.com/api/member/open/v1"


class Sms1024Error(RuntimeError):
    """所有失败都归一成这个类型，带上游错误码。"""

    def __init__(self, message: str, *, code: str = "", status: int = 0, detail: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.detail = detail


@dataclass(slots=True)
class Quote:
    id: str
    service: str
    country: str
    route: str
    price: float = 0.0
    currency: str = "USD"
    expires_in: float = 30.0
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class Order:
    id: str
    status: str = "pending"
    number: str = ""
    code: str = ""
    price: float = 0.0
    attempt_id: str = ""
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def done(self) -> bool:
        return bool(self.code)

    @property
    def failed(self) -> bool:
        return self.status.lower() in {"cancelled", "canceled", "failed", "expired", "refunded"}

    @property
    def waiting(self) -> bool:
        return not self.done and not self.failed


class Sms1024Client:
    def __init__(
        self,
        api_key: str,
        *,
        base: str = "",
        timeout: float = 40.0,
        transport: Any = None,
    ) -> None:
        self.api_key = (api_key or "").strip()
        self.base = (base or DEFAULT_BASE).rstrip("/")
        self.client = httpx.Client(
            timeout=timeout,
            trust_env=False,
            headers={
                "Accept": "application/json",
                "User-Agent": "dcg-sms1024/1.0",
                **({"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}),
            },
            **({"transport": transport} if transport is not None else {}),
        )

    def close(self) -> None:
        self.client.close()

    # ---------------------------------------------------------------- 内部

    def _request(self, method: str, path: str, *, json_body: Any = None, headers: dict[str, str] | None = None) -> Any:
        if not self.api_key:
            raise Sms1024Error("没有 1024SMS API 密钥", code="NO_KEY")
        try:
            response = self.client.request(method, f"{self.base}{path}", json=json_body, headers=headers or {})
        except httpx.HTTPError as exc:
            raise Sms1024Error(f"连不上 1024SMS：{exc}", code="NETWORK") from exc

        text = response.text[:500]
        payload: Any = {}
        if response.content:
            try:
                payload = response.json()
            except ValueError:
                payload = {"raw": text}

        if response.status_code >= 400:
            message = ""
            code = ""
            if isinstance(payload, dict):
                message = str(payload.get("message") or payload.get("error") or payload.get("detail") or "")
                code = str(payload.get("code") or payload.get("errorCode") or "")
            raise Sms1024Error(
                message or f"HTTP {response.status_code}",
                code=code or f"HTTP_{response.status_code}",
                status=response.status_code,
                detail=payload if payload else text,
            )
        return payload

    # ---------------------------------------------------------------- 查询

    def balance(self) -> dict[str, Any]:
        payload = self._request("GET", "/balance")
        if isinstance(payload, dict):
            amount = payload.get("balance", payload.get("amount"))
            try:
                payload["balance"] = float(amount)
            except (TypeError, ValueError):
                pass
        return payload if isinstance(payload, dict) else {"balance": payload}

    def services(self) -> list[dict[str, Any]]:
        payload = self._request("GET", "/services")
        rows = payload.get("services") if isinstance(payload, dict) else payload
        return [row for row in (rows or []) if isinstance(row, dict)]

    def countries(self, service: str) -> list[dict[str, Any]]:
        query = httpx.QueryParams({"service": service})
        payload = self._request("GET", f"/countries?{query}")
        rows = payload.get("countries") if isinstance(payload, dict) else payload
        return [row for row in (rows or []) if isinstance(row, dict)]

    def routes(self, service: str, country: str) -> list[dict[str, Any]]:
        query = httpx.QueryParams({"service": service, "country": country})
        payload = self._request("GET", f"/routes?{query}")
        rows = payload.get("routes") if isinstance(payload, dict) else payload
        return [row for row in (rows or []) if isinstance(row, dict)]

    # ---------------------------------------------------------------- 下单

    def quote(self, *, service: str, country: str, route: str = "") -> Quote:
        body = {"service": service, "country": country}
        if route:
            body["route"] = route
        payload = self._request("POST", "/quotes", json_body=body)
        row = payload.get("quote", payload) if isinstance(payload, dict) else {}
        quote_id = str(row.get("id") or row.get("quoteId") or row.get("quote_id") or "")
        if not quote_id:
            raise Sms1024Error("核价没有返回 quote id", code="BAD_QUOTE", detail=payload)
        return Quote(
            id=quote_id,
            service=str(row.get("service") or service),
            country=str(row.get("country") or country),
            route=str(row.get("route") or route),
            price=_to_float(row.get("price")),
            currency=str(row.get("currency") or "USD"),
            expires_in=_to_float(row.get("expiresIn") or row.get("expires_in") or 30),
            raw=row if isinstance(row, dict) else {},
        )

    def order(self, quote: Quote | str, *, idempotency_key: str = "") -> Order:
        quote_id = quote.id if isinstance(quote, Quote) else str(quote)
        key = idempotency_key or uuid.uuid4().hex
        payload = self._request(
            "POST",
            "/orders",
            json_body={"quote": quote_id},
            headers={"Idempotency-Key": key},
        )
        return _order_from(payload)

    def order_status(self, order_id: str) -> Order:
        payload = self._request("GET", f"/orders/{order_id}")
        return _order_from(payload)

    def orders(self, *, before: str = "") -> list[dict[str, Any]]:
        path = "/orders" + (f"?before={before}" if before else "")
        payload = self._request("GET", path)
        rows = payload.get("orders") if isinstance(payload, dict) else payload
        return [row for row in (rows or []) if isinstance(row, dict)]

    def cancel(self, order_id: str, *, attempt_id: str = "") -> dict[str, Any]:
        body = {"attemptId": attempt_id} if attempt_id else {}
        return self._request("POST", f"/orders/{order_id}/cancel", json_body=body)

    def replace(self, order_id: str, *, attempt_id: str = "") -> Order:
        body = {"attemptId": attempt_id} if attempt_id else {}
        payload = self._request("POST", f"/orders/{order_id}/replace", json_body=body)
        return _order_from(payload)

    # ---------------------------------------------------------------- 轮询

    def wait_code(self, order_id: str, *, timeout: float = 300.0, poll: float = 5.0) -> str:
        """每 5 秒查一次，直到拿到码 / 订单失败 / 超时。"""
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            last = self.order_status(order_id)
            if last.done:
                return last.code
            if last.failed:
                raise Sms1024Error(f"订单 {order_id} 已失败：{last.status}", code="ORDER_FAILED", detail=last.raw)
            time.sleep(poll)
        raise Sms1024Error(
            f"订单 {order_id} 等码超时（{int(timeout)}s）",
            code="TIMEOUT",
            detail=last.raw if last else None,
        )


def _to_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _order_from(payload: Any) -> Order:
    row = payload.get("order", payload) if isinstance(payload, dict) else {}
    if not isinstance(row, dict):
        row = {}
    order_id = str(row.get("id") or row.get("orderId") or row.get("order_id") or "")
    return Order(
        id=order_id,
        status=str(row.get("status") or "pending"),
        number=str(row.get("number") or row.get("phone") or ""),
        code=str(row.get("code") or row.get("smsCode") or row.get("verificationCode") or ""),
        price=_to_float(row.get("price")),
        attempt_id=str(row.get("attemptId") or row.get("attempt_id") or ""),
        raw=row,
    )
