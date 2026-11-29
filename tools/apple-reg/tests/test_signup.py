"""离线测试：iCloud/Apple ID 注册协议 + 短信通道（MockTransport，不联网、不建号）。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from apple_reg import signup as S  # noqa: E402
from apple_reg import sms as sms_api  # noqa: E402
from apple_reg.cli import main as cli_main  # noqa: E402

GOOD_COOKIE = {"scnt": "scnt-abc", "aasp": "aasp-1"}
BOT = {"X-Apple-Id-Session-Id": "sess-1", "X-Apple-Widget-Key": "key-1"}


def spec(**kw) -> S.SignupRequest:
    base = dict(
        email="ada@example.com",
        password="Xk9#mQ2vLp7!aB",
        phone="+15551234567",
        cookies=dict(GOOD_COOKIE),
        scnt="scnt-abc",
        bot_headers=dict(BOT),
    )
    base.update(kw)
    return S.SignupRequest(**base)


# ------------------------------------------------------------------ capability


def test_capability_reports_each_missing_piece():
    empty = S.capability(S.SignupRequest(email="", password="", phone=""))
    assert empty.ready is False
    missing = empty.missing()
    assert any("会话" in item for item in missing)
    assert any("机器人" in item for item in missing)
    assert any("手机号" in item for item in missing)

    full = S.capability(spec(), sms_configured=True)
    assert full.ready is True
    assert full.missing() == []
    assert full.as_dict()["ready"] is True


def test_capability_requires_sms_even_with_phone():
    cap = S.capability(spec(), sms_configured=False)
    assert cap.phone is True and cap.sms is False
    assert cap.ready is False
    assert any("短信" in item for item in cap.missing())


# ------------------------------------------------------------------- 错误分类


def test_service_errors_parsed_and_classified():
    body = {"serviceErrors": [{"code": "-22406", "message": "Too many attempts"}]}
    assert S.AppleSignup._service_errors(body) == [{"code": "-22406", "message": "Too many attempts"}]

    client = S.AppleSignup(spec(), transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    try:
        with pytest.raises(S.AppleSignupError) as captured:
            client._raise_for("x", 429, body)
        assert captured.value.kind == S.KIND_RATE
    finally:
        client.close()


def test_empty_body_means_missing_session():
    client = S.AppleSignup(spec(), transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    try:
        with pytest.raises(S.AppleSignupError) as captured:
            client._raise_for("/account/complete", 200, None)
        assert captured.value.kind == S.KIND_SESSION
        assert "会话" in str(captured.value)
    finally:
        client.close()


def test_bot_and_taken_classification():
    client = S.AppleSignup(spec(), transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    try:
        with pytest.raises(S.AppleSignupError) as bot:
            client._raise_for("x", 400, {"serviceErrors": [{"code": "-21607", "message": "captcha required"}]})
        assert bot.value.kind == S.KIND_BOT

        with pytest.raises(S.AppleSignupError) as taken:
            client._raise_for("x", 400, {"serviceErrors": [{"code": "-1", "message": "already in use"}]})
        assert taken.value.kind == S.KIND_TAKEN
    finally:
        client.close()


# ---------------------------------------------------------------------- 流程


class Backend:
    """复刻创建流程：先要会话，再校验密码，再走手机，最后 complete。"""

    def __init__(self, *, has_session=True, phone_code="123456", complete_body=None):
        self.has_session = has_session
        self.phone_code = phone_code
        self.complete_body = complete_body if complete_body is not None else {"ok": True, "scnt": "new"}
        self.calls: list[tuple[str, dict]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content) if request.content else {}
        self.calls.append((path, body))

        session_ok = self.has_session or "scnt" in {c.name for c in request.headers.get_list and []}  # noqa: SIM118
        cookie_header = request.headers.get("cookie", "")
        session_ok = self.has_session or "scnt=" in cookie_header

        if path == "/account/":
            return httpx.Response(200, text="<html>account</html>")

        if path.endswith("/account/validate/password"):
            if not session_ok:
                return httpx.Response(403, text="")
            return httpx.Response(200, json={"ok": True})

        if path.endswith("/account/security/verify/phone"):
            if not session_ok:
                return httpx.Response(401, text="")
            return httpx.Response(200, json={"sent": True})

        if path.endswith("/account/security/verify/phone/securitycode"):
            code = str((body.get("phoneNumberVerification") or {}).get("code") or "")
            if code != self.phone_code:
                return httpx.Response(400, json={"serviceErrors": [{"code": "-1", "message": "phone verification failed"}]})
            return httpx.Response(200, json={"verified": True})

        if path.endswith("/account/complete"):
            if not session_ok:
                return httpx.Response(200, text="")
            return httpx.Response(200, json=self.complete_body)

        return httpx.Response(404, text="nope")


def make_client(backend: Backend, **kw) -> S.AppleSignup:
    return S.AppleSignup(spec(**kw), transport=httpx.MockTransport(backend.handler))


def test_run_creates_account_when_everything_present():
    backend = Backend()
    with make_client(backend) as client:
        result = client.run(sms=lambda: "123456")
    assert result["ok"] is True
    steps = [step["step"] for step in result["steps"]]
    assert steps[0] == "warm"
    assert "validate_password" in steps
    assert "verify_phone_code" in steps
    assert steps[-1] == "complete"
    # 手机码真的进了请求
    codes = [body for path, body in backend.calls if path.endswith("securitycode")]
    assert codes and codes[0]["phoneNumberVerification"]["code"] == "123456"


def test_run_without_phone_is_explicit():
    backend = Backend()
    with make_client(backend, phone="") as client:
        with pytest.raises(S.AppleSignupError) as captured:
            client.run()
    assert captured.value.kind == S.KIND_PHONE
    assert "手机号" in str(captured.value)


def test_run_deferred_phone_send_when_session_missing():
    backend = Backend(has_session=False)
    with make_client(backend, cookies={}, scnt="") as client:
        with pytest.raises(S.AppleSignupError) as captured:
            client.run(sms=lambda: "123456")
    # 没会话时 complete 给空 body → 会话缺失
    assert captured.value.kind == S.KIND_SESSION


def test_warm_reports_cookie_names():
    backend = Backend()
    with make_client(backend) as client:
        info = client.warm()
    assert info["status"] == 200
    assert "scnt" in info["cookies"]


def test_bot_headers_reach_the_wire():
    seen: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(dict(request.headers))
        return httpx.Response(200, json={"ok": True})

    with S.AppleSignup(spec(), transport=httpx.MockTransport(handler)) as client:
        client.validate_password()
    header_names = {name.lower() for name in seen[0]}
    assert "x-apple-widget-key" in header_names
    assert seen[0].get("scnt") == "scnt-abc"


# ---------------------------------------------------------------------- 短信


def test_manual_provider():
    provider = sms_api.ManualProvider(number="+1555", code="999")
    assert provider.acquire() == "+1555"
    assert provider.wait_code("+1555") == "999"

    with pytest.raises(sms_api.SmsError):
        sms_api.ManualProvider().acquire()
    with pytest.raises(sms_api.SmsError):
        sms_api.ManualProvider(number="+1555").wait_code("+1555")


def test_5sim_acquire_and_code():
    def handler(request: httpx.Request) -> httpx.Response:
        if "/buy/activation/" in request.url.path:
            return httpx.Response(200, json={"id": 42, "phone": "+15550001111"})
        if "/user/check/42" in request.url.path:
            return httpx.Response(200, json={"sms": [{"text": "Your Apple code is 654321"}]})
        return httpx.Response(404)

    provider = sms_api.FiveSimProvider("key", transport=httpx.MockTransport(handler))
    try:
        number = provider.acquire()
        assert number == "+15550001111"
        assert provider.wait_code(number, timeout=2, poll=0.01) == "654321"
    finally:
        provider.close()


def test_5sim_rejects_when_unavailable():
    provider = sms_api.FiveSimProvider("key", transport=httpx.MockTransport(lambda r: httpx.Response(400, text="no numbers")))
    try:
        with pytest.raises(sms_api.SmsError) as captured:
            provider.acquire()
        assert captured.value.kind == "sms_unavailable"
    finally:
        provider.close()


def test_sms_activate_roundtrip():
    def handler(request: httpx.Request) -> httpx.Response:
        action = request.url.params.get("action")
        if action == "getNumber":
            return httpx.Response(200, text="ACCESS_NUMBER:777:+15552223333")
        if action == "getStatus":
            return httpx.Response(200, text="STATUS_OK:112233")
        return httpx.Response(200, text="OK")

    provider = sms_api.SmsActivateProvider("key", transport=httpx.MockTransport(handler))
    try:
        number = provider.acquire()
        assert number == "+15552223333"
        assert provider.wait_code(number, timeout=2, poll=0.01) == "112233"
    finally:
        provider.close()


def test_build_provider_requires_key():
    with pytest.raises(sms_api.SmsError) as captured:
        sms_api.build_provider("5sim", api_key="")
    assert captured.value.kind == "sms_no_key"

    with pytest.raises(sms_api.SmsError) as unknown:
        sms_api.build_provider("telepathy", api_key="k")
    assert unknown.value.kind == "sms_unknown_provider"

    assert isinstance(sms_api.build_provider("manual", number="+1"), sms_api.ManualProvider)


# ----------------------------------------------------------------------- CLI


def test_cli_signup_reports_capability_gap(capsys, tmp_path):
    code = cli_main(["signup", "--email", "a@example.com", "--out", str(tmp_path), "--json"])
    events = [json.loads(line) for line in capsys.readouterr().out.strip().split("\n") if line.strip()]
    assert code == 2
    cap = [e for e in events if e.get("type") == "capability"]
    assert cap and cap[0]["ready"] is False
    assert cap[0]["missing"]
