"""rev-scan 的浏览器腿（Python 侧）：把页面 HTML + chunk 源码 dump 成 JSON。

为什么用 Python：仓库里已装 `playwright`（Python 包），Node 侧没有。
rev-scan（Node）通过 `execFileSync("python", ...)` 调它，stdout 只回 JSON。

    python tools/revscan-browser/scan.py --url https://x --bundles 20 --max-bytes 400000

输出：

    {"url": "...", "status": 200, "title": "...", "html": "...", "chunks": [{"url": "...", "text": "..."}]}
"""

from __future__ import annotations

import argparse
import json
import re
import sys

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--bundles", type=int, default=20)
    parser.add_argument("--max-bytes", type=int, default=400_000)
    parser.add_argument("--filter", default="", help="chunk URL 的正则（可选）")
    parser.add_argument("--wait", type=int, default=6000)
    parser.add_argument("--headful", action="store_true")
    args = parser.parse_args(argv)

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print(json.dumps({"error": "playwright 未安装（pip install playwright）"}), flush=True)
        return 2

    pattern = re.compile(args.filter) if args.filter else None

    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(
                channel="chrome",
                headless=not args.headful,
                args=["--disable-blink-features=AutomationControlled"],
            )
        except Exception:  # noqa: BLE001
            browser = pw.chromium.launch(headless=not args.headful)
        try:
            context = browser.new_context(locale="en-US", user_agent=UA)
            page = context.new_page()
            response = page.goto(args.url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(args.wait)

            html = page.content()
            scripts = page.evaluate(
                "() => [...document.querySelectorAll('script[src]')].map(e => e.getAttribute('src')).filter(Boolean)"
            )
            resolved: list[str] = []
            for src in scripts:
                try:
                    url = src if src.startswith("http") else str(page.evaluate("u => new URL(u, location.href).href", src))
                except Exception:  # noqa: BLE001
                    continue
                if pattern and not pattern.search(url):
                    continue
                if url not in resolved:
                    resolved.append(url)
                if len(resolved) >= args.bundles:
                    break

            chunks = []
            for url in resolved:
                try:
                    got = context.request.get(url, timeout=20000)
                    text = got.text() if got.ok() else ""
                except Exception:  # noqa: BLE001
                    text = ""
                chunks.append({"url": url, "text": text[: args.max_bytes]})

            payload = {
                "url": page.url,
                "status": response.status if response else 0,
                "title": page.title(),
                "html": html[: args.max_bytes],
                "chunks": chunks,
            }
        finally:
            browser.close()

    sys.stdout.write(json.dumps(payload, ensure_ascii=False))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
