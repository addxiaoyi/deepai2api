"""revcache —— worker 侧读"自动逆向"产出的 overlay。

`scripts/rev-watch.mjs` 定时抓上游 bundle，把结果写到：

```
<dataDir>/introspect/<line>-snapshot.json   完整信号
<dataDir>/introspect/<line>-overlay.json    可被 worker 消费的"最新已知值"
<dataDir>/introspect/<line>-drift.json      漂移报告
```

overlay 结构（`dcg.introspect-overlay@1`）：

```json
{
  "line": "aws",
  "candidates": ["/signup-confirm/create", "/signup"],
  "selectors": ["[data-testid='collect-email-submit-button']", "#emailAddress"],
  "fields": ["emailAddress", "accountName", "metadata1", "captchaStatusToken"],
  "missing": { "selectors": [], "fields": [] },
  "updatedAt": "2026-11-28T…"
}
```

worker 用本模块取值：**overlay 有就用 overlay，没有就退回代码里的默认值**。
这样上游改版时，`rev-watch` 一跑，worker 下次启动就自动用新值，不用改代码。
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Iterable

__all__ = ["Overlay", "load_overlay", "resolve_selector", "resolve_endpoint"]


def _overlay_path(data_dir: str | Path, line: str) -> Path:
    return Path(data_dir) / "introspect" / f"{line}-overlay.json"


class Overlay:
    """某条线的 overlay 视图。缺文件/坏 JSON 时退化成"全部用默认值"。"""

    def __init__(self, data_dir: str | Path = "data", line: str = "") -> None:
        self.line = line
        self.path = _overlay_path(data_dir, line)
        self.data: dict[str, Any] = {}
        self.loaded = False
        self.error = ""
        try:
            if self.path.exists():
                self.data = json.loads(self.path.read_text(encoding="utf-8")) or {}
                self.loaded = isinstance(self.data, dict)
        except Exception as exc:  # noqa: BLE001
            self.error = str(exc)[:160]
            self.data = {}
            self.loaded = False

    # ---------------------------------------------------------------- 基本

    @property
    def candidates(self) -> list[str]:
        rows = self.data.get("candidates") or []
        return [row for row in rows if isinstance(row, str)]

    @property
    def selectors(self) -> list[str]:
        rows = self.data.get("selectors") or []
        return [row for row in rows if isinstance(row, str)]

    @property
    def fields(self) -> list[str]:
        rows = self.data.get("fields") or []
        return [row for row in rows if isinstance(row, str)]

    @property
    def missing_selectors(self) -> list[str]:
        return list((self.data.get("missing") or {}).get("selectors") or [])

    @property
    def missing_fields(self) -> list[str]:
        return list((self.data.get("missing") or {}).get("fields") or [])

    def age_seconds(self) -> float | None:
        stamp = self.data.get("updatedAt")
        if not stamp:
            return None
        try:
            cleaned = stamp.replace("Z", "+00:00")
            parsed = time.mktime(time.strptime(cleaned[:19], "%Y-%m-%dT%H:%M:%S"))
            return max(0.0, time.time() - parsed)
        except Exception:  # noqa: BLE001
            return None

    def stale(self, max_age_seconds: float = 7 * 86400) -> bool:
        age = self.age_seconds()
        return age is None or age > max_age_seconds

    # ---------------------------------------------------------------- 取值

    def selector(self, *needles: str, default: str = "") -> str:
        """在 overlay 的选择器里找"最匹配若干关键词"的一个。

        例如 `selector("email", "submit")` → `[data-testid='collect-email-submit-button']`。
        找不到就返回 `default`（代码里的硬编码兜底）。
        """
        if not needles:
            return default
        for candidate in self.selectors:
            lowered = candidate.lower()
            if all(needle.lower() in lowered for needle in needles):
                return candidate
        return default

    def selector_chain(self, key: str, defaults: Iterable[str] = ()) -> tuple[str, ...]:
        """返回去重后的选择器链：overlay 命中的放最前，然后接默认值。"""
        chain: list[str] = []
        found = self.selector(*str(key).split(), default="") if key else ""
        if found:
            chain.append(found)
        for item in defaults:
            if item and item not in chain:
                chain.append(item)
        return tuple(chain)

    def has_field(self, name: str) -> bool:
        return name in self.fields

    def field_missing(self, name: str) -> bool:
        """上游是不是把这个字段去掉了（意味着协议要改）。"""
        return name in self.missing_fields

    def endpoint(self, *needles: str, default: str = "") -> str:
        """在候选端点里找匹配的路径。"""
        for candidate in self.candidates:
            lowered = candidate.lower()
            if all(needle.lower() in lowered for needle in needles):
                return candidate
        return default

    def endpoints(self) -> list[str]:
        return list(self.candidates)

    def as_dict(self) -> dict[str, Any]:
        return {
            "line": self.line,
            "path": str(self.path),
            "loaded": self.loaded,
            "updatedAt": self.data.get("updatedAt"),
            "stale": self.stale(),
            "candidates": len(self.candidates),
            "selectors": len(self.selectors),
            "fields": len(self.fields),
            "missingSelectors": len(self.missing_selectors),
            "missingFields": len(self.missing_fields),
            "error": self.error,
        }


def load_overlay(data_dir: str | Path = "data", line: str = "") -> Overlay:
    return Overlay(data_dir, line)


def resolve_selector(
    data_dir: str | Path,
    line: str,
    *needles: str,
    default: str = "",
) -> str:
    return Overlay(data_dir, line).selector(*needles, default=default)


def resolve_endpoint(
    data_dir: str | Path,
    line: str,
    *needles: str,
    default: str = "",
) -> str:
    return Overlay(data_dir, line).endpoint(*needles, default=default)


def guess_selector_keys(selector: str) -> list[str]:
    """从 `[data-testid='x']` / `#id` 里拆出可用于匹配的关键词（调试用）。"""
    text = str(selector or "")
    tokens: list[str] = []
    match = re.search(r"data-testid=['\"]?([a-zA-Z0-9_\-]+)", text)
    if match:
        tokens.extend(part for part in match.group(1).split("-") if part)
    elif text.startswith("#"):
        tokens.append(text[1:])
    return tokens
