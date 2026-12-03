"""把 1024SMS 包成各注册机认的 SmsProvider。

接口和 `apple_reg.sms.SmsProvider` 一致：

    number = provider.acquire(service="apple", country="usa")
    code   = provider.wait_code(number)
    provider.release(number, ok=True)

但 1024SMS 的「号码」其实是订单 id —— 订单里带号码和验证码。
所以这里用订单 id 当 handle，`wait_code` 时再换成号码。

一次 acquire 的完整流程：

    /quotes（锁价） → /orders（拿号，带 Idempotency-Key） → 返回订单 id

失败退号走 `release(ok=False)` → `/orders/{id}/cancel`。

服务名映射：注册机传的是 `apple` / `poe` / `aws`，1024SMS 用的 id 见
`data/sms1024.json` 的 `services` 映射；没配就用默认表。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .client import Order, Sms1024Client, Sms1024Error

# 注册机的服务名 → 1024SMS 的 service id（可以在 data/sms1024.json 里覆盖）
DEFAULT_SERVICES = {
    "apple": "apple",
    "icloud": "apple",
    "poe": "poe",
    "aws": "amazon",
    "amazon": "amazon",
    "amd": "microsoft",
    "microsoft": "microsoft",
    "openai": "openai",
    "claude": "claudeai",
    "claudeai": "claudeai",
    "telegram": "telegram",
    "google": "google",
    "twitter": "twitter",
}

DEFAULT_COUNTRY = "usa"


def load_config(repo_root: str | Path | None = None) -> dict[str, Any]:
    """读 data/sms1024.json（可选）。"""
    root = Path(repo_root or os.getcwd())
    for candidate in (root / "data" / "sms1024.json", Path("data/sms1024.json")):
        try:
            if candidate.is_file():
                return json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
    return {}


class Sms1024Provider:
    """1024SMS → SmsProvider 适配层。"""

    name = "1024sms"

    def __init__(
        self,
        api_key: str = "",
        *,
        country: str = "",
        route: str = "",
        base: str = "",
        config: dict[str, Any] | None = None,
        client: Sms1024Client | None = None,
        transport: Any = None,
        poll: float = 5.0,
    ) -> None:
        self.config = config if config is not None else load_config()
        self.api_key = (api_key or self.config.get("api_key") or os.environ.get("SMS1024_API_KEY", "")).strip()
        self.country = (country or self.config.get("country") or DEFAULT_COUNTRY).strip()
        self.route = (route or self.config.get("route") or "").strip()
        self.poll = poll
        self.services = {**DEFAULT_SERVICES, **(self.config.get("services") or {})}
        self.client = client or Sms1024Client(self.api_key, base=base or self.config.get("base", ""), transport=transport)
        # 订单 id → 最近一次 Order（避免 wait_code 时再查一次）
        self._orders: dict[str, Order] = {}

    def close(self) -> None:
        self.client.close()

    # ---------------------------------------------------------------- 内部

    def _service_id(self, service: str) -> str:
        key = str(service or "").strip().lower()
        return self.services.get(key, key)

    # 成功率缺失时的保守假设（和 src/route-score.mjs 的 DEFAULT_ASSUMED_RATE 对齐）
    ASSUMED_RATE = 0.3

    def _expected_cost(self, row: dict[str, Any]) -> float:
        """每次成功成本 = 单价 / 成功率。

        库存大但成功率低的线路其实更贵 —— 接码按次扣钱，失败多数不退。
        """
        try:
            price = float(row.get("price") or 0)
        except (TypeError, ValueError):
            price = 0.0
        if price <= 0:
            return float("inf")
        try:
            rate_pct = float(row.get("rate"))
        except (TypeError, ValueError):
            rate_pct = 0.0
        rate = rate_pct / 100 if rate_pct > 0 else self.ASSUMED_RATE
        rate = min(1.0, max(0.01, rate))
        return price / rate

    def _pick_route(self, service_id: str, country: str) -> tuple[str, float]:
        """选线路：优先 config.route，否则按「每次成功成本」最低。"""
        if self.route:
            return self.route, 0.0
        try:
            routes = self.client.routes(service_id, country)
        except Sms1024Error:
            return "", 0.0

        usable = []
        for row in routes:
            try:
                stock = int(row.get("stock", row.get("available", 0)) or 0)
            except (TypeError, ValueError):
                stock = 0
            if stock > 0:
                usable.append((self._expected_cost(row), stock, row))
        if not usable:
            return "", 0.0
        # 先按成本升序，成本相同再按库存降序
        usable.sort(key=lambda item: (item[0], -item[1]))
        best = usable[0][2]
        route_id = str(best.get("id") or best.get("route") or "")
        price = float(best.get("price") or 0)
        return route_id, price

    # ---------------------------------------------------------------- 接口

    def acquire(self, *, service: str = "apple", country: str = "") -> str:
        service_id = self._service_id(service)
        country_id = (country or self.country).strip()

        route_id, _ = self._pick_route(service_id, country_id)
        try:
            quote = self.client.quote(service=service_id, country=country_id, route=route_id)
        except Sms1024Error as exc:
            raise Sms1024Error(
                f"1024SMS 核价失败（service={service_id}, country={country_id}）：{exc}",
                code=exc.code,
                status=exc.status,
                detail=exc.detail,
            ) from exc

        try:
            order = self.client.order(quote)
        except Sms1024Error as exc:
            raise Sms1024Error(f"1024SMS 拿号失败：{exc}", code=exc.code, status=exc.status, detail=exc.detail) from exc

        if not order.id:
            raise Sms1024Error("1024SMS 下单没有返回订单 id", code="BAD_ORDER", detail=order.raw)
        self._orders[order.id] = order
        return order.id

    def number_of(self, handle: str) -> str:
        order = self._orders.get(handle)
        if order and order.number:
            return order.number
        try:
            order = self.client.order_status(handle)
        except Sms1024Error:
            return ""
        self._orders[handle] = order
        return order.number

    def wait_code(self, number: str, *, timeout: float = 300.0, poll: float = 5.0) -> str:
        return self.client.wait_code(number, timeout=timeout, poll=poll or self.poll)

    def release(self, number: str, *, ok: bool = True) -> None:
        """ok=False 时取消订单（上游确认后退款）。"""
        if ok:
            return
        try:
            self.client.cancel(number, attempt_id=self._orders.get(number, Order(id=number)).attempt_id)
        except Sms1024Error:
            # 退号失败不该让整批挂掉
            pass

    def replace(self, handle: str) -> str:
        """换号：1024SMS 原生的 replace（先取消旧号再拿新号）。"""
        attempt_id = self._orders.get(handle, Order(id=handle)).attempt_id
        order = self.client.replace(handle, attempt_id=attempt_id)
        if not order.id:
            raise Sms1024Error("换号没有返回新订单", code="BAD_ORDER", detail=order.raw)
        self._orders[order.id] = order
        return order.id

    def balance(self) -> dict[str, Any]:
        return self.client.balance()
