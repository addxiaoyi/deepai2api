"""验证「名字 / 使用方法 / 注意事项 / 联动」是否真的渲染出来。"""

from __future__ import annotations

import json
import urllib.request

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:3000"
EMAIL = "admin@dcg.local"
PASSWORD = "DcgAdmin123!"

PROBE = """
() => {
  const panel = document.querySelector('[id^="tab-admin-"]');
  if (!panel) return { found: false };
  const text = (panel.innerText || '').replace(/\\s+/g, ' ');
  const details = [...panel.querySelectorAll('details')].map((d) => ({
    open: d.open,
    summary: (d.querySelector('summary')?.innerText || '').trim(),
  }));
  return {
    found: true,
    hasUsage: text.includes('使用方法'),
    hasNotes: text.includes('注意事项'),
    hasRegistrar: text.includes('协议注册') || text.includes('浏览器注册') || text.includes('无需注册') || text.includes('手工导入'),
    details,
    snippet: text.slice(0, 320),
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


def main() -> int:
    token = api_token()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True, args=["--disable-blink-features=AutomationControlled"])
        try:
            ctx = browser.new_context(viewport={"width": 1500, "height": 950}, locale="en-US")
            ctx.add_init_script(f"localStorage.setItem('token', {json.dumps(token)});")
            page = ctx.new_page()

            # 1) 单线面板（Pools only=）
            for tab in ["cleverai", "amd-panel", "deepai-social"]:
                page.goto(f"{BASE}/admin/settings/{tab}", wait_until="domcontentloaded", timeout=90000)
                page.wait_for_timeout(9000)
                info = page.evaluate(PROBE)
                print(f"\n=== {tab} ===")
                print("  使用方法:", info.get("hasUsage"), "| 注意事项:", info.get("hasNotes"), "| 注册机徽章:", info.get("hasRegistrar"))
                print("  details:", [d["summary"] for d in info.get("details", [])][:4])
                print("  片段:", info.get("snippet", "")[:200])

            # 2) LinePools（分类页签）
            page.goto(f"{BASE}/admin/settings/registrars", wait_until="domcontentloaded", timeout=90000)
            page.wait_for_timeout(10000)
            info = page.evaluate(PROBE)
            print("\n=== registrars（LinePools）===")
            print("  使用方法:", info.get("hasUsage"), "| 注意事项:", info.get("hasNotes"))
            print("  details:", [d["summary"] for d in info.get("details", [])][:4])
            print("  片段:", info.get("snippet", "")[:240])

            page.screenshot(path="out/webui-line-docs.png", full_page=True)
            print("\n截图: out/webui-line-docs.png")
        finally:
            browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())