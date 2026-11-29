"""linekit 侧的 overlay 消费：让注册机"自动跟上"上游改版。

`scripts/rev-watch.mjs` / `rev-scan.mjs` 会把上游 bundle 里发现的接口写到
`data/introspect/<line>-overlay.json`。这里把它转成对 `Site` 的**增量升级**：

* `key_candidates`：overlay 里像"发 Key / 建 Key"的路径并进候选列表（**只增不减**）
* `login_url`：overlay 里出现新的登录/注册页时替换

设计原则与 introspect 一致：只做加法。删减一律不动，交给人工看 drift 报告。
"""

from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterable

# 像"发 Key / 建 Key"的路径
KEY_HINTS = ("key", "keys", "token", "apikey", "api-key", "credential")
# 明显是静态资源的
STATIC_SUFFIX = (".js", ".css", ".png", ".jpg", ".svg", ".webp", ".woff", ".woff2", ".map")


def overlay_path(line: str, data_dir: str | Path = "data") -> Path:
    return Path(data_dir) / "introspect" / f"{line}-overlay.json"


def load(line: str, data_dir: str | Path = "data") -> dict[str, Any] | None:
    """读 overlay；优先用 revcache（统一实现），缺了就自己解析。"""
    try:
        import sys

        root = Path(__file__).resolve().parents[2] / "revcache"
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        from revcache import Overlay  # type: ignore import-not-found

        overlay = Overlay(data_dir, line)
        if overlay.loaded:
            return {"candidates": overlay.candidates, "selectors": overlay.selectors, "fields": overlay.fields, "at": overlay.data.get("updatedAt")}
        return None
    except Exception:  # noqa: BLE001
        pass
    try:
        path = overlay_path(line, data_dir)
        if not path.exists():
            return None
        payload = json.loads(path.read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else None
    except Exception:  # noqa: BLE001
        return None


def is_key_endpoint(path: str) -> bool:
    text = str(path or "").lower()
    if not text.startswith("/"):
        return False
    if any(text.endswith(suffix) for suffix in STATIC_SUFFIX):
        return False
    if "${" in text:
        return False
    return any(hint in text for hint in KEY_HINTS)


def guess_method(path: str) -> str:
    text = str(path or "").lower()
    # 明显是列表/读取
    if text.endswith("/keys") or text.endswith("/key") or text.endswith("/tokens"):
        return "GET"
    return "POST"


def extra_key_candidates(payload: dict[str, Any] | None, *, limit: int = 12) -> tuple[tuple[str, str], ...]:
    """从 overlay 里挑出"可能是发 Key"的路径，转成 (path, method) 候选。"""
    rows: list[tuple[str, str]] = []
    for path in (payload or {}).get("candidates") or []:
        if not isinstance(path, str) or not is_key_endpoint(path):
            continue
        rows.append((path, guess_method(path)))
        if len(rows) >= limit:
            break
    return tuple(rows)


def merge_candidates(
    base: Iterable[tuple[str, str]], extra: Iterable[tuple[str, str]]
) -> tuple[tuple[str, str], ...]:
    """overlay 的候选排在**前面**（更新的可能更准），原有保持顺序，去重。"""
    out: list[tuple[str, str]] = []
    for row in list(extra) + list(base):
        item = (str(row[0]), str(row[1]).upper())
        if item not in out:
            out.append(item)
    return tuple(out)


def apply(site: Any, *, data_dir: str | Path = "data") -> Any:
    """返回"升级后"的 Site（dataclass replace，不改原对象）。"""
    line = getattr(site, "id", "")
    if not line:
        return site
    payload = load(line, data_dir if data_dir else os.environ.get("DCPA_DATA_DIR", "data"))
    if not payload:
        return site

    extra = extra_key_candidates(payload)
    if not extra:
        return site
    base = tuple(getattr(site, "key_candidates", ()) or ())
    merged = merge_candidates(base, extra)
    if merged == base:
        return site
    try:
        return replace(site, key_candidates=merged)
    except Exception:  # noqa: BLE001
        return site


def describe(site: Any, *, data_dir: str | Path = "data") -> dict[str, Any]:
    """诊断用：这条线的 overlay 给它加了什么。"""
    payload = load(getattr(site, "id", ""), data_dir)
    extra = extra_key_candidates(payload)
    return {
        "line": getattr(site, "id", ""),
        "overlay": bool(payload),
        "updatedAt": (payload or {}).get("at"),
        "extraKeyCandidates": [f"{path} {method}" for path, method in extra],
        "totalCandidates": len(merge_candidates(tuple(getattr(site, "key_candidates", ()) or ()), extra)),
    }