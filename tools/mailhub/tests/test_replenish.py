"""邮箱池补货：阈值判断、批量造号、per-address 密码落盘。

测的是「补货策略」而不是 provider：mint 用可注入的假函数。
"""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from mailhub.pool import MailPool
from mailhub.replenish import replenish, secret_for, secrets_path_for


def mint_seq(prefix: str = "m", password: str = "pw"):
    counter = {"n": 0}

    def mint() -> dict:
        counter["n"] += 1
        return {"address": f"{prefix}{counter['n']}@example.com", "password": f"{password}{counter['n']}"}

    return mint


def test_replenish_fills_to_target(tmp_path):
    db = tmp_path / "mail.db"
    result = replenish(db, mint=mint_seq(), target=5, batch=10)
    assert result["added"] == 5
    assert result["stats"]["available"] == 5


def test_replenish_no_op_when_enough(tmp_path):
    db = tmp_path / "mail.db"
    pool = MailPool(db)
    for i in range(5):
        pool.add(f"x{i}@e.com")
    pool.close()
    result = replenish(db, mint=mint_seq(), target=5, batch=10)
    assert result["needed"] == 0
    assert result["added"] == 0


def test_replenish_respects_batch_cap(tmp_path):
    db = tmp_path / "mail.db"
    result = replenish(db, mint=mint_seq(), target=100, batch=3)
    assert result["added"] == 3
    assert result["needed"] == 100


def test_dry_run_does_not_mint(tmp_path):
    db = tmp_path / "mail.db"
    called = {"n": 0}

    def mint():
        called["n"] += 1
        return {"address": "a@e.com"}

    result = replenish(db, mint=mint, target=5, batch=5, dry_run=True)
    assert result["dryRun"] is True
    assert called["n"] == 0
    assert result["needed"] == 5


def test_per_address_password_saved_with_0600(tmp_path):
    db = tmp_path / "mail.db"
    replenish(db, mint=mint_seq(), target=2, batch=2)
    path = secrets_path_for(db)
    assert path.exists()
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    rows = json.loads(path.read_text(encoding="utf-8"))
    assert "m1@example.com" in rows


def test_secret_for_lookup(tmp_path):
    db = tmp_path / "mail.db"
    replenish(db, mint=mint_seq(), target=2, batch=2)
    assert secret_for(db, "m1@example.com") == "pw1"
    assert secret_for(db, "M1@EXAMPLE.COM") == "pw1", "地址大小写不敏感"
    assert secret_for(db, "nope@e.com") == ""


def test_duplicate_addresses_are_skipped(tmp_path):
    db = tmp_path / "mail.db"
    pool = MailPool(db)
    pool.add("same@e.com")
    pool.close()
    result = replenish(db, mint=lambda: {"address": "same@e.com"}, target=3, batch=3)
    assert result["skipped"] >= 1
    assert result["added"] == 0


def test_mint_failures_stop_after_three(tmp_path):
    db = tmp_path / "mail.db"
    calls = {"n": 0}

    def broken():
        calls["n"] += 1
        raise RuntimeError("api down")

    result = replenish(db, mint=broken, target=10, batch=10)
    assert result["added"] == 0
    assert calls["n"] == 3, "连续三次失败就该停手，不要硬撑"
    assert result["errors"]


def test_mint_empty_address_counts_as_error(tmp_path):
    db = tmp_path / "mail.db"
    result = replenish(db, mint=lambda: {"address": ""}, target=2, batch=2)
    assert result["added"] == 0
    assert any("空地址" in e for e in result["errors"])
