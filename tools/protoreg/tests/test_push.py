"""离线测试：protoreg → new-api 推送（两套写法 / 去重 / 鉴权 / dry-run）。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from protoreg import push as P  # noqa: E402

RECORD = {
    "site": "agnes",
    "email": "a@b.c",
    "password": "pw",
    "apiKey": "sk-agnes-1",
    "apiBase": "https://api.agnes-ai.cn/v1",
    "models": "agnes-3.0-flash,agnes-2.5-flash",
    "group": "default",
    "label": "agnes:a@b.c",
}


def pusher(handler, **kwargs) -> P.NewApiPusher:
    return P.NewApiPusher("http://newapi.test", "tok-1", transport=httpx.MockTransport(handler), **kwargs)


# ---------------------------------------------------------------- 记录 → 渠道


def test_channel_from_record_matches_newapi_fields():
    channel = P.channel_from_record(RECORD)
    assert channel["type"] == 1
    assert channel["name"] == "agnes:a@b.c"
    assert channel["base_url"] == "https://api.agnes-ai.cn/v1"
    assert channel["key"] == "sk-agnes-1"
    assert channel["models"].startswith("agnes-3.0-flash")
    assert channel["group"] == "default"


def test_channel_from_record_overrides():
    channel = P.channel_from_record(RECORD, type_id=14, group="vip", priority=5, weight=10)
    assert channel["type"] == 14
    assert channel["group"] == "vip"
    assert channel["priority"] == 5 and channel["weight"] == 10


# ---------------------------------------------------------------- 建渠道


def test_create_channel_wrapped_mode():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json={"success": True, "data": {"id": 42}})

    result = pusher(handler).create_channel(P.channel_from_record(RECORD))
    assert result.action == "created"
    assert result.channel_id == 42
    assert seen["body"]["mode"] == "single", "新版必须先试 mode 包装"
    assert seen["body"]["channel"]["key"] == "sk-agnes-1"
    assert seen["auth"] == "Bearer tok-1"


def test_create_channel_falls_back_to_raw_body():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append("wrapped" if "mode" in body else "raw")
        if "mode" in body:
            return httpx.Response(422, json={"message": "invalid mode"})
        return httpx.Response(200, json={"success": True, "data": {"id": 7}})

    client = pusher(handler)
    result = client.create_channel(P.channel_from_record(RECORD))
    assert result.action == "created"
    assert calls == ["wrapped", "raw"]
    assert client.mode == "raw", "退回成功后要记住写法"


def test_create_channel_auth_failure_is_explicit():
    result = pusher(lambda r: httpx.Response(401, json={"message": "unauthorized"})).create_channel(
        P.channel_from_record(RECORD)
    )
    assert result.action == "failed"
    assert "鉴权失败" in result.error


def test_create_channel_duplicate_is_exists():
    result = pusher(lambda r: httpx.Response(409, text="channel name exists")).create_channel(
        P.channel_from_record(RECORD)
    )
    assert result.action == "exists"


def test_create_channel_server_error_keeps_body():
    result = pusher(lambda r: httpx.Response(500, text="boom")).create_channel(P.channel_from_record(RECORD))
    assert result.action == "failed"
    assert "boom" in result.error


def test_new_api_user_header_only_when_given():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["user"] = request.headers.get("new-api-user")
        return httpx.Response(200, json={"data": {"id": 1}})

    pusher(handler).create_channel(P.channel_from_record(RECORD))
    assert seen["user"] is None

    seen.clear()
    pusher(handler, user_id="9").create_channel(P.channel_from_record(RECORD))
    assert seen["user"] == "9"


# ---------------------------------------------------------------- 批量


def test_push_many_skip_existing():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"data": [{"id": 1, "name": "agnes:a@b.c"}]})
        return httpx.Response(200, json={"data": {"id": 2}})

    results = pusher(handler).push_many([P.channel_from_record(RECORD)], skip_existing=True)
    assert results[0].action == "exists"


def test_push_many_creates_when_not_existing():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"data": []})
        return httpx.Response(200, json={"data": {"id": 3}})

    results = pusher(handler).push_many([P.channel_from_record(RECORD)], skip_existing=True)
    assert results[0].action == "created"
    assert results[0].channel_id == 3


def test_push_many_dry_run_never_calls_network():
    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
        raise AssertionError("dry-run 不该发请求")

    results = pusher(handler).push_many([P.channel_from_record(RECORD)], dry_run=True)
    assert results[0].action == "dry-run"


def test_list_channels_handles_dict_wrapper():
    rows = pusher(lambda r: httpx.Response(200, json={"data": {"items": [{"id": 1, "name": "x"}]}})).list_channels()
    assert rows == [{"id": 1, "name": "x"}]


def test_bad_base_url_is_rejected():
    with pytest.raises(P.PushError) as captured:
        P.NewApiPusher("newapi.test", "t")
    assert captured.value.kind == "push_bad_url"

def test_update_channel_uses_put_and_returns_updated():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"success": True})

    pusher = P.NewApiPusher("http://newapi.test", "tok-1", transport=httpx.MockTransport(handler))
    result = pusher.update_channel(7, {"name": "kilo:b@b.c", "key": "sk-new"})
    assert result.action == "updated"
    assert seen["method"] == "PUT", "换 key 必须 PUT：POST 只会 409"
    assert seen["body"]["id"] == 7
    assert seen["body"]["key"] == "sk-new"


def test_update_channel_auth_failure():
    pusher = P.NewApiPusher("http://newapi.test", "tok-1", transport=httpx.MockTransport(lambda r: httpx.Response(401)))
    result = pusher.update_channel(7, {"name": "n"})
    assert result.action == "failed" and "鉴权失败" in result.error
