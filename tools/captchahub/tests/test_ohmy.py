"""OhMyCaptcha 回归：任务类型映射 + 协议实现。

全部用 MockTransport，不打真服务。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx
import pytest

from captchahub import OhMyCaptchaProvider
from captchahub.kinds import AWS_WAF, HCAPTCHA, IMAGE_GRID, RECAPTCHA_V2, TURNSTILE


def make(handler, **kwargs):
    return OhMyCaptchaProvider(
        "http://127.0.0.1:8901",
        transport=httpx.MockTransport(handler),
        **kwargs,
    )


def test_supports_expected_kinds():
    provider = make(lambda request: httpx.Response(200, json={}))
    for kind in (TURNSTILE, HCAPTCHA, RECAPTCHA_V2, IMAGE_GRID, AWS_WAF):
        assert provider.supports(kind), kind
    # funcaptcha / px 只能做分类，拿不到 token
    assert not provider.supports("funcaptcha")
    assert not provider.supports("px")


def test_turnstile_maps_to_ohmy_task_type():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"errorId": 0, "taskId": "t1"})

    provider = make(handler)
    spec = type("S", (), {"external_type": "TurnstileTaskProxyless"})()
    task = provider._task(TURNSTILE, spec, {"url": "https://x", "sitekey": "0xAAA", "action": "login"})
    assert task["type"] == "TurnstileTaskProxyless"
    assert task["websiteURL"] == "https://x"
    assert task["websiteKey"] == "0xAAA"
    assert task["pageAction"] == "login"


def test_hcaptcha_and_recaptcha_task_types():
    provider = make(lambda request: httpx.Response(200, json={}))
    spec = type("S", (), {"external_type": ""})()
    assert provider._task(HCAPTCHA, spec, {"url": "u", "sitekey": "k"})["type"] == "HCaptchaTaskProxyless"
    assert provider._task(RECAPTCHA_V2, spec, {"url": "u", "sitekey": "k"})["type"] == "RecaptchaV2TaskProxyless"


@pytest.mark.parametrize(
    "family,expected",
    [
        ("hcaptcha", "HCaptchaClassification"),
        ("recaptcha", "ReCaptchaV2Classification"),
        ("funcaptcha", "FunCaptchaClassification"),
        ("arkose", "FunCaptchaClassification"),
        ("aws", "AwsClassification"),
    ],
)
def test_image_grid_family_routing(family, expected):
    provider = make(lambda request: httpx.Response(200, json={}))
    spec = type("S", (), {"external_type": ""})()
    task = provider._task(IMAGE_GRID, spec, {"family": family, "image": "BASE64", "question": "选红绿灯"})
    assert task["type"] == expected
    assert task["image"] == "BASE64"
    assert task["question"] == "选红绿灯"


def test_image_grid_defaults_to_recaptcha_classification():
    provider = make(lambda request: httpx.Response(200, json={}))
    spec = type("S", (), {"external_type": ""})()
    assert provider._task(IMAGE_GRID, spec, {"image": "x"})["type"] == "ReCaptchaV2Classification"


def test_solve_returns_token():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/createTask"):
            return httpx.Response(200, json={"errorId": 0, "taskId": "abc"})
        return httpx.Response(200, json={"errorId": 0, "status": "ready", "solution": {"token": "TOKEN123"}})

    provider = make(handler)
    spec = type("S", (), {"external_type": "TurnstileTaskProxyless"})()
    result = provider.solve(TURNSTILE, spec, {"url": "https://x", "sitekey": "k"}, timeout=5)
    assert result.ok
    assert result.token == "TOKEN123"
    assert calls[0].endswith("/createTask")


def test_solve_handles_error_id():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"errorId": 1, "errorCode": "ERROR_KEY_DOES_NOT_EXIST", "errorDescription": "bad key"})

    provider = make(handler)
    spec = type("S", (), {"external_type": "TurnstileTaskProxyless"})()
    result = provider.solve(TURNSTILE, spec, {"url": "https://x", "sitekey": "k"}, timeout=5)
    assert not result.ok
    assert "ERROR_KEY_DOES_NOT_EXIST" in str(result.detail)


def test_solve_returns_structured_result_for_classification():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/createTask"):
            return httpx.Response(200, json={"errorId": 0, "taskId": "c1"})
        return httpx.Response(
            200,
            json={"errorId": 0, "status": "ready", "solution": {"objects": [1, 3, 5]}},
        )

    provider = make(handler)
    spec = type("S", (), {"external_type": ""})()
    result = provider.solve(IMAGE_GRID, spec, {"family": "recaptcha", "image": "x"}, timeout=5)
    assert result.ok
    assert result.token == "", "分类任务没有 token"
    assert result.detail["solution"]["objects"] == [1, 3, 5]


def test_unreachable_returns_unavailable():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    provider = make(handler)
    spec = type("S", (), {"external_type": "TurnstileTaskProxyless"})()
    result = provider.solve(TURNSTILE, spec, {"url": "https://x", "sitekey": "k"}, timeout=5)
    assert not result.ok
    assert "连不上" in str(result.detail)


def test_health_ok():
    provider = make(lambda request: httpx.Response(200, json={"status": "ok"}))
    assert provider.health()["ok"] is True


def test_balance_ok():
    provider = make(lambda request: httpx.Response(200, json={"errorId": 0, "balance": 99999}))
    payload = provider.balance()
    assert payload["ok"] is True
    assert payload["balance"] == 99999


def test_balance_reports_error():
    provider = make(lambda request: httpx.Response(200, json={"errorId": 1, "errorCode": "X"}))
    assert provider.balance()["ok"] is False


def test_default_base_is_local_8901():
    provider = OhMyCaptchaProvider()
    assert provider.base == "http://127.0.0.1:8901"


def test_name_is_ohmycaptcha():
    assert OhMyCaptchaProvider().name == "ohmycaptcha"
