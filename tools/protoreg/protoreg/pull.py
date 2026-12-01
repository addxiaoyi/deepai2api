"""从 new-api 反向拉取渠道 → 本地池（接管已有部署用）。

推送解决了"我造号 → 进 new-api"，但真实运维里更常见的是反向：
**已经有部署在跑，想把现有渠道收进本地池做统一管理/备份/迁移**。

渠道 → 池记录的映射：

| new-api 渠道字段 | 池记录 |
| --- | --- |
| `key`（可能多行，一个渠道多 key） | `apiKey`（多 key 拆成多条） |
| `base_url` | `apiBase` |
| `models` | `models` |
| `name` | `label`；再拆 `site:email` 还原 `site`/`email` |
| `group` | `group` |
| `type` | `type`（默认只收 1 = OpenAI 兼容） |

注意 `key` 字段：new-api 支持一个渠道挂多把 key（换行分隔），所以**一个渠道可能产出多条记录**。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

import httpx

from .push import NewApiPusher, PushError


@dataclass(slots=True)
class PulledChannel:
    channel_id: int
    name: str
    base_url: str
    group: str
    type_id: int
    keys: list[str]

    def as_dict(self) -> dict[str, Any]:
        return {
            "channelId": self.channel_id,
            "name": self.name,
            "baseUrl": self.base_url,
            "group": self.group,
            "type": self.type_id,
            "keys": len(self.keys),
        }


def _split_keys(raw: Any) -> list[str]:
    """new-api 的 key 可以是单值，也可以是换行/逗号分隔的多把。"""
    text = str(raw or "")
    parts: list[str] = []
    for chunk in text.replace(",", "\n").splitlines():
        value = chunk.strip()
        if value and value not in parts:
            parts.append(value)
    return parts


def normalize_channel(row: dict[str, Any], *, default_site: str = "newapi") -> list[dict[str, Any]]:
    """一个渠道 → 若干条池记录（多 key 拆多条）。"""
    name = str(row.get("name") or "")
    site, email = default_site, name
    if ":" in name:
        head, _, tail = name.partition(":")
        if head and tail:
            site, email = head, tail
    if not email:
        email = f"channel-{row.get('id') or 'x'}"
    records: list[dict[str, Any]] = []
    for index, key in enumerate(_split_keys(row.get("key"))):
        # 池的唯一键是 (site, email)：一个渠道挂多把 key 时必须区分，
        # 否则第二把会把第一把覆盖掉（实测踩到过）
        alias = email if index == 0 else f"{email}#{index + 1}"
        records.append(
            {
                "site": site,
                "email": alias,
                "apiKey": key,
                "apiBase": str(row.get("base_url") or row.get("baseUrl") or ""),
                "models": str(row.get("models") or ""),
                "group": str(row.get("group") or "default"),
                "label": name or f"{site}:{email}",
            }
        )
    return records


class NewApiPuller:
    """复用 NewApiPusher 的连接与鉴权，只补分页与映射。"""

    def __init__(self, pusher: NewApiPusher) -> None:
        self.pusher = pusher

    def channels(self, *, page_size: int = 100, max_pages: int = 20, type_id: int | None = 1) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        with self.pusher._client() as client:  # noqa: SLF001 复用同一套鉴权头
            for page in range(1, max_pages + 1):
                try:
                    response = client.get(
                        f"{self.pusher.base}/api/channel/",
                        params={"p": page, "page_size": page_size},
                    )
                except httpx.HTTPError as exc:
                    raise PushError(f"拉渠道失败：{exc}", kind="push_transport") from exc
                if response.status_code in (401, 403):
                    raise PushError(
                        f"鉴权失败（HTTP {response.status_code}）：检查 --token / --user-id",
                        kind="push_auth_failed",
                        detail=(response.text or "")[:200],
                    )
                if response.status_code >= 400:
                    raise PushError(
                        f"拉渠道失败（HTTP {response.status_code}）",
                        kind="push_list_failed",
                        detail=(response.text or "")[:200],
                    )
                try:
                    payload = response.json() if response.content else {}
                except ValueError:
                    break
                batch = payload.get("data") if isinstance(payload, dict) else payload
                if isinstance(batch, dict):
                    batch = batch.get("items") or batch.get("records") or []
                batch = [row for row in (batch or []) if isinstance(row, dict)]
                if not batch:
                    break
                rows.extend(batch)
                if len(batch) < page_size:
                    break
        if type_id is not None:
            rows = [row for row in rows if int(row.get("type") or 0) == int(type_id)]
        return rows

    def records(self, *, type_id: int | None = 1, site_filter: str = "") -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for row in self.channels(type_id=type_id):
            for record in normalize_channel(row):
                if site_filter and record["site"] != site_filter:
                    continue
                out.append(record)
        return out


def pull_into(pool: Any, records: Iterable[dict[str, Any]]) -> dict[str, int]:
    """写进池：新增/更新分别计数。"""
    added = updated = skipped = 0
    for record in records:
        if not record.get("apiKey"):
            skipped += 1
            continue
        if pool.add(record):
            added += 1
        else:
            updated += 1
    return {"added": added, "updated": updated, "skipped": skipped}
