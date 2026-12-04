"""腾讯防水墙（tcaptcha）：task 构造 + 双字段 ticket/randstr 解析。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx
import pytest

from captchahub.kinds import SPECS, TENCENT
from captchahub.providers import ExternalProvider


def _client(handler):
    return ExternalProvider(client_key="test-key", transport=httpx.MockTransport(handler))


def test_tencent_spec_registered():
    spec = SPECS[TENCENT]
    assert spec.external_type == "TencentTaskProxyless"
    assert spec.required == ("url",)          # sitekey 可留空
    assert spec.token_field == "ticket"


def test_supports_tencent():
    assert ExternalProvider(client_key="k").supports(TENCENT)


def test_task_omits_empty_sitekey_for_tencent():
    provider = ExternalProvider(client_key="k", transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})))
    task = provider._task(TENCENT, SPECS[TENCENT], {"url": "https://x/login"})
    assert task["type"] == "TencentTaskProxyless"
    assert task["websiteURL"] == "https://x/login"
    assert "websiteKey" not in task, "腾讯的 sitekey 留空时不该发空字段"


def test_task_keeps_sitekey_for_other_kinds():
    from captchahub.kinds import SPECS as S, TURNSTILE

    provider = ExternalProvider(client_key="k", transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})))
    task = provider._task(TURNSTILE, S[TURNSTILE], {"url": "https://x", "sitekey": "0xAAA"})
    assert task["websiteKey"] == "0xAAA"


def test_solve_returns_ticket_and_randstr():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/createTask"):
            return httpx.Response(200, json={"errorId": 0, "taskId": "t-1"})
        calls["n"] += 1
        return httpx.Response(200, json={
            "errorId": 0, "status": "ready",
            "solution": {"ticket": "tr03ABC", "randstr": "@xyz"},
        })

    result = _client(handler).solve(TENCENT, SPECS[TENCENT], {"url": "https://x/login"}, timeout=10)
    assert result.ok
    assert result.token == "tr03ABC#@xyz"


def test_solve_fails_when_ticket_missing():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/createTask"):
            return httpx.Response(200, json={"taskId": "t-2"})
        return httpx.Response(200, json={"status": "ready", "solution": {"randstr": "@x"}})

    result = _client(handler).solve(TENCENT, SPECS[TENCENT], {"url": "https://x"}, timeout=5)
    assert not result.ok


def test_solve_without_key_is_unavailable():
    provider = ExternalProvider(client_key="", transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})))
    result = provider.solve(TENCENT, SPECS[TENCENT], {"url": "https://x"}, timeout=5)
    assert not result.ok
    assert "CAPTCHA_KEY" in str(result.detail)

def test_task_sends_appid_when_given():
    provider = ExternalProvider(client_key="k", transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})))
    task = provider._task(TENCENT, SPECS[TENCENT], {"url": "https://x/login", "app_id": "199999164"})
    assert task["appId"] == "199999164"


def test_task_omits_appid_when_empty():
    provider = ExternalProvider(client_key="k", transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})))
    task = provider._task(TENCENT, SPECS[TENCENT], {"url": "https://x/login"})
    assert "appId" not in task
