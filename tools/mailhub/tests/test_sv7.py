"""Tests for sv7.cn iCloud inbox provider + address pool."""

from __future__ import annotations

import json

import httpx

from mailhub.sv7 import Sv7Pool, Sv7Provider, parse_link


def test_parse_link_with_email():
    email, token = parse_link("a@icloud.com----https://sv7.cn/inbox/ABC123_-x")
    assert email == "a@icloud.com"
    assert token == "ABC123_-x"


def test_parse_link_plain_url():
    email, token = parse_link("https://sv7.cn/inbox/TOK9")
    assert email == ""
    assert token == "TOK9"


def test_parse_link_ignores_comment():
    assert parse_link("# comment") == ("", "")


def test_pool_replenish_and_claim(tmp_path):
    links = tmp_path / "links"
    links.mkdir()
    (links / "batch.txt").write_text(
        "a@icloud.com----https://sv7.cn/inbox/T1\n"
        "b@icloud.com----https://sv7.cn/inbox/T2\n",
        encoding="utf-8",
    )
    pool = Sv7Pool(tmp_path / "pool.json", links)
    assert pool.replenish() == 2
    assert pool.replenish() == 0  # 幂等

    first = pool.claim()
    assert first["token"] == "T1"
    assert first["status"] == "in_use"

    pool.mark_used("T1", "a@icloud.com")
    stats = pool.stats()
    assert stats["available"] == 1
    assert stats["used"] == 1


def test_pool_release_returns_to_available(tmp_path):
    links = tmp_path / "links"
    links.mkdir()
    (links / "b.txt").write_text("c@icloud.com----https://sv7.cn/inbox/T3\n", encoding="utf-8")
    pool = Sv7Pool(tmp_path / "pool.json", links)
    pool.replenish()
    pool.claim()
    pool.mark_available("T3")
    assert pool.stats()["available"] == 1
    assert pool.stats()["in_use"] == 0


def test_provider_acquire_and_wait_code(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/inbox/T9"):
            return httpx.Response(200, json={"data": {"email": "z@icloud.com"}, "success": True})
        if request.url.path.endswith("/api/inbox/T9/mails"):
            return httpx.Response(200, json={
                "data": {"count": 1, "folder": "inbox", "mails": [
                    {"subject": "Your code", "text": "Your verification code is 482913"},
                ]},
                "success": True,
            })
        return httpx.Response(404)

    links = tmp_path / "links"
    links.mkdir()
    (links / "c.txt").write_text("----https://sv7.cn/inbox/T9\n", encoding="utf-8")

    provider = Sv7Provider(
        pool_path=tmp_path / "pool.json",
        links_dir=links,
        transport=httpx.MockTransport(handler),
    )
    box = provider.acquire()
    assert box.address == "z@icloud.com"
    assert box.token == "T9"
    assert provider.wait_code(box, timeout=5, poll=0.1) == "482913"

    provider.release(box, ok=True)
    assert provider.status()["used"] == 1