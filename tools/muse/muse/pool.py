"""Muse 号池（muse2api `app/pool/store.py` 的简化移植）。

Muse 与其他线最大的不同：
    注册完的号**还不能用**。要先「租一个工作区」才能出图/出片。
    所以池里有两个「可用」概念：
        registered → 已注册、待分配工作区（还不能接活）
        available  → 已租到工作区（能接活）
    少这一步，注册完的号会被当作可用号派出去，然后全部 403。
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

MAX_FAIL_COUNT = 3


class MusePoolError(RuntimeError):
    def __init__(self, message: str, *, code: str = "MUSE_POOL_ERROR") -> None:
        super().__init__(message)
        self.code = code


@dataclass
class MuseAccount:
    id: str
    email: str
    token: str
    status: str = "registered"          # registered | available | leased | disabled
    workspace: str = ""
    lease_owner: str = ""
    lease_until: float = 0.0
    fail_count: int = 0
    created_at: float = 0.0
    last_used_at: float | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    def public(self) -> dict:
        """对外视图：token 只给前 6 位。"""
        row = asdict(self)
        token = row.pop("token", "")
        row["tokenPreview"] = f"{token[:6]}***" if token else ""
        return row


class MusePool:
    def __init__(self, path: str | Path, *, lease_seconds: float = 900.0, clock=None) -> None:
        self.path = Path(str(path)).expanduser()
        self.lease_seconds = float(lease_seconds)
        self.clock = clock or time.time
        # RLock 而不是 Lock：acquire() 在锁里调 save()，而 save() 自己也要锁。
        # 用普通 Lock 会当场死锁（这个坑踩过一次，测试里留了并发用例挡回退）。
        self._lock = threading.RLock()
        self.accounts: dict[str, MuseAccount] = {}
        self.load()

    # ------------------------------------------------------------------ 持久化

    def load(self) -> "MusePool":
        if not self.path.exists():
            return self
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # 坏文件不能让网关起不来：备份后从空池开始
            try:
                self.path.rename(self.path.with_suffix(f".corrupt.{int(self.clock())}"))
            except OSError:
                pass
            return self
        rows = payload.get("accounts") if isinstance(payload, dict) else None
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, dict) or not row.get("id"):
                    continue
                known = {k: row[k] for k in MuseAccount.__dataclass_fields__ if k in row}
                self.accounts[str(row["id"])] = MuseAccount(**known)
        return self

    def save(self) -> None:
        with self._lock:
            payload = {"version": 1, "accounts": [asdict(row) for row in self.accounts.values()]}
            text = json.dumps(payload, ensure_ascii=False, indent=2)
            tmp = self.path.with_suffix(f".{uuid.uuid4().hex}.tmp")
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(text, encoding="utf-8")
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, self.path)

    # ------------------------------------------------------------------ 增删改

    def add(self, *, email: str, token: str, status: str = "registered", **extra: Any) -> MuseAccount:
        email = str(email or "").strip()
        if not email:
            raise MusePoolError("email 不能为空", code="BAD_EMAIL")
        if status not in ("registered", "available", "leased", "disabled"):
            raise MusePoolError(f"非法状态 {status}", code="BAD_STATUS")

        with self._lock:
            for row in self.accounts.values():
                if row.email.lower() == email.lower():
                    raise MusePoolError(f"账号已存在：{email}", code="DUPLICATE_EMAIL")
            account = MuseAccount(
                id=uuid.uuid4().hex[:12],
                email=email,
                token=str(token or ""),
                status=status,
                created_at=self.clock(),
                meta=dict(extra),
            )
            self.accounts[account.id] = account
        self.save()
        return account

    def add_many(self, rows: list[dict]) -> dict:
        added = 0
        skipped = 0
        for row in rows or []:
            try:
                self.add(
                    email=row.get("email", ""),
                    token=row.get("token", ""),
                    status=row.get("status", "registered"),
                    **{k: v for k, v in row.items() if k not in ("email", "token", "status")},
                )
                added += 1
            except MusePoolError:
                skipped += 1
        return {"added": added, "skipped": skipped}

    # ------------------------------------------------------------------ 状态机

    def lease_workspace(self, account_id: str, *, workspace: str = "") -> bool:
        """registered → available（租到工作区）。"""
        with self._lock:
            account = self.accounts.get(str(account_id))
            if account is None:
                return False
            if account.status != "registered":
                return False
            account.status = "available"
            account.workspace = workspace or f"ws-{uuid.uuid4().hex[:8]}"
        self.save()
        return True

    def acquire(self, owner: str) -> MuseAccount | None:
        owner = str(owner or "").strip()
        if not owner:
            raise MusePoolError("owner 不能为空", code="BAD_OWNER")
        now = self.clock()
        self._reap_locked(now)
        with self._lock:
            for account in self.accounts.values():
                if account.status != "available":
                    continue
                account.status = "leased"
                account.lease_owner = owner
                account.lease_until = now + self.lease_seconds
                account.last_used_at = now
                self.save()
                return account
        return None

    def release(self, account_id: str, *, ok: bool = True) -> None:
        with self._lock:
            account = self.accounts.get(str(account_id))
            if account is None:
                return
            account.lease_owner = ""
            account.lease_until = 0.0
            if ok:
                account.status = "available"
                account.fail_count = 0
            else:
                account.fail_count += 1
                account.status = "disabled" if account.fail_count >= MAX_FAIL_COUNT else "available"
        self.save()

    def _reap_locked(self, now: float) -> int:
        reaped = 0
        for account in self.accounts.values():
            if account.status == "leased" and account.lease_until and account.lease_until <= now:
                account.status = "available"
                account.lease_owner = ""
                account.lease_until = 0.0
                reaped += 1
        return reaped

    def reap_expired(self) -> int:
        with self._lock:
            count = self._reap_locked(self.clock())
        if count:
            self.save()
        return count

    # ------------------------------------------------------------------ 查询

    def stats(self) -> dict:
        counts = {"registered": 0, "available": 0, "leased": 0, "disabled": 0}
        for account in self.accounts.values():
            counts[account.status] = counts.get(account.status, 0) + 1
        return {"total": len(self.accounts), **counts}

    def list(self, *, status: str = "", limit: int = 100) -> list[MuseAccount]:
        rows = [row for row in self.accounts.values() if not status or row.status == status]
        return rows[-max(1, int(limit)):]
