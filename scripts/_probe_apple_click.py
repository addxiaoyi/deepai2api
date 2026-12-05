"""点击 DeepAI 页面上的 Apple 按钮，看它真实跳到哪里、报什么错。"""

import json

from camoufox.sync_api import Camoufox

with Camoufox(headless=True, humanize=True, os="windows") as b:
    p = b.new_page(viewport={"width": 1280, "height": 900})
    p.goto("https://deepai.org/", timeout=60000)
    p.wait_for_timeout(3000)

    # 打开登录弹窗（页面上通常有个 Login/Sign in 入口）
    clicked = False
    for text in ("Login", "Log in", "Sign in", "Sign In", "Sign up"):
        try:
            loc = p.get_by_text(text, exact=False).first
            if loc.count():
                loc.click(timeout=4000)
                clicked = True
                print("clicked:", text)
                break
        except Exception:
            continue
    p.wait_for_timeout(2500)

    # 找 Apple 按钮
    for sel in ("#social-auth-apple", ".social-auth-apple", "[class*=apple]", "text=Apple"):
        try:
            loc = p.locator(sel).first
            if loc.count():
                loc.click(timeout=5000)
                print("apple clicked via", sel)
                break
        except Exception:
            continue

    p.wait_for_timeout(6000)
    print("URL:", p.url[:160])
    try:
        print("TEXT:", p.inner_text("body")[:400].replace("\n", " | "))
    except Exception:
        pass
    try:
        print("FORMS:", json.dumps(p.eval_on_selector_all("form", "e=>e.map(f=>f.action)"), ensure_ascii=False)[:300])
    except Exception:
        pass