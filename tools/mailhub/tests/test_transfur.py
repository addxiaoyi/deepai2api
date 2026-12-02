"""TransFur 域名池回归。

不打真接口——全部用 mock transport。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx
import pytest

from mailhub import TransfurProvider, build


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler), trust_env=False)


def test_build_transfur_with_explicit_domains():
    provider = build({"provider": "transfur", "domains": ["fox.xwx.me"], "inner": {"provider": "manual", "code": "1"}})
    assert provider.name == "transfur"
    assert provider.domains == ["fox.xwx.me"]
    box = provider.acquire("aws01")
    assert box.address == "aws01@fox.xwx.me"
    assert box.provider == "transfur"


def test_acquire_rotates_domains():
    provider = build({"provider": "transfur", "domains": ["a.xwx.me", "b.net.fly"], "inner": {"provider": "manual"}})
    first = provider.acquire("x").address
    second = provider.acquire("y").address
    third = provider.acquire("z").address
    assert first.endswith("@a.xwx.me")
    assert second.endswith("@b.net.fly")
    assert third.endswith("@a.xwx.me"), "应该轮转"


def test_acquire_generates_random_prefix_when_empty():
    provider = build({"provider": "transfur", "domains": ["a.xwx.me"], "inner": {"provider": "manual"}})
    box = provider.acquire()
    local = box.address.split("@")[0]
    assert local.startswith("m")
    assert len(local) >= 8


def test_no_domains_raises():
    provider = build({"provider": "transfur", "domains": [], "pool_path": "", "inner": {"provider": "manual"}})
    with pytest.raises(Exception) as excinfo:
        provider.acquire("x")
    assert "没有可用域名" in str(excinfo.value)


def test_no_inner_raises_on_wait_code():
    provider = build({"provider": "transfur", "domains": ["a.xwx.me"]})
    box = provider.acquire("x")
    with pytest.raises(Exception) as excinfo:
        provider.wait_code(box, timeout=0.1)
    assert "inner provider" in str(excinfo.value)


def test_inner_manual_returns_code():
    provider = build(
        {
            "provider": "transfur",
            "domains": ["a.xwx.me"],
            "inner": {"provider": "manual", "address": "x@a.xwx.me", "code": "778899"},
        }
    )
    box = provider.acquire("reg")
    assert provider.wait_code(box, timeout=1) == "778899"


def test_pool_path_filters_to_domains_with_mx(tmp_path):
    import json

    pool = tmp_path / "domains.json"
    pool.write_text(
        json.dumps(
            {
                "domains": [
                    {"fqdn": "withmx.xwx.me", "mx": {"host": "mail.local", "priority": 10}},
                    {"fqdn": "nomx.xwx.me"},
                ]
            }
        ),
        encoding="utf-8",
    )
    provider = build(
        {"provider": "transfur", "pool_path": str(pool), "inner": {"provider": "manual", "code": "1"}}
    )
    assert provider.domains == ["withmx.xwx.me"], "没 MX 的域名收不到信，不该用"


def test_pool_path_keeps_all_when_none_have_mx(tmp_path):
    import json

    pool = tmp_path / "domains.json"
    pool.write_text(json.dumps({"domains": [{"fqdn": "a.xwx.me"}, {"fqdn": "b.xwx.me"}]}), encoding="utf-8")
    provider = build(
        {"provider": "transfur", "pool_path": str(pool), "inner": {"provider": "manual", "code": "1"}}
    )
    assert len(provider.domains) == 2, "全都没 MX 时不要过滤成空"


def test_status_reports_domains_and_inner():
    provider = build(
        {"provider": "transfur", "domains": ["a.xwx.me", "b.xwx.me"], "inner": {"provider": "manual"}}
    )
    status = provider.status()
    assert status["provider"] == "transfur"
    assert status["domains"] == 2
    assert status["inner"]["provider"] == "manual"
