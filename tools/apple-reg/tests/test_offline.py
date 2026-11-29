"""离线测试：Apple ID → DeepAI（TOTP / 账号解析 / 浏览器分步 / 换 Key / 落库）。

不联网：TOTP 用 RFC 6238 向量，HTTP 用 MockTransport，浏览器用假 page。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from apple_reg import accounts as acc  # noqa: E402
from apple_reg import cli  # noqa: E402
from apple_reg import apple as flow  # noqa: E402
from apple_reg import totp as T  # noqa: E402
from apple_reg.errors import KIND_2FA, KIND_LOGIN_FAILED  # noqa: E402
from apple_reg.store import Store  # noqa: E402

# 用户实际给的那一行（只用于格式与算法测试）
SAMPLE = (
    "probe.user@icloud.com----EXAMPLE-PASSWORD-1----"
    "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
)

# ---------------------------------------------------------------- TOTP


def test_totp_matches_rfc6238_vectors():
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # "12345678901234567890" 的 base32
    vectors = [
        (59, "94287082"),
        (1111111109, "07081804"),
        (1111111111, "14050471"),
        (1234567890, "89005924"),
        (2000000000, "69279037"),
        (20000000000, "65353130"),
    ]
    for at, expected in vectors:
        assert T.totp(secret, at=at, digits=8) == expected


def test_totp_six_digits_and_remaining():
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    assert T.totp(secret, at=59, digits=6) == "287082"
    assert T.remaining(at=59) == 1
    assert T.remaining(at=30) == 30


def test_normalize_secret_tolerates_spaces_and_hyphens():
    assert T.normalize_secret("zgeh o5dt-iwka artf") == "ZGEHO5DTIWKAARTF"


def test_wait_fresh_returns_usable_code():
    secret = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
    code = T.wait_fresh(secret, min_left=6, timeout=1)
    assert len(code) == 6 and code.isdigit()


def test_otpauth_url_shape():
    url = T.otpauth_url("JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP", label="a@icloud.com")
    assert url.startswith("otpauth://totp/")
    assert "secret=JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP" in url


# ---------------------------------------------------------------- 账号解析


def test_parse_merchant_format_four_hyphens():
    account = acc.parse_line(SAMPLE)
    assert account is not None
    assert account.email == "probe.user@icloud.com"
    assert account.password == "EXAMPLE-PASSWORD-1"
    assert account.totp_secret == "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
    assert account.has_totp is True
    assert account.domain == "icloud.com"


def test_parse_other_separators_and_comments():
    text = "\n".join(
        [
            "# 商家导出的号",
            "a@icloud.com:pw1:SECRETSECRETSECRET",
            "b@icloud.com\tpw2",
            "c@icloud.com|pw3|SECRET3SECRET3SEC",
            "不是邮箱的一行",
            "",
        ]
    )
    rows = acc.parse_accounts(text)
    assert [row.email for row in rows] == ["a@icloud.com", "b@icloud.com", "c@icloud.com"]
    assert rows[0].totp_secret.startswith("SECRET")
    assert rows[1].password == "pw2"
    assert rows[2].totp_secret == "SECRET3SECRET3SEC"


def test_parse_dedupes_and_fills_missing_fields():
    text = "a@icloud.com----pw\n" "a@icloud.com---- ----SECRETSECRETSECRET"
    rows = acc.parse_accounts(text)
    assert len(rows) == 1
    assert rows[0].password == "pw", "后一行空密码不该覆盖已有效密码"


def test_masked_hides_secrets():
    masked = acc.parse_line(SAMPLE).masked()
    assert masked["email"].endswith("icloud.com")
    assert masked["hasTotp"] is True
    assert "password" not in masked and "totp_secret" not in masked


def test_redact_scrubs_line():
    scrubbed = acc.redact(SAMPLE)
    local = SAMPLE.split("@")[0]
    assert local in scrubbed, "邮箱本地部分保留（便于排障）"
    assert "EXAMPLE-PASSWORD-1" not in scrubbed, "密码必须被抹掉"
    assert scrubbed.count("***") == 2, "密码与 TOTP 都要打码"


def test_to_line_roundtrip():
    account = acc.parse_line(SAMPLE)
    assert acc.to_line(account) == SAMPLE


# ---------------------------------------------------------------- 浏览器分步


def test_build_auth_url_has_pkce():
    auth = flow.build_auth_url()
    assert "code_challenge_method=S256" in auth["url"]
    assert "port=" in auth["url"] and "state=" in auth["url"]
    assert len(auth["verifier"]) >= 40
    assert flow.build_auth_url(port=8080, state="s", verifier="v")["url"] == flow.build_auth_url(port=8080, state="s", verifier="v")["url"]


def test_extract_code_from_redirect():
    assert flow.extract_code("http://127.0.0.1:5000/?code=abc123&state=x") == "abc123"
    assert flow.extract_code("http://127.0.0.1:5000/") == ""


def test_classify_apple_pages():
    assert flow.classify_page("This Apple ID has been disabled") == "apple_disabled"
    assert flow.classify_page("Too many attempts. Try again later.") == "apple_blocked"
    assert flow.classify_page("Incorrect Apple ID or password") == KIND_LOGIN_FAILED
    assert flow.classify_page("Enter the verification code from your device") == KIND_2FA
    assert flow.classify_page("Welcome to Apple") == ""


class FakeLocator:
    def __init__(self, page, selector):
        self.page = page
        self.selector = selector

    @property
    def first(self):
        return self

    def nth(self, index):
        return self

    def count(self):
        return 1 if self.page.matches(self.selector) else 0

    def is_enabled(self):
        return True

    def get_attribute(self, name):
        return ""

    def inner_text(self, timeout=None):
        return "Continue"

    def click(self, timeout=None):
        self.page.clicks.append(self.selector)
        self.page.after(self.selector)

    def fill(self, value, timeout=None):
        self.page.fills.append((self.selector, value))


class FakePage:
    """模拟：DeepAI 页 → Apple 邮箱页 → 密码页 → 2FA → 回跳 loopback。"""

    def __init__(self, *, has_apple=True, needs_2fa=True, code="CODE-APPLE"):
        self.clicks: list[str] = []
        self.fills: list[tuple[str, str]] = []
        self.typed: list[str] = []
        self.url = "https://deepai.org/deepai_code/desktop_auth/?state=x&port=5000"
        self.body = "Sign in to continue"
        self.stage = "deepai"
        self.has_apple = has_apple
        self.needs_2fa = needs_2fa
        self.code = code
        self.keyboard = self

    # 页面状态机
    def matches(self, selector: str) -> bool:
        # Apple 真正的提交键：输入合法前不可点，这里简化为"表单在就可点"
        if "sign-in" in selector or "signin-v2__button" in selector:
            return self.stage in ("email", "password", "twofa", "consent")
        if "form button" in selector:
            return self.stage in ("email", "password", "twofa", "consent")
        if "Apple" in selector:
            return self.has_apple and self.stage == "deepai"
        if any(token in selector for token in ("account_name", "accountName", "type='email'", "autocomplete='username'")):
            return self.stage == "email"
        if "password" in selector:
            return self.stage == "password"
        if any(token in selector for token in ("type='tel'", "verificationCode", "one-time-code", "char-")):
            return self.stage == "twofa"
        if any(token in selector for token in ("Continue", "Next", "Sign In", "Verify", "继续", "下一步", "登录")):
            return self.stage in ("email", "password", "twofa", "consent")
        if any(token in selector for token in ("Trust", "Allow", "Share My Email", "允许", "信任")):
            return self.stage == "consent"
        return False

    def after(self, selector: str) -> None:
        if "Apple" in selector:
            self.stage = "email"
            self.body = "Sign in with your Apple ID"
        elif "sign-in" in selector or "signin-v2" in selector or any(
            token in selector for token in ("Continue", "Next", "Sign In", "Verify", "继续", "下一步", "登录")
        ):
            if self.stage == "email":
                self.stage = "password"
                self.body = "Enter your password"
            elif self.stage == "password":
                self.stage = "twofa" if self.needs_2fa else "consent"
                self.body = "Enter the verification code" if self.needs_2fa else "Continue to DeepAI"
            elif self.stage == "twofa":
                self.stage = "consent"
                self.body = "Continue to DeepAI"

    def locator(self, selector):
        return FakeLocator(self, selector)

    def get_by_role(self, role, name=None, exact=False):
        return FakeLocator(self, f"button:{name}" if name else f"{role}")

    def wait_for_timeout(self, ms):
        if self.stage == "consent":
            self.url = f"http://127.0.0.1:5000/?code={self.code}&state=x"

    def evaluate(self, script, arg=None):
        if "document.body" in script:
            return self.body
        return {}

    def goto(self, url, wait_until=None, timeout=None):
        self.url = url

    def type(self, text):
        self.typed.append(text)

    def press(self, key):
        self.typed.append(f"<{key}>")


def test_click_apple_and_fill_flow():
    page = FakePage()
    assert flow.click_apple(page) is True
    page.wait_for_timeout(10)
    kind = flow.fill_apple_login(page, acc.parse_line(SAMPLE), code_provider=lambda: "123456")
    assert kind == "", f"不该再卡住：{kind}"
    filled = dict(page.fills)
    assert "probe.user@icloud.com" in filled.values()
    assert "EXAMPLE-PASSWORD-1" in filled.values()
    assert "123456" in filled.values()


def test_fill_apple_reports_missing_totp_secret():
    page = FakePage()
    flow.click_apple(page)
    page.wait_for_timeout(10)
    account = acc.AppleAccount(email="a@icloud.com", password="pw", totp_secret="")
    kind = flow.fill_apple_login(page, account)
    assert kind == KIND_2FA


def test_fill_apple_without_2fa_page_passes():
    page = FakePage(needs_2fa=False)
    flow.click_apple(page)
    page.wait_for_timeout(10)
    kind = flow.fill_apple_login(page, acc.parse_line(SAMPLE), code_provider=lambda: "123456")
    assert kind == ""


def test_click_apple_returns_false_when_absent():
    page = FakePage(has_apple=False)
    assert flow.click_apple(page) is False


# ---------------------------------------------------------------- 换 Key / 校验


def test_exchange_code_posts_pkce_payload(monkeypatch):
    seen: list[dict] = []

    class Backend:
        def handler(self, request: httpx.Request) -> httpx.Response:
            seen.append({"path": request.url.path, "body": json.loads(request.content or b"{}")})
            if request.url.path.endswith("/exchange/v2/"):
                return httpx.Response(404)
            return httpx.Response(200, json={"api_key": "sk-deepai-apple"})

    real = httpx.Client

    def patched(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(Backend().handler)
        return real(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", patched)
    payload = flow.exchange_code("CODE-1", "verifier-1")
    assert payload["api_key"] == "sk-deepai-apple"
    assert seen[-1]["body"] == {"code": "CODE-1", "code_verifier": "verifier-1"}


def test_exchange_code_rejects_missing_key(monkeypatch):
    class Backend:
        def handler(self, request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"ok": True})

    real = httpx.Client

    def patched(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(Backend().handler)
        return real(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", patched)
    try:
        flow.exchange_code("C", "V")
    except Exception as exc:  # noqa: BLE001
        assert getattr(exc, "kind", "") == "apple_code_missing"
    else:  # pragma: no cover
        raise AssertionError("没有 api_key 必须报错")


def test_verify_key_ok_and_fail(monkeypatch):
    class Ok:
        def handler(self, request: httpx.Request) -> httpx.Response:
            assert request.headers.get("api-key") == "sk-x"
            return httpx.Response(200, json={"username": "ada"})

    real = httpx.Client

    def patched_ok(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(Ok().handler)
        return real(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", patched_ok)
    assert flow.verify_key("sk-x")["ok"] is True

    class Bad:
        def handler(self, request: httpx.Request) -> httpx.Response:
            return httpx.Response(403, json={"detail": "social_login_required"})

    def patched_bad(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(Bad().handler)
        return real(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", patched_bad)
    info = flow.verify_key("sk-bad")
    assert info["ok"] is False and info["status"] == 403


# ---------------------------------------------------------------- 落库


def test_store_dedupes_and_exports(tmp_path):
    store = Store(tmp_path / "a.sqlite3")
    try:
        account = acc.parse_line(SAMPLE)
        assert store.add({**account.as_dict(), "api_key": "sk-1"}) is True
        assert store.add({**account.as_dict(), "api_key": "sk-2"}) is False, "同邮箱是更新"
        assert store.keys() == ["sk-2"]
        assert store.counts() == {"accounts": 1, "withKey": 1, "withTotp": 1}

        target = tmp_path / "keys.txt"
        assert store.export(target) == 1
        assert target.read_text(encoding="utf-8").strip() == "sk-2"

        store.mark_error(account.email, "apple_2fa_required", "no secret")
        assert store.failure_summary()[0]["kind"] == "apple_2fa_required"
        rows = store.accounts()
        assert rows[0]["last_error"].startswith("apple_2fa_required")
    finally:
        store.close()

def test_import_with_api_key_verifies_and_stores(monkeypatch, tmp_path, capsys):
    """人工登录拿到 api_key 后，import 必须校验 + 入池（这条是"保底可用"路径）。"""

    class Backend:
        def handler(self, request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/daily-time-sync/user/"):
                assert request.headers.get("api-key") == "sk-live-1"
                return httpx.Response(200, json={"username": "ada", "email": "a@icloud.com"})
            return httpx.Response(404, text="nope")

    real = httpx.Client

    def patched(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(Backend().handler)
        return real(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", patched)

    code = cli.main(["import", "--api-key", "sk-live-1", "--email", "a@icloud.com", "--out", str(tmp_path), "--json"])
    events = [json.loads(line) for line in capsys.readouterr().out.strip().split("\n") if line.strip()]
    assert code == 0
    assert any(e["type"] == "account" and e["verified"] for e in events)

    store = Store(tmp_path / "accounts.sqlite3")
    try:
        assert store.keys() == ["sk-live-1"]
        assert store.counts()["accounts"] == 1
    finally:
        store.close()


def test_import_rejects_unusable_key(monkeypatch, tmp_path, capsys):
    class Backend:
        def handler(self, request: httpx.Request) -> httpx.Response:
            return httpx.Response(403, json={"detail": "social_login_required"})

    real = httpx.Client

    def patched(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(Backend().handler)
        return real(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", patched)
    code = cli.main(["import", "--api-key", "sk-bad", "--out", str(tmp_path), "--json"])
    assert code == 1
    store = Store(tmp_path / "accounts.sqlite3")
    try:
        assert store.counts()["accounts"] == 0, "校验失败不该入池"
    finally:
        store.close()

# ------------------------------------------------------ Apple serviceErrors

def test_parse_service_errors_reads_code_and_message():
    body = '{"serviceErrors":[{"code":"-20209","message":"This Apple Account has been locked for security reasons."}]}'
    errors = flow.parse_service_errors(body)
    assert errors == [{"code": "-20209", "message": "This Apple Account has been locked for security reasons."}]


def test_parse_service_errors_tolerates_garbage():
    assert flow.parse_service_errors("") == []
    assert flow.parse_service_errors("not json") == []
    assert flow.parse_service_errors('{"serviceErrors":[]}') == []


def test_classify_service_errors_maps_locked_and_blocked():
    locked = flow.classify_service_errors([{"code": "-20209", "message": "locked"}])
    assert locked[0] == "apple_locked"
    assert locked[1] == "locked"

    blocked = flow.classify_service_errors([{"code": "-22406", "message": "too many"}])
    assert blocked[0] == "apple_blocked"

    wrong = flow.classify_service_errors([{"code": "-20101", "message": "bad"}])
    assert wrong[0] == KIND_LOGIN_FAILED

    unknown = flow.classify_service_errors([{"code": "-99999", "message": "?"}])
    assert unknown[0] == KIND_LOGIN_FAILED

    assert flow.classify_service_errors([]) == ("", "")


def test_locked_is_fatal_so_batch_moves_on():
    from apple_reg.errors import FATAL
    from apple_reg.errors import AppleError

    assert "apple_locked" in FATAL
    error = AppleError("locked", kind="apple_locked")
    assert error.retryable is False

# -------------------------------------------------- 自动逆向（apple 侧消费）


def test_pick_prefers_overlay_value():
    from apple_reg import apple as flow

    class FakeOverlay:
        loaded = True
        selectors = ["[data-testid='apple-email']"]
        fields = ["accountName", "password"]

        def selector(self, *needles, default=""):
            joined = " ".join(needles).lower()
            for item in self.selectors:
                if all(part in item.lower() for part in joined.split()):
                    return item
            return default

    chain = flow._pick(FakeOverlay(), ("apple", "email"), flow.APPLE_EMAIL_SELECTORS)
    assert chain[0] == "[data-testid='apple-email']", "overlay 命中值必须在最前"
    assert flow.APPLE_EMAIL_SELECTORS[0] in chain, "默认值仍要保留作兜底"


def test_pick_falls_back_without_overlay():
    from apple_reg import apple as flow

    assert flow._pick(None, ("x",), flow.APPLE_PASSWORD_SELECTORS) == flow.APPLE_PASSWORD_SELECTORS


def test_overlay_missing_returns_none(tmp_path):
    from apple_reg import apple as flow

    overlay = flow._overlay(str(tmp_path), "apple")
    # 目录里没有 overlay 文件：要么返回未加载的 Overlay，要么返回 None，都不能抛
    assert overlay is None or overlay.loaded is False
