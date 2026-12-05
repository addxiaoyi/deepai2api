"""Dump Apple login page inputs."""

import json

from camoufox.sync_api import Camoufox

with Camoufox(headless=True, humanize=True, os="windows") as b:
    p = b.new_page(viewport={"width": 1280, "height": 900})
    p.goto("https://deepai.org/accounts/apple/login/?process=login", timeout=60000)
    p.wait_for_timeout(6000)
    print("URL:", p.url[:160])
    print("TITLE:", p.title()[:80])
    try:
        print("INPUTS:", json.dumps(p.eval_on_selector_all(
            "input",
            "els => els.map(e => ({id:e.id, name:e.name, type:e.type, placeholder:e.placeholder, cls:e.className}))"
        ), ensure_ascii=False)[:1200])
    except Exception as exc:
        print("INPUTS_ERR:", repr(exc)[:200])
    try:
        print("TEXT:", p.inner_text("body")[:400].replace("\n", " | "))
    except Exception:
        pass