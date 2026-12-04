"""mailhub 内置邮箱池：SQLite(WAL) + 事务租约的账号调度。

为什么需要「池」这一层
----------------------
注册流程里有一条硬约束：**同一个邮箱同一时刻只能被一个任务占用**。
两个 worker 同时用一个号收码，验证码会被先取走的那一方读掉，另一个必然超时失败。
所以池子必须提供原子的「领取」语义，并且要在进程崩溃后自动把号收回来。

为什么落 SQLite 而不是内存字典
------------------------------
1. 多个 worker 进程 / 多个脚本要共享同一个池（注册机经常是多进程跑）；
2. 崩溃重启后状态还在：`leased` 的号靠租约超时自动回到 `available`；
3. WAL 模式下读不阻塞写，20 个线程抢 5 个号也不会退化成一坨串行锁等待。

为什么是「租约(lease)」而不是「锁」
-----------------------------------
锁依赖调用方 release，进程被 kill 就永远不释放 → 号池慢慢漏干。
租约自带 TTL：到期即作废，下一次 `acquire` / `reap_expired` 顺手回收。
`release` 只是「提前归还」的优化路径，不是正确性前提。

状态机
------
    available --acquire--> leased --release(ok=True)--> used
                              |  \\--release(ok=False)--> available (fail_count+1)
                              |                          \\--fail_count>=3--> disabled
                              \\--租约到期(reap)--> available

    used / disabled 不会再被 acquire 选中（used 表示这个号已经把该注册的注册完了）。

密码不落盘
----------
`add(..., meta={"password": "..."})` 里的明文**不会写进数据库**：
库里只留一个 sha256 指纹（`secret_ref`）当引用，真值只存在当前进程内存里，
或者由外部密钥库/环境变量按 `secret_ref` 取回（见 `resolve_secret`）。
这样即使 db 文件被拷走，也拿不到邮箱密码。
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

__all__ = [
    "MAX_FAIL_COUNT",
    "MailAccount",
    "MailPool",
    "MailPoolError",
    "STATUS_AVAILABLE",
    "STATUS_DISABLED",
    "STATUS_LEASED",
    "STATUS_USED",
]

# 连续失败这么多次就认为号坏了，自动 disabled，避免反复浪费注册配额
MAX_FAIL_COUNT = 3

STATUS_AVAILABLE = "available"
STATUS_LEASED = "leased"
STATUS_USED = "used"
STATUS_DISABLED = "disabled"
_STATUSES = (STATUS_AVAILABLE, STATUS_LEASED, STATUS_USED, STATUS_DISABLED)

# 这些 meta 键被当成凭据：值绝不落盘
_SECRET_KEYS = frozenset(
    {
        "password",
        "passwd",
        "pass",
        "pwd",
        "app_password",
        "secret",
        "client_secret",
        "token",
        "access_token",
        "refresh_token",
        "api_key",
        "apikey",
    }
)

_COLUMNS = (
    "id, address, provider, status, lease_owner, lease_until, "
    "fail_count, created_at, last_used_at, meta, secret_ref"
)


class MailPoolError(RuntimeError):
    """池子层的统一异常；`code` 给调用方做分支判断，不用去解析文案。"""

    def __init__(self, message: str, *, code: str = "POOL_ERROR") -> None:
        super().__init__(message)
        self.message = message
        self.code = code

    def __str__(self) -> str:  # pragma: no cover - 只是可读性
        return f"[{self.code}] {self.message}"


@dataclass(slots=True)
class MailAccount:
    """池里的一条邮箱账号快照（只读视图，改它不会写回数据库）。"""

    id: str
    address: str
    provider: str = "imap"
    status: str = STATUS_AVAILABLE
    lease_owner: str = ""
    lease_until: float = 0.0
    fail_count: int = 0
    created_at: float = 0.0
    last_used_at: float | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    # 明文密码的引用指纹（不是密码本身）；空串表示这条账号没有凭据
    secret_ref: str = ""

    @property
    def leased(self) -> bool:
        return self.status == STATUS_LEASED and self.lease_until > 0


def _looks_like_address(value: str) -> bool:
    """极简校验：必须有 @、两侧非空、不含空白。不追求 RFC 完备。"""
    if not value or any(ch.isspace() for ch in value):
        return False
    local, _, domain = value.partition("@")
    return bool(local) and "." in domain and not domain.startswith(".") and not domain.endswith(".")


class MailPool:
    """SQLite 邮箱池。线程安全：每次操作单独开连接，不做跨线程共享。"""

    def __init__(
        self,
        db_path: str | Path,
        *,
        lease_seconds: float = 600.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if db_path is None or str(db_path).strip() == "":
            raise MailPoolError("db_path 不能为空", code="DB_UNAVAILABLE")
        try:
            lease_s = float(lease_seconds)
        except (TypeError, ValueError) as exc:
            raise MailPoolError(f"lease_seconds 非法: {lease_seconds!r}", code="BAD_LEASE") from exc
        if lease_s <= 0:
            raise MailPoolError("lease_seconds 必须 > 0", code="BAD_LEASE")

        self._db_path = Path(db_path)
        self._lease_seconds = lease_s
        # clock 可注入：测试用假时钟推进租约到期，生产就是 time.time
        self._clock: Callable[[], float] = clock or time.time
        self._lock = threading.RLock()
        # 进程内明文凭据缓存：key=account_id。**不落盘**，重启即丢
        self._secrets: dict[str, str] = {}
        self._closed = False
        # SQLite 3.35+ 才支持 UPDATE ... RETURNING，低版本走等价的事务内两步式
        self._has_returning = sqlite3.sqlite_version_info >= (3, 35, 0)

        try:
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            # 父路径是个普通文件、或者没有权限 —— 早点报错比后面每条语句都炸好
            raise MailPoolError(
                f"无法创建数据库目录 {self._db_path.parent}: {exc}", code="DB_UNAVAILABLE"
            ) from exc

        self._init_schema()

    # ------------------------------------------------------------ 连接/事务

    def _connect(self) -> sqlite3.Connection:
        """每次操作新建连接。

        为什么不复用一条长连接：sqlite3 的连接默认绑定创建它的线程，
        多线程共享要 `check_same_thread=False` + 自己做锁，反而更慢更容易错。
        连接本身很便宜（WAL 下打开只是读一个 header），真正贵的是事务。
        """
        conn = sqlite3.connect(str(self._db_path), timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        # busy_timeout：拿不到写锁时最多等 5s 再报错，避免高并发下随机 "database is locked"
        conn.execute("PRAGMA busy_timeout=5000;")
        # synchronous 是**连接级**设置，所以每条连接都要设；NORMAL 在 WAL 下已足够安全
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    @contextlib.contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        """显式写事务。

        用 `BEGIN IMMEDIATE` 而不是默认的 DEFERRED：DEFERRED 是「先读后写」时才升级锁，
        升级失败会直接 SQLITE_BUSY 且**不重试**（busy_timeout 对锁升级无效）。
        IMMEDIATE 一开始就拿 RESERVED 写锁，多进程同时抢只会排队，不会互相踩。
        """
        self._ensure_open()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            yield conn
            if conn.in_transaction:
                conn.execute("COMMIT;")
        except sqlite3.Error as exc:
            if conn.in_transaction:
                with contextlib.suppress(sqlite3.Error):
                    conn.execute("ROLLBACK;")
            raise MailPoolError(f"数据库写入失败: {exc}", code="DB_WRITE_FAILED") from exc
        except BaseException:
            if conn.in_transaction:
                with contextlib.suppress(sqlite3.Error):
                    conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    @contextlib.contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        self._ensure_open()
        conn = self._connect()
        try:
            yield conn
        except sqlite3.Error as exc:
            raise MailPoolError(f"数据库读取失败: {exc}", code="DB_READ_FAILED") from exc
        finally:
            conn.close()

    def _ensure_open(self) -> None:
        if self._closed:
            raise MailPoolError("邮箱池已关闭", code="POOL_CLOSED")

    def _init_schema(self) -> None:
        conn: sqlite3.Connection | None = None
        try:
            conn = self._connect()
            # journal_mode 是**数据库级持久设置**，设一次就写进文件头，不必每条连接重复设
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS mail_accounts (
                    id           TEXT PRIMARY KEY,
                    address      TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    provider     TEXT NOT NULL DEFAULT 'imap',
                    status       TEXT NOT NULL DEFAULT 'available',
                    lease_owner  TEXT NOT NULL DEFAULT '',
                    lease_until  REAL NOT NULL DEFAULT 0,
                    fail_count   INTEGER NOT NULL DEFAULT 0,
                    created_at   REAL NOT NULL,
                    last_used_at REAL,
                    meta         TEXT NOT NULL DEFAULT '{}',
                    secret_ref   TEXT NOT NULL DEFAULT ''
                );
                """
            )
            # 覆盖 acquire 的挑选条件（status + 租约过期）和轮转排序（last_used_at）
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_mail_pick "
                "ON mail_accounts(status, lease_until, last_used_at);"
            )
            conn.execute("COMMIT;")
        except sqlite3.Error as exc:
            if conn is not None and conn.in_transaction:
                with contextlib.suppress(sqlite3.Error):
                    conn.execute("ROLLBACK;")
            # 路径指向目录、文件不是数据库、磁盘只读 …… 统一收敛成一个可识别的错误码
            raise MailPoolError(
                f"初始化邮箱池失败（{self._db_path}）: {exc}", code="DB_UNAVAILABLE"
            ) from exc
        finally:
            if conn is not None:
                conn.close()

    # ---------------------------------------------------------------- 内部工具

    @staticmethod
    def _row_to_account(row: sqlite3.Row) -> MailAccount:
        raw_meta = row["meta"]
        try:
            meta = json.loads(raw_meta) if raw_meta else {}
        except (TypeError, ValueError):
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        last_used = row["last_used_at"]
        return MailAccount(
            id=str(row["id"]),
            address=str(row["address"]),
            provider=str(row["provider"]),
            status=str(row["status"]),
            lease_owner=str(row["lease_owner"] or ""),
            lease_until=float(row["lease_until"] or 0.0),
            fail_count=int(row["fail_count"] or 0),
            created_at=float(row["created_at"] or 0.0),
            last_used_at=None if last_used is None else float(last_used),
            meta=meta,
            secret_ref=str(row["secret_ref"] or ""),
        )

    @staticmethod
    def _split_secrets(meta: dict[str, Any] | None) -> tuple[dict[str, Any], str, str]:
        """把 meta 拆成 (可落盘的干净副本, 指纹, 明文)。

        明文只在调用方内存里传一圈，绝不进入 SQL —— 这是「不存密码明文」的落点。
        """
        if not meta:
            return {}, "", ""
        if not isinstance(meta, dict):
            raise MailPoolError("meta 必须是 dict", code="BAD_META")
        clean: dict[str, Any] = {}
        secrets_found: list[str] = []
        redacted: list[str] = []
        for key, value in meta.items():
            skey = str(key)
            if skey.lower() in _SECRET_KEYS and value not in (None, ""):
                secrets_found.append(str(value))
                clean[skey] = ""  # 保留键位，值清空
                redacted.append(skey)
            else:
                clean[skey] = value
        if redacted:
            clean["_redacted"] = redacted
        ref = ""
        plain = ""
        if secrets_found:
            joined = "\x1f".join(sorted(secrets_found))
            # 单向指纹当引用：能判断「是不是同一份凭据」，但反推不出原文
            ref = hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]
            plain = joined
        return clean, ref, plain

    @staticmethod
    def _normalize(address: str) -> str:
        addr = str(address or "").strip().lower()
        if not _looks_like_address(addr):
            raise MailPoolError(f"邮箱地址非法: {address!r}", code="INVALID_ADDRESS")
        return addr

    @staticmethod
    def _normalize_owner(owner: str) -> str:
        o = str(owner or "").strip()
        if not o:
            raise MailPoolError("owner 不能为空", code="BAD_OWNER")
        return o[:80]

    def _insert(
        self,
        conn: sqlite3.Connection,
        address: str,
        provider: str,
        meta: dict[str, Any],
        secret_ref: str,
        now: float,
    ) -> MailAccount:
        account_id = uuid.uuid4().hex
        try:
            conn.execute(
                f"INSERT INTO mail_accounts ({_COLUMNS}) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    account_id,
                    address,
                    provider or "imap",
                    STATUS_AVAILABLE,
                    "",
                    0.0,
                    0,
                    now,
                    None,
                    json.dumps(meta, ensure_ascii=False, sort_keys=True),
                    secret_ref,
                ),
            )
        except sqlite3.IntegrityError as exc:
            # 去重完全交给 UNIQUE(address COLLATE NOCASE)，比「先 SELECT 再 INSERT」可靠：
            # 后者在并发导入时会两边都查不到然后一起插进去。
            # 单条语句失败(ABORT)只回滚该语句，外层事务还能继续跑批。
            raise MailPoolError(f"邮箱已存在: {address}", code="DUPLICATE_ADDRESS") from exc
        return MailAccount(
            id=account_id,
            address=address,
            provider=provider or "imap",
            status=STATUS_AVAILABLE,
            created_at=now,
            meta=dict(meta),
            secret_ref=secret_ref,
        )

    # -------------------------------------------------------------------- 写入

    def add(self, address: str, *, provider: str = "imap", meta: dict | None = None) -> MailAccount:
        """加一个账号。地址重复抛 `DUPLICATE_ADDRESS`（`add_many` 会把它算作 skipped）。"""
        addr = self._normalize(address)
        clean_meta, ref, plain = self._split_secrets(meta)
        now = self._clock()
        with self._write() as conn:
            account = self._insert(conn, addr, str(provider or "imap"), clean_meta, ref, now)
        if plain:
            with self._lock:
                self._secrets[account.id] = plain
        return account

    def add_many(self, rows: list[dict] | list[str], *, provider: str = "imap") -> dict:
        """批量导入，返回 {"added","skipped","invalid"}。

        整批走**一个** BEGIN IMMEDIATE 事务：1000 条的导入只需要一次 fsync，
        而不是 1000 次；中途出错也不会留下半批数据。
        """
        added = 0
        skipped = 0
        invalid = 0
        now = self._clock()
        seen: set[str] = set()

        with self._write() as conn:
            for row in rows or []:
                meta: dict | None
                if isinstance(row, str):
                    raw_addr, prov, meta = row, provider, None
                elif isinstance(row, dict):
                    raw_addr = row.get("address") or row.get("email") or row.get("user") or ""
                    prov = str(row.get("provider") or provider)
                    meta = row.get("meta") if isinstance(row.get("meta"), dict) else None
                    if meta is None:
                        # 允许 {"address":..., "password":...} 这种扁平写法
                        flat = {
                            k: v
                            for k, v in row.items()
                            if k not in {"address", "email", "user", "provider", "meta"}
                        }
                        meta = flat or None
                else:
                    invalid += 1
                    continue

                try:
                    addr = self._normalize(raw_addr)
                except MailPoolError:
                    invalid += 1
                    continue
                if addr in seen:  # 批内重复直接算 skipped，少一次数据库往返
                    skipped += 1
                    continue
                seen.add(addr)

                try:
                    clean_meta, ref, plain = self._split_secrets(meta)
                    account = self._insert(conn, addr, prov, clean_meta, ref, now)
                except MailPoolError as exc:
                    if exc.code == "DUPLICATE_ADDRESS":
                        skipped += 1
                    else:
                        invalid += 1
                    continue
                if plain:
                    with self._lock:
                        self._secrets[account.id] = plain
                added += 1

        return {"added": added, "skipped": skipped, "invalid": invalid}

    def acquire(self, owner: str) -> MailAccount | None:
        """原子领取一个可用账号；没有就返回 None。

        原子性靠两件事：
          1) `BEGIN IMMEDIATE` —— 一开始就拿写锁，别的进程/线程排队等，不会读到脏的中间态；
          2) 「挑一个 + 占住」压成**一条**带条件子查询的 UPDATE。
             如果拆成 SELECT 再 UPDATE，两个 worker 会同时选中同一行；
             条件 `WHERE status='available'` 保证只有一个能改成功。
        """
        owner_s = self._normalize_owner(owner)
        now = self._clock()
        expire_at = now + self._lease_seconds

        with self._write() as conn:
            # 顺带回收过期租约：调用方通常只调 acquire，不会记得单独 reap
            self._reap_locked(conn, now)

            row: sqlite3.Row | None
            if self._has_returning:
                row = conn.execute(
                    f"""
                    UPDATE mail_accounts
                       SET status = 'leased',
                           lease_owner = ?,
                           lease_until = ?,
                           last_used_at = ?
                     WHERE id = (
                         SELECT id FROM mail_accounts
                          WHERE status = 'available'
                          ORDER BY COALESCE(last_used_at, 0) ASC, created_at ASC, id ASC
                          LIMIT 1
                     )
                    RETURNING {_COLUMNS}
                    """,
                    (owner_s, expire_at, now),
                ).fetchone()
            else:  # pragma: no cover - 只在 SQLite < 3.35 走这里
                row = conn.execute(
                    f"""
                    SELECT {_COLUMNS} FROM mail_accounts
                     WHERE status = 'available'
                     ORDER BY COALESCE(last_used_at, 0) ASC, created_at ASC, id ASC
                     LIMIT 1
                    """
                ).fetchone()
                if row is not None:
                    # 写锁在手，这条 UPDATE 不可能被别的进程插队；rowcount 兜底防万一
                    cur = conn.execute(
                        "UPDATE mail_accounts SET status='leased', lease_owner=?, lease_until=?, "
                        "last_used_at=? WHERE id=? AND status='available'",
                        (owner_s, expire_at, now, row["id"]),
                    )
                    if cur.rowcount == 0:
                        row = None
                    else:
                        row = conn.execute(
                            f"SELECT {_COLUMNS} FROM mail_accounts WHERE id=?", (row["id"],)
                        ).fetchone()

        return self._row_to_account(row) if row is not None else None

    def requeue(self, account_id: str) -> None:
        """中立归还：直接回 available，**不动 fail_count**。

        用于「这个号还没真正被用到就失败了」的场景（比如注册卡在验证码，
        邮件根本没发出去）。用 release(ok=False) 会把它记成一次失败，
        连着几次就把好号打成 disabled —— 池子会被自己的失败计数掏空。
        """
        account_id = str(account_id or "").strip()
        if not account_id:
            raise MailPoolError("account_id 不能为空", code="BAD_ACCOUNT_ID")
        with self._write() as conn:
            conn.execute(
                """
                UPDATE mail_accounts
                   SET status = 'available',
                       lease_owner = '',
                       lease_until = 0
                 WHERE id = ?
                """,
                (account_id,),
            )

    def release(self, account_id: str, *, ok: bool = True) -> None:
        """归还账号。

        ok=True  → 注册成功，置 `used`（这个号不再参与分配）；
        ok=False → 本次失败，回 `available` 并 `fail_count += 1`；
                   连续失败到 `MAX_FAIL_COUNT` 直接 `disabled`，避免反复踩雷。
        """
        account_id = str(account_id or "").strip()
        if not account_id:
            raise MailPoolError("account_id 不能为空", code="BAD_ACCOUNT_ID")
        now = self._clock()

        with self._write() as conn:
            cur = conn.execute(
                """
                UPDATE mail_accounts
                   SET fail_count = fail_count + CASE WHEN ? THEN 0 ELSE 1 END,
                       status = CASE
                           WHEN ? THEN 'used'
                           WHEN fail_count + 1 >= ? THEN 'disabled'
                           ELSE 'available'
                       END,
                       lease_owner = '',
                       lease_until = 0,
                       last_used_at = ?
                 WHERE id = ?
                """,
                (1 if ok else 0, 1 if ok else 0, MAX_FAIL_COUNT, now, account_id),
            )
            if cur.rowcount == 0:
                raise MailPoolError(f"账号不存在: {account_id}", code="ACCOUNT_NOT_FOUND")

    def renew(self, account_id: str, owner: str) -> bool:
        """续租。只有「还是 leased + 还是你的 + 租约没到期」才成功。

        已过期的租约故意不给续：那一刻别人可能已经把它领走了，
        再续就会出现两个 owner 同时认为自己持有 → 撞号。
        这种情况返回 False，让调用方重新 acquire。
        """
        account_id = str(account_id or "").strip()
        owner_s = self._normalize_owner(owner)
        now = self._clock()

        with self._write() as conn:
            cur = conn.execute(
                """
                UPDATE mail_accounts
                   SET lease_until = ?
                 WHERE id = ?
                   AND status = 'leased'
                   AND lease_owner = ?
                   AND lease_until > ?
                """,
                (now + self._lease_seconds, account_id, owner_s, now),
            )
            return cur.rowcount > 0

    def reap_expired(self) -> int:
        """回收所有超时租约，返回回收数量。"""
        now = self._clock()
        with self._write() as conn:
            return self._reap_locked(conn, now)

    def _reap_locked(self, conn: sqlite3.Connection, now: float) -> int:
        cur = conn.execute(
            """
            UPDATE mail_accounts
               SET status = 'available', lease_owner = '', lease_until = 0
             WHERE status = 'leased' AND lease_until <= ?
            """,
            (now,),
        )
        return int(cur.rowcount or 0)

    # -------------------------------------------------------------------- 读取

    def stats(self) -> dict:
        """各状态计数 + 按 provider 分布。"""
        now = self._clock()
        with self._read() as conn:
            rows = conn.execute(
                "SELECT status, provider, lease_until FROM mail_accounts"
            ).fetchall()

        counts = {s: 0 for s in _STATUSES}
        by_provider: dict[str, int] = {}
        expired = 0
        for row in rows:
            status = str(row["status"])
            counts[status] = counts.get(status, 0) + 1
            prov = str(row["provider"] or "")
            by_provider[prov] = by_provider.get(prov, 0) + 1
            if status == STATUS_LEASED and float(row["lease_until"] or 0) <= now:
                # 还没被 reap 掉、但事实上已经没人持有的租约：单独报出来便于监控
                expired += 1
        return {
            "total": len(rows),
            **counts,
            "expired_leases": expired,
            "by_provider": by_provider,
        }

    def list(self, *, status: str = "", limit: int = 100) -> list[MailAccount]:
        """列出账号；`status=""` 表示不过滤。"""
        status = str(status or "").strip().lower()
        if status and status not in _STATUSES:
            raise MailPoolError(f"未知状态: {status}", code="BAD_STATUS")
        try:
            cap = max(1, min(int(limit), 1000))
        except (TypeError, ValueError):
            cap = 100

        sql = f"SELECT {_COLUMNS} FROM mail_accounts"
        params: list[Any] = []
        if status:
            sql += " WHERE status = ?"
            params.append(status)
        sql += " ORDER BY created_at ASC, id ASC LIMIT ?"
        params.append(cap)

        with self._read() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_account(r) for r in rows]

    def get(self, account_id: str) -> MailAccount | None:
        """按 id 取一条（测试/排障用，接口外的小工具）。"""
        with self._read() as conn:
            row = conn.execute(
                f"SELECT {_COLUMNS} FROM mail_accounts WHERE id = ?", (str(account_id or ""),)
            ).fetchone()
        return self._row_to_account(row) if row is not None else None

    def resolve_secret(self, account_id: str) -> str:
        """取回凭据明文。

        明文从没进过数据库，所以这里只有两条路：
          1. 同一个进程里 add 过 → 内存缓存命中；
          2. 进程重启后 → 去环境变量 `MAILHUB_SECRET_<secret_ref>` 取（由外部密钥库注入）。
        两条都没有就返回空串，调用方自己决定怎么处理。
        """
        with self._lock:
            hit = self._secrets.get(str(account_id or ""))
        if hit:
            return hit
        account = self.get(account_id)
        if account is None or not account.secret_ref:
            return ""
        return os.environ.get(f"MAILHUB_SECRET_{account.secret_ref.upper()}", "")

    # -------------------------------------------------------------------- 生命周期

    def close(self) -> None:
        """关闭池子：丢掉内存里的明文凭据，之后的调用抛 `POOL_CLOSED`。

        数据库连接是「用后即关」的，所以这里没有连接要收尾；
        但 `_secrets` 里是明文密码，必须主动清掉。
        """
        with self._lock:
            self._closed = True
            self._secrets.clear()

    def __enter__(self) -> "MailPool":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def __repr__(self) -> str:  # pragma: no cover
        return f"<MailPool {self._db_path} lease={self._lease_seconds}s closed={self._closed}>"


def iter_addresses(rows: Iterable[dict] | Iterable[str]) -> Iterator[str]:
    """把各种导入行摊平成地址，方便调用方先预览再入库。"""
    for row in rows or []:
        if isinstance(row, str):
            yield row.strip()
        elif isinstance(row, dict):
            yield str(row.get("address") or row.get("email") or row.get("user") or "").strip()
