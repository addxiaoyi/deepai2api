"""离线测试：AWS 注册协议 / 身份 / 能力门槛 / 错误分类 / 落库（不联网、不开号）。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from aws_reg import api  # noqa: E402
from aws_reg import identity as ident  # noqa: E402
from aws_reg.store import Store  # noqa: E402

EMAIL = "alex.chen12@duck.com"
PASSWORD = "Xk9#mQ2vLp7!aB"
CAPTCHA = "hcaptcha-token-abc123"


def spec(**kw) -> api.SignupRequest:
    base = dict(email=EMAIL, password=PASSWORD, phone="+15551234567", captcha_token=CAPTCHA)
    base.update(kw)
    return api.SignupRequest(**base)


# ------------------------------------------------------------------ 常量


def test_reverse_engineered_constants():
    assert api.SIGNUP_PAGE == "https://signup.aws.amazon.com/billing/signup"
    assert api.SIGNUP_API == "https://signup.aws.amazon.com/billing/signup/rest/v1.0"
    assert "d3c9ouasuy8pg6.cloudfront.net" in api.SIGNUP_BUNDLE
    assert api.ACCOUNT_CENTER == "https://account.global.app.aws"


# ------------------------------------------------------------------ 能力门槛


def test_capability_blocks_without_captcha_phone_sms():
    cap = api.capability(spec(captcha_token="", phone=""), captcha_ready=False, sms_ready=False)
    assert cap.ready is False
    missing = cap.missing()
    assert any("hCaptcha" in item for item in missing)
    assert any("手机号" in item for item in missing)
    assert any("短信" in item for item in missing)


def test_capability_ready_when_everything_present():
    cap = api.capability(spec(), captcha_ready=True, sms_ready=True)
    assert cap.ready is True
    assert cap.missing() == []
    payload = cap.as_dict()
    assert payload["ready"] is True
    assert "四关" in payload["note"]


def test_capability_rejects_short_password():
    cap = api.capability(spec(password="short"), captcha_ready=True, sms_ready=True)
    assert cap.password is False
    assert cap.ready is False


# ------------------------------------------------------------------ 身份


def test_make_identity_duck_and_icloud():
    duck = ident.make_identity(provider="duck")
    assert duck.email.endswith("@duck.com")
    assert duck.provider == "duck"
    assert len(duck.password) >= 8

    icloud = ident.make_identity(provider="icloud")
    assert icloud.email.endswith("@icloud.com")

    catchall = ident.make_identity(provider="catchall", domain="example.com")
    assert catchall.email.endswith("@example.com")


def test_make_identity_requires_domain_for_catchall():
    with pytest.raises(ValueError):
        ident.make_identity(provider="catchall")


def test_parse_identities_reads_provider_from_domain():
    rows = ident.parse_identities("\n".join(["a@duck.com:pw1", "b@icloud.com:pw2:jamie,lee", "# skip", "bad-line"]))
    assert [r.email for r in rows] == ["a@duck.com", "b@icloud.com"]
    assert rows[0].provider == "duck"
    assert rows[1].provider == "icloud"
    assert rows[1].full_name == "Jamie Lee"


def test_redact_email():
    assert ident.redact_email(EMAIL) == "ale***@duck.com"
    assert ident.redact_email("") == "***"


# ------------------------------------------------------------------ 分类


@pytest.mark.parametrize(
    "status,body,expected",
    [
        (400, {"message": "email already exists"}, api.KIND_EMAIL_TAKEN),
        (400, {"message": "invalid email address"}, api.KIND_EMAIL_REJECTED),
        (400, {"message": "captcha verification failed"}, api.KIND_CAPTCHA),
        (400, {"message": "password does not meet requirement"}, api.KIND_PASSWORD),
        (400, {"message": "verification code is invalid"}, api.KIND_PHONE_CODE),
        (402, {"message": "payment method required"}, api.KIND_CARD),
        (429, {}, api.KIND_RATE),
        (403, {}, api.KIND_SESSION),
        (500, {}, "aws_upstream_error"),
    ],
)
def test_classification(status, body, expected):
    assert api.AwsSignup._classify(status, body) == expected


def test_retryable_flags():
    assert api.AwsError("x", kind=api.KIND_CAPTCHA).retryable is True
    assert api.AwsError("x", kind=api.KIND_BLOCKED).retryable is False
    assert api.AwsError("x", kind=api.KIND_EMAIL_TAKEN).retryable is False


# ------------------------------------------------------------------ 协议


class Backend:
    def __init__(self, *, captcha_ok=True, email_taken=False, code="123456"):
        self.captcha_ok = captcha_ok
        self.email_taken = email_taken
        self.code = code
        self.calls: list[tuple[str, dict]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content) if request.content else {}
        self.calls.append((path, body))

        if path.endswith("/billing/signup"):
            return httpx.Response(200, text="<html>signup</html>")

        if path.endswith("/email/check"):
            if self.email_taken:
                return httpx.Response(400, json={"message": "An account with this email already exists"})
            return httpx.Response(200, json={"available": True})

        if path.endswith("/registration/start"):
            if body.get("hcaptchaToken") != CAPTCHA:
                return httpx.Response(400, json={"message": "captcha verification failed"})
            if not self.captcha_ok:
                return httpx.Response(400, json={"message": "captcha verification failed"})
            return httpx.Response(200, json={"state": "phone"})

        if path.endswith("/phone/send-code"):
            return httpx.Response(200, json={"sent": True})

        if path.endswith("/phone/verify-code"):
            if str(body.get("code")) != self.code:
                return httpx.Response(400, json={"message": "verification code is invalid"})
            return httpx.Response(200, json={"verified": True})

        if path.endswith("/registration/complete"):
            return httpx.Response(200, json={"accountId": "1234-5678-9012"})

        return httpx.Response(404, text="nope")


def make_client(backend: Backend, **kw) -> api.AwsSignup:
    return api.AwsSignup(spec(**kw), transport=httpx.MockTransport(backend.handler))


def test_run_full_flow():
    backend = Backend()
    with make_client(backend) as client:
        result = client.run(sms=lambda: "123456")
    assert result["ok"] is True
    steps = [s["step"] for s in result["steps"]]
    assert steps == [
        "warm",
        "check_email",
        "registration_start",
        "send_phone_code",
        "verify_phone_code",
        "complete",
    ]
    # captcha token 与 phone 真的进了请求体
    start = next(b for p, b in backend.calls if p.endswith("/registration/start"))
    assert start["hcaptchaToken"] == CAPTCHA
    assert start["emailAddress"] == EMAIL


def test_run_without_captcha_is_blocked_locally():
    with make_client(Backend(), captcha_token="") as client:
        with pytest.raises(api.AwsError) as captured:
            client.run()
    assert captured.value.kind == api.KIND_CAPTCHA


def test_run_without_phone_is_blocked_locally():
    with make_client(Backend(), phone="") as client:
        with pytest.raises(api.AwsError) as captured:
            client.run()
    assert captured.value.kind == api.KIND_PHONE


def test_email_taken_surfaces_typed_error():
    with make_client(Backend(email_taken=True)) as client:
        with pytest.raises(api.AwsError) as captured:
            client.run()
    assert captured.value.kind == api.KIND_EMAIL_TAKEN
    assert captured.value.retryable is False


def test_wrong_phone_code_surfaces_typed_error():
    backend = Backend(code="999999")
    with make_client(backend) as client:
        with pytest.raises(api.AwsError) as captured:
            client.run(sms=lambda: "123456")
    assert captured.value.kind == api.KIND_PHONE_CODE


def test_captcha_sitekey_extraction():
    bundle = 'foo sitekey:"10000000-ffff-ffff-ffff-000000000001" bar'
    assert api.parse_captcha_sitekey(bundle) == "10000000-ffff-ffff-ffff-000000000001"
    assert api.parse_captcha_sitekey("nothing here") == ""


# ------------------------------------------------------------------ 落库


def test_store_roundtrip_and_export(tmp_path):
    store = Store(tmp_path / "a.sqlite3")
    try:
        record = {
            "email": EMAIL,
            "password": PASSWORD,
            "fullName": "Alex Chen",
            "provider": "duck",
            "region": "us-east-1",
            "accessKey": "AKIAEXAMPLE123456",
            "secretKey": "secret",
        }
        assert store.add(record) is True
        assert store.add(record) is False, "同邮箱是更新"
        assert store.counts() == {"accounts": 1, "withKey": 1}

        creds = tmp_path / "creds.txt"
        assert store.export(creds) == 1
        assert creds.read_text(encoding="utf-8").strip().startswith(f"{EMAIL}|AKIAEXAMPLE123456")

        store.mark_error(EMAIL, api.KIND_EMAIL_TAKEN, "taken")
        assert store.failures()[0]["kind"] == api.KIND_EMAIL_TAKEN
        assert store.accounts()[0]["status"] == "error"
    finally:
        store.close()

# ------------------------------------------------------------ hCaptcha / 手机号


def test_normalize_phone_china_mobile():
    """用户给的是 13800000000，应补成 +86。"""
    from aws_reg import captcha as cap

    assert cap.normalize_phone("13800000000") == "+8613800000000"
    assert cap.normalize_phone("138 0000 0000") == "+8613800000000"
    assert cap.normalize_phone("+8613800000000") == "+8613800000000"
    assert cap.normalize_phone("008613800000000") == "+8613800000000"
    assert cap.phone_country("+8613800000000") == "CN"


def test_normalize_phone_other_regions():
    from aws_reg import captcha as cap

    assert cap.normalize_phone("5551234567", default_region="US") == "+15551234567"
    assert cap.phone_country("+15551234567") == "US"
    assert cap.phone_country("+819012345678") == "JP"


def test_normalize_phone_rejects_empty():
    from aws_reg import captcha as cap

    with pytest.raises(cap.CaptchaError):
        cap.normalize_phone("")


def test_mask_phone():
    from aws_reg import captcha as cap

    masked = cap.mask_phone("+8613800000000")
    assert "****" in masked
    assert "13800000000" not in masked


def test_pick_token_prefers_network_hook():
    from aws_reg import captcha as cap

    payload = {"fromHook": "", "fromHidden": "A" * 30, "fromWidget": "B" * 30, "fromFrames": ""}
    assert cap.pick_token(payload) == "A" * 30

    payload["fromHook"] = "C" * 30
    assert cap.pick_token(payload) == "C" * 30
    assert cap.pick_token({}) == ""
    assert cap.pick_token({"fromWidget": "short"}) == "", "太短的不算"


def test_manual_token_validation():
    from aws_reg import captcha as cap

    assert cap.manual("P1_" + "x" * 40).startswith("P1_")
    with pytest.raises(cap.CaptchaError):
        cap.manual("too-short")


def test_debug_snippet_mentions_both_paths():
    from aws_reg import captcha as cap
    import json as _json

    payload = _json.loads(cap.debug_snippet())
    assert "hcaptcha?.getResponse" in payload["console"]
    assert "iframe" in payload["console"]
    assert payload["hint"]

# ------------------------------------------------------------ 浏览器腿（纯逻辑）


def test_find_account_id():
    from aws_reg import browser as br

    assert br.find_account_id("Your account ID is 1234-5678-9012.") == "1234-5678-9012"
    assert br.find_account_id("no id here") == ""


def test_looks_like_success():
    from aws_reg import browser as br

    assert br.looks_like_success("Congratulations! Your account is ready") is True
    assert br.looks_like_success("Verify your email address") is True
    assert br.looks_like_success("Enter your password") is False


def test_classify_stage():
    from aws_reg import browser as br

    assert br.classify_stage("Enter the verification code we sent you") == "phone_code"
    assert br.classify_stage("Please complete the captcha to continue") == "captcha"
    assert br.classify_stage("Email and password") == "credentials"
    assert br.classify_stage("Add a payment method") == "payment"
    assert br.classify_stage("Congratulations, account created") == "done"
    assert br.classify_stage("something else") == "unknown"


def test_assist_result_public_hides_cookies():
    from aws_reg import browser as br

    result = br.AssistResult(ok=True, stage="done", email="a@duck.com", cookies={"session": "SECRET"}, account_id="1234-5678-9012")
    public = result.public()
    assert public["cookieNames"] == ["session"]
    assert "SECRET" not in json.dumps(public)
    assert "SECRET" in json.dumps(result.as_dict())

# ---------------------------------------------------- 真实注册页（classic）


def test_extract_csrf_from_meta():
    from aws_reg import classic as cl

    html = '<meta name="csrf_token" content="ABC123xyz"/>'
    assert cl.extract_csrf(html) == "ABC123xyz"
    assert cl.extract_csrf("") == ""


def test_build_payload_has_bundle_fields():
    from aws_reg import classic as cl

    spec = cl.ClassicRequest(email="a@duck.com", password="Xk9#mQ2vLp7!aB", metadata1="FP1", captcha_status_token="AMS1")
    payload = cl.build_payload(spec, "CSRF1")
    for key in ("csrf", "metadata1", "email", "accountName", "password", "captchaStatusToken", "step", "timeSpentOnPage"):
        assert key in payload, key
    assert payload["csrf"] == "CSRF1"
    assert payload["metadata1"] == "FP1"
    assert payload["captchaStatusToken"] == "AMS1"


def test_classic_capability_lists_browser_only_values():
    from aws_reg import classic as cl

    cap = cl.capability(cl.ClassicRequest(email="a@duck.com", password="pw12345678"), csrf=True)
    assert cap["ready"] is False
    assert any("metadata1" in item for item in cap["missing"])
    assert any("captchaStatusToken" in item for item in cap["missing"])
    assert "浏览器" in cap["note"]

    full = cl.capability(
        cl.ClassicRequest(email="a@duck.com", password="pw12345678", metadata1="FP", captcha_status_token="AMS"),
        csrf=True,
    )
    assert full["ready"] is True and full["missing"] == []


def test_classic_submit_requires_browser_values():
    from aws_reg import classic as cl

    spec = cl.ClassicRequest(email="a@duck.com", password="pw12345678")
    client = cl.AwsClassic(spec, transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})))
    try:
        with pytest.raises(cl.ClassicError) as captured:
            client.submit()
        assert captured.value.kind == "aws_fingerprint_required"
    finally:
        client.close()


def test_classic_submit_posts_expected_body():
    from aws_reg import classic as cl

    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"ok": True})

    spec = cl.ClassicRequest(email="a@duck.com", password="pw12345678", metadata1="FP", captcha_status_token="AMS")
    client = cl.AwsClassic(spec, transport=httpx.MockTransport(handler))
    try:
        client.csrf = "CSRF1"
        assert client.submit()["ok"] is True
    finally:
        client.close()
    assert seen["path"] == "/signup"
    assert seen["body"]["metadata1"] == "FP"
    assert seen["body"]["captchaStatusToken"] == "AMS"
    assert seen["body"]["csrf"] == "CSRF1"


def test_classify_classic_maps_errors():
    from aws_reg import classic as cl

    assert cl.classify_classic(400, {"message": "email already exists"}) == "aws_email_taken"
    assert cl.classify_classic(400, {"message": "captcha failed"}) == "aws_captcha_required"
    assert cl.classify_classic(429, {}) == "aws_rate_limited"
    assert cl.classify_classic(403, {}) == "aws_session_missing"


def test_extract_fingerprint_from_hooked_body():
    from aws_reg import browser as br

    body = json.dumps({"csrf": "C", "metadata1": "FP-BLOB", "captchaStatusToken": "AMS-TOK", "step": "CODE"})
    fp = br.extract_fingerprint(body)
    assert fp["metadata1"] == "FP-BLOB"
    assert fp["captchaStatusToken"] == "AMS-TOK"
    assert fp["csrf"] == "C"

    form = "metadata1=FP2&captchaStatusToken=AMS2"
    fp2 = br.extract_fingerprint(form)
    assert fp2["metadata1"] == "FP2"
    assert fp2["captchaStatusToken"] == "AMS2"
    assert br.extract_fingerprint("")["metadata1"] == ""

# ------------------------------------------------------------------ OTP


def test_extract_code_skips_years():
    from aws_reg import otp

    assert otp.extract_code("Your code is 839201.") == "839201"
    assert otp.extract_code("Copyright 2026 AWS") == ""
    assert otp.extract_code("valid 2 hours: 451287") == "451287"
    assert otp.extract_code("") == ""


def test_looks_like_aws():
    from aws_reg import otp

    assert otp.looks_like_aws("Verify your email", "no-reply@signin.aws") is True
    assert otp.looks_like_aws("hello", "friend@example.com") is False


def test_manual_provider_validates():
    from aws_reg import otp

    assert otp.ManualProvider(code="123456")() == "123456"
    with pytest.raises(otp.OtpError):
        otp.ManualProvider(code="12")()
    with pytest.raises(otp.OtpError):
        otp.ManualProvider(code="abcdef")()


def test_build_provider_prefers_manual_then_imap():
    from aws_reg import otp

    assert otp.build_provider(code="") is None
    assert isinstance(otp.build_provider(code="654321"), otp.ManualProvider)
    imap = otp.build_provider(imap_host="imap.example.com", imap_user="u", imap_pass="p", timeout=1)
    assert isinstance(imap, otp.ImapProvider)
