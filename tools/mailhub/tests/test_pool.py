"""mailhub 邮箱池（pool.py）离线测试。

重点验证三件容易写错的事：
  1. 并发领取的**原子性**（20 线程 / 多进程抢 5 个号，不能撞号）；
  2. 租约超时后能自动回到可领取状态（不需要人工介入）；
  3. 失败累计与密码明文不落盘。

全部用假时钟（`clock=`）控制租约到期，不 sleep，跑得快也不 flaky。
"""

from __future__ import annotations

import multiprocessing
import sqlite3
import sys
import threading
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from mailhub.pool import (  # noqa: E402
    MAX_FAIL_COUNT,
    MailAccount,
    MailPool,
    MailPoolError,
)


# --------------------------------------------------------------- 测试脚手架


class FakeClock:
    """可手动推进的时钟；租约测试不该靠 time.sleep 等真实时间。"""

    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self.now = start
        self._lock = threading.Lock()

    def __call__(self) -> float:
        with self._lock:
            return self.now

    def advance(self, seconds: float) -> float:
        with self._lock:
            self.now += seconds
            return self.now


@pytest.fixture()
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture()
def pool(tmp_path, clock):
    p = MailPool(tmp_path / "mail.db", lease_seconds=60.0, clock=clock)
    yield p
    p.close()


def seed(pool: MailPool, count: int, *, provider: str = "imap") -> list[str]:
    """塞 count 个号，返回地址列表。"""
    rows = [f"user{i:03d}@example.com" for i in range(count)]
    result = pool.add_many(rows, provider=provider)
    assert result["added"] == count
    return rows


# ------------------------------------------------------------------ 基本读写


def test_add_returns_available_account(pool):
    account = pool.add("Alice@Example.COM", provider="outlook", meta={"note": "主力号"})

    assert isinstance(account, MailAccount)
    assert account.address == "alice@example.com"  # 统一小写，避免大小写重复
    assert account.provider == "outlook"
    assert account.status == "available"
    assert account.lease_owner == ""
    assert account.lease_until == 0.0
    assert account.fail_count == 0
    assert account.last_used_at is None
    assert account.meta == {"note": "主力号"}
    # 落库后再读出来必须一致
    assert pool.get(account.id) == account


def test_acquire_marks_leased_and_rotates_to_unused(pool, clock):
    seed(pool, 2)

    first = pool.acquire("worker-a")
    assert first is not None and first.status == "leased"
    assert first.lease_owner == "worker-a"
    assert first.lease_until == clock() + 60.0
    assert first.last_used_at == clock()

    # 第二个 worker 应该拿到另一个号（已用过的排在后面）
    second = pool.acquire("worker-b")
    assert second is not None and second.id != first.id

    # 池子空了就返回 None，而不是抛异常
    assert pool.acquire("worker-c") is None


def test_release_ok_marks_used_and_never_reused(pool):
    account = pool.add("one@example.com")
    got = pool.acquire("w1")
    assert got is not None and got.id == account.id

    pool.release(got.id, ok=True)

    fresh = pool.get(got.id)
    assert fresh is not None
    assert fresh.status == "used"
    assert fresh.lease_owner == ""
    assert fresh.lease_until == 0.0
    assert fresh.fail_count == 0
    assert pool.acquire("w2") is None  # used 不再参与分配


def test_release_failure_increments_then_disables(pool):
    account = pool.add("flaky@example.com")

    for attempt in range(1, MAX_FAIL_COUNT):
        got = pool.acquire("w1")
        assert got is not None
        pool.release(got.id, ok=False)
        row = pool.get(got.id)
        assert row is not None
        assert row.status == "available"  # 还能再试
        assert row.fail_count == attempt

    # 第 3 次失败 → 自动 disabled
    got = pool.acquire("w1")
    assert got is not None and got.id == account.id
    pool.release(got.id, ok=False)

    row = pool.get(got.id)
    assert row is not None
    assert row.status == "disabled"
    assert row.fail_count == MAX_FAIL_COUNT
    assert pool.acquire("w2") is None


