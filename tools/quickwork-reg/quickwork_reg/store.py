"""Quick 会话池（sqlite）。存的是会话，不是账号密码。"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id         TEXT PRIMARY KEY,
    label      TEXT,
    email      TEXT,
    tenant     TEXT,
    token      TEXT,
    outpost    TEXT,
    status     TEXT DEFAULT 'active',
    last_ok    TEXT,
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

    def add(self, session: dict[str, Any]) -> bool:
        token = str(session.get("token") or "").strip()
        if not token:
            return False
        sid = str(session.get("id") or session.get("label") or token[:12])
        now = _now()
        exists = self.db.execute("SELECT id FROM sessions WHERE id = ?", (sid,)).fetchone()
        if exists:
            self.db.execute(
                "UPDATE sessions SET email=?, tenant=?, token=?, outpost=?, status=?, updated_at=? WHERE id=?",
                (
                    session.get("email", ""),
                    session.get("tenant", ""),
                    token,
                    session.get("outpost", ""),
                    session.get("status", "active"),
                    now,
                    sid,
                ),
            )
            self.db.commit()
            return False
        self.db.execute(
            """INSERT INTO sessions (id, label, email, tenant, token, outpost, status, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                sid,
                session.get("label", sid),
                session.get("email", ""),
                session.get("tenant", ""),
                token,
                session.get("outpost", ""),
                session.get("status", "active"),
                session.get("createdAt", now),
                now,
            ),
        )
        self.db.commit()
        return True

    def mark(self, sid: str, *, ok: bool, reason: str = "") -> None:
        self.db.execute(
            "UPDATE sessions SET last_ok=?, last_error=?, status=?, updated_at=? WHERE id=?",
            (
                _now() if ok else None,
                "" if ok else reason[:200],
                "active" if ok else "error",
                _now(),
                sid,
            ),
        )
        self.db.commit()

    def fail(self, label: str, kind: str, reason: str) -> None:
        self.db.execute(
            "INSERT INTO failures (label, kind, reason, at) VALUES (?,?,?,?)",
            (label, kind, (reason or "")[:400], _now()),
        )
        self.db.commit()

    def sessions(self) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT * FROM sessions ORDER BY created_at").fetchall()
        return [dict(r) for r in rows]

    def tokens(self) -> list[str]:
        return [r["token"] for r in self.sessions() if r.get("token")]

    def counts(self) -> dict[str, int]:
        total = int(self.db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0])
        active = int(self.db.execute("SELECT COUNT(*) FROM sessions WHERE status='active'").fetchone()[0])
        return {"sessions": total, "active": active}

    def failures(self, limit: int = 10) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT kind, COUNT(*) AS count, MAX(reason) AS example FROM failures GROUP BY kind ORDER BY count DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    def export(self, path: str | Path, *, kind: str = "tokens") -> int:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        rows = self.sessions()
        if kind == "tokens":
            tokens = [r["token"] for r in rows if r.get("token")]
            target.write_text("\n".join(tokens) + ("\n" if tokens else ""), encoding="utf-8")
            return len(tokens)
        target.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + ("\n" if rows else ""), encoding="utf-8")
        return len(rows)

    def close(self) -> None:
        self.db.close()
