"""PooledProvider：邮箱池 + 内层 provider 的组合。

测的是「生命周期」而不是收发：
  · acquire 从池里领号，编号用完即释放
  · wait_code 成功 → used；失败 → fail_count+1
  · close 时还攥着租约 → 按失败释放
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from mailhub.pool import MailPool
from mailhub.pooled import PooledMailError, PooledProvider
from mailhub.providers import Mailbox, MailProvider


class FakeInner(MailProvider):
    name = "fake"

    def __init__(self, address: str, *, code: str = "123456", fail: bool = False) -> None:
        self.address = address
        self.code = code
        self.fail = fail
        self.closed = False
        self.calls = 0

    def acquire(self, prefix: str = "") -> Mailbox:
        return Mailbox(address=self.address, provider="fake")

    def wait_code(self, mailbox, *, kind="generic", keywords=(), timeout=300.0, poll=5.0, after=0.0) -> str:
        self.calls += 1
        if self.fail:
            raise RuntimeError("code never arrived")
        return self.code

    def wait_link(self, mailbox, *, keywords=(), timeout=300.0, poll=5.0, after=0.0) -> str:
        return "https://example.com/verify?t=1"

    def close(self) -> None:
        self.closed = True


def make_pool(tmp_path, count: int = 2) -> MailPool:
    pool = MailPool(tmp_path / "mail.db")
    for i in range(count):
        pool.add(f"user{i}@example.com", provider="imap")
    return pool


def test_acquire_takes_an_address_from_pool(tmp_path):
    pool = make_pool(tmp_path)
    provider = PooledProvider(pool, lambda address: FakeInner(address), owner="job-1")
    mailbox = provider.acquire()
    assert mailbox.address.endswith("@example.com")
    assert mailbox.extra.get("lease")


def test_wait_code_success_marks_used(tmp_path):
    pool = make_pool(tmp_path, 1)
    provider = PooledProvider(pool, lambda address: FakeInner(address), owner="job-1")
    mailbox = provider.acquire()
    assert provider.wait_code(mailbox) == "123456"
    # used 之后不能再被领
    assert pool.acquire("other") is None
    assert pool.stats()["used"] == 1


def test_wait_code_failure_counts_and_returns_to_pool(tmp_path):
    pool = make_pool(tmp_path, 1)
    provider = PooledProvider(pool, lambda address: FakeInner(address, fail=True), owner="job-1")
    mailbox = provider.acquire()
    with pytest.raises(RuntimeError):
        provider.wait_code(mailbox)
    # 失败后回到 available，可以被别人领走
    assert pool.stats()["available"] == 1


def test_third_failure_disables_account(tmp_path):
    pool = make_pool(tmp_path, 1)
    for _ in range(3):
        provider = PooledProvider(pool, lambda address: FakeInner(address, fail=True), owner="job-1")
        mailbox = provider.acquire()
        with pytest.raises(RuntimeError):
            provider.wait_code(mailbox)
    assert pool.stats()["disabled"] == 1


def test_empty_pool_raises_pool_empty(tmp_path):
    pool = MailPool(tmp_path / "mail.db")
    provider = PooledProvider(pool, lambda address: FakeInner(address), owner="job-1")
    with pytest.raises(PooledMailError) as info:
        provider.acquire()
    assert info.value.code == "POOL_EMPTY"


def test_close_releases_unused_lease(tmp_path):
    pool = make_pool(tmp_path, 1)
    provider = PooledProvider(pool, lambda address: FakeInner(address), owner="job-1")
    provider.acquire()
    assert pool.stats()["leased"] == 1
    provider.close()
    assert pool.stats()["available"] == 1, "关掉 provider 不该把号锁死"


def test_close_closes_inner(tmp_path):
    pool = make_pool(tmp_path, 1)
    created = []

    def factory(address):
        inner = FakeInner(address)
        created.append(inner)
        return inner

    provider = PooledProvider(pool, factory, owner="job-1")
    provider.acquire()
    provider.close()
    assert created[0].closed is True


def test_each_acquire_gets_a_different_address(tmp_path):
    pool = make_pool(tmp_path, 2)
    seen = []
    for _ in range(2):
        provider = PooledProvider(pool, lambda address: FakeInner(address), owner="job-1")
        mailbox = provider.acquire()
        provider.wait_code(mailbox)
        seen.append(mailbox.address)
    assert len(set(seen)) == 2, "两个任务不该拿到同一个邮箱"


def test_build_wraps_provider_when_pool_configured(tmp_path):
    from mailhub.providers import build

    db = tmp_path / "mail.db"
    pool = MailPool(db)
    pool.add("a@example.com", provider="imap")

    provider = build({"provider": "imap", "pool": {"db": str(db), "provider": "imap"}})
    assert isinstance(provider, PooledProvider)
    mailbox = provider.acquire()
    assert mailbox.address == "a@example.com"


def test_build_without_pool_is_unchanged(tmp_path):
    from mailhub.providers import ManualProvider, build

    provider = build({"provider": "manual", "address": "x@y.z"})
    assert isinstance(provider, ManualProvider)
