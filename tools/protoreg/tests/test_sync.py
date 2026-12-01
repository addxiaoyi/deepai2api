"""离线测试：本地池 ↔ new-api 对账（分类 / 掩码 / 收敛）。"""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from protoreg import sync as Y  # noqa: E402
from protoreg.store import Pool  # noqa: E402


def rec(site: str, email: str, key: str, base: str = "https://api.test/v1") -> dict:
    return {"site": site, "email": email, "apiKey": key, "apiBase": base}


def test_plan_classifies_all_four_cases():
    local = [
        rec("agnes", "a@b.c", "sk-1"),  # 两边一样
        rec("kilo", "b@b.c", "sk-old"),  # key 不同
        rec("jevai", "c@b.c", "sk-3"),  # 本地独有
    ]
    remote = [
        rec("agnes", "a@b.c", "sk-1"),
        rec("kilo", "b@b.c", "sk-new"),
        rec("gabai", "d@b.c", "sk-4"),  # 远端独有
    ]
    plan = Y.plan(local, remote)
    assert [row["email"] for row in plan.pull] == ["d@b.c"]
    assert [row["email"] for row in plan.push] == ["c@b.c"]
    assert [row["email"] for row in plan.changed] == ["b@b.c"]
    assert plan.same == 1
    assert plan.clean is False


def test_plan_changed_keeps_both_keys():
    plan = Y.plan([rec("k", "b@b.c", "local-key-1234567890")], [rec("k", "b@b.c", "remote-key-1234567890")])
    row = plan.changed[0]
    assert row["localKey"] == "local-key-1234567890"
    assert row["remoteKey"] == "remote-key-1234567890"


def test_plan_clean_when_identical():
    same = [rec("agnes", "a@b.c", "sk-1")]
    plan = Y.plan(same, same)
    assert plan.clean is True
    assert plan.same == 1


def test_plan_ignores_incomplete_rows():
    plan = Y.plan([{"site": "x", "email": ""}], [{"site": "", "email": "y@b.c"}])
    assert plan.clean is True


def test_plan_email_is_case_insensitive():
    plan = Y.plan([rec("agnes", "A@B.C", "sk-1")], [rec("agnes", "a@b.c", "sk-1")])
    assert plan.same == 1
    assert plan.clean is True


def test_as_dict_masks_keys_and_counts():
    plan = Y.plan(
        [rec("kilo", "b@b.c", "sk-old-1234567890"), rec("j", "c@b.c", "sk-3")],
        [rec("g", "d@b.c", "sk-remote-4-1234567890"), rec("kilo", "b@b.c", "sk-new-1234567890")],
    )
    payload = plan.as_dict()
    # 远端独有 g:d@b.c；本地独有 j:c@b.c；kilo:b@b.c 两边都有但 key 不同
    assert payload["toPull"] == 1 and payload["toPush"] == 1 and payload["changed"] == 1
    assert payload["pull"][0]["key"].endswith("…"), "key 要打码"
    assert "sk-old-1234567890" not in str(payload)
    assert payload["changedDetail"][0]["localKey"] == "sk-old-1…"


def test_apply_pull_writes_remote_as_truth(tmp_path):
    pool = Pool(tmp_path / "p.sqlite3")
    try:
        pool.add({"site": "kilo", "email": "b@b.c", "apiKey": "sk-old"})
        stats = Y.apply_pull(
            pool,
            [{"site": "kilo", "email": "b@b.c", "apiKey": "sk-new"}, {"site": "g", "email": "d@b.c", "apiKey": "sk-4"}],
        )
        assert stats == {"added": 1, "updated": 1}
        rows = {row["email"]: row["api_key"] for row in pool.rows()}
        assert rows["b@b.c"] == "sk-new", "远端为准（否则推上去的 key 永远拉不回来）"
        assert rows["d@b.c"] == "sk-4"
    finally:
        pool.close()
def test_channel_over_local_replaces_key():
    row = {"site": "kilo", "email": "b@b.c", "apiKey": "sk-remote", "localKey": "sk-local", "remoteKey": "sk-remote"}
    fixed = Y.channel_over_local(row)
    assert fixed["apiKey"] == "sk-local", "prefer-local 必须用本地 key，否则 PUT 会把旧 key 写回去"


def test_channel_over_local_falls_back_to_apikey():
    row = {"site": "k", "email": "e", "apiKey": "sk-x"}
    assert Y.channel_over_local(row)["apiKey"] == "sk-x"
