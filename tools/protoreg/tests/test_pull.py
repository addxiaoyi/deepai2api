"""离线测试：从 new-api 反拉渠道（映射 / 多 key / 分页 / 过滤 / 入库）。"""

from __future__ import annotations

import sys
from pathlib import Path

import httpx
import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from protoreg import pull as L  # noqa: E402
from protoreg import push as P  # noqa: E402
from protoreg.store import Pool  # noqa: E402


def puller(handler, **kwargs) -> L.NewApiPuller:
    pusher = P.NewApiPusher("http://newapi.test", "tok-1", transport=httpx.MockTransport(handler), **kwargs)
    return L.NewApiPuller(pusher)


# ---------------------------------------------------------------- 映射


def test_normalize_parses_site_from_name():
    row = {"id": 1, "name": "agnes:a@b.c", "key": "sk-1", "base_url": "https://api.x/v1", "models": "m1,m2", "group": "vip"}
    records = L.normalize_channel(row)
    assert len(records) == 1
    assert records[0]["site"] == "agnes"
    assert records[0]["email"] == "a@b.c"
    assert records[0]["apiBase"] == "https://api.x/v1"
    assert records[0]["group"] == "vip"


def test_normalize_splits_multiple_keys_with_alias():
    row = {"id": 2, "name": "kilo:x", "key": "sk-1\nsk-2\n\nsk-3", "base_url": "u"}
    records = L.normalize_channel(row)
    assert [r["apiKey"] for r in records] == ["sk-1", "sk-2", "sk-3"]
    # 池的唯一键是 (site,email)，多 key 必须区分，否则互相覆盖
    assert [r["email"] for r in records] == ["x", "x#2", "x#3"]


def test_normalize_without_colon_uses_name_as_email():
    records = L.normalize_channel({"id": 3, "name": "plain-name", "key": "sk-9"})
    assert records[0]["site"] == "newapi"
    assert records[0]["email"] == "plain-name"


def test_normalize_skips_channels_without_key():
    assert L.normalize_channel({"id": 4, "name": "x", "key": ""}) == []


def test_normalize_accepts_camelcase_base():
    records = L.normalize_channel({"id": 5, "name": "s:e", "key": "k", "baseUrl": "https://camel/v1"})
    assert records[0]["apiBase"] == "https://camel/v1"


# ---------------------------------------------------------------- 拉取


def test_channels_paginates_and_stops_on_short_page():
    pages = []

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("p", "1"))
        pages.append(page)
        if page == 1:
            return httpx.Response(200, json={"data": [{"id": 1, "name": "a:x", "key": "k1", "type": 1}]})
        return httpx.Response(200, json={"data": []})

    rows = puller(handler).channels(page_size=1)
    assert [row["id"] for row in rows] == [1]
    assert pages == [1, 2]


def test_channels_filters_by_type():
    def handler(request):
        return httpx.Response(
            200,
            json={"data": [{"id": 1, "name": "a", "key": "k", "type": 1}, {"id": 2, "name": "b", "key": "k", "type": 14}]},
        )

    rows = puller(handler).channels(type_id=1)
    assert [row["id"] for row in rows] == [1]

    all_rows = puller(handler).channels(type_id=None)
    assert len(all_rows) == 2


def test_records_site_filter():
    def handler(request):
        return httpx.Response(
            200,
            json={"data": [{"id": 1, "name": "agnes:a", "key": "k1", "type": 1}, {"id": 2, "name": "kilo:b", "key": "k2", "type": 1}]},
        )

    records = puller(handler).records(site_filter="agnes")
    assert len(records) == 1
    assert records[0]["email"] == "a"


def test_pull_auth_failure_raises():
    with pytest.raises(P.PushError) as captured:
        puller(lambda r: httpx.Response(401, json={"message": "unauthorized"})).channels()
    assert captured.value.kind == "push_auth_failed"


# ---------------------------------------------------------------- 入库


def test_pull_into_counts(tmp_path):
    pool = Pool(tmp_path / "p.sqlite3")
    try:
        records = [
            {"site": "agnes", "email": "a@b.c", "apiKey": "sk-1"},
            {"site": "agnes", "email": "a@b.c", "apiKey": "sk-1"},  # 重复 → 更新
            {"site": "agnes", "email": "c@b.c", "apiKey": ""},  # 没 key → 跳过
        ]
        stats = L.pull_into(pool, records)
        assert stats == {"added": 1, "updated": 1, "skipped": 1}
        assert pool.counts()["accounts"] == 1
        assert pool.counts()["withKey"] == 1

        # 多 key 渠道：两条都要留下
        multi = L.normalize_channel({"id": 9, "name": "kilo:z", "key": "k1\nk2"})
        stats2 = L.pull_into(pool, multi)
        assert stats2["added"] == 2
        assert pool.counts()["accounts"] == 3
    finally:
        pool.close()
