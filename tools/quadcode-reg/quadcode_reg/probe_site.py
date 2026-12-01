"""侦察 quadcode.ai 注册表单的真实 DOM（按钮是脚本，不是链接）。"""

import json
import re

from playwright.sync_api import sync_playwright

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

DUMP = """
() => ({
  url: location.href,
  title: document.title,
  inputs: [...document.querySelectorAll('input')].map(el => ({
    id: el.id || '', name: el.name || '', type: el.type || '',
    placeholder: el.getAttribute('placeholder') || '', autocomplete: el.getAttribute('autocomplete') || '',
  })),
  buttons: [...document.querySelectorAll('button, [role=button]')]
    .map(el => (el.innerText || el.getAttribute('aria-label') || '').trim())
    .filter(Boolean).slice(0, 25),
  forms: document.querySelectorAll('form').length,
  text: (document.body ? document.body.innerText : '').slice(0, 600),
})
"""


def run() -> int:
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True, args=["--disable-blink-features=AutomationControlled"])
        try:
            ctx = browser.new_context(locale="en-US", user_agent=UA)
            page = ctx.new_page()
            page.goto("https://quadcode.ai/", wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(5000)

            state = page.evaluate(DUMP)
            print("=== 首页 ===")
            print("title:", state["title"])
            print("buttons:", state["buttons"][:12])

            # 文档说按钮是脚本：按 innerText / aria-label / title 找 "Start for free"
            clicked = False
            for how in ("innerText", "aria", "title"):
                try:
                    if how == "innerText":
                        loc = page.get_by_role("button", name=re.compile("start for free", re.I)).first
                    elif how == "aria":
                        loc = page.locator("[aria-label*='Start for free' i]").first
                    else:
                        loc = page.locator("[title*='Start for free' i]").first
                    if loc.count():
                        loc.click(timeout=8000)
                        clicked = True
                        print(f"\n点击 Start for free（{how}）")
                        break
                except Exception as exc:  # noqa: BLE001
                    print(f"  {how} 点击失败: {str(exc)[:60]}")

            page.wait_for_timeout(6000)
            state = page.evaluate(DUMP)
            print("\n=== 点击后 ===")
            print("url:", state["url"])
            print("inputs:", json.dumps(state["inputs"][:8], ensure_ascii=False))
            print("buttons:", state["buttons"][:12])
            print("forms:", state["forms"])
            print("text:", state["text"].replace("\n", " | ")[:400])
            page.screenshot(path="out/quadcode-signup.png", full_page=True)
            print("\nscreenshot: out/quadcode-signup.png")
        finally:
            browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
