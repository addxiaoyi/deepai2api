"""第二遍：只看注册表单内部（提交按钮/协议勾选/字段顺序）。"""

import json
import re

from playwright.sync_api import sync_playwright

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

FORM_DUMP = """
() => {
  const form = document.querySelector('form');
  if (!form) return { form: false };
  const nodes = [...form.querySelectorAll('input, button, [role=button], a')];
  return {
    form: true,
    text: (form.innerText || '').replace(/\\s+/g, ' ').slice(0, 500),
    controls: nodes.map(el => ({
      tag: el.tagName.toLowerCase(),
      type: el.getAttribute('type') || '',
      name: el.getAttribute('name') || '',
      placeholder: el.getAttribute('placeholder') || '',
      autocomplete: el.getAttribute('autocomplete') || '',
      label: (el.innerText || el.getAttribute('aria-label') || el.getAttribute('value') || '').trim().slice(0, 40),
      href: el.getAttribute('href') || '',
    })),
    checkboxes: form.querySelectorAll('input[type=checkbox]').length,
    turnstile: !!form.querySelector('[name="cf-turnstile-response"], iframe[src*="challenges.cloudflare.com"]'),
  };
}
"""


def run() -> int:
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True, args=["--disable-blink-features=AutomationControlled"])
        try:
            ctx = browser.new_context(locale="en-US", user_agent=UA)
            page = ctx.new_page()
            page.goto("https://quadcode.ai/", wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(4000)
            page.get_by_role("button", name=re.compile("start for free", re.I)).first.click(timeout=8000)
            page.wait_for_timeout(5000)

            form = page.evaluate(FORM_DUMP)
            print("form 存在:", form.get("form"))
            print("turnstile:", form.get("turnstile"), "| checkbox:", form.get("checkboxes"))
            print("text:", form.get("text", "")[:300])
            print("\ncontrols:")
            for row in form.get("controls", []):
                print("  ", json.dumps(row, ensure_ascii=False))
        finally:
            browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
