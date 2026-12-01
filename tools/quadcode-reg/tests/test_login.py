"""离线测试：Neteragen 协议层（登录/资料/促销码/池记录）。"""

from __future__ import annotations

import sys
from pathlib import Path

import httpx
import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from quadcode_reg import login as L  # noqa: E402


def tr(handler):
    return httpx.MockTransport(handler)


# ---------------------------------------------------------------- check

def test_check_ok():
    got = L.check(transport=tr(lambda r: httpx.Response(200, json={"data": {"message": "API v1 is working!!!"}})))
    assert "working" in got["data"]["message"]


# ---------------------------------------------------------------- login

def test_login_success_returns_token():
    payload = {"data": {"token": "tok-abc", "id": 7, "balance": 12.5}, "status": 200}
    session = L.login("a@b.c", "pw", transport=tr(lambda r: httpx.Response(200, json=payload)))
    assert session.ok and session.token == "tok-abc"
    assert session.profile["balance"] == 12.5


def test_login_accepts_access_token_key():
    payload = {"data": {"access_token": "tok-xyz"}}
    session = L.login("a@b.c", "pw", transport=tr(lambda r: httpx.Response(200, json=payload)))
    assert session.token == "tok-xyz"


def test_login_sends_login_and_password_fields():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        seen.update(json.loads(request.content))
        return httpx.Response(200, json={"data": {"token": "t"}})

    L.login("user@x.y", "secret", transport=tr(handler))
    assert seen == {"login": "user@x.y", "password": "secret"}, "后端要的是 login 字段，不是 email"


def test_login_400_is_bad_request():
    with pytest.raises(L.ApiError) as captured:
        L.login("a@b.c", "pw", transport=tr(lambda r: httpx.Response(400, json={"data": {"message": "login and password are required"}})))
    assert captured.value.kind == "neteragen_bad_request"
    assert captured.value.status == 400


def test_login_401_is_invalid_credentials():
    with pytest.raises(L.ApiError) as captured:
        L.login("a@b.c", "pw", transport=tr(lambda r: httpx.Response(401, json={"data": {"message": "Invalid credentials"}})))
    assert captured.value.kind == "neteragen_invalid_credentials"


def test_login_429_is_rate_limited():
    with pytest.raises(L.ApiError) as captured:
        L.login("a@b.c", "pw", transport=tr(lambda r: httpx.Response(429)))
    assert captured.value.kind == "neteragen_rate_limited"


# ---------------------------------------------------------------- profile

def test_profile_requires_token():
    with pytest.raises(L.ApiError) as captured:
        L.profile("")
    assert captured.value.kind == "neteragen_no_token"


def test_profile_sends_bearer_and_query():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("authorization")
        seen["params"] = dict(request.url.params)
        return httpx.Response(200, json={"data": {"username": "u"}})

    got = L.profile("tok-1", transport=tr(handler))
    assert seen["auth"] == "Bearer tok-1"
    assert seen["params"]["platform"] == "linux"
    assert got["data"]["username"] == "u"


def test_profile_401_is_unauthorized():
    with pytest.raises(L.ApiError) as captured:
        L.profile("tok", transport=tr(lambda r: httpx.Response(401)))
    assert captured.value.kind == "neteragen_unauthorized"


# ---------------------------------------------------------------- promo

def test_promo_payload_shape():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        seen.update(json.loads(request.content))
        return httpx.Response(200, json={"data": {"valid": True, "discount": 3}})

    got = L.validate_promo("tok", "SAVE20", transport=tr(handler))
    assert seen == {"code": "SAVE20", "service_type": "LLM", "amount": 10.0}
    assert got["ok"] is True


def test_promo_invalid_returns_not_ok():
    got = L.validate_promo("tok", "NOPE", transport=tr(lambda r: httpx.Response(400, json={"data": {"message": "invalid"}})))
    assert got["ok"] is False


# ---------------------------------------------------------------- 池记录

def test_pool_record_points_at_cloud_api():
    record = L.pool_record(L.Session(login="a@b.c", token="tok-1"))
    assert record["apiBase"] == L.API_BASE
    assert record["apiKey"] == "tok-1"
    assert record["label"] == "quadcode:a@b.c"
