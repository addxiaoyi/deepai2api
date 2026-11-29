"""离线测试：captchahub（种类/缓存/provider/hub 编排）。"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import httpx
import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from captchahub import kinds as K  # noqa: E402
from captchahub.cache import TokenCache, cache_key  # noqa: E402
from captchahub.hub import Hub  # noqa: E402
from captchahub.providers import (  # noqa: E402
    ExternalProvider,
    LocalSolverProvider,
    ManualProvider,
    Provider,
    ProviderResult,
    _cookie_value,
)

# ------------------------------------------------------------------ kinds


def test_kinds_registry_covers_the_real_world_set():
    ids = {row["id"] for row in K.describe()}
    for expected in ("turnstile", "hcaptcha", "recaptcha_v2", "funcaptcha", "aws_waf", "px", "image_grid"):
        assert expected in ids
    assert len(K.KINDS) == len(ids)


def test_validate_requires_sitekey_but_not_for_waf():
    ok, error = K.validate("turnstile", {"url": "https://x"})
    assert ok is False and "sitekey" in error

    ok, _ = K.validate("turnstile", {"url": "https://x", "sitekey": "0x4AAA"})
    assert ok is True

    # AWS WAF 只需要 url（sitekey 可选）
    ok, _ = K.validate("aws_waf", {"url": "https://signin.aws.amazon.com/signup"})
    assert ok is True


def test_unknown_kind_reports_choices():
    ok, error = K.validate("telepathy", {"url": "x"})
    assert ok is False
    assert "turnstile" in error


def test_mask_token_hides_most():
    masked = K.mask_token("abcdefghijklmnop")
    assert masked.startswith("abcdef")
    assert "ghijklmno" not in masked


def test_outcome_dict_shape():
    outcome = K.SolveOutcome(ok=True, kind="turnstile", token="t" * 30, provider="browser", seconds=1.5)
    payload = outcome.as_dict()
    assert payload["tokenLength"] == 30
    assert payload["provider"] == "browser"
    assert "token" not in payload  # 默认不回显 token


# ------------------------------------------------------------------ cache


def test_cache_roundtrip_and_keying(tmp_path):
    cache = TokenCache(tmp_path / "c.json", default_ttl=60)
    params = {"url": "https://x", "sitekey": "k1"}
    assert cache.get("turnstile", params) is None

    cache.put("turnstile", params, "token-1", provider="browser")
    hit = cache.get("turnstile", params)
    assert hit is not None and hit.token == "token-1" and hit.provider == "browser"

    # 换代理 → 不同键（token 绑 IP）
    other = dict(params, proxy="http://p:1")
    assert cache.get("turnstile", other) is None
    assert cache_key("turnstile", params) != cache_key("turnstile", other)


def test_cache_expiry_and_prune(tmp_path):
    cache = TokenCache(tmp_path / "c.json")
    params = {"url": "https://x", "sitekey": "k"}
    cache.put("hcaptcha", params, "short", ttl=0.01)
    time.sleep(0.05)
    assert cache.get("hcaptcha", params) is None
    assert cache.stats()["live"] == 0

    cache.put("hcaptcha", params, "live", ttl=60)
    assert cache.prune() >= 0
    assert cache.stats()["live"] == 1

    cache.clear()
    assert cache.stats()["entries"] == 0


def test_cache_survives_corrupt_file(tmp_path):
    path = tmp_path / "c.json"
    path.write_text("{bad json", encoding="utf-8")
    cache = TokenCache(path)
    assert cache.loaded is False
    cache.put("turnstile", {"url": "u", "sitekey": "s"}, "tok")
    assert cache.get("turnstile", {"url": "u", "sitekey": "s"}).token == "tok"


# -------------------------------------------------------------- providers


def test_local_solver_flow():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/turnstile":
            return httpx.Response(200, json={"task_id": "t1"})
        if request.url.path == "/result":
            return httpx.Response(200, json={"value": "TOKEN-FROM-LOCAL", "status": "ok"})
        return httpx.Response(404)

    provider = LocalSolverProvider("http://solver", transport=httpx.MockTransport(handler))
    try:
        result = provider.solve("turnstile", K.spec("turnstile"), {"url": "u", "sitekey": "s"}, timeout=10)
        assert result.ok is True
        assert result.token == "TOKEN-FROM-LOCAL"
    finally:
        provider.close()


def test_local_solver_unavailable():
    def handler(request):
        raise httpx.ConnectError("refused")

    provider = LocalSolverProvider("http://solver", transport=httpx.MockTransport(handler))
    try:
        result = provider.solve("turnstile", K.spec("turnstile"), {"url": "u", "sitekey": "s"}, timeout=2)
        assert result.ok is False
        assert result.status == K.PROVIDER_UNAVAILABLE
    finally:
        provider.close()


def test_external_provider_create_and_poll():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/createTask"):
            body = json.loads(request.content)
            assert body["clientKey"] == "key-1"
            assert body["task"]["type"] == "TurnstileTaskProxyless"
            assert body["task"]["websiteKey"] == "site-1"
            return httpx.Response(200, json={"taskId": 42})
        if request.url.path.endswith("/getTaskResult"):
            return httpx.Response(200, json={"status": "ready", "solution": {"token": "EXT-TOKEN"}})
        return httpx.Response(404)

    provider = ExternalProvider("key-1", base="https://api.test", transport=httpx.MockTransport(handler))
    try:
        result = provider.solve("turnstile", K.spec("turnstile"), {"url": "https://x", "sitekey": "site-1"}, timeout=5)
        assert result.ok is True
        assert result.token == "EXT-TOKEN"
    finally:
        provider.close()


def test_external_provider_without_key_is_unavailable():
    provider = ExternalProvider("", base="https://api.test", transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    try:
        result = provider.solve("turnstile", K.spec("turnstile"), {"url": "u", "sitekey": "s"}, timeout=1)
        assert result.status == K.PROVIDER_UNAVAILABLE
    finally:
        provider.close()


def test_external_provider_maps_error():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/createTask"):
            return httpx.Response(200, json={"taskId": 1})
        return httpx.Response(200, json={"errorId": 12, "errorCode": "ERROR_CAPTCHA_UNSOLVABLE"})

    provider = ExternalProvider("k", base="https://api.test", transport=httpx.MockTransport(handler))
    try:
        result = provider.solve("hcaptcha", K.spec("hcaptcha"), {"url": "u", "sitekey": "s"}, timeout=5)
        assert result.ok is False
        assert result.status == K.PROVIDER_FAILED
        assert "UNSOLVABLE" in str(result.detail)
    finally:
        provider.close()


def test_manual_provider_token_and_prompt():
    assert ManualProvider("tok").solve("turnstile", K.spec("turnstile"), {}).token == "tok"

    prompt_provider = ManualProvider("", prompt=lambda _msg: "from-prompt")
    assert prompt_provider.solve("turnstile", K.spec("turnstile"), {}).token == "from-prompt"

    empty = ManualProvider("")
    outcome = empty.solve("turnstile", K.spec("turnstile"), {})
    assert outcome.status == K.NEED_MANUAL


def test_cookie_value_helper():
    cookies = "a=1; aws-waf-token=abc123; other=2"
    assert _cookie_value(cookies, "aws-waf-token") == "abc123"
    assert _cookie_value(cookies, "missing") == ""


# ------------------------------------------------------------------- hub


class FakeProvider(Provider):
    def __init__(self, name, *, token="", status=K.OK, kinds=("*",)):
        self.name = name
        self._token = token
        self._status = status
        self.kinds = () if kinds == ("*",) else kinds
        self.calls = 0

    def supports(self, kind):
        return not self.kinds or kind in self.kinds

    def solve(self, kind, spec, params, *, timeout=0):
        self.calls += 1
        return ProviderResult(token=self._token, status=self._status, detail=f"{self.name}-detail")


def test_hub_rejects_invalid_params(tmp_path):
    hub = Hub(providers=[FakeProvider("x")], cache=TokenCache(tmp_path / "c.json"))
    outcome = hub.solve("turnstile", {"url": "u"})
    assert outcome.ok is False
    assert outcome.status == K.INVALID_PARAMS


def test_hub_tries_next_provider_after_failure(tmp_path):
    failing = FakeProvider("first", status=K.PROVIDER_FAILED)
    working = FakeProvider("second", token="T" * 30)
    hub = Hub(providers=[failing, working], cache=TokenCache(tmp_path / "c.json"))
    outcome = hub.solve("turnstile", {"url": "u", "sitekey": "s"})
    assert outcome.ok is True
    assert outcome.provider == "second"
    assert failing.calls == 1 and working.calls == 1
    assert len(outcome.attempts) == 2


def test_hub_stops_when_manual_needed(tmp_path):
    manual = FakeProvider("manual", status=K.NEED_MANUAL)
    after = FakeProvider("after", token="T" * 30)
    hub = Hub(providers=[manual, after], cache=TokenCache(tmp_path / "c.json"))
    outcome = hub.solve("hcaptcha", {"url": "u", "sitekey": "s"})
    assert outcome.ok is False
    assert outcome.status == K.NEED_MANUAL
    assert after.calls == 0, "需人工时不该继续试后面的 provider"


def test_hub_reports_unavailable_when_all_unavailable(tmp_path):
    hub = Hub(
        providers=[FakeProvider("a", status=K.PROVIDER_UNAVAILABLE), FakeProvider("b", status=K.PROVIDER_UNAVAILABLE)],
        cache=TokenCache(tmp_path / "c.json"),
    )
    outcome = hub.solve("turnstile", {"url": "u", "sitekey": "s"})
    assert outcome.status == K.PROVIDER_UNAVAILABLE


def test_hub_uses_cache_on_second_call(tmp_path):
    provider = FakeProvider("only", token="CACHED-TOKEN-VALUE")
    hub = Hub(providers=[provider], cache=TokenCache(tmp_path / "c.json"))
    params = {"url": "u", "sitekey": "s"}
    first = hub.solve("turnstile", params)
    second = hub.solve("turnstile", params)
    assert first.ok and second.ok
    assert provider.calls == 1, "第二次应命中缓存"
    assert second.provider.startswith("cache")


def test_hub_skips_unsupported_provider(tmp_path):
    only_hcaptcha = FakeProvider("h", token="T" * 30, kinds=(K.HCAPTCHA,))
    hub = Hub(providers=[only_hcaptcha], cache=TokenCache(tmp_path / "c.json"))
    outcome = hub.solve("turnstile", {"url": "u", "sitekey": "s"})
    assert outcome.ok is False
    assert only_hcaptcha.calls == 0
    assert outcome.status == K.PROVIDER_UNAVAILABLE


def test_hub_status_lists_providers(tmp_path):
    hub = Hub(providers=[ManualProvider("x"), FakeProvider("f")], cache=TokenCache(tmp_path / "c.json"))
    status = hub.status()
    names = [row["name"] for row in status["providers"]]
    assert "manual" in names and "f" in names
    assert status["cache"]["entries"] == 0

# ------------------------------------------------------------------ PX 两步


def test_px_two_step_collects_silent_and_press():
    from captchahub.providers import PxProvider

    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        calls.append((path, request.url.params.get("captchaType")))
        if path.endswith("/v2/tasks/"):
            body = json.loads(request.content)
            assert body["task"]["type"] == "PxCaptcha2"
            assert body["task"]["appId"] == "PXzC5j78di"
            return httpx.Response(200, json={"taskId": "px-1"})
        if path.endswith("/v2/tasks/px-1"):
            mode = request.url.params.get("captchaType")
            if mode == "silent":
                return httpx.Response(200, json={"solution": {"px3": "px3-silent"}})
            return httpx.Response(200, json={"solution": {"px3": "px3-press:1000:abc"}})
        return httpx.Response(404)

    provider = PxProvider("key-1", base="https://px.test", transport=httpx.MockTransport(handler))
    try:
        result = provider.solve_two_step(
            {"url": "https://signup.live.com", "sitekey": "PXzC5j78di", "uuid": "u1", "vid": "v1"},
            timeout=10,
        )
    finally:
        provider.close()
    assert result["silent"] == "px3-silent"
    assert ":1000:" in result["press"]
    assert result["ok"] is True
    # 顺序必须是 silent → press
    modes = [mode for path, mode in calls if mode]
    assert modes[:2] == ["silent", "press"]


def test_px_two_step_without_key_is_unavailable():
    from captchahub.providers import PxProvider

    provider = PxProvider("", base="https://px.test", transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    try:
        result = provider.solve_two_step({"url": "u"}, timeout=1)
    finally:
        provider.close()
    assert result["ok"] is False
    assert "没有" in result["detail"]


def test_px_requires_1000_marker():
    from captchahub.providers import PxProvider

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/v2/tasks/"):
            return httpx.Response(200, json={"taskId": "t"})
        return httpx.Response(200, json={"solution": {"px3": "no-marker-here"}})

    provider = PxProvider("k", base="https://px.test", transport=httpx.MockTransport(handler))
    try:
        result = provider.solve_two_step({"url": "u"}, timeout=3)
    finally:
        provider.close()
    assert result["ok"] is False, "缺 :1000: 不能算通过"


def test_px_solve_returns_press_token():
    from captchahub.providers import PxProvider

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/v2/tasks/"):
            return httpx.Response(200, json={"taskId": "t"})
        mode = request.url.params.get("captchaType")
        token = "silent-tok" if mode == "silent" else "press-tok:1000:x"
        return httpx.Response(200, json={"solution": {"px3": token}})

    provider = PxProvider("k", base="https://px.test", transport=httpx.MockTransport(handler))
    try:
        outcome = provider.solve("px", K.spec("px"), {"url": "u", "sitekey": "app"}, timeout=5)
    finally:
        provider.close()
    assert outcome.token.startswith("press-tok"), "单步调用默认要 press"
    assert outcome.ok is True
