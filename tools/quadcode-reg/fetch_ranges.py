"""分块并发下载：服务端每条连接只给约 10MB 就断时用这个。

    python fetch_ranges.py <url> <out> [--total N] [--chunk 10485760] [--threads 16]

做法：先 HEAD/GET Range 探总长，然后把文件切成 chunk，多线程各自请求
`Range: start-end` 并 seek 写入同一文件；单块失败自动重试。
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
import time
import urllib.request
from pathlib import Path

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"


def probe_total(url: str, timeout: float = 30.0) -> int:
    request = urllib.request.Request(url, headers={"User-Agent": UA, "Range": "bytes=0-0"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        content_range = response.headers.get("Content-Range") or ""
        if "/" in content_range:
            return int(content_range.rsplit("/", 1)[1])
        length = response.headers.get("Content-Length")
        if length:
            return int(length)
    raise SystemExit("拿不到文件长度")


def fetch_chunk(url: str, start: int, end: int, path: Path, retries: int = 6) -> int:
    want = end - start + 1
    for attempt in range(retries):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": UA, "Range": f"bytes={start}-{end}"})
            with urllib.request.urlopen(request, timeout=90) as response:
                data = response.read()
            if len(data) < want:
                # 服务端提前断流：把拿到的写进去，交给调用方重试剩余
                with path.open("r+b") as handle:
                    handle.seek(start)
                    handle.write(data)
                return len(data)
            with path.open("r+b") as handle:
                handle.seek(start)
                handle.write(data)
            return len(data)
        except Exception:  # noqa: BLE001
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"块 {start}-{end} 失败")


def download(url: str, out: Path, total: int, chunk: int, threads: int) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("wb") as handle:
        handle.truncate(total)
    done = 0
    lock = threading.Lock()
    cursor = 0
    cursor_lock = threading.Lock()

    def worker() -> None:
        nonlocal done, cursor
        while True:
            with cursor_lock:
                start = cursor
                if start >= total:
                    return
                cursor += chunk
            end = min(total - 1, start + chunk - 1)
            got = fetch_chunk(url, start, end, out)
            with lock:
                done += got
                pct = done * 100 / total
                if int(pct) != int((done - got) * 100 / total):
                    print(f"  {pct:5.1f}%  {done/1024/1024:7.1f} MB / {total/1024/1024:.1f} MB", flush=True)

    started = time.time()
    workers = [threading.Thread(target=worker, daemon=True) for _ in range(threads)]
    for thread in workers:
        thread.start()
    for thread in workers:
        thread.join()
    size = out.stat().st_size
    if done < total:
        print(f"未完成：拿到 {done/1024/1024:.1f} / {total/1024/1024:.1f} MB，用时 {time.time()-started:.0f}s")
        raise SystemExit(2)
    print(f"完成：{done/1024/1024:.1f} MB，用时 {time.time()-started:.0f}s")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("url")
    parser.add_argument("out")
    parser.add_argument("--total", type=int, default=0)
    parser.add_argument("--chunk", type=int, default=10_000_000)
    parser.add_argument("--threads", type=int, default=16)
    args = parser.parse_args()

    total = args.total or probe_total(args.url)
    print(f"总长 {total/1024/1024:.1f} MB，块 {args.chunk/1e6:.1f} MB，线程 {args.threads}")
    download(args.url, Path(args.out), total, args.chunk, args.threads)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())