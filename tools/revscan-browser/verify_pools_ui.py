"""登录 Open WebUI，打开 /admin/pools，确认分组侧边栏真的渲染出来。

用 API 拿 token → 注入 localStorage → 直接进管理员页，避免依赖登录表单的 DOM 细节。
"""

from __future__ import annotations

import json
import urllib.request

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:3000"
EMAIL = "admin@dcg.local"
PASSWORD = "DcgAdmin123!"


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
    print("token 长度:", len(token))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True, args=["--disable-blink-features=AutomationControlled"])
        try:
            ctx = browser.new_context(viewport={"width": 1440, "height": 950}, locale="en-US")
            ctx.add_init_script(f"localStorage.setItem('token', {json.dumps(token)});")
            page = ctx.new_page()

            page.goto(f"{BASE}/admin/pools", wait_until="domcontentloaded", timeout=90000)
            page.wait_for_timeout(12000)

            report: dict = {"url": page.url}
            report["tabs"] = page.locator("[data-testid='pool-kind-tabs']").count()
            report["rail"] = page.locator("[data-testid='pool-group-rail']").count()
            groups = page.locator("[data-group]")
            report["groupCount"] = groups.count()
            report["groups"] = []
            for index in range(min(groups.count(), 10)):
                node = groups.nth(index)
                try:
                    text = (node.inner_text(timeout=2500) or "").strip().replace("\n", " | ")
                except Exception:  # noqa: BLE001
                    text = ""
                report["groups"].append({"id": node.get_attribute("data-group"), "text": text[:140]})
            tabs = page.locator("[data-testid='pool-kind-tabs'] button")
            report["tabLabels"] = []
            for index in range(min(tabs.count(), 8)):
                try:
                    report["tabLabels"].append((tabs.nth(index).inner_text(timeout=1500) or "").strip())
                except Exception:  # noqa: BLE001
                    report["tabLabels"].append("?")
            print(json.dumps(report, ensure_ascii=False, indent=2))

            page.screenshot(path="out/webui-pools.png", full_page=True)
            print("截图: out/webui-pools.png")
        finally:
            browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
