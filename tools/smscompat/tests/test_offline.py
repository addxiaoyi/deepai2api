"""sms-activate 兼容 provider 的离线测试。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx
import pytest

from smscompat import PRESETS, SmsActivateCompatProvider


def make(handler, **kwargs):
    kwargs.setdefault("base", "https://api.grizzlysms.com")
    kwargs.setdefault("api_key", "test-key-not-real")
    kwargs.setdefault("country", "0")
    return SmsActivateCompatProvider(transport=httpx.MockTransport(handler), **kwargs)


def test_presets_cover_known_platforms():
    for name in ("grizzlysms", "tiger-sms", "smshub", "sms-activate"):
        assert name in PRESETS
        assert PRESETS[name].startswith("https://")


def test_requires_base():
    with pytest.raises(Exception) as info:
        SmsActivateCompatProvider("k", base="")
    assert "base" in str(info.value)


def test_balance_ok():
    p = make(lambda r: httpx.Response(200, text="ACCESS_BALANCE:12.34"))
    payload = p.balance()
    assert payload["ok"] is True
    assert payload["balance"] == 12.34


def test_balance_error_text():
    p = make(lambda r: httpx.Response(200, text="NO_KEY"))
    assert p.balance()["ok"] is False


def test_acquire_parses_access_number():
    def handler(request):
        assert request.url.params["action"] == "getNumber"
        assert request.url.params["service"] == "ot"
        return httpx.Response(200, text="ACCESS_NUMBER:12345:+15551234567")

    p = make(handler)
    number = p.acquire(service="apple")
    assert number == "+15551234567"
    assert p._ids[number] == "12345"


def test_acquire_service_mapping():
    seen = {}

    def handler(request):
        seen["service"] = request.url.params["service"]
        return httpx.Response(200, text="ACCESS_NUMBER:1:+1")

    p = make(handler)
    p.acquire(service="google")
    assert seen["service"] == "go", "google 应该映射成 go"


def test_acquire_service_mapping_override():
    seen = {}

    def handler(request):
        seen["service"] = request.url.params["service"]
        return httpx.Response(200, text="ACCESS_NUMBER:1:+1")

    p = make(handler, services={"apple": "apple_custom"})
    p.acquire(service="apple")
    assert seen["service"] == "apple_custom"


def test_acquire_failure():
    p = make(lambda r: httpx.Response(200, text="NO_NUMBERS"))
    with pytest.raises(Exception) as info:
        p.acquire(service="apple")
    assert "NO_NUMBERS" in str(info.value)


def test_wait_code_ok(monkeypatch):
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if request.url.params["action"] == "getNumber":
            return httpx.Response(200, text="ACCESS_NUMBER:1:+1555")
        if calls["n"] < 3:
            return httpx.Response(200, text="STATUS_WAIT_CODE")
        return httpx.Response(200, text="STATUS_OK:654321")

    monkeypatch.setattr("time.sleep", lambda _: None)
    p = make(handler)
    number = p.acquire(service="apple")
    assert p.wait_code(number, timeout=5, poll=0.01) == "654321"


def test_wait_code_cancelled(monkeypatch):
    def handler(request):
        if request.url.params["action"] == "getNumber":
            return httpx.Response(200, text="ACCESS_NUMBER:1:+1555")
        return httpx.Response(200, text="STATUS_CANCEL")

    monkeypatch.setattr("time.sleep", lambda _: None)
    p = make(handler)
    number = p.acquire(service="apple")
    with pytest.raises(Exception) as info:
        p.wait_code(number, timeout=5, poll=0.01)
    assert "已取消" in str(info.value)


def test_wait_code_timeout(monkeypatch):
    def handler(request):
        if request.url.params["action"] == "getNumber":
            return httpx.Response(200, text="ACCESS_NUMBER:1:+1555")
        return httpx.Response(200, text="STATUS_WAIT_CODE")

    monkeypatch.setattr("time.sleep", lambda _: None)
    p = make(handler)
    number = p.acquire(service="apple")
    with pytest.raises(Exception) as info:
        p.wait_code(number, timeout=0, poll=0.01)
    assert "超时" in str(info.value)


def test_release_success_sets_status_6():
    seen = {}

    def handler(request):
        if request.url.params["action"] == "getNumber":
            return httpx.Response(200, text="ACCESS_NUMBER:1:+1555")
        seen["status"] = request.url.params.get("status")
        return httpx.Response(200, text="ACCESS_READY")

    p = make(handler)
    number = p.acquire(service="apple")
    p.release(number, ok=True)
    assert seen["status"] == "6"


def test_release_failure_sets_status_8():
    seen = {}

    def handler(request):
        if request.url.params["action"] == "getNumber":
            return httpx.Response(200, text="ACCESS_NUMBER:1:+1555")
        seen["status"] = request.url.params.get("status")
        return httpx.Response(200, text="ACCESS_READY")

    p = make(handler)
    number = p.acquire(service="apple")
    p.release(number, ok=False)
    assert seen["status"] == "8"


def test_release_unknown_number_is_noop():
    called = {"n": 0}

    def handler(request):
        called["n"] += 1
        return httpx.Response(200, text="ok")

    p = make(handler)
    p.release("+1999", ok=False)
    assert called["n"] == 0


def test_release_swallows_network_errors():
    def handler(request):
        if request.url.params["action"] == "getNumber":
            return httpx.Response(200, text="ACCESS_NUMBER:1:+1555")
        raise httpx.ConnectError("down")

    p = make(handler)
    number = p.acquire(service="apple")
    p.release(number, ok=False)  # 不该抛


def test_name_includes_host():
    p = make(lambda r: httpx.Response(200, text=""))
    assert "grizzlysms" in p.name


def test_http_error_with_empty_body_raises():
    p = make(lambda r: httpx.Response(500, text=""))
    with pytest.raises(Exception) as info:
        p.balance()
    assert "500" in str(info.value)
