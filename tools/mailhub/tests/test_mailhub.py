"""离线测试：mailhub 解析（软换行/RFC2047/HTML 拆码）+ 各 provider（MockTransport）。"""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

import httpx
import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from mailhub import parse as P  # noqa: E402
from mailhub import providers as M  # noqa: E402

# ---------------------------------------------------------------- 解析


def raw_mail(subject: str, body: str, *, cte: str = "", ctype: str = "text/plain") -> bytes:
    headers = [
        "From: AWS <no-reply@signin.aws>",
        f"Subject: {subject}",
        "Date: Fri, 28 Nov 2026 22:00:00 +0800",
        f"Content-Type: {ctype}; charset=utf-8",
    ]
    if cte:
        headers.append(f"Content-Transfer-Encoding: {cte}")
    return ("\r\n".join(headers) + "\r\n\r\n" + body).encode()


def test_decode_plain_message():
    message = P.decode_message(raw_mail("Your code", "Your verification code is 839201."))
    assert message.subject == "Your code"
    assert "signin.aws" in message.sender
    assert P.extract_code(message.body, "aws") == "839201"


def test_decode_quoted_printable_soft_break_keeps_code_whole():
    """QP 软换行会把 `839` / `201` 拆两行 —— 必须解码后拼回。"""
    body = "Your verification code is 839=\r\n201 and it expires soon."
    message = P.decode_message(raw_mail("Code", body, cte="quoted-printable"))
    assert "839201" in message.body.replace("\n", ""), message.body
    assert P.extract_code(message.body, "aws") == "839201"


def test_decode_base64_body():
    body = base64.b64encode("Your code: 445566".encode()).decode()
    message = P.decode_message(raw_mail("Code", body, cte="base64"))
    assert P.extract_code(message.body, "aws") == "445566"


def test_decode_rfc2047_subject():
    subject = "=?UTF-8?B?" + base64.b64encode("你的验证码".encode()).decode() + "?="
    message = P.decode_message(raw_mail(subject, "code 123456"))
    assert "验证码" in message.subject


def test_strip_html_rejoins_split_code():
    """Grok 那类邮件会把码拆到多个 span —— `I6R</span>-<span>B2W`。"""
    html = "<div>Your code: <span>I6R</span>-<span>B2W</span></div>"
    text = P.strip_html(html)
    assert "I6R-B2W" in text
    assert P.extract_code(text, "xai") == "I6R-B2W"


def test_strip_html_drops_style_and_script():
    html = "<style>.sm-w-per-100{color:red}</style><script>var per=1;</script><p>code 998877</p>"
    text = P.strip_html(html)
    assert "sm-w-per-100" not in text
    assert "var per" not in text
    assert P.extract_code(text, "generic") == "998877"


def test_xai_code_requires_uppercase():
    assert P.extract_code("Your code is I6R-B2W", "xai") == "I6R-B2W"
    # 小写不该命中（避免误报）
    assert P.extract_code("your code is i6r-b2w", "xai") == ""


def test_generic_skips_year_like_numbers():
    assert P.extract_code("Copyright 2026 AWS. Code 445566", "aws") == "445566"
    assert P.extract_code("no code here 2026", "generic") == ""


def test_extract_link_prefers_keyword():
    body = "click https://x.test/a/1 or https://x.test/verify?t=9"
    assert P.extract_link(body, prefer=["verify"]).endswith("t=9")


def test_best_code_prefers_subject_when_keyword_matches():
    message = P.Message(subject="Amazon: 112233", text="other 998877")
    assert P.best_code(message, kind="aws", keywords=["amazon"]) == "112233"


# ---------------------------------------------------------------- outlook 账号行


def test_parse_outlook_line_four_and_six_segments():
    four = M.parse_outlook_line("a@outlook.com----pw----client-1----rt-1")
    assert four["email"] == "a@outlook.com"
    assert four["client_id"] == "client-1"
    assert four["refresh_token"] == "rt-1"

    six = M.parse_outlook_line("b@outlook.com----pw----client-2----rt-2----rec@x.com")
    assert six["recovery"] == "rec@x.com"


def test_parse_outlook_line_rejects_garbage():
    with pytest.raises(M.MailError):
        M.parse_outlook_line("not-an-account")


# ---------------------------------------------------------------- outlook provider


def test_outlook_refresh_and_graph_messages():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "login.microsoftonline.com":
            seen["token_body"] = request.content.decode()
            return httpx.Response(200, json={"access_token": "at-1"})
        if request.url.host == "graph.microsoft.com":
            seen["graph_auth"] = request.headers.get("authorization")
            return httpx.Response(
                200,
                json={
                    "value": [
                        {
                            "subject": "Verify your email",
                            "from": {"emailAddress": {"address": "no-reply@signin.aws"}},
                            "body": {"contentType": "text", "content": "code 778899"},
                        }
                    ]
                },
            )
        return httpx.Response(404)

    provider = M.OutlookProvider(["a@outlook.com----pw----cid----rt"], transport=httpx.MockTransport(handler))
    try:
        assert provider.refresh("rt", client_id="cid") == "at-1"
        assert "grant_type=refresh_token" in seen["token_body"]
        box = provider.acquire()
        assert box.address == "a@outlook.com"
        code = provider.wait_code(box, kind="aws", keywords=["aws"], timeout=5, poll=0.01)
        assert code == "778899"
        assert seen["graph_auth"] == "Bearer at-1"
    finally:
        provider.close()


