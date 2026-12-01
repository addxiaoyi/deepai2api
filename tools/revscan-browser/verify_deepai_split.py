"""确认 DeepAI Code 页只剩自己的东西，Poe / MoonAI 各占独立页签。"""

from __future__ import annotations

import json
import urllib.request

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:3000"
EMAIL = "admin@dcg.local"
PASSWORD = "DcgAdmin123!"

PAGES = ["deepai", "poe", "moonai", "registrars", "relays"]

CARDS = """
() => {
  const panel = document.querySelector('[id^="tab-admin-"]');
  if (!panel) return { found: false };
  const text = (panel.innerText || '').replace(/\\s+/g, ' ');
  const headings = [...panel.querySelectorAll('.font-medium')]
    .map((el) => (el.innerText || '').trim())
    .filter((t) => t && t.length < 40);
  return { found: true, headings: [...new Set(headings)].slice(0, 14), textSample: text.slice(0, 220) };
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


def main() -> int:
    token = api_token()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True, args=["--disable-blink-features=AutomationControlled"])
        try:
            ctx = browser.new_context(viewport={"width": 1400, "height": 900}, locale="en-US")
            ctx.add_init_script(f"localStorage.setItem('token', {json.dumps(token)});")
            page = ctx.new_page()

            for tab in PAGES:
                bad: list[str] = []
                page.on("response", lambda r, b=bad: b.append(f"{r.status} {r.url.split(':3000')[-1][:70]}") if r.status >= 400 else None)
                page.goto(f"{BASE}/admin/settings/{tab}", wait_until="domcontentloaded", timeout=90000)
                page.wait_for_timeout(9000)
                info = page.evaluate(CARDS)
                real = [x for x in bad if "/channels" not in x]
                print(f"\n=== {tab} ===")
                print("  headings:", " | ".join(info.get("headings", [])[:10]) or "(无)")
                print("  失败请求:", len(real), real[:3] if real else "")
            page.screenshot(path="out/webui-poe-tab.png", full_page=True)
            print("\n截图: out/webui-poe-tab.png")
        finally:
            browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
