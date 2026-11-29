"""离线测试：Quick 会话池 / 探活 / 能力门槛 / 明确"无注册入口"。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from quickwork_reg import session as S  # noqa: E402
from quickwork_reg.store import Store  # noqa: E402

TOKEN = "eyJhbGciOiJIUzI1NiJ9.quick-instance-token.payload"


# ------------------------------------------------------------------ 解析


def test_parse_sessions_accepts_three_shapes():
    text = "\n".join(
        [
            "# comment",
            TOKEN,
            f"token-only\t{TOKEN}",
            f"laptop|{TOKEN}|http://127.0.0.1:9999|me@example.com",
            "",
        ]
    )
    rows = S.parse_sessions(text)
    assert len(rows) == 3
    assert rows[0].outpost == S.OUTPOST_DEFAULT
    assert rows[0].token == TOKEN
    assert rows[1].token == "token-only"
    assert rows[1].outpost == TOKEN
    assert rows[2].label == "laptop"
    assert rows[2].outpost == "http://127.0.0.1:9999"
    assert rows[2].email == "me@example.com"


def test_session_masks_token():
    session = S.Session(token=TOKEN, label="a")
    assert "…" in session.masked
    assert session.masked != TOKEN
    assert TOKEN not in session.masked
    assert "tokenPreview" in session.public()
    assert TOKEN not in json.dumps(session.public())


# ------------------------------------------------------------------ 探活


def test_probe_session_hits_local_routes():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.headers.get("authorization") != f"Bearer {TOKEN}":
            return httpx.Response(401)
        if request.url.path == "/local/invoke_tool":
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)

    real = httpx.Client

    def patched(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real(*args, **kwargs)

    original = httpx.Client
    httpx.Client = patched
    try:
        report = S.probe_session(S.Session(token=TOKEN, outpost="http://127.0.0.1:8780"))
    finally:
        httpx.Client = original

    assert report["reachable"] is True
    assert report["authorized"] is True
    assert any(item["route"] == "/local/invoke_tool" for item in report["routes"])
    assert seen, "应该真的打了 outpost"


def test_probe_session_unauthorized():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401)

    original = httpx.Client

    def patched(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return original(*args, **kwargs)

    httpx.Client = patched
    try:
        report = S.probe_session(S.Session(token="bad", outpost="http://127.0.0.1:8780"))
    finally:
        httpx.Client = original
    assert report["authorized"] is False


def test_probe_session_raises_when_outpost_down():
    original = httpx.Client

    def patched(*args, **kwargs):
        def boom(request):
            raise httpx.ConnectError("refused")

        kwargs["transport"] = httpx.MockTransport(boom)
        return original(*args, **kwargs)

    httpx.Client = patched
    try:
        with pytest.raises(S.QuickError) as captured:
            S.probe_session(S.Session(token=TOKEN, outpost="http://127.0.0.1:1"))
        assert captured.value.kind == S.KIND_NO_OUTPOST
    finally:
        httpx.Client = original


# -------------------------------------------------------------- 能力门槛


def test_capability_never_claims_signup():
    cap = S.capability([S.Session(token=TOKEN)], outpost_up=True)
    assert cap.ready is True
    assert cap.signup is False
    payload = cap.as_dict()
    assert payload["signup"] is False
    assert "SSO" in payload["note"]


def test_capability_lists_missing():
    cap = S.capability([], outpost_up=False)
    assert cap.ready is False
    missing = cap.missing()
    assert any("instance token" in item for item in missing)
    assert any("outpost" in item for item in missing)


def test_signup_raises_with_explanation():
    with pytest.raises(S.QuickError) as captured:
        S.signup("a@b.c", "pw")
    assert captured.value.kind == S.KIND_SSO_ONLY
    assert "SSO" in str(captured.value)


# ------------------------------------------------------------------ 落库


def test_store_add_updates_and_exports(tmp_path):
    store = Store(tmp_path / "q.sqlite3")
    try:
        assert store.add(S.Session(token=TOKEN, label="laptop", outpost="http://127.0.0.1:8780").as_dict()) is True
        assert store.add(S.Session(token=TOKEN + "-v2", label="laptop").as_dict()) is False, "同 id 是更新"
        assert store.tokens() == [TOKEN + "-v2"]
        assert store.counts() == {"sessions": 1, "active": 1}

        target = tmp_path / "tokens.txt"
        assert store.export(target) == 1
        assert target.read_text(encoding="utf-8").strip() == TOKEN + "-v2"

        store.mark("laptop", ok=False, reason="401")
        assert store.sessions()[0]["status"] == "error"
        store.fail("laptop", S.KIND_UNAUTHORIZED, "401")
        assert store.failures()[0]["kind"] == S.KIND_UNAUTHORIZED
    finally:
        store.close()


def test_store_export_json(tmp_path):
    store = Store(tmp_path / "q.sqlite3")
    try:
        store.add(S.Session(token=TOKEN, label="a").as_dict())
        target = tmp_path / "sessions.jsonl"
        assert store.export(target, kind="json") == 1
        row = json.loads(target.read_text(encoding="utf-8").strip())
        assert row["label"] == "a"
        assert row["token"] == TOKEN
    finally:
        store.close()