def test_outlook_pool_exhausts():
    provider = M.OutlookProvider(["a@outlook.com----pw"], transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})))
    try:
        provider.acquire()
        with pytest.raises(M.MailError) as captured:
            provider.acquire()
        assert captured.value.kind == "mail_exhausted"
    finally:
        provider.close()


def test_outlook_token_failure_is_typed():
    provider = M.OutlookProvider(
        ["a@outlook.com----pw----cid----rt"],
        transport=httpx.MockTransport(lambda r: httpx.Response(400, text="AADSTS7005106")),
    )
    try:
        with pytest.raises(M.MailError) as captured:
            provider.refresh("rt")
        assert captured.value.kind == "mail_token_failed"
        assert "AADSTS7005106" in str(captured.value.detail)
    finally:
        provider.close()


# ---------------------------------------------------------------- cloudflare


def test_cloudflare_acquire_and_wait_code():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/domains":
            return httpx.Response(200, json={"results": [{"domain": "mail.test"}]})
        if request.url.path == "/admin/new_address":
            body = json.loads(request.content)
            return httpx.Response(200, json={"address": f"{body['name']}@mail.test", "jwt": "jwt-1"})
        if request.url.path == "/api/mails":
            return httpx.Response(200, json={"results": [{"subject": "AWS code", "text": "your code is 556677"}]})
        return httpx.Response(404)

    provider = M.CloudflareProvider("https://cf.test", admin_auth="admin", transport=httpx.MockTransport(handler))
    try:
        box = provider.acquire("aws01")
        assert box.address == "aws01@mail.test"
        assert box.token == "jwt-1"
        assert provider.wait_code(box, kind="aws", keywords=["aws"], timeout=3, poll=0.01) == "556677"
    finally:
        provider.close()


# ---------------------------------------------------------------- duckmail


def test_duckmail_acquire_and_wait_code():
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/domains":
            return httpx.Response(200, json={"hydra:member": [{"domain": "duck.test"}]})
        if path == "/accounts":
            return httpx.Response(201, json={"id": "acc-1"})
        if path == "/token":
            return httpx.Response(200, json={"token": "tok-1"})
        if path == "/messages":
            return httpx.Response(200, json={"hydra:member": [{"id": "m1", "subject": "code"}]})
        if path == "/messages/m1":
            return httpx.Response(200, json={"text": "here is 112244"})
        return httpx.Response(404)

    provider = M.DuckMailProvider("https://duck.test", transport=httpx.MockTransport(handler))
    try:
        box = provider.acquire("d1")
        assert box.address == "d1@duck.test"
        assert box.token == "tok-1"
        assert provider.wait_code(box, kind="generic", timeout=3, poll=0.01) == "112244"
    finally:
        provider.close()


# ---------------------------------------------------------------- manual / build


def test_manual_provider():
    provider = M.ManualProvider(address="me@x.com", code="123456")
    assert provider.acquire().address == "me@x.com"
    assert provider.wait_code("me@x.com") == "123456"

    empty = M.ManualProvider()
    with pytest.raises(M.MailError):
        empty.acquire()
    with pytest.raises(M.MailError):
        M.ManualProvider(address="me@x.com").wait_code("me@x.com")


def test_build_dispatch():
    assert isinstance(M.build({"provider": "manual", "address": "a@b.c"}), M.ManualProvider)
    assert isinstance(M.build({"provider": "imap", "host": "h", "user": "u@d.c", "password": "p"}), M.ImapProvider)
    assert isinstance(M.build({"provider": "cloudflare", "base": "https://cf.test"}), M.CloudflareProvider)
    assert isinstance(M.build({"provider": "duckmail"}), M.DuckMailProvider)
    with pytest.raises(M.MailError) as captured:
        M.build({"provider": "telepathy"})
    assert captured.value.kind == "mail_unknown_provider"


def test_imap_acquire_uses_catchall_domain():
    provider = M.ImapProvider(host="h", user="box@dom.test", password="p")
    box = provider.acquire("aws07")
    assert box.address == "aws07@dom.test"
    assert box.provider == "imap"

# ---------------------------------------------------------------- gmail


def test_gmail_preset_uses_imap_host():
    provider = M.build({"provider": "gmail", "user": "someone@gmail.com", "password": "app-pass"})
    assert provider.name == "imap"
    assert provider.host == "imap.gmail.com"
    assert provider.port == 993
    assert provider.user == "someone@gmail.com"
    assert provider.domain == "gmail.com"


def test_gmail_accepts_address_alias():
    provider = M.build({"provider": "googlemail", "address": "a@googlemail.com", "app_password": "x"})
    assert provider.user == "a@googlemail.com"
    assert provider.domain == "googlemail.com"
