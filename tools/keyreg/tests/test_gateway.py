"""离线测试：keyreg.gateway（候选生成 / 探活 / 逐个试到达标）。"""

from __future__ import annotations

import sys
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from keyreg import gateway as G  # noqa: E402


def transport(handler):
    return httpx.MockTransport(handler)


# ---------------------------------------------------------------- 候选生成


def test_candidates_prefer_declared_then_guesses():
    rows = G.candidates("https://api.inferway.ai/v1", docs="https://docs.inferway.ai/quickstart")
    assert rows[0] == "https://api.inferway.ai/v1", "声明值排第一"
    assert "https://api.inferway.ai" in rows
    assert "https://inferway.ai/api/v1" in rows, "去 api. 前缀的猜测"
    assert len(rows) == len(set(rows)), "不能有重复"


def test_candidates_handle_docs_domain():
    rows = G.candidates("https://api.albastov.com/v1", docs="https://docs.albastov.com/get-started/quick-start")
    assert "https://api.albastov.com/v1" in rows
    assert any("albastov.com" in row for row in rows)


def test_candidates_empty_input():
    assert G.candidates("") == []


# ---------------------------------------------------------------- 探活


def test_probe_counts_models_on_200():
    def handler(request):
        assert request.url.path.endswith("/models")
        return httpx.Response(200, json={"data": [{"id": "a"}, {"id": "b"}]})

    got = G.probe("https://api.test/v1", transport=transport(handler))
    assert got.status == 200
    assert got.models == 2
    assert got.public is True and got.usable is True


def test_probe_401_is_usable_but_not_public():
    got = G.probe("https://api.test/v1", transport=transport(lambda r: httpx.Response(401, json={"detail": "Unauthorized"})))
    assert got.status == 401
    assert got.usable is True, "401 说明主机+路径都对"
    assert got.public is False


def test_probe_connection_error_is_status_zero():
    def handler(request):
        raise httpx.ConnectError("dns")

    got = G.probe("https://nope.test/v1", transport=transport(handler))
    assert got.status == 0
    assert got.usable is False
    assert got.error


# ---------------------------------------------------------------- 逐个试


def test_resolve_skips_404_and_stops_at_401():
    seen = []

    def handler(request):
        seen.append(str(request.url))
        if request.url.host == "api.dead.test":
            return httpx.Response(404)
        if request.url.host == "dead.test":
            return httpx.Response(401, json={"detail": "Unauthorized"})
        return httpx.Response(500)

    res = G.resolve("https://api.dead.test/v1", transport=transport(handler))
    assert res.ok is True
    assert res.status == 401
    assert "dead.test" in res.base
    assert len(res.tried) >= 2, "404 之后要继续试"


def test_resolve_all_fail_reports_last():
    res = G.resolve("https://api.none.test/v1", transport=transport(lambda r: httpx.Response(404)))
    assert res.ok is False
    assert res.status == 404
    assert res.tried


def test_resolve_hits_declared_first_when_200():
    res = G.resolve(
        "https://api.inferway.ai/v1",
        transport=transport(lambda r: httpx.Response(200, json={"data": [{"id": "x"}]})),
    )
    assert res.ok is True
    assert res.base == "https://api.inferway.ai/v1"
    assert len(res.tried) == 1, "第一个就通了就不该继续试"


def test_resolve_many_rows():
    def handler(request):
        if request.url.host == "api.good.test":
            return httpx.Response(200, json={"data": []})
        return httpx.Response(404)

    rows = G.resolve_many(
        [{"name": "good", "base": "https://api.good.test/v1"}, {"name": "bad", "base": "https://api.bad.test/v1"}],
        transport=transport(handler),
    )
    assert rows[0]["ok"] is True and rows[0]["name"] == "good"
    assert rows[1]["ok"] is False


def test_403_is_blocked_not_ok():
    got = G.probe("https://api.test/v1", transport=transport(lambda r: httpx.Response(403)))
    assert got.status == 403
    assert got.usable is False, "403 是 WAF 拦，不能算找到网关"
    assert got.blocked is True


def test_resolve_skips_403_and_keeps_trying():
    def handler(request):
        if request.url.host == "api.blocked.test":
            return httpx.Response(403)
        return httpx.Response(401, json={"detail": "Unauthorized"})

    res = G.resolve("https://api.blocked.test/v1", transport=transport(handler))
    assert res.ok is True, "403 之后应该继续试别的候选"
    assert res.status == 401
