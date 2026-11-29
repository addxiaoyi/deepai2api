"""AWS 账号池（sqlite）。"""

from __future__ import annotations

import csv
import json
import sqlite3
import time
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    email        TEXT PRIMARY KEY,
    password     TEXT,
    full_name    TEXT,
    provider     TEXT,
    region       TEXT,
    account_id   TEXT,
    access_key   TEXT,
    secret_key   TEXT,
    session_token TEXT,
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
        exists = self.db.execute("SELECT email FROM accounts WHERE email = ?", (email,)).fetchone()
        values = (
            record.get("password", ""),
            record.get("fullName") or record.get("full_name", ""),
            record.get("provider", ""),
            record.get("region", ""),
            record.get("accountId") or record.get("account_id", ""),
            record.get("accessKey") or record.get("access_key", ""),
            record.get("secretKey") or record.get("secret_key", ""),
            record.get("sessionToken") or record.get("session_token", ""),
            record.get("status", "active"),
            record.get("note", ""),
            now,
            email,
        )
        if exists:
            self.db.execute(
                """UPDATE accounts SET password=?, full_name=?, provider=?, region=?, account_id=?,
                   access_key=?, secret_key=?, session_token=?, status=?, note=?, updated_at=?
                   WHERE email=?""",
                values,
            )
            self.db.commit()
            return False
        self.db.execute(
            """INSERT INTO accounts
               (email, password, full_name, provider, region, account_id, access_key, secret_key,
                session_token, status, note, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (email, *values[:-1], now),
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
            "UPDATE accounts SET last_error=?, status='error', updated_at=? WHERE email=?",
            (f"{kind}: {(reason or '')[:200]}", _now(), email),
        )
        self.db.commit()

    def accounts(self) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT * FROM accounts ORDER BY created_at DESC").fetchall()
        return [dict(r) for r in rows]

    def keys(self) -> list[dict[str, str]]:
        rows = self.db.execute(
            "SELECT email, access_key, secret_key, session_token, region FROM accounts WHERE access_key != ''"
        ).fetchall()
        return [dict(r) for r in rows]

    def counts(self) -> dict[str, int]:
        total = int(self.db.execute("SELECT COUNT(*) FROM accounts").fetchone()[0])
        with_key = int(self.db.execute("SELECT COUNT(*) FROM accounts WHERE access_key != ''").fetchone()[0])
        return {"accounts": total, "withKey": with_key}

    def failures(self, limit: int = 10) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT kind, COUNT(*) AS count, MAX(reason) AS example FROM failures GROUP BY kind ORDER BY count DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    def export(self, path: str | Path, *, kind: str = "credentials") -> int:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        rows = self.accounts()
        if kind == "credentials":
            lines = [
                f"{r['email']}|{r['access_key']}|{r['secret_key']}|{r['session_token']}|{r['region']}"
                for r in rows
                if r.get("access_key")
            ]
            target.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
            return len(lines)
        if kind == "csv":
            with target.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(["email", "provider", "region", "account_id", "has_key", "status", "created_at"])
                for r in rows:
                    writer.writerow(
                        [
                            r["email"],
                            r["provider"],
                            r["region"],
                            r["account_id"],
                            bool(r["access_key"]),
                            r["status"],
                            r["created_at"],
                        ]
                    )
            return len(rows)
        target.write_text(
            "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + ("\n" if rows else ""),
            encoding="utf-8",
        )
        return len(rows)

    def close(self) -> None:
        self.db.close()
