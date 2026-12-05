"""Dump Apple login page inputs (including shadow DOM)."""

import json

from camoufox.sync_api import Camoufox

JS = """
() => {
    const out = [];
    const walk = (root) => {
        for (const el of root.querySelectorAll('*')) {
            if (el.tagName === 'INPUT') {
                out.push({type: el.type, id: el.id, name: el.name, ph: el.placeholder,
                          visible: !!(el.offsetWidth || el.offsetHeight)});
            }
            if (el.shadowRoot) walk(el.shadowRoot);
        }
    };
    walk(document);
    return out;
}
"""

with Camoufox(headless=True, humanize=True, os="windows") as b:
    p = b.new_page(viewport={"width": 1280, "height": 800})
    p.goto("https://deepai.org/accounts/apple/login/?process=login", timeout=60000)
    p.wait_for_timeout(7000)
    print("URL:", p.url[:110])
    print("TITLE:", p.title()[:60])
    try:
        print("INPUTS:", json.dumps(p.evaluate(JS), ensure_ascii=False)[:1200])
    except Exception as exc:
        print("EVAL_ERR:", str(exc)[:200])
    try:
        print("TEXT:", p.inner_text("body")[:300].replace("\n", " | "))
    except Exception:
        pass