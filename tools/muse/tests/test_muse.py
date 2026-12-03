"""Muse：客户端 / 号池 / 注册机。"""

from __future__ import annotations

import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx
import pytest

from muse.client import MuseClient, MuseError
from muse.pool import MusePool, MusePoolError
from muse.registrar import MuseRegistrar, MuseSignupError, build_steps, generate_password


# --------------------------------------------------------------------- client

def make_client(handler, *, token="tok-123456789"):
    return MuseClient(base="https://api.test", token=token, transport=httpx.MockTransport(handler))


def test_chat_returns_payload():
    client = make_client(lambda request: httpx.Response(200, json={"id": "c1", "choices": []}))
    assert client.chat({"model": "muse-spark", "messages": []})["id"] == "c1"


def test_401_maps_to_auth():
    client = make_client(lambda request: httpx.Response(401, json={}))
    with pytest.raises(MuseError) as info:
        client.chat({})
    assert info.value.code == "AUTH"
    assert info.value.status == 401


def test_429_maps_to_rate_limit():
    client = make_client(lambda request: httpx.Response(429, json={}))
    with pytest.raises(MuseError) as info:
        client.chat({})
    assert info.value.code == "RATE_LIMIT"


def test_500_maps_to_upstream():
    client = make_client(lambda request: httpx.Response(502, text="bad gateway"))
    with pytest.raises(MuseError) as info:
        client.chat({})
    assert info.value.code == "UPSTREAM"


def test_timeout_maps_to_timestamp():
    def handler(request):
        raise httpx.ConnectTimeout("slow", request=request)

    client = make_client(handler)
    with pytest.raises(MuseError) as info:
        client.chat({})
    assert info.value.code == "TIMEOUT"


def test_repr_hides_token():
    client = make_client(lambda request: httpx.Response(200, json={}), token="supersecrettoken")
    assert "supersecrettoken" not in repr(client)


def test_models_returns_list():
    client = make_client(lambda request: httpx.Response(200, json={"data": [{"id": "muse-spark"}]}))
    assert client.models()[0]["id"] == "muse-spark"


def test_chat_stream_parses_sse():
    body = b'data: {"a":1}\n\ndata: {"b":2}\n\ndata: [DONE]\n\n'
    client = make_client(lambda request: httpx.Response(200, content=body))
    assert list(client.chat_stream({"model": "muse-spark"})) == ['{"a":1}', '{"b":2}']


def test_chat_stream_handles_split_chunks():
    # 故意把一行 JSON 切成两段：跨 chunk 的半行必须能拼回来
    chunks = [b'data: {"delta":', b'"hello"}\n\ndata: [DONE]\n\n']

    def handler(request):
        return httpx.Response(200, content=iter(chunks))

    client = make_client(handler)
    assert list(client.chat_stream({})) == ['{"delta":"hello"}']


def test_image_and_video_and_task():
    def handler(request):
        if request.url.path == "/v1/images/generations":
            return httpx.Response(200, json={"data": [{"url": "https://cdn/i.png"}]})
        if request.url.path == "/v1/videos/generations":
            return httpx.Response(200, json={"id": "task-1", "status": "running"})
        return httpx.Response(200, json={"id": "task-1", "status": "succeeded"})

    client = make_client(handler)
    assert client.image({"prompt": "x"})["data"][0]["url"].endswith("i.png")
    assert client.video({"prompt": "x"})["id"] == "task-1"
    assert client.task("task-1")["status"] == "succeeded"


def test_task_empty_id_rejected():
    client = make_client(lambda request: httpx.Response(200, json={}))
    with pytest.raises(MuseError):
        client.task("")


# ----------------------------------------------------------------------- pool

def make_pool(tmp_path, **kwargs):
    return MusePool(tmp_path / "muse.json", **kwargs)


def test_pool_add_and_stats(tmp_path):
    pool = make_pool(tmp_path)
    pool.add(email="a@x.com", token="t1")
    assert pool.stats() == {"total": 1, "registered": 1, "available": 0, "leased": 0, "disabled": 0}


def test_pool_duplicate_email_rejected(tmp_path):
    pool = make_pool(tmp_path)
    pool.add(email="a@x.com", token="t1")
    with pytest.raises(MusePoolError) as info:
        pool.add(email="A@X.com", token="t2")
    assert info.value.code == "DUPLICATE_EMAIL"


