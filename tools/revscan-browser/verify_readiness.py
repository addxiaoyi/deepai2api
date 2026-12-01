"""验证「注册前置」状态在号池页真的显示出来。"""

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
    hasReady: text.includes('注册前置就绪'),
    hasNotReady: text.includes('注册前置未就绪'),
    hasMailBlocker: text.includes('邮箱通道未配置'),
    hasCaptchaBlocker: text.includes('验证码未配置'),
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
            ctx = browser.new_context(viewport={"width": 1500, "height": 950}, locale="en-US")
            ctx.add_init_script(f"localStorage.setItem('token', {json.dumps(token)});")
            page = ctx.new_page()
            page.goto(f"{BASE}/admin/settings/registrars", wait_until="domcontentloaded", timeout=90000)
            page.wait_for_timeout(11000)
            info = page.evaluate(PROBE)
            print("注册前置就绪:", info.get("hasReady"))
            print("注册前置未就绪:", info.get("hasNotReady"))
            print("提到邮箱:", info.get("hasMailBlocker"))
            print("提到验证码:", info.get("hasCaptchaBlocker"))
            print("片段:", info.get("snippet", "")[:360])
            page.screenshot(path="out/webui-readiness.png", full_page=True)
            print("截图: out/webui-readiness.png")
        finally:
            browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())