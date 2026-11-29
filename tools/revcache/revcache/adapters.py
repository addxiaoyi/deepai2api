"""把 overlay 里的"候选端点"接到 worker 自己的候选列表上。

worker 侧的典型写法：

    from revcache.adapters import merge_key_candidates

    KEY_CANDIDATES = merge_key_candidates(
        "jevai",
        (
            ("/api/keys", "GET"),
            ("/api/keys/create", "POST"),
        ),
    )

规则与 introspect 一致：**只做加法**，overlay 的候选排在前面（更新），
原有顺序保持，去重。删减永远不动，只体现在 drift 报告里。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Callable, Iterable

from . import Overlay

KEY_HINTS = ("key", "keys", "token", "apikey", "api-key", "credential")
STATIC_SUFFIX = (".js", ".css", ".png", ".jpg", ".svg", ".webp", ".woff", ".woff2", ".map")


def is_key_endpoint(path: str) -> bool:
    text = str(path or "").lower()
    if not text.startswith("/") or "${" in text:
        return False
    if any(text.endswith(suffix) for suffix in STATIC_SUFFIX):
        return False
    return any(hint in text for hint in KEY_HINTS)


def guess_method(path: str) -> str:
    text = str(path or "").lower()
    if text.endswith("/keys") or text.endswith("/key") or text.endswith("/tokens"):
        return "GET"
    return "POST"


def endpoints(
    line: str,
    *,
    data_dir: str | Path = "data",
    filter_fn: Callable[[str], bool] = is_key_endpoint,
    limit: int = 16,
) -> tuple[tuple[str, str], ...]:
    """从 overlay 里挑候选端点，转成 (path, METHOD)。"""
    overlay = Overlay(data_dir, line)
    rows: list[tuple[str, str]] = []
    for path in overlay.candidates:
        if not filter_fn(path):
            continue
        rows.append((path, guess_method(path)))
        if len(rows) >= limit:
            break
    return tuple(rows)


def merge_key_candidates(
    line: str,
    base: Iterable[tuple[str, str]],
    *,
    data_dir: str | Path = "data",
    filter_fn: Callable[[str], bool] = is_key_endpoint,
    limit: int = 16,
) -> tuple[tuple[str, str], ...]:
    """overlay 候选在前 + 代码里的候选在后，去重（大小写方法统一）。"""
    extra = endpoints(line, data_dir=data_dir, filter_fn=filter_fn, limit=limit)
    out: list[tuple[str, str]] = []
    for row in list(extra) + list(base):
        item = (str(row[0]), str(row[1]).upper())
        if item not in out:
            out.append(item)
    return tuple(out)


def summary(line: str, *, data_dir: str | Path = "data") -> dict[str, object]:
    overlay = Overlay(data_dir, line)
    extra = endpoints(line, data_dir=data_dir)
    return {
        "line": line,
        "loaded": overlay.loaded,
        "updatedAt": overlay.data.get("updatedAt"),
        "candidates": len(overlay.candidates),
        "keyCandidates": [f"{path} {method}" for path, method in extra],
        "stale": overlay.stale(),
    }


def looks_like_endpoint(path: str) -> bool:
    """通用端点判定（比 is_key_endpoint 宽）：以 / 开头、不是静态资源、无模板变量。"""
    text = str(path or "")
    if not text.startswith("/") or "${" in text:
        return False
    if any(text.lower().endswith(suffix) for suffix in STATIC_SUFFIX):
        return False
    return bool(re.match(r"^/[a-zA-Z0-9_\-./{}$:]+$", text))

def merge_paths(
    line: str,
    base: tuple[str, ...],
    pattern: str,
    *,
    data_dir: str | Path = "data",
    limit: int = 8,
) -> tuple[str, ...]:
    """通用路径合并：把 overlay 里正则命中 `pattern` 的候选排到 `base` 前面。

    与 `merge_key_candidates` 的区别：这里不猜 method，也不限于"发 Key"，
    适合"某个固定端点可能有多个变体"的场景（如 oauth exchange / sign-up 路径）。
    """
    import re as _re

    matcher = _re.compile(pattern) if pattern else None
    overlay = Overlay(data_dir, line)
    extra: list[str] = []
    for path in overlay.candidates:
        if not isinstance(path, str) or not path.startswith("/"):
            continue
        if "${" in path:
            continue
        if matcher is not None and not matcher.search(path):
            continue
        if path not in extra:
            extra.append(path)
        if len(extra) >= limit:
            break
    out: list[str] = []
    for path in extra + list(base):
        text = str(path or "").strip()
        if text and text not in out:
            out.append(text)
    return tuple(out)


def firebase_keys(line: str, *, data_dir: str | Path = "data", limit: int = 3) -> tuple[str, ...]:
    """overlay 里抓到的 Firebase Web API Key（`AIza` + 35）。

    这类 key 会轮换：上游一换，用 Firebase Auth 的注册机（cleverai）直接 400。
    所以把它当"候选"而不是硬编码。
    """
    overlay = Overlay(data_dir, line)
    rows = [str(key) for key in (overlay.data.get("apikeys") or []) if isinstance(key, str)]
    # overlay 顶层没存 apikeys 时，从 snapshot 侧兜底（applyActions 只写 selectors/fields）
    if not rows:
        try:
            import json as _json

            snap_path = Path(data_dir) / "introspect" / f"{line}.json"
            if snap_path.exists():
                payload = _json.loads(snap_path.read_text(encoding="utf-8"))
                rows = [str(k) for k in ((payload.get("signals") or {}).get("apikeys") or []) if isinstance(k, str)]
        except Exception:  # noqa: BLE001
            rows = []
    out: list[str] = []
    for key in rows:
        if key not in out:
            out.append(key)
        if len(out) >= limit:
            break
    return tuple(out)


def gql_ops(line: str, *, data_dir: str | Path = "data", limit: int = 200) -> dict[str, list[str]]:
    """overlay/snapshot 里的 GraphQL 契约：operation 名 + 持久化哈希。"""
    import json as _json

    def _read(path: Path) -> dict:
        try:
            if path.exists():
                payload = _json.loads(path.read_text(encoding="utf-8"))
                return payload if isinstance(payload, dict) else {}
        except Exception:  # noqa: BLE001
            pass
        return {}

    overlay = _read(Path(data_dir) / "introspect" / f"{line}-overlay.json")
    snapshot = _read(Path(data_dir) / "introspect" / f"{line}.json")
    signals = (snapshot.get("signals") or {}) if isinstance(snapshot.get("signals"), dict) else {}

    ops = [str(x) for x in (signals.get("gqlops") or overlay.get("gqlops") or []) if isinstance(x, str)]
    hashes = [str(x) for x in (signals.get("gqlhashes") or overlay.get("gqlhashes") or []) if isinstance(x, str)]
    return {"ops": ops[:limit], "hashes": hashes[:limit]}


def gql_diff(line: str, local_ops: Iterable[str], *, data_dir: str | Path = "data") -> dict[str, list[str]]:
    """本地模板里的 operation 与上游快照对比：谁消失了 / 谁是新的。"""
    upstream = set(gql_ops(line, data_dir=data_dir)["ops"])
    local = {str(op) for op in local_ops}
    if not upstream:
        return {"missingUpstream": [], "unknownLocal": []}
    return {
        "missingUpstream": sorted(local - upstream),   # 本地有、上游没了 → 模板失效
        "unknownLocal": sorted(upstream - local),      # 上游有、本地没有 → 新功能
    }
