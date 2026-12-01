"""验证「邮箱类型适配」表在面板上渲染。"""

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
  const rows = [...panel.querySelectorAll('table tr')].length;
  return {
    found: true,
    hasMatrix: text.includes('邮箱类型适配'),
    mentionsAllmodels: text.includes('allmodels'),
    mentionsDeepai: text.includes('deepai'),
    mentionsNeedsPhone: text.includes('必须手机号'),
    rowCount: rows,
    snippet: text.slice(0, 420),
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
            ctx = browser.new_context(viewport={"width": 1600, "height": 1000}, locale="en-US")
            ctx.add_init_script(f"localStorage.setItem('token', {json.dumps(token)});")
            page = ctx.new_page()
            page.goto(f"{BASE}/admin/settings/registrars", wait_until="domcontentloaded", timeout=90000)
            page.wait_for_timeout(12000)
            info = page.evaluate(PROBE)
            print("矩阵存在:", info.get("hasMatrix"))
            print("提到 allmodels:", info.get("mentionsAllmodels"))
            print("提到 deepai:", info.get("mentionsDeepai"))
            print("提到必须手机号:", info.get("mentionsNeedsPhone"))
            print("表格行数:", info.get("rowCount"))
            print("片段:", (info.get("snippet") or "")[:320])
            page.screenshot(path="out/webui-mail-matrix.png", full_page=True)
            print("截图: out/webui-mail-matrix.png")
        finally:
            browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())