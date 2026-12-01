"""双向对账：本地池 ↔ new-api 渠道。

运维里最常见的事故不是"推不上去"，而是**两边悄悄漂移**：

* 有人在 new-api 控制台手动加了渠道 → 本地池没有；
* 本地刚注册出来的号还没推 → 远端没有；
* 同一个渠道的 key 被换了 → 两边不一致（这时候用哪边的 key 决定还能不能通）。

`sync` 就是把这个差异算出来，并按需收敛。

对账的主键与池一致：`(site, email)`。多 key 渠道在 pull 侧已拆成 `email#n`，所以对得上。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

KEY = ("site", "email")


def _index(records: Iterable[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for row in records:
        key = (str(row.get("site") or ""), str(row.get("email") or "").lower())
        if not all(key):
            continue
        out[key] = row
    return out


@dataclass(slots=True)
class SyncPlan:
    pull: list[dict[str, Any]] = field(default_factory=list)  # 远端有、本地没有
    push: list[dict[str, Any]] = field(default_factory=list)  # 本地有、远端没有
    changed: list[dict[str, Any]] = field(default_factory=list)  # 两边都有但 key 不同
    same: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "toPull": len(self.pull),
            "toPush": len(self.push),
            "changed": len(self.changed),
            "same": self.same,
            "pull": [_brief(row) for row in self.pull],
            "push": [_brief(row) for row in self.push],
            "changedDetail": [
                {
                    "site": row["site"],
                    "email": row["email"],
                    "localKey": _mask(row.get("localKey")),
                    "remoteKey": _mask(row.get("remoteKey")),
                }
                for row in self.changed
            ],
        }

    @property
    def clean(self) -> bool:
        return not (self.pull or self.push or self.changed)


def _brief(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "site": row.get("site", ""),
        "email": row.get("email", ""),
        "apiBase": row.get("apiBase", ""),
        "key": _mask(row.get("apiKey")),
    }


def _mask(key: Any, keep: int = 8) -> str:
    text = str(key or "")
    if len(text) <= keep:
        return text
    return f"{text[:keep]}…"


def plan(local: Iterable[dict[str, Any]], remote: Iterable[dict[str, Any]]) -> SyncPlan:
    """算差异。`changed` 里同时保留两边的 key，方便决定用哪边。"""
    local_index = _index(local)
    remote_index = _index(remote)
    result = SyncPlan()

    for key, row in remote_index.items():
        if key not in local_index:
            result.pull.append(row)
            continue
        local_key = str(local_index[key].get("apiKey") or "")
        remote_key = str(row.get("apiKey") or "")
        if local_key != remote_key:
            result.changed.append({**row, "localKey": local_key, "remoteKey": remote_key})
        else:
            result.same += 1

    for key, row in local_index.items():
        if key not in remote_index:
            result.push.append(row)

    return result


def apply_pull(pool: Any, rows: Iterable[dict[str, Any]]) -> dict[str, int]:
    """把远端记录写进本地池（远端为准）。"""
    added = updated = 0
    for row in rows:
        record = {
            "site": row.get("site"),
            "email": row.get("email"),
            "apiKey": row.get("apiKey") or "",
            "apiBase": row.get("apiBase", ""),
            "models": row.get("models", ""),
            "group": row.get("group", "default"),
            "password": row.get("password", ""),
        }
        if pool.add(record):
            added += 1
        else:
            updated += 1
    return {"added": added, "updated": updated}

def channel_over_local(row: dict[str, Any]) -> dict[str, Any]:
    """`plan.changed` 的行 → 用**本地** key 的渠道对象。

    plan.changed 是"远端记录 + localKey/remoteKey"，它的 apiKey 仍是远端旧值；
    直接拿去 PUT 会把旧 key 写回去（实测踩过），所以必须显式换成 localKey。
    """
    return {**row, "apiKey": row.get("localKey") or row.get("apiKey") or ""}
