"""验证注册机页签顶部的「注册前置 + 邮箱配置」面板。"""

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
  const selects = [...panel.querySelectorAll('select')].map((s) => s.value);
  const inputs = [...panel.querySelectorAll('input')].map((i) => i.placeholder || i.type);
  return {
    found: true,
    hasReadiness: text.includes('注册前置'),
    hasScore: /\\d+ \\/ \\d+ 就绪/.test(text),
    hasMailForm: text.includes('邮箱配置'),
    hasProbeButton: text.includes('探活'),
    selects,
    inputs: inputs.slice(0, 6),
    snippet: text.slice(0, 260),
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
            ctx = browser.new_context(viewport={"width": 1500, "height": 1000}, locale="en-US")
            ctx.add_init_script(f"localStorage.setItem('token', {json.dumps(token)});")
            page = ctx.new_page()
            page.goto(f"{BASE}/admin/settings/registrars", wait_until="domcontentloaded", timeout=90000)
            page.wait_for_timeout(11000)
            info = page.evaluate(PROBE)
            print("注册前置:", info.get("hasReadiness"))
            print("就绪分数:", info.get("hasScore"))
            print("邮箱表单:", info.get("hasMailForm"))
            print("探活按钮:", info.get("hasProbeButton"))
            print("select:", info.get("selects"))
            print("inputs:", info.get("inputs"))
            print("片段:", (info.get("snippet") or "")[:240])
            page.screenshot(path="out/webui-register-setup.png", full_page=True)
            print("截图: out/webui-register-setup.png")
        finally:
            browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())