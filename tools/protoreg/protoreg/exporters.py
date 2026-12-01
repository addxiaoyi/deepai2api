"""池 → 别人家的格式：new-api 渠道 / sub2api 账号 / 纯 key 行。

为什么用"模板 + JSON 声明"而不是写死代码：
这两家的字段会随版本变（`base_url` vs `baseUrl`、`key` vs `api_key`），
写死就要跟着改代码；声明成模板后，改 JSON 就行。

模板占位符：

| 占位符 | 含义 |
| --- | --- |
| `{email}` `{password}` | 账号 |
| `{apiKey}` | 该账号产出的 key |
| `{apiBase}` | 该线网关 |
| `{site}` `{label}` `{models}` `{group}` | 站点 id / 显示名 / 模型列表 / 分组 |
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PLACEHOLDER = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")


@dataclass(slots=True)
class Exporter:
    id: str
    name: str
    kind: str = "json-object"  # json-object | jsonl | lines
    template: Any = field(default_factory=dict)
    note: str = ""

    def render(self, record: dict[str, Any]) -> Any:
        def sub(value: Any) -> Any:
            if isinstance(value, str):
                return PLACEHOLDER.sub(lambda m: str(record.get(m.group(1), "")), value)
            if isinstance(value, dict):
                return {k: sub(v) for k, v in value.items()}
            if isinstance(value, list):
                return [sub(v) for v in value]
            return value

        return sub(self.template)

    def render_many(self, records: list[dict[str, Any]]) -> str:
        rendered = [self.render(row) for row in records]
        if self.kind == "jsonl":
            return "\n".join(json.dumps(row, ensure_ascii=False) for row in rendered) + ("\n" if rendered else "")
        if self.kind == "lines":
            return "\n".join(str(row) for row in rendered) + ("\n" if rendered else "")
        payload = rendered[0] if len(rendered) == 1 else rendered
        return json.dumps(payload, ensure_ascii=False, indent=2)

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "kind": self.kind, "note": self.note}


def load_exporters(directory: str | Path) -> dict[str, Exporter]:
    out: dict[str, Exporter] = {}
    base = Path(directory)
    if not base.exists():
        return out
    for path in sorted(base.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            exporter = Exporter(
                id=str(payload.get("id") or path.stem),
                name=str(payload.get("name") or path.stem),
                kind=str(payload.get("kind") or "json-object"),
                template=payload.get("template") or {},
                note=str(payload.get("note") or ""),
            )
            out[exporter.id] = exporter
        except (ValueError, OSError):
            continue
    return out


def export(exporter: Exporter, records: list[dict[str, Any]], path: str | Path | None = None) -> str | Path:
    """渲染并在给了 path 时落盘。"""
    text = exporter.render_many(records)
    if path is None:
        return text
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    try:
        target.chmod(0o600)
    except OSError:
        pass
    return target
