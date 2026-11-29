"""离线测试：Kilo 网关（模型/免费判定/匿名 chat/错误分类/Key 池）。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from kilo_reg import gateway as gw  # noqa: E402
from kilo_reg.store import Store  # noqa: E402

MODELS = {
    "data": [
        {"id": "kilo-auto/efficient"},
        {"id": "kilo-auto/free"},
        {"id": "anthropic/claude-opus-5.5"},
        {"id": "liquid/lfm-3-1.7b:free"},
        {"id": "z-ai/glm-5:free"},
    ]
}


def transport(handler):
    return httpx.MockTransport(handler)


# ---------------------------------------------------------------- 免费判定


def test_is_free_markers():
    assert gw.is_free("liquid/lfm-3-1.7b:free") is True
    assert gw.is_free("kilo-auto/free") is True
    assert gw.is_free("anthropic/claude-opus-5.5") is False
    assert gw.is_free("") is False


def test_pick_free_orders_and_limits():
    ids = ["a:free", "b", "c:free", "kilo-auto/free"]
    assert gw.pick_free(ids) == ["a:free", "c:free", "kilo-auto/free"]
    assert gw.pick_free(ids, limit=1) == ["a:free"]


# ---------------------------------------------------------------- 模型列表


def test_list_models_splits_free():
    def handler(request):
        assert request.url.path.endswith("/models")
        return httpx.Response(200, json=MODELS)

    info = gw.list_models(gw.KiloTarget(), transport=transport(handler))
    assert info["count"] == 5
    assert info["free"] == ["kilo-auto/free", "liquid/lfm-3-1.7b:free", "z-ai/glm-5:free"]


def test_list_models_raises_on_error():
    def handler(request):
        return httpx.Response(503, text="down")

    with pytest.raises(gw.KiloError) as captured:
        gw.list_models(gw.KiloTarget(), transport=transport(handler))
    assert captured.value.kind == "kilo_models_failed"


# ---------------------------------------------------------------- 匿名 chat


def test_chat_anonymous_ok():
    def handler(request):
        body = json.loads(request.content)
        assert body["model"] == "kilo-auto/free"
        assert "authorization" not in {k.lower() for k in request.headers}
        return httpx.Response(
            200,
            json={
                "model": "nvidia/nemotron-3-ultra-550b:free",
                "choices": [{"message": {"content": "ok"}}],
            },
        )

    result = gw.chat(gw.KiloTarget(), transport=transport(handler))
    assert result["ok"] is True
    assert result["routed"] == "nvidia/nemotron-3-ultra-550b:free"
    assert result["reply"] == "ok"


def test_chat_paid_requires_key():
    def handler(request):
        return httpx.Response(
            401,
            json={"error": {"code": "PAID_MODEL_AUTH_REQUIRED", "message": "You need to sign in"}},
        )

    result = gw.chat(gw.KiloTarget(), model="anthropic/claude-opus-5.5", transport=transport(handler))
    assert result["ok"] is False
    assert result["error"]["code"] == "PAID_MODEL_AUTH_REQUIRED"
    assert gw.classify(result["status"], result["error"]) == "kilo_paid_requires_key"


def test_chat_sends_bearer_and_org_header():
    seen = {}

    def handler(request):
        seen["auth"] = request.headers.get("authorization")
        seen["org"] = request.headers.get("x-kilocode-organizationid")
        return httpx.Response(200, json={"choices": [{"message": {"content": "hi"}}]})

    gw.chat(gw.KiloTarget(key="jwt-abc", org_id="org-1"), transport=transport(handler))
    assert seen["auth"] == "Bearer jwt-abc"
    assert seen["org"] == "org-1"


# ---------------------------------------------------------------- 错误分类


@pytest.mark.parametrize(
    "status,payload,expected",
    [
        (401, {"error": {"code": "INVALID_TOKEN"}}, "kilo_invalid_key"),
        (402, {"error": {"code": "insufficient_credits"}}, "kilo_out_of_credits"),
        (403, {"error": {"code": "policy"}}, "kilo_org_blocked"),
        (429, {"error": {"code": "rate"}}, "kilo_rate_limited"),
        (413, {}, "kilo_payload_too_large"),
        (500, {}, "kilo_upstream_error"),
        (400, {}, "kilo_error"),
    ],
)
def test_classify(status, payload, expected):
    assert gw.classify(status, payload) == expected


# ---------------------------------------------------------------- Key 池


def test_store_roundtrip(tmp_path):
    store = Store(tmp_path / "kilo.sqlite3")
    try:
        assert store.add({"label": "a", "key": "jwt-1", "orgId": "org"}) is True
        assert store.add({"label": "a", "key": "jwt-2", "orgId": "org"}) is False
        assert store.keys() == ["jwt-2"]
        assert store.counts() == {"keys": 1, "active": 1}

        target = tmp_path / "keys.txt"
        assert store.export(target) == 1
        assert target.read_text(encoding="utf-8").strip() == "jwt-2|org"

        store.mark("a", ok=False, kind="kilo_invalid_key", reason="401")
        assert store.counts()["active"] == 0
        assert store.accounts()[0]["last_error"].startswith("kilo_invalid_key")
    finally:
        store.close()


def test_key_lines_format():
    assert gw.key_lines(["a", "", "b"], org_id="") == ["a", "b"]
    assert gw.key_lines(["a"], org_id="org") == ["a|org"]