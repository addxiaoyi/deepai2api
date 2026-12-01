"""逆向扫描：在一堆 JS/JSON 里找"服务端契约"。

解包 asar 之后，人肉翻几万个文件不现实。这个扫描器只回答四个问题：

1. **后端在哪** —— 所有 `https://…` 主机，按出现次数排序；
2. **有哪些接口** —— 路径片段（`/api/...`、`/engine/v1/...`、`/v1/...`）；
3. **怎么鉴权** —— `Authorization` / `Bearer` / `api_key` / `token` 的上下文；
4. **本机口是什么** —— `127.0.0.1:<port>` 与路由（`/ping`、`/instances`、`/sse`）。

输出既能人读（表格），也能 `--json` 喂给后续脚本。
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

TEXT_SUFFIXES = {".js", ".mjs", ".cjs", ".ts", ".json", ".html", ".map", ".txt", ".yml", ".yaml", ".md"}

HOST = re.compile(r"https?://([a-z0-9][a-z0-9.\-]{2,60}\.[a-z]{2,12})(?::(\d+))?", re.I)
PATH = re.compile(
    r"(?<![\w.])"
    r"(/(?:api|engine|v1|auth|oauth|session|token|user|account|keys?|models?|chat|projects?|instances|ping|sse|ws|mcp)"
    r"[a-zA-Z0-9_\-/{}$.:]*)"
)
LOOPBACK = re.compile(r"(?:https?|wss?)://(127\.0\.0\.1|localhost)(?::(\d{2,5}))?([^\s\"'`]*)", re.I)
AUTH = re.compile(r"(?:authorization|bearer|x-api-key|api[_-]?key|access[_-]?token|refresh[_-]?token)[^\n]{0,80}", re.I)
SECRET = re.compile(r"(?:sk-[A-Za-z0-9]{16,}|eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}|pk_(?:live|test)_[A-Za-z0-9]{10,}|AIza[0-9A-Za-z_\-]{30,})")
PORT = re.compile(r"\b(4[0-9]{4}|5[0-9]{4}|8[0-9]{3}|3[0-9]{3})\b")


@dataclass(slots=True)
class ScanResult:
    files: int = 0
    bytes: int = 0
    hosts: Counter = field(default_factory=Counter)
    paths: Counter = field(default_factory=Counter)
    loopback: Counter = field(default_factory=Counter)
    auth: Counter = field(default_factory=Counter)
    secrets: Counter = field(default_factory=Counter)
    samples: dict[str, list[str]] = field(default_factory=dict)

    def as_dict(self, top: int = 25) -> dict[str, Any]:
        return {
            "files": self.files,
            "mb": round(self.bytes / 1024 / 1024, 1),
            "hosts": self.hosts.most_common(top),
            "paths": self.paths.most_common(top),
            "loopback": self.loopback.most_common(top),
            "auth": self.auth.most_common(top),
            "secrets": [(value[:24] + "…", count) for value, count in self.secrets.most_common(top)],
            "samples": {key: rows[:5] for key, rows in self.samples.items()},
        }


def _iter_files(root: Path) -> Iterable[Path]:
    for path in root.rglob("*"):
        if path.is_file() and path.suffix.lower() in TEXT_SUFFIXES:
            yield path


def scan(root: str | Path, *, max_bytes: int = 6_000_000) -> ScanResult:
    base = Path(root)
    result = ScanResult()
    for path in _iter_files(base):
        try:
            size = path.stat().st_size
            if size > max_bytes:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        result.files += 1
        result.bytes += size

        for match in HOST.finditer(text):
            host = match.group(1).lower()
            if host.endswith((".map", ".css")):
                continue
            result.hosts[host] += 1
        for match in PATH.finditer(text):
            result.paths[match.group(1)[:70]] += 1
        for match in LOOPBACK.finditer(text):
            port = match.group(2) or "?"
            result.loopback[f"{match.group(1)}:{port}{match.group(3)[:24]}"] += 1
        for match in AUTH.finditer(text):
            snippet = re.sub(r"\s+", " ", match.group(0)).strip()
            result.auth[snippet[:90]] += 1
        for match in SECRET.finditer(text):
            result.secrets[match.group(0)] += 1

        # 记几个上下文样本，方便回看
        for label, pattern in (("loopback", LOOPBACK), ("auth", AUTH)):
            hit = pattern.search(text)
            if hit:
                start = max(0, hit.start() - 60)
                result.samples.setdefault(label, []).append(f"{path.relative_to(base)}: …{re.sub(chr(10), ' ', text[start:hit.end() + 60])}…")
    return result


def render(result: ScanResult, *, top: int = 20) -> str:
    data = result.as_dict(top)
    lines = [f"扫描：{data['files']} 个文件 / {data['mb']} MB", ""]
    for title, key in (("后端主机", "hosts"), ("接口路径", "paths"), ("本机口", "loopback"), ("鉴权", "auth")):
        lines.append(f"── {title} ──")
        rows = data[key]
        if not rows:
            lines.append("  （无）")
        for value, count in rows[:top]:
            lines.append(f"  {count:>5}  {value}")
        lines.append("")
    if data["secrets"]:
        lines.append("── 疑似密钥（已截断）──")
        for value, count in data["secrets"][:10]:
            lines.append(f"  {count:>5}  {value}")
        lines.append("")
    return "\n".join(lines)


def write_report(result: ScanResult, path: str | Path) -> str:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(result.as_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    return str(target)
