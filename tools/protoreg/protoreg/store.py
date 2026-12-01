"""账号池（sqlite）：一个账号一行，产出 Key 后可直接导出成别人家的格式。"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    site       TEXT NOT NULL,
    email      TEXT NOT NULL,
    password   TEXT DEFAULT '',
    api_key    TEXT DEFAULT '',
    api_base   TEXT DEFAULT '',
    models     TEXT DEFAULT '',
    group_name TEXT DEFAULT 'default',
    status     TEXT DEFAULT 'active',
    last_error TEXT DEFAULT '',
    created_at TEXT,
    updated_at TEXT,
    PRIMARY KEY (site, email)
);
CREATE TABLE IF NOT EXISTS failures (
    id   INTEGER PRIMARY KEY AUTOINCREMENT,
    site TEXT,
    email TEXT,
    kind TEXT,
    reason TEXT,
    at   TEXT
);
"""


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


class Pool:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.db.commit()

    def add(self, record: dict[str, Any]) -> bool:
        """写入/更新；返回 True 表示新增。"""
        site = str(record.get("site") or "").strip()
        email = str(record.get("email") or "").strip().lower()
        if not site or not email:
            return False
        now = _now()
        exists = self.db.execute(
            "SELECT 1 FROM accounts WHERE site = ? AND email = ?", (site, email)
        ).fetchone()
        values = (
            record.get("password", ""),
            record.get("apiKey") or record.get("api_key", ""),
            record.get("apiBase") or record.get("api_base", ""),
            record.get("models", ""),
            record.get("group", "default"),
            record.get("status", "active"),
            record.get("lastError", ""),
            now,
            site,
            email,
        )
        if exists:
            self.db.execute(
                """UPDATE accounts SET password=?, api_key=?, api_base=?, models=?, group_name=?,
                   status=?, last_error=?, updated_at=? WHERE site=? AND email=?""",
                values,
            )
            self.db.commit()
            return False
        # values = (password, apiKey, apiBase, models, group, status, lastError, now, site, email)
        self.db.execute(
            """INSERT INTO accounts (site, email, password, api_key, api_base, models, group_name,
               status, last_error, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (site, email, *values[:7], now, now),
        )
        self.db.commit()
        return True

    def fail(self, site: str, email: str, kind: str, reason: str) -> None:
        self.db.execute("INSERT INTO failures (site, email, kind, reason, at) VALUES (?,?,?,?,?)", (site, email, kind, reason[:400], _now()))
        self.db.execute("UPDATE accounts SET status='error', last_error=?, updated_at=? WHERE site=? AND email=?", (f"{kind}: {reason[:160]}", _now(), site, email.lower()))
        self.db.commit()

    def rows(self, site: str = "", *, only_keyed: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM accounts"
        clauses, params = [], []
        if site:
            clauses.append("site = ?")
            params.append(site)
        if only_keyed:
            clauses.append("api_key != ''")
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY created_at"
        return [dict(r) for r in self.db.execute(sql, params).fetchall()]

    def records(self, site: str = "", *, only_keyed: bool = True) -> list[dict[str, Any]]:
        """导出用的扁平记录（占位符名与 exporters 对齐）。"""
        out: list[dict[str, Any]] = []
        for row in self.rows(site, only_keyed=only_keyed):
            out.append(
                {
                    "site": row["site"],
                    "email": row["email"],
                    "password": row["password"],
                    "apiKey": row["api_key"],
                    "apiBase": row["api_base"],
                    "models": row["models"],
                    "group": row["group_name"],
                    "label": f"{row['site']}:{row['email']}",
                }
            )
        return out

    def counts(self) -> dict[str, int]:
        total = int(self.db.execute("SELECT COUNT(*) FROM accounts").fetchone()[0])
        keyed = int(self.db.execute("SELECT COUNT(*) FROM accounts WHERE api_key != ''").fetchone()[0])
        errored = int(self.db.execute("SELECT COUNT(*) FROM accounts WHERE status = 'error'").fetchone()[0])
        return {"accounts": total, "withKey": keyed, "error": errored}

    def close(self) -> None:
        self.db.close()
