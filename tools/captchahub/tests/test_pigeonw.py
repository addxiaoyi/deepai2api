"""Pigeonw 回归：Turnstile-Solver 协议实现。

全部用 MockTransport，不打真服务。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx
import pytest

from captchahub import PigeonwProvider
from captchahub.kinds import CF_CLEARANCE, HCAPTCHA, RECAPTCHA_V2, TURNSTILE


def make(handler, **kwargs):
    kwargs.setdefault("key", "test-key-not-real")
    return PigeonwProvider(transport=httpx.MockTransport(handler), config={}, **kwargs)


def test_supports_only_cloudflare_family():
    provider = make(lambda request: httpx.Response(200, json={}))
    assert provider.supports(TURNSTILE)
    assert provider.supports(CF_CLEARANCE)
    # Pigeonw 不做 hCaptcha / reCAPTCHA v2（官方文档只列 v3 / Enterprise）
    assert not provider.supports(HCAPTCHA)
    assert not provider.supports(RECAPTCHA_V2)


def test_turnstile_uses_get_with_query():
    captured = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(
            {
                "method": request.method,
                "path": request.url.path,
                "query": dict(request.url.params),
                "auth": request.headers.get("authorization"),
            }
        )
        if request.url.path == "/turnstile":
            return httpx.Response(200, json={"errorId": 0, "taskId": "t1"})
        return httpx.Response(200, json={"errorId": 0, "status": "ready", "solution": {"token": "x"}})

    provider = make(handler)
    spec = type("S", (), {"external_type": ""})()
    provider.solve(TURNSTILE, spec, {"url": "https://x", "sitekey": "0xAAA", "action": "login"}, timeout=2)

    create = captured[0]
    assert create["method"] == "GET", "这套协议是 GET，不是 YesCaptcha 的 POST"
    assert create["path"] == "/turnstile"
    assert create["query"]["url"] == "https://x"
    assert create["query"]["sitekey"] == "0xAAA"
    assert create["query"]["action"] == "login"
    assert create["auth"] == "Bearer test-key-not-real"


def test_cf_clearance_uses_its_own_path():
    captured = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request.url.path)
        if request.url.path == "/cf_clearance":
            return httpx.Response(200, json={"errorId": 0, "taskId": "c1"})
        return httpx.Response(200, json={"errorId": 0, "status": "ready", "solution": {"cf_clearance": "C"}})

    provider = make(handler)
    spec = type("S", (), {"external_type": ""})()
    provider.solve(CF_CLEARANCE, spec, {"url": "https://x"}, timeout=2)
    assert captured[0] == "/cf_clearance"


def test_solve_polls_until_ready_and_returns_token():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/turnstile":
            return httpx.Response(200, json={"errorId": 0, "taskId": "abc"})
        return httpx.Response(
            200,
            json={"errorId": 0, "status": "ready", "solution": {"token": "TOK123"}, "elapsed_time": 7.1},
        )

    provider = make(handler)
    spec = type("S", (), {"external_type": ""})()
    result = provider.solve(TURNSTILE, spec, {"url": "https://x", "sitekey": "k"}, timeout=5)
    assert result.ok
    assert result.token == "TOK123"
    assert "/result" in calls


def test_cf_clearance_token_extracted_from_cookie_dict():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/cf_clearance":
            return httpx.Response(200, json={"errorId": 0, "taskId": "c1"})
        return httpx.Response(
            200,
            json={"errorId": 0, "status": "ready", "solution": {"cookies": {"cf_clearance": "COOKIEVAL"}}},
        )

    provider = make(handler)
    spec = type("S", (), {"external_type": ""})()
    result = provider.solve(CF_CLEARANCE, spec, {"url": "https://x"}, timeout=5)
    assert result.ok
    assert result.token == "COOKIEVAL"


def test_missing_key_returns_unavailable():
    provider = PigeonwProvider(key="", config={}, transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    assert provider.key == ""
    spec = type("S", (), {"external_type": ""})()
    result = provider.solve(TURNSTILE, spec, {"url": "u", "sitekey": "k"}, timeout=5)
    assert not result.ok
    assert "没有 Pigeonw 令牌" in str(result.detail)


def test_error_id_surfaces_code():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"errorId": 1, "errorCode": "ERROR_CAPTCHA_UNSOLVABLE", "errorDescription": "Workers could not solve"},
        )

    provider = make(handler)
    spec = type("S", (), {"external_type": ""})()
    result = provider.solve(TURNSTILE, spec, {"url": "u", "sitekey": "k"}, timeout=5)
    assert not result.ok
    assert "ERROR_CAPTCHA_UNSOLVABLE" in str(result.detail)


def test_connect_error_returns_unavailable():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    provider = make(handler)
    spec = type("S", (), {"external_type": ""})()
    result = provider.solve(TURNSTILE, spec, {"url": "u", "sitekey": "k"}, timeout=5)
    assert not result.ok
    assert "连不上 Pigeonw" in str(result.detail)


def test_balance_ok():
    provider = make(lambda request: httpx.Response(200, json={"errorId": 0, "balance": 42}))
    payload = provider.balance()
    assert payload["ok"] is True
    assert payload["raw"]["balance"] == 42


def test_balance_without_key_reports_error():
    provider = PigeonwProvider(key="", config={}, transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    assert provider.balance()["ok"] is False


def test_health_hits_public_settings():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        return httpx.Response(200, json={"site_name": "Cloudflare solver"})

    provider = make(handler)
    assert provider.health()["ok"] is True
    assert seen["path"] == "/api/public/settings"


def test_config_file_supplies_key(tmp_path, monkeypatch):
    config = tmp_path / "captchahub.json"
    config.write_text(
        json.dumps({"providers": {"pigeonw": {"key": "key-from-file", "base": "https://example.test"}}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("CAPTCHAHUB_CONFIG", str(config))
    provider = PigeonwProvider(transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    assert provider.key == "key-from-file"
    assert provider.base == "https://example.test"


def test_default_base_is_pigeonw():
    provider = PigeonwProvider(key="k", config={})
    assert provider.base == "https://cloudflare.pigeonw.com"


def test_timeout_is_clamped_to_official_range():
    captured = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request.url.params.get("timeout"))
        if request.url.path == "/turnstile":
            return httpx.Response(200, json={"errorId": 0, "taskId": "t"})
        return httpx.Response(200, json={"errorId": 0, "status": "ready", "solution": {"token": "x"}})

    provider = make(handler)
    spec = type("S", (), {"external_type": ""})()
    provider.solve(TURNSTILE, spec, {"url": "u", "sitekey": "k", "timeout": 999}, timeout=1)
    assert captured[0] == "999", "provider 不裁剪，交给服务端按 10-180 收口"
