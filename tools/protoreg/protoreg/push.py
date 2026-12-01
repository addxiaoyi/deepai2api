"""把池里的账号推到 **new-api**（`POST /api/channel/`），让导出不只是文件。

## new-api 的渠道接口（按版本有两套写法）

| 形态 | 请求体 |
| --- | --- |
| 新版（`mode` 包装） | `{"mode": "single", "channel": {type, name, base_url, key, models, group, …}}` |
| 老版（one-api 血统） | 直接就是渠道对象 `{type, name, …}` |

两种我都见过，所以推送器**先发新版，400/422 再退回老版**，并把实际生效的写法记下来。

鉴权：`Authorization: Bearer <admin access_token>`；部分版本还要 `New-Api-User: <用户 id>`，
所以 `--user-id` 给了就带上。

去重：`GET /api/channel/?p=1&page_size=100` 拉现有渠道，按 `name` 匹配；
`--skip-existing` 时同名跳过，避免重复建渠道把额度算乱。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

import httpx

UA = "protoreg/0.1 (+new-api pusher)"


class PushError(RuntimeError):
    def __init__(self, message: str, *, kind: str = "push_error", detail: Any = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.detail = detail


@dataclass(slots=True)
class PushResult:
    label: str = ""
    action: str = "failed"  # created | exists | failed
    status: int = 0
    error: str = ""
    channel_id: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "action": self.action,
            "status": self.status,
            "channelId": self.channel_id,
            "error": self.error[:200],
        }


@dataclass(slots=True)
class NewApiPusher:
    base: str
    token: str
    user_id: str = ""
    timeout: float = 30.0
    transport: Any = None
    mode: str = ""  # 记住第一次成功的写法：wrapped | raw
    log: Any = None

    def __post_init__(self) -> None:
        self.base = (self.base or "").rstrip("/")
        if not self.base.startswith("http"):
            raise PushError(f"new-api 地址不合法：{self.base}", kind="push_bad_url")

    # ---------------------------------------------------------------- 基础

    def _client(self) -> httpx.Client:
        kwargs: dict[str, Any] = {"timeout": self.timeout, "trust_env": False, "follow_redirects": True}
        if self.transport is not None:
            kwargs["transport"] = self.transport
        client = httpx.Client(**kwargs)
        headers = {"Authorization": f"Bearer {self.token}", "Accept": "application/json", "User-Agent": UA}
        if self.user_id:
            headers["New-Api-User"] = str(self.user_id)
        client.headers.update(headers)
        return client

    def _say(self, message: str) -> None:
        if callable(self.log):
            self.log(message)

    # ---------------------------------------------------------------- 读

    def list_channels(self, *, page_size: int = 100) -> list[dict[str, Any]]:
        with self._client() as client:
            try:
                response = client.get(f"{self.base}/api/channel/", params={"p": 1, "page_size": page_size})
            except httpx.HTTPError as exc:
                raise PushError(f"拉渠道列表失败：{exc}", kind="push_transport") from exc
        if response.status_code in (401, 403):
            raise PushError(
                f"鉴权失败（HTTP {response.status_code}）：检查 --token / --user-id",
                kind="push_auth_failed",
                detail=(response.text or "")[:200],
            )
        if response.status_code >= 400:
            raise PushError(
                f"拉渠道列表失败（HTTP {response.status_code}）",
                kind="push_list_failed",
                detail=(response.text or "")[:200],
            )
        try:
            payload = response.json() if response.content else {}
        except ValueError:
            return []
        rows = payload.get("data") if isinstance(payload, dict) else payload
        if isinstance(rows, dict):
            rows = rows.get("items") or rows.get("records") or []
        return [row for row in (rows or []) if isinstance(row, dict)]

    # ---------------------------------------------------------------- 写

    def _attempt(self, client: httpx.Client, channel: dict[str, Any], mode: str) -> httpx.Response:
        body: dict[str, Any] = {"mode": "single", "channel": channel} if mode == "wrapped" else channel
        return client.post(f"{self.base}/api/channel/", json=body)

    def create_channel(self, channel: dict[str, Any]) -> PushResult:
        result = PushResult(label=str(channel.get("name") or ""))
        with self._client() as client:
            try:
                response = self._attempt(client, channel, self.mode or "wrapped")
                if response.status_code in (400, 404, 405, 422) and not self.mode:
                    # 退回老写法再试一次
                    self._say("新版写法被拒，退回裸渠道对象重试")
                    response = self._attempt(client, channel, "raw")
                    self.mode = "raw"
                elif response.status_code < 400 and not self.mode:
                    self.mode = "wrapped"
            except httpx.HTTPError as exc:
                result.action = "failed"
                result.error = f"transport: {exc}"
                return result

        result.status = response.status_code
        if response.status_code in (401, 403):
            result.error = "鉴权失败：检查 --token / --user-id"
            return result
        if response.status_code in (409,) or "exist" in (response.text or "").lower():
            result.action = "exists"
            return result
        if response.status_code >= 400:
            result.error = (response.text or "")[:200]
            return result

        result.action = "created"
        try:
            payload = response.json() if response.content else {}
            data = payload.get("data") if isinstance(payload, dict) else None
            if isinstance(data, dict):
                result.channel_id = int(data.get("id") or 0)
            elif isinstance(data, int):
                result.channel_id = data
        except (ValueError, TypeError):
            pass
        return result

    def update_channel(self, channel_id: int, channel: dict[str, Any]) -> PushResult:
        """改已存在的渠道（换 key 必须走这里，POST 只会得到 409）。"""
        result = PushResult(label=str(channel.get("name") or ""), channel_id=int(channel_id))
        body = dict(channel, id=int(channel_id))
        with self._client() as client:
            try:
                response = client.put(f"{self.base}/api/channel/", json=body)
            except httpx.HTTPError as exc:
                result.action = "failed"
                result.error = f"transport: {exc}"
                return result
        result.status = response.status_code
        if response.status_code in (401, 403):
            result.error = "鉴权失败：检查 --token / --user-id"
            return result
        if response.status_code >= 400:
            result.error = (response.text or "")[:200]
            return result
        result.action = "updated"
        return result

    # ---------------------------------------------------------------- 批量

    def push_many(
        self,
        channels: Iterable[dict[str, Any]],
        *,
        skip_existing: bool = False,
        dry_run: bool = False,
    ) -> list[PushResult]:
        rows = list(channels)
        existing: set[str] = set()
        if skip_existing and rows and not dry_run:
            existing = {str(row.get("name") or "") for row in self.list_channels()}

        results: list[PushResult] = []
        for channel in rows:
            name = str(channel.get("name") or "")
            if dry_run:
                results.append(PushResult(label=name, action="dry-run", status=0))
                continue
            if skip_existing and name in existing:
                results.append(PushResult(label=name, action="exists", status=0))
                continue
            results.append(self.create_channel(channel))
        return results


def channel_from_record(record: dict[str, Any], *, type_id: int = 1, group: str = "", priority: int = 0, weight: int = 1) -> dict[str, Any]:
    """池记录 → new-api 渠道对象（与 exporters/new-api.json 保持同一套字段）。"""
    return {
        "type": type_id,
        "name": str(record.get("label") or f"{record.get('site', '')}:{record.get('email', '')}"),
        "base_url": str(record.get("apiBase") or ""),
        "key": str(record.get("apiKey") or ""),
        "models": str(record.get("models") or ""),
        "group": group or str(record.get("group") or "default"),
        "priority": priority,
        "weight": weight,
    }
