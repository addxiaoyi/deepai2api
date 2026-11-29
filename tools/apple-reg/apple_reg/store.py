"""Apple ID → DeepAI Key 的落库（sqlite）。"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    email        TEXT PRIMARY KEY,
    password     TEXT,
    totp_secret  TEXT,
    api_key      TEXT,
    auth         TEXT DEFAULT 'apple',
    status       TEXT DEFAULT 'active',
    note         TEXT,
    last_error   TEXT,
    created_at   TEXT,
    updated_at   TEXT
);
CREATE TABLE IF NOT EXISTS failures (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    email  TEXT,
    kind   TEXT,
    reason TEXT,
    at     TEXT
);
CREATE INDEX IF NOT EXISTS idx_fail_at ON failures(at);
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
        email = str(record.get("email") or "").strip().lower()
        if not email:
            return False
        now = _now()
        row = (
            email,
            record.get("password", ""),
            record.get("totp_secret", ""),
            record.get("api_key", ""),
            record.get("auth", "apple"),
            record.get("status", "active"),
            record.get("note", ""),
            now,
            now,
        )
        existing = self.db.execute("SELECT email FROM accounts WHERE email = ?", (email,)).fetchone()
        if existing:
            self.db.execute(
                """UPDATE accounts SET password = ?, totp_secret = ?, api_key = COALESCE(NULLIF(?, ''), api_key),
                   auth = ?, status = ?, note = ?, updated_at = ? WHERE email = ?""",
                (row[1], row[2], row[3], row[4], row[5], row[6], row[8], email),
            )
            self.db.commit()
            return False
        self.db.execute(
            """INSERT INTO accounts (email, password, totp_secret, api_key, auth, status, note, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            row,
        )
        self.db.commit()
        return True

    def mark_error(self, email: str, kind: str, reason: str) -> None:
        email = str(email or "").strip().lower()
        self.db.execute(
            "INSERT INTO failures (email, kind, reason, at) VALUES (?,?,?,?)",
            (email, kind or "error", (reason or "")[:600], _now()),
        )
        self.db.execute(
            "UPDATE accounts SET last_error = ?, updated_at = ? WHERE email = ?",
            (f"{kind}: {(reason or '')[:200]}", _now(), email),
        )
        self.db.commit()

    def accounts(self) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT * FROM accounts ORDER BY created_at DESC").fetchall()
        return [dict(row) for row in rows]

    def with_key(self) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT * FROM accounts WHERE api_key != '' ORDER BY created_at").fetchall()
        return [dict(row) for row in rows]

    def keys(self) -> list[str]:
        return [row["api_key"] for row in self.with_key() if row.get("api_key")]

    def counts(self) -> dict[str, Any]:
        total = int(self.db.execute("SELECT COUNT(*) FROM accounts").fetchone()[0])
        keyed = int(self.db.execute("SELECT COUNT(*) FROM accounts WHERE api_key != ''").fetchone()[0])
        with_totp = int(self.db.execute("SELECT COUNT(*) FROM accounts WHERE totp_secret != ''").fetchone()[0])
        return {"accounts": total, "withKey": keyed, "withTotp": with_totp}

    def failure_summary(self, limit: int = 10) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT kind, COUNT(*) AS count, MAX(reason) AS example FROM failures GROUP BY kind ORDER BY count DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(row) for row in rows]

    def export(self, path: str | Path, *, kind: str = "keys") -> int:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        if kind == "keys":
            rows = self.keys()
            target.write_text("\n".join(rows) + ("\n" if rows else ""), encoding="utf-8")
            return len(rows)
        if kind == "jsonl":
            rows = self.accounts()
            target.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + ("\n" if rows else ""), encoding="utf-8")
            return len(rows)
        rows = self.accounts()
        import csv

        with target.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["email", "auth", "status", "has_password", "has_totp", "has_key", "created_at"])
            for row in rows:
                writer.writerow(
                    [
                        row["email"],
                        row["auth"],
                        row["status"],
                        bool(row["password"]),
                        bool(row["totp_secret"]),
                        bool(row["api_key"]),
                        row["created_at"],
                    ]
                )
        return len(rows)

    def close(self) -> None:
        self.db.close()
