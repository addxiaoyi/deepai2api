"""离线测试：keyreg（目标登记 / JSON 取值 / 浏览器流程编排）。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from keyreg import targets as Z  # noqa: E402

# ------------------------------------------------------------------ 登记表


def test_targets_cover_the_free_tier_shortlist():
    ids = set(Z.TARGETS)
    for expected in ("openrouter", "deepinfra", "groq", "mistral", "nvidia"):
        assert expected in ids


def test_unknown_target_is_typed_error():
    with pytest.raises(Z.KeyRegError) as captured:
        Z.target("telepathy")
    assert captured.value.kind == "keyreg_unknown_target"


def test_capability_reports_captcha_and_key_support():
    cap = Z.capability("openrouter")
    assert cap["captcha"] == "clerk_action_blocked", "OpenRouter 的拦截原因要写进能力"
    assert cap["canCreateKey"] is True
    assert "sign-up" in cap["signupUrl"]

    nvidia = Z.capability("nvidia")
    assert nvidia["canCreateKey"] is False, "NVIDIA 建 Key 在组织页，先只做注册"


# ------------------------------------------------------------------ 取值


def test_dig_handles_nested_and_index_paths():
    payload = {"data": {"items": [{"token": "tok-1"}], "key": "k"}, "key": "top"}
    assert Z.dig(payload, "key") == "top"
    assert Z.dig(payload, "data.key") == "k"
    assert Z.dig(payload, "data.items[0].token") == "tok-1"
    assert Z.dig(payload, "data.items[3].token") is None
    assert Z.dig(payload, "nope.deep") is None


# ------------------------------------------------------- 浏览器流程（假浏览器）


class FakeLocator:
    def __init__(self, page, selector):
        self.page = page
        self.selector = selector

    @property
    def first(self):
        return self

    def count(self):
        return 1 if self.page.visible(self.selector) else 0

    def is_enabled(self):
        return True

    def click(self, timeout=None):
        self.page.clicked.append(self.selector)


class FakeResponse:
    def __init__(self, status, text):
        self.status = status
        self._text = text

    def text(self):
        return self._text


class FakeRequest:
    def __init__(self, page):
        self.page = page
        self.calls = []

    def fetch(self, url, method="GET", headers=None, data=None, timeout=None):
        self.calls.append({"url": url, "method": method, "data": data})
        self.page.requests.append(url)
        return FakeResponse(200, json.dumps({"key": "sk-or-v1-test"}))


class FakePage:
    def __init__(self, success_url):
        self.success_url = success_url
        self.stage = "email"
        self.url = "https://example.test/sign-up"
        self.clicked: list[str] = []
        self.requests: list[str] = []
        self.fills: list[str] = []
        self.keyboard = self
        self._waits = 0

    def visible(self, selector):
        if "email" in selector:
            return True
        if "password" in selector:
            return self.stage == "password"
        if "code" in selector or "tel" in selector or "numeric" in selector:
            return self.stage == "code"
        if "button" in selector or "role" in selector:
            return True
        return False

    def locator(self, selector):
        return FakeLocator(self, selector)

    def goto(self, url, wait_until=None, timeout=None):
        self.url = url

    def wait_for_timeout(self, ms):
        self._waits += 1
        if self.stage == "email" and self._waits >= 1:
            self.stage = "code"
        elif self.stage == "code" and self._waits >= 2:
            self.url = self.success_url

    def type(self, text, delay=None):
        self.fills.append(text)

    def title(self):
        return "fake"

    def evaluate(self, script, arg=None):
        return ""


class FakeContext:
    def __init__(self, page):
        self._page = page
        self.request = FakeRequest(page)

    def new_page(self):
        return self._page

    def cookies(self):
        return [{"name": "sid", "value": "abc"}]


class FakeBrowser:
    def __init__(self, page):
        self._page = page
        self.closed = False

    def new_context(self, **kwargs):
        return FakeContext(self._page)

    def close(self):
        self.closed = True


class FakeRuntime:
    def __init__(self):
        self.stopped = False

    def stop(self):
        self.stopped = True


@pytest.fixture()
def fake_target(monkeypatch):
    success = "https://example.test/dashboard"
    page = FakePage(success)
    browser = FakeBrowser(page)
    runtime = FakeRuntime()
    monkeypatch.setattr(Z, "_launch", lambda headless: (runtime, browser))

    spec = Z.Target(
        id="faketier",
        name="Fake Tier",
        signup_url="https://example.test/sign-up",
        success_pattern=r"example\.test/dashboard",
        key_request=Z.KeyRequest(url="https://example.test/api/keys", json_body={"name": "dcg"}),
        key_json_path="key",
    )
    Z.TARGETS["faketier"] = spec
    try:
        yield {"spec": spec, "page": page, "browser": browser, "runtime": runtime}
    finally:
        Z.TARGETS.pop("faketier", None)


def test_run_signup_full_flow_creates_key(fake_target):
    result = Z.run_signup(
        "faketier",
        email="probe@example.test",
        password="Xk9#mQ2vLp7!aB",
        code_provider=lambda: "123456",
        headless=True,
        timeout=5,
    )
    assert result["ok"] is True
    assert result["api_key"] == "sk-or-v1-test"
    assert result["cookies"]["sid"] == "abc"
    steps = [step["step"] for step in result["steps"]]
    assert steps[0] == "open"
    assert "email" in steps and "code" in steps and "create_key" in steps
    # 验证码真的被填进去了
    assert "123456" in fake_target["page"].fills
    # 建 Key 用的是浏览器会话
    assert fake_target["page"].requests[-1] == "https://example.test/api/keys"


def test_run_signup_without_code_provider_stops_at_email_code(fake_target):
    result = Z.run_signup("faketier", email="probe@example.test", password="pw", headless=True, timeout=3)
    assert result["ok"] is False
    assert result["stage"] == "email_code"
    assert result["api_key"] == ""


def test_run_signup_can_skip_key_creation(fake_target):
    result = Z.run_signup(
        "faketier",
        email="probe@example.test",
        password="pw",
        code_provider=lambda: "999999",
        headless=True,
        timeout=5,
        create_key=False,
    )
    assert result["ok"] is True
    assert result["api_key"] == ""
    assert "create_key" not in [step["step"] for step in result["steps"]]


def test_run_signup_raises_when_no_email_field(monkeypatch):
    class BlankPage(FakePage):
        def visible(self, selector):
            return False

    page = BlankPage("https://example.test/dashboard")
    monkeypatch.setattr(Z, "_launch", lambda headless: (FakeRuntime(), FakeBrowser(page)))
    Z.TARGETS["blanktier"] = Z.Target(id="blanktier", name="Blank", signup_url="https://example.test/sign-up")
    try:
        with pytest.raises(Z.KeyRegError) as captured:
            Z.run_signup("blanktier", email="a@b.c", password="pw", headless=True, timeout=2)
        assert captured.value.kind == "keyreg_no_email_field"
    finally:
        Z.TARGETS.pop("blanktier", None)


def test_browser_is_always_closed(fake_target):
    Z.run_signup("faketier", email="a@b.c", password="pw", code_provider=lambda: "1", headless=True, timeout=3)
    assert fake_target["browser"].closed is True
    assert fake_target["runtime"].stopped is True


# ------------------------------------------------------------ 失败识别


def test_detect_failure_network_blocked_variants():
    # OpenRouter 实测原文（两种）
    assert Z.detect_failure("We couldn't complete your sign-up. Sign-ups from this network aren't allowed.")[0] == (
        "keyreg_network_blocked"
    )
    assert Z.detect_failure("Unable to verify (3I6uHGEzUir4riUj7qwvIgm9K5w) For your security, this request could not be completed.")[0] == (
        "keyreg_network_blocked"
    )


def test_detect_failure_other_kinds():
    assert Z.detect_failure("This action was detected as suspicious and has been blocked")[0] == "keyreg_bot_blocked"
    assert Z.detect_failure("An account with this email already exists")[0] == "keyreg_email_taken"
    assert Z.detect_failure("Your password is too weak")[0] == "keyreg_weak_password"
    assert Z.detect_failure("invalid code")[0] == "keyreg_code_rejected"
    assert Z.detect_failure("everything is fine here") == ("", "")


def test_openrouter_target_uses_clerk_field_ids():
    spec = Z.target("openrouter")
    assert "#emailAddress-field" in spec.email_selectors, "Clerk 的邮箱框不是 type=email"
    assert "#password-field" in spec.password_selectors
    assert any(selector == "#firstName-field" for selector, _ in spec.extra_fields)
    assert spec.consent_selectors, "legalAccepted 不勾会静默失败"


# ------------------------------------------------ 无审查 API 榜单的目标


def test_inferway_target_matches_clerk_fields_and_key_api():
    spec = Z.target("inferway")
    assert "#emailAddress-field" in spec.email_selectors
    assert spec.signup_url.endswith("/sign-up")
    assert spec.key_request is not None
    assert spec.key_request.url == "https://api.inferway.ai/v1/keys", "实测 401 说明端点存在"
    assert "1.5M" in spec.note or "1.5M" in spec.name


def test_unlid_and_albastar_are_registered_with_reasons():
    for target_id in ("unlid", "albastar"):
        cap = Z.capability(target_id)
        assert cap["signupUrl"], f"{target_id} 要有注册入口（哪怕不可用）"
        assert cap["note"], f"{target_id} 要写明为什么现在跑不了"


def test_all_free_tier_targets_are_listed():
    ids = set(Z.TARGETS)
    for expected in ("openrouter", "inferway", "unlid", "albastar", "deepinfra", "groq", "mistral", "nvidia"):
        assert expected in ids

def test_detect_failure_disposable_email_beats_consent_text():
    text = (
        "Temporary email services are not supported. Please use your regular email address "
        "I agree to the Terms of Service and Privacy Policy Continue"
    )
    kind, message = Z.detect_failure(text)
    assert kind == "keyreg_disposable_email", "真实原因是一次性邮箱，不是协议"
    assert "一次性邮箱" in message


def test_consent_pattern_requires_to_continue():
    assert Z.detect_failure("I agree to the Terms of Service and Privacy Policy Continue") == ("", "")
    assert Z.detect_failure("You must agree to the Terms of Service to continue")[0] == "keyreg_consent_required"


def test_oneai_target_uses_console_ui_for_key():
    spec = Z.target("oneai")
    assert "console/sign-up" in spec.signup_url
    assert any("name='email'" in s for s in spec.email_selectors)
    assert any("name='code'" in s for s in spec.code_selectors), "注册要邮箱验证码"
    assert any("name='username'" == s.split("=")[-1].strip("'") or "username" in s for s, _ in spec.extra_fields)
    assert spec.key_ui is not None, "One AI 只能从控制台建 Key"
    assert "console/keys" in spec.key_ui.page_url
    assert spec.captcha == "turnstile"


def test_all_uncensored_free_targets_registered():
    ids = set(Z.TARGETS)
    for expected in ("oneai", "inferway", "unlid", "albastar"):
        assert expected in ids
