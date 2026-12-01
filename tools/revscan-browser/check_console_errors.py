"""抓设置页的控制台/网络错误，确认 404 清理干净。

判据：打开四个池页签，收集所有失败的 XHR（状态 >= 400），
只有预期内的失败（比如 /api/v1/channels/ 对自己是 403）才算通过。
"""

from __future__ import annotations

import json
import urllib.request

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:3000"
EMAIL = "admin@dcg.local"
PASSWORD = "DcgAdmin123!"

TABS = ["registrars", "relays", "gpu-pools", "session-pools", "deepai"]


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


def main() -> int:
    token = api_token()
    failures: dict[str, list[dict]] = {}

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True, args=["--disable-blink-features=AutomationControlled"])
        try:
            ctx = browser.new_context(viewport={"width": 1400, "height": 900}, locale="en-US")
            ctx.add_init_script(f"localStorage.setItem('token', {json.dumps(token)});")
            page = ctx.new_page()

            for tab in TABS:
                bad: list[dict] = []

                def on_response(response, bucket=bad):
                    if response.status >= 400:
                        bucket.append({"status": response.status, "url": response.url.split(":3000")[-1][:110]})

                page.on("response", on_response)
                page.goto(f"{BASE}/admin/settings/{tab}", wait_until="domcontentloaded", timeout=90000)
                page.wait_for_timeout(9000)
                page.remove_listener("response", on_response)
                failures[tab] = bad

            # 同时确认 deepai 可滚动
            page.goto(f"{BASE}/admin/settings/deepai", wait_until="domcontentloaded", timeout=90000)
            page.wait_for_timeout(9000)
            scroll = page.evaluate(
                """() => {
                    const panel = document.querySelector('[id^="tab-admin-deepai"]');
                    const child = panel ? panel.firstElementChild : null;
                    return {
                      childHeight: child ? child.clientHeight : 0,
                      childScroll: child ? child.scrollHeight : 0,
                      scrollable: child ? child.scrollHeight > child.clientHeight + 4 : false,
                    };
                }"""
            )
        finally:
            browser.close()

    total = 0
    for tab, rows in failures.items():
        # /api/v1/channels/ 是 Open WebUI 自己对普通用户的限制，不算我们的问题
        real = [r for r in rows if "/channels" not in r["url"]]
        total += len(real)
        print(f"{tab:14} 失败 {len(real)} 个" + ("" if not real else ":"))
        for row in real[:8]:
            print(f"    {row['status']}  {row['url']}")
    print()
    print("deepai 滚动:", json.dumps(scroll, ensure_ascii=False))
    print("结论:", "干净 ✓" if total == 0 else f"仍有 {total} 个失败")
    return 0 if total == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
