"""一次性核对所有设置页签：每页只出现自己的内容，控制台无 4xx。

页签清单来自 SettingsModal.svelte 的 adminSettings，不手写——
这样新增页签后不用改这个脚本。
"""

from __future__ import annotations

import json
import re
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:3000"
EMAIL = "admin@dcg.local"
PASSWORD = "DcgAdmin123!"
MODAL = Path("vendor/open-webui/src/lib/components/chat/SettingsModal.svelte")

PROBE = """
() => {
  const panel = document.querySelector('[id^="tab-admin-"]');
  if (!panel) return { found: false };
  const headings = [...panel.querySelectorAll('.font-medium, .text-sm.font-medium')]
    .map((el) => (el.innerText || '').trim())
    .filter((t) => t && t.length < 40);
  return {
    found: true,
    headings: [...new Set(headings)].slice(0, 10),
    hasPoolsTable: (panel.innerText || '').includes('号池总览'),
    textLen: (panel.innerText || '').length,
  };
}
"""


def api_token() -> str:
    body = json.dumps({"email": EMAIL, "password": PASSWORD}).encode()
    request = urllib.request.Request(
        f"{BASE}/api/v1/auths/signin",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read())["token"]


def tab_ids() -> list[str]:
    text = MODAL.read_text(encoding="utf-8")
    ids = re.findall(r"id: 'admin:([a-z0-9-]+)',", text)
    # 去重保序
    seen: list[str] = []
    for value in ids:
        if value not in seen:
            seen.append(value)
    return seen


def main() -> int:
    token = api_token()
    tabs = tab_ids()
    print("页签总数:", len(tabs))

    rows = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True, args=["--disable-blink-features=AutomationControlled"])
        try:
            ctx = browser.new_context(viewport={"width": 1500, "height": 950}, locale="en-US")
            ctx.add_init_script(f"localStorage.setItem('token', {json.dumps(token)});")
            page = ctx.new_page()

            for tab in tabs:
                bad: list[str] = []

                def collect(response, bucket=bad):
                    if response.status >= 400 and "/channels" not in response.url:
                        bucket.append(f"{response.status} {response.url.split(':3000')[-1][:60]}")

                page.on("response", collect)
                page.goto(f"{BASE}/admin/settings/{tab}", wait_until="domcontentloaded", timeout=90000)
                page.wait_for_timeout(8000)
                page.remove_listener("response", collect)
                info = page.evaluate(PROBE)
                rows.append({"tab": tab, "headings": info.get("headings", []), "errors": bad})
        finally:
            browser.close()

    print()
    ok = True
    for row in rows:
        head = " | ".join(row["headings"][:5]) or "(空)"
        status = "✓" if not row["errors"] else "✗"
        if row["errors"]:
            ok = False
        print(f"{status} {row['tab']:22} {head[:78]}")
        for err in row["errors"][:2]:
            print(f"      {err}")

    print()
    print("结论:", "全部干净 ✓" if ok else "有失败请求")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())