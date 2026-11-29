"""离线测试：Google 登录路线（URL/PKCE、页面分类、tempgmail、换 Key、CLI）。"""

from __future__ import annotations

import base64
import hashlib
import json
import sys
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from deepai_reg import google, tempgmail  # noqa: E402
from deepai_reg.google import GoogleAccount, GoogleError, build_auth_url, extract_code, parse_accounts  # noqa: E402


# ------------------------------------------------------------------ 纯函数


def test_build_auth_url_has_pkce_params():
    auth = build_auth_url()
    assert "code_challenge_method=S256" in auth["url"]
    assert "state=" in auth["url"] and "port=" in auth["url"]
    assert auth["redirect"] == f"http://127.0.0.1:{auth['port']}/"
    # challenge 必须是 verifier 的 S256
    expected = (
        base64.urlsafe_b64encode(hashlib.sha256(auth["verifier"].encode()).digest()).rstrip(b"=").decode()
    )
    assert expected in auth["url"]


def test_build_auth_url_is_deterministic_with_inputs():
    a = build_auth_url(port=51234, state="st", verifier="ver")
    b = build_auth_url(port=51234, state="st", verifier="ver")
    assert a["url"] == b["url"]


def test_extract_code_from_loopback_redirect():
    assert extract_code("http://127.0.0.1:50001/?code=abc.def-123&state=x") == "abc.def-123"
    assert extract_code("http://127.0.0.1:50001/") == ""


def test_parse_accounts_handles_totp_and_comments():
    rows = parse_accounts("# c\nada@gmail.com:pw1\nbob@gmail.com:pw2:JBSWY3DPEHPK3PXP\nbad-line\n")
    assert [row.email for row in rows] == ["ada@gmail.com", "bob@gmail.com"]
    assert rows[1].totp_secret == "JBSWY3DPEHPK3PXP"
    assert rows[0].totp_secret == ""


def test_classify_page_maps_google_walls():
    assert google.classify_page("This browser or app may not be secure") == google.GOOGLE_BLOCKED
    assert google.classify_page("Our systems have detected unusual traffic") == google.GOOGLE_CAPTCHA
    assert google.classify_page("Enter the verification code from your authenticator") == google.GOOGLE_2FA
    assert google.classify_page("Couldn't find your Google Account") == google.GOOGLE_LOGIN_FAILED
    assert google.classify_page("Welcome") == ""


# ------------------------------------------------------------------ 假页面


class FakeLocator:
    def __init__(self, page, selector):
        self.page = page
        self.selector = selector

    @property
    def first(self):
        return self

    def count(self):
        return 1 if self.page._matches(self.selector) else 0

    def click(self, timeout=None):
        self.page.clicks.append(self.selector)
        self.page._after(self.selector)

    def fill(self, value, timeout=None):
        self.page.fills.append((self.selector, value))


class FakePage:
    def __init__(self, *, has_google_button=True, password_step=True, code_after=3):
        self.clicks: list[str] = []
        self.fills: list[tuple[str, str]] = []
        self.url = "https://deepai.org/deepai_code/desktop_auth/?state=x"
        self.body = "Sign in to continue"
        self.has_google_button = has_google_button
        self.password_step = password_step
        self.code_after = code_after
        self.ticks = 0
        self.port = 0

    def _matches(self, selector: str) -> bool:
        if "Google" in selector:
            return self.has_google_button
        if "email" in selector or "identifier" in selector.lower():
            return "accounts.google.com" in self.url
        if "password" in selector or "Passwd" in selector:
            return self.password_step and "pwd" in self.url
        if "Next" in selector or "下一步" in selector or "Verify" in selector:
            return True
        if "tel" in selector or "totpPin" in selector or "numeric" in selector:
            return False
        if "aria-label" in selector or "data-provider" in selector or "href*=" in selector:
            return False
        return False

    def _after(self, selector: str) -> None:
        if "Google" in selector:
            self.url = "https://accounts.google.com/signin/v2/identifier"
            self.body = "Sign in with your Google Account"
        elif "Next" in selector or "下一步" in selector:
            if "identifier" in self.url:
                self.url = "https://accounts.google.com/signin/v2/challenge/pwd"
                self.body = "Enter your password"
            elif "pwd" in self.url:
                self.url = "https://accounts.google.com/oauth/consent"
                self.body = "Continue to DeepAI"

    def locator(self, selector):
        return FakeLocator(self, selector)

    def wait_for_timeout(self, ms):
        self.ticks += 1
        if "consent" in self.url and self.ticks >= self.code_after:
            self.url = f"http://127.0.0.1:{self.port}/?code=CODE-123&state=x"

    def evaluate(self, script, arg=None):
        if "document.body" in script:
            return self.body
        return {"api_key": "sk-deepai-from-google"}

    def goto(self, url, wait_until=None, timeout=None):
        self.url = url
        # 从 auth url 里取 port，方便模拟 loopback 回跳
        import re

        match = re.search(r"port=(\d+)", url)
        self.port = int(match.group(1)) if match else 0

    def wait_for_timeout_placeholder(self):
        pass


def test_click_google_finds_button():
    page = FakePage()
    assert google.click_google(page) is True
    assert any("Google" in selector for selector in page.clicks)


def test_click_google_returns_false_when_absent():
    page = FakePage(has_google_button=False)
    assert google.click_google(page) is False


