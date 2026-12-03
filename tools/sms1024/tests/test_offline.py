"""1024SMS 离线测试：协议流程 + provider 适配。全部 MockTransport。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx
import pytest

from sms1024 import Sms1024Client, Sms1024Error, Sms1024Provider

BASE = "https://1024sms.com/api/member/open/v1"


def client_for(handler, key="test-key-not-real"):
    return Sms1024Client(key, transport=httpx.MockTransport(handler))


def test_balance_parsed():
    c = client_for(lambda r: httpx.Response(200, json={"balance": 12.5}))
    assert c.balance()["balance"] == 12.5


def test_balance_string_coerced():
    c = client_for(lambda r: httpx.Response(200, json={"balance": "3.25"}))
    assert c.balance()["balance"] == 3.25


def test_no_key_raises():
    c = Sms1024Client("", transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})))
    with pytest.raises(Sms1024Error) as info:
        c.balance()
    assert info.value.code == "NO_KEY"


def test_http_error_surfaces_message():
    c = client_for(lambda r: httpx.Response(401, json={"message": "invalid key", "code": "UNAUTHORIZED"}))
    with pytest.raises(Sms1024Error) as info:
        c.balance()
    assert info.value.code == "UNAUTHORIZED"
    assert info.value.status == 401
    assert "invalid key" in str(info.value)


def test_services_returns_list():
    payload = {"services": [{"id": "apple", "name": "Apple", "price": 0.02}]}
    c = client_for(lambda r: httpx.Response(200, json=payload))
    assert c.services()[0]["id"] == "apple"


def test_countries_uses_query():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"countries": [{"id": "usa"}]})

    c = client_for(handler)
    c.countries("telegram")
    assert "service=telegram" in seen["url"]
    assert "/countries" in seen["url"]


def test_quote_requires_id():
    c = client_for(lambda r: httpx.Response(200, json={"price": 0.02}))
    with pytest.raises(Sms1024Error) as info:
        c.quote(service="apple", country="usa")
    assert info.value.code == "BAD_QUOTE"


def test_quote_parsed():
    c = client_for(
        lambda r: httpx.Response(200, json={"quote": {"id": "q1", "price": 0.02, "currency": "USD", "expiresIn": 30}})
    )
    q = c.quote(service="apple", country="usa", route="r1")
    assert q.id == "q1"
    assert q.price == 0.02
    assert q.expires_in == 30


def test_order_sends_idempotency_key():
    seen = {}

    def handler(request):
        seen["idem"] = request.headers.get("idempotency-key")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"order": {"id": "o1", "status": "pending", "number": "+1555"}})

    c = client_for(handler)
    order = c.order("q1", idempotency_key="fixed-key")
    assert seen["idem"] == "fixed-key"
    assert seen["body"]["quote"] == "q1"
    assert order.id == "o1"
    assert order.number == "+1555"


def test_order_generates_idempotency_key_when_missing():
    seen = {}
    c = client_for(
        lambda r: (
            seen.update({"idem": r.headers.get("idempotency-key")})
            or httpx.Response(200, json={"order": {"id": "o1"}})
        )
    )
    c.order("q1")
    assert seen["idem"], "必须自动生成 Idempotency-Key"


def test_order_status_carries_code():
    c = client_for(lambda r: httpx.Response(200, json={"order": {"id": "o1", "status": "completed", "code": "123456"}}))
    order = c.order_status("o1")
    assert order.done
    assert order.code == "123456"


def test_cancel_posts_attempt_id():
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content or b"{}")
        return httpx.Response(200, json={"ok": True})

    c = client_for(handler)
    c.cancel("o1", attempt_id="a1")
    assert seen["body"]["attemptId"] == "a1"


def test_wait_code_polls_until_ready(monkeypatch):
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(200, json={"order": {"id": "o1", "status": "pending"}})
        return httpx.Response(200, json={"order": {"id": "o1", "status": "completed", "code": "999"}})

    c = client_for(handler)
    monkeypatch.setattr("time.sleep", lambda _: None)
    assert c.wait_code("o1", timeout=5, poll=0.01) == "999"


def test_wait_code_gives_up_on_failed_order(monkeypatch):
    c = client_for(lambda r: httpx.Response(200, json={"order": {"id": "o1", "status": "cancelled"}}))
    monkeypatch.setattr("time.sleep", lambda _: None)
    with pytest.raises(Sms1024Error) as info:
        c.wait_code("o1", timeout=5, poll=0.01)
    assert info.value.code == "ORDER_FAILED"


def test_wait_code_timeout(monkeypatch):
    c = client_for(lambda r: httpx.Response(200, json={"order": {"id": "o1", "status": "pending"}}))
    monkeypatch.setattr("time.sleep", lambda _: None)
    with pytest.raises(Sms1024Error) as info:
        c.wait_code("o1", timeout=0, poll=0.01)
    assert info.value.code == "TIMEOUT"


# ---------------------------------------------------------------- provider


def provider_for(handler, **kwargs):
    return Sms1024Provider(
        "test-key-not-real",
        country="usa",
        config={},
        client=Sms1024Client("test-key-not-real", transport=httpx.MockTransport(handler)),
        **kwargs,
    )


def test_provider_maps_service_name():
    p = provider_for(lambda r: httpx.Response(200, json={}))
    assert p._service_id("icloud") == "apple"
    assert p._service_id("aws") == "amazon"
    assert p._service_id("poe") == "poe"
    assert p._service_id("amd") == "microsoft"


def test_provider_acquire_full_flow():
    seen = {"quote": None, "order": None}

    def handler(request):
        if request.url.path.endswith("/routes"):
            return httpx.Response(200, json={"routes": [{"id": "r1", "stock": 5, "price": 0.02}]})
        if request.url.path.endswith("/quotes"):
            seen["quote"] = json.loads(request.content)
            return httpx.Response(200, json={"quote": {"id": "q1", "price": 0.02}})
        if request.url.path.endswith("/orders"):
            seen["order"] = json.loads(request.content)
            return httpx.Response(200, json={"order": {"id": "o1", "number": "+1555"}})
        return httpx.Response(404, json={"message": "no route"})

    p = provider_for(handler)
    handle = p.acquire(service="apple")
    assert handle == "o1"
    assert seen["quote"]["service"] == "apple"
    assert seen["quote"]["route"] == "r1", "应该挑库存最多的线路"
    assert seen["order"]["quote"] == "q1"


def test_provider_acquire_without_stock_still_quotes():
    def handler(request):
        if request.url.path.endswith("/routes"):
            return httpx.Response(200, json={"routes": []})
        if request.url.path.endswith("/quotes"):
            body = json.loads(request.content)
            assert "route" not in body, "没库存就不该指定线路"
            return httpx.Response(200, json={"quote": {"id": "q1"}})
        return httpx.Response(200, json={"order": {"id": "o1"}})

    p = provider_for(handler)
    assert p.acquire(service="apple") == "o1"


def test_provider_acquire_bad_order():
    def handler(request):
        if request.url.path.endswith("/routes"):
            return httpx.Response(200, json={"routes": []})
        if request.url.path.endswith("/quotes"):
            return httpx.Response(200, json={"quote": {"id": "q1"}})
        return httpx.Response(200, json={"order": {}})

    p = provider_for(handler)
    with pytest.raises(Sms1024Error) as info:
        p.acquire(service="apple")
    assert info.value.code == "BAD_ORDER"


def test_provider_release_ok_does_nothing():
    called = {"n": 0}

    def handler(request):
        called["n"] += 1
        return httpx.Response(200, json={})

    p = provider_for(handler)
    p.release("o1", ok=True)
    assert called["n"] == 0, "成功就不该调接口"


def test_provider_release_failure_cancels():
    seen = {}

    def handler(request):
        if request.url.path.endswith("/cancel"):
            seen["cancel"] = True
        return httpx.Response(200, json={"ok": True})

    p = provider_for(handler)
    p.release("o1", ok=False)
    assert seen.get("cancel") is True


def test_provider_release_swallows_errors():
    def handler(request):
        raise httpx.ConnectError("down")

    p = provider_for(handler)
    p.release("o1", ok=False)  # 不该抛


def test_provider_replace_returns_new_handle():
    p = provider_for(lambda r: httpx.Response(200, json={"order": {"id": "o2"}}))
    assert p.replace("o1") == "o2"


# ---------------------------------------------------------------- 线路选择


APPLE_ROUTES = [
    {"id": "virtual28", "stock": 90311, "rate": 0, "price": 0.38},
    {"id": "virtual51", "stock": 46832, "rate": 47.47, "price": 0.2},
    {"id": "virtual58", "stock": 0, "rate": None, "price": 0.4},
    {"id": "virtual63", "stock": 360, "rate": 48.56, "price": 0.22},
    {"id": "virtual8", "stock": 34948, "rate": 47.6, "price": 0.2},
    {"id": "route-h", "stock": 948363, "rate": 32.12, "price": 0.2},
]


def test_expected_cost_basic():
    p = provider_for(lambda r: httpx.Response(200, json={}))
    assert p._expected_cost({"price": 0.2, "rate": 50}) == 0.4


def test_expected_cost_missing_rate_uses_assumption():
    p = provider_for(lambda r: httpx.Response(200, json={}))
    cost = p._expected_cost({"price": 0.3, "rate": None})
    assert abs(cost - 0.3 / p.ASSUMED_RATE) < 1e-9


def test_expected_cost_zero_price_is_infinite():
    p = provider_for(lambda r: httpx.Response(200, json={}))
    assert p._expected_cost({"price": 0}) == float("inf")


def test_pick_route_prefers_low_cost_not_high_stock():
    def handler(request):
        if request.url.path.endswith("/routes"):
            return httpx.Response(200, json={"routes": APPLE_ROUTES})
        return httpx.Response(404, json={})

    p = provider_for(handler)
    route_id, _ = p._pick_route("apple", "usa")
    assert route_id == "virtual8", "0.20/0.476 比 route-h 的 0.20/0.3212 便宜"


def test_pick_route_skips_out_of_stock():
    def handler(request):
        return httpx.Response(200, json={"routes": [{"id": "empty", "stock": 0, "rate": 99, "price": 0.01}]})

    p = provider_for(handler)
    assert p._pick_route("apple", "usa") == ("", 0.0)


def test_pick_route_respects_explicit_route():
    p = provider_for(lambda r: httpx.Response(200, json={}), route="virtual63")
    assert p._pick_route("apple", "usa") == ("virtual63", 0.0)


def test_pick_route_survives_api_error():
    def handler(request):
        raise httpx.ConnectError("down")

    p = provider_for(handler)
    assert p._pick_route("apple", "usa") == ("", 0.0)
