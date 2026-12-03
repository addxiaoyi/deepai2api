"""ProviderChain 的离线测试：故障转移、sticky、冷却。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from smschain import ChainError, ProviderChain, build_chain


class FakeProvider:
    def __init__(self, name, outcomes=None, code="111111"):
        self.name = name
        # outcomes: 每次 acquire 依次取一个，'ok' 或异常字符串
        self.outcomes = list(outcomes or ["ok"])
        self.code = code
        self.acquired = 0
        self.released = []
        self.closed = False

    def acquire(self, *, service="apple", country=""):
        self.acquired += 1
        outcome = self.outcomes.pop(0) if self.outcomes else "ok"
        if outcome != "ok":
            raise RuntimeError(outcome)
        return f"{self.name}-{self.acquired}"

    def wait_code(self, handle, *, timeout=300.0, poll=5.0):
        return self.code

    def release(self, handle, *, ok=True):
        self.released.append((handle, ok))

    def close(self):
        self.closed = True


def test_first_provider_wins():
    a, b = FakeProvider("a"), FakeProvider("b")
    chain = ProviderChain([a, b])
    assert chain.acquire() == "a-1"
    assert b.acquired == 0


def test_failover_to_backup():
    a = FakeProvider("a", ["NO_NUMBERS"])
    b = FakeProvider("b")
    chain = ProviderChain([a, b])
    assert chain.acquire() == "b-1"
    assert a.acquired == 1


def test_all_fail_raises_with_attempts():
    a = FakeProvider("a", ["down"])
    b = FakeProvider("b", ["down too"])
    chain = ProviderChain([a, b])
    with pytest.raises(ChainError) as info:
        chain.acquire()
    assert len(info.value.attempts) == 2
    assert "所有短信通道" in str(info.value)


def test_sticky_prefers_last_success():
    a = FakeProvider("a", ["boom", "ok"])
    b = FakeProvider("b")
    chain = ProviderChain([a, b])
    assert chain.acquire() == "b-1"     # a 挂了，用 b
    assert chain.acquire() == "b-2"     # sticky 到 b
    assert a.acquired == 1


def test_cooldown_after_threshold_failures():
    now = [0.0]
    a = FakeProvider("a", ["x"] * 6)          # 永远失败
    b = FakeProvider("b", ["ok", "y", "y"])   # 先成功，随后连续失败
    chain = ProviderChain([a, b], failure_threshold=2, cooldown=100, now=lambda: now[0])

    assert chain.acquire() == "b-1"   # a 挂 → b 成功
    with pytest.raises(ChainError):
        chain.acquire()               # b 挂(1)，a 挂(2→冷却)
    with pytest.raises(ChainError):
        chain.acquire()               # b 挂(2→冷却)，a 已冷却

    snapshot = {row["name"]: row for row in chain.snapshot()}
    assert snapshot["a"]["cooling"] is True
    assert snapshot["b"]["cooling"] is True
    assert snapshot["b"]["cooldownLeft"] == 100


def test_cooling_provider_is_last_resort():
    now = [0.0]
    a = FakeProvider("a")
    b = FakeProvider("b", ["y"])
    chain = ProviderChain([a, b], failure_threshold=1, cooldown=100, now=lambda: now[0])
    chain.acquire()          # a 成功
    b.outcomes = ["y"]
    chain.acquire()          # a 成功（sticky）
    # 手工让 b 冷却
    chain._mark_fail(1, "y")
    chain._mark_fail(1, "y")
    # 冷却中的 b 仍排在最后，但不会先被选
    order = chain._order()
    assert order[0] == 0


def test_wait_code_routed_to_owner():
    a = FakeProvider("a", code="AAA")
    b = FakeProvider("b", ["x"], code="BBB")
    chain = ProviderChain([a, b])
    handle = chain.acquire()
    assert chain.wait_code(handle) == "AAA"


def test_release_routed_to_owner():
    a = FakeProvider("a")
    b = FakeProvider("b", ["x"])
    chain = ProviderChain([a, b])
    handle = chain.acquire()
    chain.release(handle, ok=False)
    assert a.released == [(handle, False)]


def test_release_unknown_handle_is_noop():
    a = FakeProvider("a")
    chain = ProviderChain([a])
    chain.release("nope", ok=False)  # 不该抛


def test_release_swallows_errors():
    class Bad(FakeProvider):
        def release(self, handle, *, ok=True):
            raise RuntimeError("nope")

    chain = ProviderChain([Bad("bad")])
    handle = chain.acquire()
    chain.release(handle, ok=False)


def test_empty_handle_counts_as_failure():
    class Empty(FakeProvider):
        def acquire(self, *, service="apple", country=""):
            return ""

    chain = ProviderChain([Empty("e"), FakeProvider("ok")])
    assert chain.acquire() == "ok-1"


def test_close_closes_all():
    a, b = FakeProvider("a"), FakeProvider("b")
    chain = ProviderChain([a, b])
    chain.close()
    assert a.closed and b.closed


def test_close_swallows_errors():
    class Bad(FakeProvider):
        def close(self):
            raise RuntimeError("x")

    ProviderChain([Bad("bad")]).close()


def test_snapshot_shape():
    chain = ProviderChain([FakeProvider("a"), FakeProvider("b")])
    rows = chain.snapshot()
    assert [row["name"] for row in rows] == ["a", "b"]
    assert all("cooling" in row and "lastError" in row for row in rows)


def test_build_chain_uses_factory():
    seen = []

    def factory(name, entry):
        seen.append((name, entry.get("base")))
        return FakeProvider(name)

    chain = build_chain(
        [{"provider": "a", "base": "https://a"}, {"provider": "b"}],
        factory,
    )
    assert seen == [("a", "https://a"), ("b", None)]
    assert chain.acquire() == "a-1"


def test_build_chain_rejects_empty():
    with pytest.raises(ChainError):
        build_chain([], lambda n, e: FakeProvider(n))


def test_build_chain_skips_blank_names():
    chain = build_chain([{"provider": ""}, {"provider": "b"}], lambda n, e: FakeProvider(n))
    assert chain.names == ["b"]
