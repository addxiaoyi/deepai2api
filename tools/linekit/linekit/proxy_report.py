"""代理使用结果上报。

为什么要有这个文件：
    代理池只知道「我主动测活的结果」，不知道「注册机实际用起来怎么样」。
    这两件事经常不一致：测活能通，但目标站把这条 IP 拉黑了 —— 那才是真信号。

做法：注册机每用一个代理发起请求，就把结果追加一行 JSONL 到
``data/proxy-report.jsonl``。网关（autopilot 每轮）读这个文件，把结果回写进
代理池的 ``recordResult``，坏代理自然被降级。

为什么不直接调网关 HTTP：
    注册机是独立子进程，可能跑在别的机器 / 容器里，也没有网关 token。
    追加文件是最低耦合的方式：谁写谁负责，网关只读不写。

格式（一行一条）：
    {"ts": 1764700000.0, "proxy": "http://user:pass@host:port", "ok": true, "status": 200, "line": "kilo", "error": ""}
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

_LOCK = threading.Lock()


def report_path() -> Path:
    """默认 data/proxy-report.jsonl，可用 PROXY_REPORT_FILE 覆盖。"""
    override = os.environ.get("PROXY_REPORT_FILE", "").strip()
    if override:
        return Path(override)
    root = os.environ.get("DCG_REPO_ROOT", "").strip() or os.getcwd()
    return Path(root) / "data" / "proxy-report.jsonl"


def report(
    proxy: str,
    *,
    ok: bool,
    status: int = 0,
    line: str = "",
    error: str = "",
    path: str | Path | None = None,
) -> bool:
    """追加一条结果。失败不抛 —— 上报不该把注册流程带崩。"""
    if not proxy:
        return False
    target = Path(path) if path else report_path()
    row = {
        "ts": time.time(),
        "proxy": str(proxy),
        "ok": bool(ok),
        "status": int(status or 0),
        "line": str(line or os.environ.get("LINE_ID", "")),
        "error": str(error or "")[:200],
    }
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with _LOCK:
            with target.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        return True
    except OSError:
        return False


def mask(proxy: str) -> str:
    """`http://user:pass@host:port` → `http://user:***@host:port`，给日志用。"""
    text = str(proxy or "")
    if "@" not in text:
        return text
    head, tail = text.split("@", 1)
    if "://" not in head:
        return f"***@{tail}"
    scheme, auth = head.split("://", 1)
    user = auth.split(":", 1)[0]
    return f"{scheme}://{user}:***@{tail}"