def test_fill_google_login_walks_email_then_password():
    page = FakePage()
    page.url = "https://accounts.google.com/signin/v2/identifier"
    kind = google.fill_google_login(page, GoogleAccount("ada@gmail.com", "pw"))
    assert kind in ("", google.GOOGLE_2FA)
    filled = dict(page.fills)
    assert any(value == "ada@gmail.com" for value in filled.values())
    assert any(value == "pw" for value in filled.values())


# ------------------------------------------------------------------ tempgmail


class TempBackend:
    def __init__(self):
        self.calls: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(f"{request.method} {request.url.path}")
        if request.url.path == "/":
            return httpx.Response(200, text="<html>tempgmail</html>")
        if request.url.path == "/api/accounts/new":
            return httpx.Response(404, json={"error": "not found"})
        if request.url.path == "/api/generate":
            return httpx.Response(
                200,
                json={"success": True, "data": {"email": "fresh@gmail.com", "password": "Secret123!"}},
            )
        if request.url.path == "/api/inbox":
            return httpx.Response(200, json={"data": [{"subject": "DeepAI", "body": "code 123456"}]})
        return httpx.Response(404, json={"error": "nope"})


def patch(monkeypatch, backend, base="https://tempgmail.test"):
    real = httpx.Client

    def patched(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(backend.handler)
        return real(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", patched)
    monkeypatch.setenv("TEMPGMAIL_BASE", base)


def test_tempgmail_probes_candidates_until_one_answers(monkeypatch):
    backend = TempBackend()
    patch(monkeypatch, backend)
    found = tempgmail.create_account()
    assert found["email"] == "fresh@gmail.com"
    assert found["password"] == "Secret123!"
    assert found["from"].endswith("/api/generate")
    # 先试了 /api/accounts/new（404）才到 /api/generate
    assert backend.calls[0].endswith("/api/accounts/new")


def test_tempgmail_reports_failure_clearly(monkeypatch):
    class Empty:
        def handler(self, request):
            return httpx.Response(522, text="origin down")

    patch(monkeypatch, Empty())
    try:
        tempgmail.create_account()
    except tempgmail.TempGmailError as exc:
        assert "tempgmail 没给出可用账号" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("应该抛 TempGmailError")


def test_tempgmail_probe_flags_cloudflare_522(monkeypatch):
    class Down:
        def handler(self, request):
            return httpx.Response(522, text="origin down")

    patch(monkeypatch, Down())
    info = tempgmail.probe()
    assert info["ok"] is False and info["cloudflare52x"] is True
    assert "522" in info["note"]


def test_tempgmail_inbox_returns_messages(monkeypatch):
    patch(monkeypatch, TempBackend())
    rows = tempgmail.inbox("fresh@gmail.com")
    assert rows and rows[0]["subject"] == "DeepAI"


# --------------------------------------------------------------- 换 Key / 校验


def test_exchange_code_posts_pkce_payload(monkeypatch):
    seen: list[dict] = []

    class Backend:
        def handler(self, request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content or b"{}")
            seen.append({"path": request.url.path, "body": body})
            if request.url.path.endswith("/exchange/v2/"):
                return httpx.Response(404)
            return httpx.Response(200, json={"api_key": "sk-from-exchange"})

    real = httpx.Client

    def patched(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(Backend().handler)
        return real(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", patched)

    from deepai_reg.protocol import DeepAI

    with DeepAI() as client:
        payload = client.exchange_code("CODE-1", "verifier-1")
    assert payload["api_key"] == "sk-from-exchange"
    assert [item["path"] for item in seen][-1].endswith("/desktop_auth/exchange/")
    assert seen[-1]["body"] == {"code": "CODE-1", "code_verifier": "verifier-1"}


def test_verify_key_reports_ok(monkeypatch):
    class Backend:
        def handler(self, request: httpx.Request) -> httpx.Response:
            assert request.headers.get("api-key") == "sk-test"
            return httpx.Response(200, json={"username": "ada", "pk": 1})

    real = httpx.Client

    def patched(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(Backend().handler)
        return real(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", patched)
    info = google.verify_key("sk-test")
    assert info["ok"] is True and info["profile"]["username"] == "ada"


def test_verify_key_reports_failure(monkeypatch):
    class Backend:
        def handler(self, request: httpx.Request) -> httpx.Response:
            return httpx.Response(403, json={"detail": "social_login_required"})

    real = httpx.Client

    def patched(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(Backend().handler)
        return real(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", patched)
    info = google.verify_key("sk-bad")
    assert info["ok"] is False and info["status"] == 403

def test_google_cli_rejects_missing_account_source(capsys, tmp_path):
    from deepai_reg import cli

    code = cli.main(["google", "run", "--out", str(tmp_path)])
    out = capsys.readouterr()
    assert code != 0
    assert "没有 Google 账号来源" in (out.out + out.err)


def test_google_cli_rejects_missing_accounts_file(capsys, tmp_path):
    from deepai_reg import cli

    code = cli.main(["google", "run", "--accounts-file", str(tmp_path / "nope.txt"), "--out", str(tmp_path)])
    assert code != 0


def test_google_doctor_reports_dependencies(capsys):
    from deepai_reg import cli

    code = cli.main(["google", "doctor"])
    payload = json.loads(capsys.readouterr().out)
    assert code in (0, 1)
    assert "tempgmail" in payload and "camoufox" in payload
