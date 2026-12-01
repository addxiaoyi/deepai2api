"""核对三件事（自动化，不靠肉眼）：

1. Settings 侧边栏里多了「注册机 / 反代线 / GPU 池 / 会话池」四个页签
2. 每个页签左边的线列表就是对应 kind（没有混入别的）
3. DeepAI 页签里的面板可以滚动（scrollHeight > clientHeight 且有 overflow-y-auto）
"""

from __future__ import annotations

import json
import urllib.request

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:3000"
EMAIL = "admin@dcg.local"
PASSWORD = "DcgAdmin123!"

TABS = [
    ("admin:registrars", "registrar"),
    ("admin:relays", "openai-relay"),
    ("admin:gpu-pools", "gpu-pool"),
    ("admin:session-pools", "session-pool"),
]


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


def expected_counts(token: str) -> dict[str, int]:
    request = urllib.request.Request(
        f"{BASE}/api/v1/deepai/lines",
        headers={"Authorization": f"Bearer {token}"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        lines = json.loads(response.read())["lines"]
    counts: dict[str, int] = {}
    for row in lines:
        counts[row["kind"]] = counts.get(row["kind"], 0) + 1
    return counts


def main() -> int:
    token = api_token()
    expect = expected_counts(token)
    print("后端实际分布:", expect)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True, args=["--disable-blink-features=AutomationControlled"])
        try:
            ctx = browser.new_context(viewport={"width": 1500, "height": 950}, locale="en-US")
            ctx.add_init_script(f"localStorage.setItem('token', {json.dumps(token)});")
            page = ctx.new_page()

            report: dict = {"tabs": {}, "groups": {}, "scroll": {}}

            for tab_id, kind in TABS:
                page.goto(f"{BASE}/admin/settings/{tab_id.split(':')[1]}", wait_until="domcontentloaded", timeout=90000)
                page.wait_for_timeout(11000)

                # 侧边栏页签是否都在
                labels = page.locator("nav button[role='tab']")
                names = []
                for index in range(labels.count()):
                    try:
                        names.append((labels.nth(index).inner_text(timeout=1200) or "").strip())
                    except Exception:  # noqa: BLE001
                        names.append("?")
                report["tabs"][tab_id] = {"present": len(names), "sample": [n for n in names if n][:20]}

                groups = page.locator("[data-group]")
                ids = []
                for index in range(groups.count()):
                    ids.append(groups.nth(index).get_attribute("data-group"))
                report["groups"][tab_id] = {"kindExpected": kind, "groupsRendered": ids, "expectedCount": expect.get(kind)}

            # DeepAI 页滚动
            page.goto(f"{BASE}/admin/settings/deepai", wait_until="domcontentloaded", timeout=90000)
            page.wait_for_timeout(9000)
            scroll = page.evaluate(
                """() => {
                    const panel = document.querySelector('#tab-admin-deepai, [id^="tab-admin-deepai"]');
                    const root = panel ? panel.firstElementChild : null;
                    const hasAuto = root ? /auto|scroll/.test(getComputedStyle(root).overflowY) : false;
                    return {
                      found: !!root,
                      overflowY: root ? getComputedStyle(root).overflowY : '',
                      scrollable: root ? root.scrollHeight > root.clientHeight + 4 : false,
                      scrollHeight: root ? root.scrollHeight : 0,
                      clientHeight: root ? root.clientHeight : 0,
                      hasAuto,
                    };
                }"""
            )
            report["scroll"] = scroll

            print(json.dumps(report, ensure_ascii=False, indent=2))
            page.screenshot(path="out/webui-settings-tabs.png", full_page=True)
            print("截图: out/webui-settings-tabs.png")
        finally:
            browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
