"""浏览器线吃 overlay 的 selectors：拿到"上游最新的 DOM 锚点"当首选。

浏览器驱动的注册机（gabai / poe / cleverai / deepai / allmodels / proxyscrape）
以前把选择器写死在代码里，上游改版就得改代码。现在：

    from revcache.selectors import chain

    EMAIL_SELECTORS = chain("gabai", ("email",), ("input[type='email']",))

overlay 里命中 `input[type='email']` 或 `[data-testid='email-input']` 之类时，
命中值会排在最前面；代码里的默认值继续作为兜底，顺序去重。
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable

from . import Overlay

__all__ = ["chain", "matches", "candidates"]


def candidates(line: str, needles: Iterable[str], *, data_dir: str | Path = "data", limit: int = 6) -> tuple[str, ...]:
    """在 overlay 的选择器里找"全部关键词都命中"的锚点（不区分大小写）。"""
    keys = [str(needle).lower() for needle in needles if str(needle).strip()]
    if not keys:
        return ()
    overlay = Overlay(data_dir, line)
    rows: list[str] = []
    for selector in overlay.selectors:
        lowered = selector.lower()
        if all(key in lowered for key in keys):
            rows.append(selector)
        if len(rows) >= limit:
            break
    return tuple(rows)


def chain(
    line: str,
    needles: Iterable[str],
    defaults: Iterable[str],
    *,
    data_dir: str | Path = "data",
    limit: int = 6,
) -> tuple[str, ...]:
    """overlay 命中值在前，默认值在后，去重。找不到就返回 defaults。"""
    out: list[str] = []
    for selector in list(candidates(line, needles, data_dir=data_dir, limit=limit)) + list(defaults):
        text = str(selector or "").strip()
        if text and text not in out:
            out.append(text)
    return tuple(out)


def matches(line: str, selector: str, *, data_dir: str | Path = "data") -> bool:
    """某个选择器是否在上游最新快照里出现过（用来判断"是不是失效了"）。"""
    overlay = Overlay(data_dir, line)
    return str(selector) in set(overlay.selectors)


def summary(line: str, *, data_dir: str | Path = "data") -> dict[str, object]:
    overlay = Overlay(data_dir, line)
    submit_like = [s for s in overlay.selectors if any(k in s.lower() for k in ("submit", "continue", "verify", "email", "password"))]
    return {
        "line": line,
        "loaded": overlay.loaded,
        "total": len(overlay.selectors),
        "useful": submit_like[:10],
        "updatedAt": overlay.data.get("updatedAt"),
    }