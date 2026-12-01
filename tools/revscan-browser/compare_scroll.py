"""对比各设置页的滚动状态，找出"谁的滚动容器写对了"。

关键判据不是 overflowY，而是 `clientHeight`：
如果 clientHeight 等于内容高度（≈3000px），说明元素被内容撑开，
父级又是 overflow-hidden，于是那部分内容直接被裁掉——表现就是"滚不动"。
"""

from __future__ import annotations

import json
import urllib.request

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:3000"
EMAIL = "admin@dcg.local"
PASSWORD = "DcgAdmin123!"

TABS = ["general", "connections", "deepai", "registrars", "models", "documents"]

PROBE = """
(id) => {
  const panel = document.querySelector(`[id="tab-admin-${id}"]`);
  if (!panel) return { found: false };
  const panelStyle = getComputedStyle(panel);
  const child = panel.firstElementChild;
  const childStyle = child ? getComputedStyle(child) : null;
  const box = (el) => (el ? { h: el.clientHeight, sh: el.scrollHeight, oy: getComputedStyle(el).overflowY } : null);
  return {
    found: true,
    panel: { ...box(panel), display: panelStyle.display, height: panelStyle.height },
    child: box(child),
    childDisplay: childStyle ? childStyle.display : '',
    childFlex: childStyle ? childStyle.flex : '',
    // 真正能滚的判定：元素有确定高度 + overflow auto + 内容超出
    childScrollable: child ? child.scrollHeight > child.clientHeight + 4 : false,
    panelScrollable: panel.scrollHeight > panel.clientHeight + 4,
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
    out: dict = {}

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True, args=["--disable-blink-features=AutomationControlled"])
        try:
            ctx = browser.new_context(viewport={"width": 1400, "height": 860}, locale="en-US")
            ctx.add_init_script(f"localStorage.setItem('token', {json.dumps(token)});")
            page = ctx.new_page()

            for tab in TABS:
                page.goto(f"{BASE}/admin/settings/{tab}", wait_until="domcontentloaded", timeout=90000)
                page.wait_for_timeout(9000)
                try:
                    out[tab] = page.evaluate(PROBE, tab)
                except Exception as exc:  # noqa: BLE001
                    out[tab] = {"error": str(exc)[:80]}
        finally:
            browser.close()

    for tab, info in out.items():
        if not info.get("found"):
            print(f"{tab:14} 没找到面板")
            continue
        child = info.get("child") or {}
        print(
            f"{tab:14} panel(h={info['panel']['h']:>4} sh={info['panel']['sh']:>5} oy={info['panel']['oy']:<6}) "
            f"child(h={child.get('h'):>4} sh={child.get('sh'):>5} oy={child.get('oy'):<6} flex={str(info.get('childFlex'))[:12]:<12}) "
            f"childScrollable={info.get('childScrollable')}"
        )
    print()
    print(json.dumps(out, ensure_ascii=False, indent=2)[:1500])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
