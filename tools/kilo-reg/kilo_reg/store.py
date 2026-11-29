"""Kilo Key 池（sqlite）。只存付费 Key，免费模型走匿名不需要池。"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS keys (
    id         TEXT PRIMARY KEY,
    label      TEXT,
    key        TEXT,
    org_id     TEXT,
    status     TEXT DEFAULT 'active',
    last_error TEXT,
    created_at TEXT,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS failures (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    label  TEXT,
    kind   TEXT,
    reason TEXT,
    at     TEXT
);
"""


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


class Store:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.db.commit()

    def add(self, record: dict[str, Any]) -> bool:
        key = str(record.get("key") or "").strip()
        if not key:
            return False
        rid = str(record.get("id") or record.get("label") or key[:10])
        now = _now()
        exists = self.db.execute("SELECT id FROM keys WHERE id = ?", (rid,)).fetchone()
        if exists:
            self.db.execute(
                "UPDATE keys SET key=?, org_id=?, status=?, label=?, updated_at=? WHERE id=?",
                (key, record.get("orgId", ""), record.get("status", "active"), record.get("label", rid), now, rid),
            )
            self.db.commit()
            return False
        self.db.execute(
            "INSERT INTO keys (id, label, key, org_id, status, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
            (rid, record.get("label", rid), key, record.get("orgId", ""), record.get("status", "active"), now, now),
        )
        self.db.commit()
        return True

    def mark(self, rid: str, *, ok: bool, kind: str = "", reason: str = "") -> None:
        self.db.execute(
            "UPDATE keys SET status=?, last_error=?, updated_at=? WHERE id=?",
            ("active" if ok else "error", "" if ok else f"{kind}: {reason[:160]}", _now(), rid),
        )
        if not ok:
            self.db.execute(
                "INSERT INTO failures (label, kind, reason, at) VALUES (?,?,?,?)",
                (rid, kind or "error", (reason or "")[:400], _now()),
            )
        self.db.commit()

    def accounts(self) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT * FROM keys ORDER BY created_at").fetchall()
        return [dict(r) for r in rows]

    def keys(self) -> list[str]:
        return [r["key"] for r in self.accounts() if r.get("key")]

    def counts(self) -> dict[str, int]:
        total = int(self.db.execute("SELECT COUNT(*) FROM keys").fetchone()[0])
        active = int(self.db.execute("SELECT COUNT(*) FROM keys WHERE status='active'").fetchone()[0])
        return {"keys": total, "active": active}

    def export(self, path: str | Path) -> int:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        rows = [f"{r['key']}|{r['org_id']}" if r.get("org_id") else r["key"] for r in self.accounts() if r.get("key")]
        target.write_text("\n".join(rows) + ("\n" if rows else ""), encoding="utf-8")
        return len(rows)

    def close(self) -> None:
        self.db.close()


def dump(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2)