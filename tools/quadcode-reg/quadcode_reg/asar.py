"""纯 Python 的 asar 读取/解包（不依赖 node 与 7-Zip）。

Electron 把整个前端 + 主进程代码打包进 `resources/app.asar`。要逆向它，
第一步就是把这个容器打开。格式（官方 asar 规范）：

```
offset 0   uint32  4                    # 头部长度字段本身的大小
offset 4   uint32  headerSize           # 头部（含 8 字节）总长
offset 8   uint32  headerSize - 4
offset 12  uint32  jsonSize             # 头部 JSON 的字节数
offset 16  char[]  JSON                 # 目录树 + 每个文件的 offset/size
offset 8+headerSize                    # 数据区起点（文件 offset 相对这里）
```
"""

from __future__ import annotations

import json
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator


class AsarError(RuntimeError):
    pass


@dataclass(slots=True)
class Entry:
    path: str
    offset: int
    size: int
    unpacked: bool = False


def read_header(asar: str | Path) -> tuple[dict[str, Any], int]:
    """返回 (目录树, 数据区起点)。"""
    path = Path(asar)
    if not path.is_file():
        raise AsarError(f"文件不存在：{path}")
    with path.open("rb") as handle:
        head = handle.read(16)
        if len(head) < 16:
            raise AsarError("不是 asar：文件太短")
        first, header_size, pickle_size, json_size = struct.unpack("<4I", head)
        if first != 4 or pickle_size != header_size - 4:
            raise AsarError(f"不是 asar：头字段异常 {first}/{header_size}/{pickle_size}/{json_size}")
        raw = handle.read(json_size)
    try:
        header = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise AsarError(f"头部 JSON 解析失败：{exc}") from exc
    return header, 8 + header_size


def walk(node: dict[str, Any], prefix: str = "") -> Iterator[Entry]:
    for name, meta in (node.get("files") or {}).items():
        path = f"{prefix}{name}"
        if "files" in meta:
            yield from walk(meta, path + "/")
        else:
            yield Entry(
                path=path,
                offset=int(meta.get("offset") or 0),
                size=int(meta.get("size") or 0),
                unpacked=bool(meta.get("unpacked")),
            )


def entries(asar: str | Path) -> list[Entry]:
    header, _ = read_header(asar)
    return sorted(walk(header), key=lambda row: row.path)


def read_file(asar: str | Path, entry: Entry) -> bytes:
    if entry.unpacked:
        raise AsarError(f"{entry.path} 是 unpacked，去 app.asar.unpacked 目录取")
    _, base = read_header(asar)
    with Path(asar).open("rb") as handle:
        handle.seek(base + entry.offset)
        return handle.read(entry.size)


def extract(
    asar: str | Path,
    out_dir: str | Path,
    *,
    suffixes: tuple[str, ...] = (),
    limit: int = 0,
) -> list[str]:
    """解到目录；`suffixes` 非空时只解这些后缀。返回写出的相对路径。"""
    target = Path(out_dir)
    written: list[str] = []
    base = Path(asar)
    with base.open("rb") as handle:
        header, data_base = read_header(asar)
        for entry in walk(header):
            if entry.unpacked:
                continue
            if suffixes and not entry.path.lower().endswith(tuple(s.lower() for s in suffixes)):
                continue
            destination = target / entry.path
            destination.parent.mkdir(parents=True, exist_ok=True)
            handle.seek(data_base + entry.offset)
            destination.write_bytes(handle.read(entry.size))
            written.append(entry.path)
            if limit and len(written) >= limit:
                return written
    return written


def summary(asar: str | Path, top: int = 12) -> dict[str, Any]:
    """给个概览：文件数、总大小、最大的几个文件（逆向先看这些）。"""
    rows = entries(asar)
    total = sum(row.size for row in rows)
    biggest = sorted(rows, key=lambda row: row.size, reverse=True)[:top]
    buckets: dict[str, int] = {}
    for row in rows:
        suffix = Path(row.path).suffix.lower() or "(noext)"
        buckets[suffix] = buckets.get(suffix, 0) + 1
    return {
        "files": len(rows),
        "bytes": total,
        "mb": round(total / 1024 / 1024, 1),
        "bySuffix": dict(sorted(buckets.items(), key=lambda kv: kv[1], reverse=True)[:10]),
        "biggest": [{"path": row.path, "mb": round(row.size / 1024 / 1024, 2)} for row in biggest],
    }