def test_pool_lease_workspace_moves_to_available(tmp_path):
    pool = make_pool(tmp_path)
    account = pool.add(email="a@x.com", token="t1")
    assert pool.lease_workspace(account.id) is True
    assert pool.stats()["available"] == 1
    assert pool.lease_workspace(account.id) is False, "不能重复租"


def test_pool_lease_unknown_returns_false(tmp_path):
    assert make_pool(tmp_path).lease_workspace("nope") is False


def test_pool_acquire_concurrent_exactly_three(tmp_path):
    pool = make_pool(tmp_path)
    ids = []
    for i in range(3):
        account = pool.add(email=f"a{i}@x.com", token=f"t{i}")
        pool.lease_workspace(account.id)
        ids.append(account.id)

    got = []
    lock = threading.Lock()
    barrier = threading.Barrier(10)

    def worker():
        barrier.wait()
        account = pool.acquire(f"w-{threading.get_ident()}")
        if account:
            with lock:
                got.append(account.id)

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(got) == 3
    assert len(set(got)) == 3


def test_pool_release_failure_disables_after_three(tmp_path):
    pool = make_pool(tmp_path)
    account = pool.add(email="a@x.com", token="t1")
    pool.lease_workspace(account.id)
    for _ in range(3):
        pool.release(account.id, ok=False)
    assert pool.stats()["disabled"] == 1


def test_pool_expired_lease_reaped(tmp_path):
    now = {"value": 1000.0}
    pool = make_pool(tmp_path, lease_seconds=10, clock=lambda: now["value"])
    account = pool.add(email="a@x.com", token="t1")
    pool.lease_workspace(account.id)
    assert pool.acquire("w1") is not None
    now["value"] += 100
    assert pool.reap_expired() == 1
    assert pool.acquire("w2") is not None


def test_pool_empty_acquire_returns_none(tmp_path):
    assert make_pool(tmp_path).acquire("w") is None


def test_pool_corrupt_file_recovers(tmp_path):
    path = tmp_path / "muse.json"
    path.write_text("{broken", encoding="utf-8")
    pool = MusePool(path)
    assert pool.stats()["total"] == 0


def test_pool_public_hides_token(tmp_path):
    pool = make_pool(tmp_path)
    account = pool.add(email="a@x.com", token="supersecret")
    assert "supersecret" not in str(account.public())


# ------------------------------------------------------------------- registrar

class FakeClient:
    def __init__(self, *, fail_at: str = "") -> None:
        self.fail_at = fail_at
        self.calls: list[str] = []

    def post(self, path: str, json=None):
        self.calls.append(path)
        if self.fail_at and self.fail_at in path:
            raise RuntimeError("boom")
        if path.endswith("/password"):
            return {"token": "tok-abc", "accountId": "acc-1"}
        return {"session": "sess-1"}


class FakeMail:
    def __init__(self, *, code: str = "123456", fail: bool = False) -> None:
        self.code = code
        self.fail = fail

    def wait_code(self, address: str, timeout: float = 300.0) -> str:
        if self.fail:
            raise RuntimeError("no mail")
        return self.code


def test_register_full_flow():
    registrar = MuseRegistrar(FakeClient(), FakeMail())
    result = registrar.register(email="a@x.com", birth_year=1995)
    assert result["ok"] is True
    assert result["token"] == "tok-abc"
    assert result["steps"] == build_steps()


def test_register_bad_email():
    with pytest.raises(MuseSignupError) as info:
        MuseRegistrar(FakeClient(), FakeMail()).register(email="")
    assert info.value.code == "BAD_EMAIL"


def test_register_bad_age():
    with pytest.raises(MuseSignupError) as info:
        MuseRegistrar(FakeClient(), FakeMail()).register(email="a@x.com", birth_year=1800)
    assert info.value.code == "BAD_AGE"


def test_register_code_timeout():
    with pytest.raises(MuseSignupError) as info:
        MuseRegistrar(FakeClient(), FakeMail(fail=True), timeout=0.1).register(email="a@x.com")
    assert info.value.code == "CODE_TIMEOUT"


def test_register_step_failure_named():
    with pytest.raises(MuseSignupError) as info:
        MuseRegistrar(FakeClient(fail_at="/signup/age"), FakeMail()).register(email="a@x.com")
    assert info.value.step == "age"


def test_password_generator_strong():
    for _ in range(3):
        value = generate_password()
        assert len(value) == 16
        assert any(c.isupper() for c in value)
        assert any(c.islower() for c in value)
        assert any(c.isdigit() for c in value)
