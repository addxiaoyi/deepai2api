"""抓注册表单的真实提交（URL + 载荷 + 响应），确认注册端点。"""

from __future__ import annotations

import json
import re

from playwright.sync_api import sync_playwright

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

CAPTURED: list[dict] = []


def main() -> int:
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True, args=["--disable-blink-features=AutomationControlled"])
        try:
            ctx = browser.new_context(locale="en-US", user_agent=UA)
            page = ctx.new_page()

            def on_request(request):
                if request.method in ("POST", "PUT") and any(
                    key in request.url for key in ("register", "signup", "sign-up", "user", "auth", "account", "engine")
                ):
                    try:
                        body = request.post_data
                    except Exception:  # noqa: BLE001
                        body = None
                    CAPTURED.append({"kind": "request", "method": request.method, "url": request.url, "body": (body or "")[:600]})

            def on_response(response):
                if response.request.method in ("POST", "PUT"):
                    try:
                        text = response.text()[:300]
                    except Exception:  # noqa: BLE001
                        text = ""
                    CAPTURED.append({"kind": "response", "status": response.status, "url": response.url, "body": text})

            page.on("request", on_request)
            page.on("response", on_response)

            page.goto("https://quadcode.ai/", wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(4000)
            page.get_by_role("button", name=re.compile("start for free", re.I)).first.click(timeout=10000)
            page.wait_for_timeout(4000)

            page.fill("input[autocomplete='given-name']", "Probe")
            page.fill("input[autocomplete='family-name']", "User")
            page.fill("input[type='email'][autocomplete='email']", "qc.probe.1130@niceground.shop")
            page.fill("input[autocomplete='new-password']", "Kq7#mZ2vLp9!aBx")
            page.wait_for_timeout(5000)  # 等 Turnstile

            submit = page.locator("form button[type=submit]").first
            print("提交按钮文案:", (submit.inner_text(timeout=4000) or "").strip()[:40])
            submit.click(timeout=15000)
            page.wait_for_timeout(8000)

            print("落地:", page.url)
        finally:
            browser.close()

    print("\n=== 捕获 ===")
    seen = set()
    for row in CAPTURED:
        key = (row.get("url"), row.get("kind"))
        if key in seen:
            continue
        seen.add(key)
        print(json.dumps(row, ensure_ascii=False)[:500])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())