def test_release_unknown_account_raises(pool):
    with pytest.raises(MailPoolError) as excinfo:
        pool.release("no-such-id", ok=True)
    assert excinfo.value.code == "ACCOUNT_NOT_FOUND"


# -------------------------------------------------------------------- 租约


def test_lease_expiry_is_reaped_and_reacquirable(pool, clock):
    account = pool.add("lease@example.com")
    first = pool.acquire("worker-a")
    assert first is not None and first.id == account.id

    clock.advance(61.0)  # 超过 60s 租约
    assert pool.stats()["expired_leases"] == 1  # 还没回收，但已经过期

    # acquire 内部顺带回收，新 owner 拿到同一个号
    again = pool.acquire("worker-b")
    assert again is not None and again.id == account.id
    assert again.lease_owner == "worker-b"
    assert again.status == "leased"


def test_reap_expired_returns_count(pool, clock):
    seed(pool, 3)
    a = pool.acquire("w1")
    b = pool.acquire("w2")
    assert a is not None and b is not None
    c = pool.acquire("w3")
    assert c is not None

    # 只有一个租约到期：把 a 的到期时间单独提前
    with sqlite3.connect(str(pool._db_path)) as conn:  # noqa: SLF001 - 测试内直接改一行
        conn.execute("UPDATE mail_accounts SET lease_until=? WHERE id=?", (clock() - 1, a.id))
        conn.commit()

    assert pool.reap_expired() == 1
    assert pool.reap_expired() == 0  # 幂等
    assert pool.stats()["available"] == 1
    assert pool.stats()["leased"] == 2


def test_renew_extends_lease_for_owner(pool, clock):
    seed(pool, 1)
    got = pool.acquire("w1")
    assert got is not None
    clock.advance(30.0)

    assert pool.renew(got.id, "w1") is True
    renewed = pool.get(got.id)
    assert renewed is not None
    assert renewed.lease_until == clock() + 60.0

    # 别的 owner 续不了（防止 A 的租约被 B 偷偷延长）
    assert pool.renew(got.id, "w2") is False
    # 过期后也续不了：那一刻别人可能已经领走了
    clock.advance(61.0)
    assert pool.renew(got.id, "w1") is False


# -------------------------------------------------------------------- 原子性


def test_acquire_is_atomic_under_20_threads(pool):
    """20 线程抢 5 个号：恰好 5 个成功、id 不重复、owner 不重复。"""
    seed(pool, 5)

    workers = 20
    barrier = threading.Barrier(workers)
    results: list[MailAccount | None] = [None] * workers
    errors: list[BaseException] = []

    def run(idx: int) -> None:
        try:
            barrier.wait(timeout=10)  # 尽量让 20 个线程同时冲进去
            results[idx] = pool.acquire(f"worker-{idx}")
        except BaseException as exc:  # noqa: BLE001 - 线程里的异常要带回主线程
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(i,)) for i in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert not errors, errors

    won = [r for r in results if r is not None]
    assert len(won) == 5
    assert len({r.id for r in won}) == 5  # 没有两个线程拿到同一个号
    assert len({r.lease_owner for r in won}) == 5
    assert {r.status for r in won} == {"leased"}

    stats = pool.stats()
    assert stats["leased"] == 5
    assert stats["available"] == 0


def _mp_worker(db_path: str, owner: str, out) -> None:  # pragma: no cover - 子进程
    """子进程：开自己的池，抢 1 个号，把 (owner, id) 或 (owner, None) 丢回队列。"""
    p = MailPool(db_path)
    try:
        got = p.acquire(owner)
        out.put((owner, got.id if got else None))
    finally:
        p.close()


def test_acquire_is_atomic_across_processes(tmp_path):
    """跨进程也要原子：4 个进程抢 2 个号，成功数恰好 2 且不重复。"""
    db_path = tmp_path / "multi.db"
    pool = MailPool(db_path)
    seed(pool, 2)
    pool.close()

    ctx = multiprocessing.get_context("spawn")
    out = ctx.Queue()
    procs = [ctx.Process(target=_mp_worker, args=(str(db_path), f"p{i}", out)) for i in range(4)]
    for proc in procs:
        proc.start()
    for proc in procs:
        proc.join(timeout=60)
        assert not proc.is_alive(), "子进程卡住了"

    rows = [out.get(timeout=10) for _ in range(4)]
    got = [r for r in rows if r[1]]
    assert len(got) == 2
    assert len({r[1] for r in got}) == 2


