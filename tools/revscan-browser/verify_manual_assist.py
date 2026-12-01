"""验证「人工辅助」面板渲染。"""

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
  return {
    found: true,
    hasManual: text.includes('人工辅助'),
    hasSms: text.includes('短信通道'),
    hasDeepai: text.includes('DeepAI 社交登录'),
    hasGitee: text.includes('Gitee AI'),
    hasBalance: text.includes('查余额'),
    snippet: text.slice(0, 500),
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
            page.wait_for_timeout(13000)
            info = page.evaluate(PROBE)
            print("人工辅助:", info.get("hasManual"))
            print("短信通道:", info.get("hasSms"))
            print("DeepAI 社交:", info.get("hasDeepai"))
            print("Gitee:", info.get("hasGitee"))
            print("查余额:", info.get("hasBalance"))
            print("片段:", (info.get("snippet") or "")[:400])
            page.screenshot(path="out/webui-manual-assist.png", full_page=True)
            print("截图: out/webui-manual-assist.png")
        finally:
            browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())