# ------------------------------------------------------------------ 导入/统计


def test_add_many_dedupes_batch_and_existing(pool):
    first = pool.add_many(
        [
            "a@example.com",
            "A@Example.com",  # 批内重复（大小写不同）
            {"address": "b@example.com", "provider": "gmail"},
            {"email": "c@example.com"},
            "not-an-email",  # 非法，计入 invalid
            {"address": ""},
        ]
    )
    assert first == {"added": 3, "skipped": 1, "invalid": 2}

    second = pool.add_many(["a@example.com", {"address": "d@example.com", "provider": "duckmail"}])
    assert second == {"added": 1, "skipped": 1, "invalid": 0}

    assert pool.stats()["total"] == 4
    assert pool.stats()["by_provider"]["gmail"] == 1
    assert pool.stats()["by_provider"]["duckmail"] == 1


def test_add_duplicate_raises_with_code(pool):
    pool.add("dup@example.com")
    with pytest.raises(MailPoolError) as excinfo:
        pool.add("DUP@example.com")
    assert excinfo.value.code == "DUPLICATE_ADDRESS"


def test_acquire_fallback_path_without_returning(pool):
    """SQLite < 3.35 没有 UPDATE...RETURNING，走的是「事务内 SELECT + 条件 UPDATE」。

    这条分支同样必须是原子的（写锁已在手，rowcount=0 时退化为「没抢到」）。
    """
    pool._has_returning = False  # noqa: SLF001 - 强制走兼容分支
    seed(pool, 3)

    winners: list[MailAccount] = []
    lock = threading.Lock()

    def run(idx: int) -> None:
        got = pool.acquire(f"w{idx}")
        if got is not None:
            with lock:
                winners.append(got)

    threads = [threading.Thread(target=run, args=(i,)) for i in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert len(winners) == 3
    assert len({a.id for a in winners}) == 3
    assert pool.stats()["leased"] == 3


def test_stats_counts_every_state(pool):
    seed(pool, 2)

    used_acc = pool.acquire("w1")
    assert used_acc is not None
    pool.release(used_acc.id, ok=True)  # → used

    leased_acc = pool.acquire("w2")
    assert leased_acc is not None and leased_acc.id != used_acc.id  # 保持 leased

    # 直接对一个账号连打 3 次失败：release 不看租约状态（worker 可能在租约过期后才报失败）
    bad = pool.add("bad@example.com")
    for _ in range(MAX_FAIL_COUNT):
        pool.release(bad.id, ok=False)
    assert pool.get(bad.id).status == "disabled"  # type: ignore[union-attr]

    stats = pool.stats()
    assert stats["total"] == 3
    assert stats["used"] == 1
    assert stats["leased"] == 1
    assert stats["disabled"] == 1
    assert stats["available"] == 0
    assert stats["expired_leases"] == 0
    assert sum(stats[s] for s in ("available", "leased", "used", "disabled")) == stats["total"]


def test_list_filters_by_status_and_limit(pool):
    seed(pool, 3)
    got = pool.acquire("w1")
    assert got is not None
    pool.release(got.id, ok=True)

    used = pool.list(status="used")
    assert [a.address for a in used] == [got.address]

    assert len(pool.list(status="available")) == 2
    assert len(pool.list()) == 3
    assert len(pool.list(limit=1)) == 1

    with pytest.raises(MailPoolError) as excinfo:
        pool.list(status="bogus")
    assert excinfo.value.code == "BAD_STATUS"


# ------------------------------------------------------------- 密码不落盘


def test_password_is_never_stored_in_plaintext(pool):
    plaintext = "Hunter2!SuperSecret"
    account = pool.add(
        "secret@example.com",
        provider="imap",
        meta={"password": plaintext, "imap_host": "imap.example.com"},
    )

    # meta 里保留键位但值被清空，另留一个指纹引用
    assert account.meta["password"] == ""
    assert account.meta["imap_host"] == "imap.example.com"
    assert account.meta["_redacted"] == ["password"]
    assert account.secret_ref and plaintext not in account.secret_ref

    # 同进程内能取回明文（只在内存里）
    assert pool.resolve_secret(account.id) == plaintext

    # 数据库文件（含 WAL）里搜不到明文
    pool.close()
    blobs = b""
    for suffix in ("", "-wal", "-shm"):
        path = Path(str(pool._db_path) + suffix)  # noqa: SLF001
        if path.exists():
            blobs += path.read_bytes()
    assert plaintext.encode() not in blobs


def test_resolve_secret_falls_back_to_env(pool, monkeypatch):
    account = pool.add("env@example.com", meta={"password": "from-memory"})
    ref = account.secret_ref
    # 模拟「进程重启」：内存缓存没了
    pool._secrets.clear()  # noqa: SLF001
    monkeypatch.setenv(f"MAILHUB_SECRET_{ref.upper()}", "from-keyvault")
    assert pool.resolve_secret(account.id) == "from-keyvault"
    assert pool.resolve_secret("nope") == ""


# ------------------------------------------------------------- 配置/错误处理


def test_wal_and_pragmas_are_applied(tmp_path):
    db_path = tmp_path / "wal.db"
    pool = MailPool(db_path)
    pool.add("wal@example.com")

    # journal_mode 是数据库级持久设置 → 换个全新连接也应该是 wal
    conn = sqlite3.connect(str(db_path))
    try:
        assert conn.execute("PRAGMA journal_mode;").fetchone()[0].lower() == "wal"
    finally:
        conn.close()

    # synchronous / busy_timeout 是**连接级**设置，不会写进文件头，
    # 所以必须在池子自己开的连接上验证（每条连接都要设一遍）。
    conn = pool._connect()  # noqa: SLF001
    try:
        assert conn.execute("PRAGMA synchronous;").fetchone()[0] == 1  # 1 = NORMAL
        assert conn.execute("PRAGMA busy_timeout;").fetchone()[0] == 5000
    finally:
        conn.close()

    pool.close()


def test_bad_db_path_raises_pool_error(tmp_path):
    # 路径是个目录 → sqlite 打不开
    directory = tmp_path / "a-directory"
    directory.mkdir()
    with pytest.raises(MailPoolError) as excinfo:
        MailPool(directory)
    assert excinfo.value.code == "DB_UNAVAILABLE"

    with pytest.raises(MailPoolError) as excinfo2:
        MailPool("")
    assert excinfo2.value.code == "DB_UNAVAILABLE"


def test_invalid_config_and_input(pool):
    with pytest.raises(MailPoolError) as excinfo:
        MailPool("x.db", lease_seconds=0)
    assert excinfo.value.code == "BAD_LEASE"

    with pytest.raises(MailPoolError) as excinfo2:
        pool.add("no-at-sign")
    assert excinfo2.value.code == "INVALID_ADDRESS"

    with pytest.raises(MailPoolError) as excinfo3:
        pool.acquire("")
    assert excinfo3.value.code == "BAD_OWNER"

    with pytest.raises(MailPoolError) as excinfo4:
        pool.add("ok@example.com", meta="not-a-dict")  # type: ignore[arg-type]
    assert excinfo4.value.code == "BAD_META"


def test_close_is_idempotent_and_blocks_use(tmp_path):
    pool = MailPool(tmp_path / "closed.db")
    pool.add("c@example.com")
    pool.close()
    pool.close()  # 重复关闭不该炸

    with pytest.raises(MailPoolError) as excinfo:
        pool.acquire("w1")
    assert excinfo.value.code == "POOL_CLOSED"

    with pytest.raises(MailPoolError):
        pool.stats()


def test_context_manager_closes(tmp_path):
    with MailPool(tmp_path / "ctx.db") as pool:
        pool.add("ctx@example.com")
        assert pool.stats()["total"] == 1
    with pytest.raises(MailPoolError):
        pool.stats()
