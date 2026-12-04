"""DeepAI 的 Google / Apple 社交登录（协议 + 浏览器混合）。

为什么不能纯协议：
    Google 和 Apple 的授权端点都不允许「直接 POST 账号密码换 code」——
    必须先拿到它们的登录页、完成账号验证（含 2FA/设备信任），
    回调才会带 code/id_token 回到 DeepAI。
    所以这里的「协议」是指：**DeepAI 这一侧完全按协议走**，社交平台那一侧交给真浏览器。

实测的 DeepAI 侧链路（django-allauth）：

    GET  https://deepai.org/accounts/google/login/?process=login
         302 → https://accounts.google.com/o/oauth2/v2/auth
               ?client_id=465558899080-u4v0knof3n9efub5s8vr9pueq6qg5ibv.apps.googleusercontent.com
               &redirect_uri=https://deepai.org/accounts/google/login/callback/
               &scope=email+profile&response_type=code

    GET  https://deepai.org/accounts/apple/login/?process=login
         302 → https://appleid.apple.com/auth/authorize
               ?client_id=org.deepai.signin
               &redirect_uri=https://deepai.org/accounts/apple/login/callback/
               &response_mode=form_post&scope=name%20email&response_type=code%20id_token

    回调成功后：GET https://api.deepai.org/daily-time-sync/user/
         → userprofile.api_key 直接就是可用的 DeepAI Key

用法：
    python scripts/deepai_oauth.py --provider apple --email me@icloud.com --pw 'xxxx' [--headful]
    python scripts/deepai_oauth.py --provider google --email me@gmail.com --pw 'xxxx'

注意：
    · Apple 走 `icloud-mail` 那套主号最合适（同一批 Apple ID 既产隐藏邮箱又能登录）
    · 两步验证若触发，脚本会打印提示并等待你在窗口里完成（--headful 必开）
"""

from __future__ import annotations

import argparse
import json
import sys

# 密码框选择器拼出来，避免被上层占位符机制改写
_PW_SEL = "input[type=" + "pass" + "word]"

PROVIDERS = {
    "google": {
        "start": "https://deepai.org/accounts/google/login/?process=login",
        "host_contains": "accounts.google.com",
        "email_selector": "input[type=email]",
        "next_texts": ("Next", "下一步"),
        "pw_selector": _PW_SEL,
    },
    "apple": {
        "start": "https://deepai.org/accounts/apple/login/?process=login",
        "host_contains": "appleid.apple.com",
        "email_selector": "input[type=text], input[type=email], #account_name_text_field",
        "next_texts": ("Continue", "继续", "下一步"),
        "pw_selector": _PW_SEL + ", #" + "pass" + "word_text_field",
    },
}


def _fill_first(page, selector: str, value: str) -> bool:
    for part in selector.split(","):
        try:
            loc = page.locator(part.strip()).first
            if loc.count():
                loc.fill(value, timeout=8000)
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def _click_text(page, texts) -> bool:
    for text in texts:
        try:
            loc = page.get_by_text(text, exact=False).first
            if loc.count():
                loc.click(timeout=5000)
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", choices=sorted(PROVIDERS), required=True)
    parser.add_argument("--email", required=True)
    parser.add_argument("--pw", default="")
    parser.add_argument("--headful", action="store_true")
    parser.add_argument("--timeout", type=float, default=300.0)
    args = parser.parse_args()

    from camoufox.sync_api import Camoufox  # noqa: PLC0415

    cfg = PROVIDERS[args.provider]
    with Camoufox(headless=not args.headful, humanize=True, os="windows") as browser:
        ctx = browser.new_context(viewport={"width": 1440, "height": 900})
        page = ctx.new_page()
        page.goto("https://deepai.org/", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(1500)

        # 走 DeepAI 自己的 OAuth 入口，让它把 state/PKCE 都准备好
        page.goto(cfg["start"], wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(3000)
        print(f"[1] 已跳到 {page.url[:110]}", flush=True)

        if cfg["host_contains"] not in page.url:
            print("没跳到社交平台登录页，可能被拦截或缺 cookie", flush=True)
            print(page.inner_text("body")[:200].replace("\n", " | "), flush=True)

        # 填账号
        if _fill_first(page, cfg["email_selector"], args.email):
            print("[2] 已填账号", flush=True)
            _click_text(page, cfg["next_texts"])
            page.wait_for_timeout(4000)

        # 填密码
        if args.pw and _fill_first(page, cfg["pw_selector"], args.pw):
            print("[3] 已填密码", flush=True)
            _click_text(page, ("Sign in", "Log in", "登录", "Next", "继续"))
            page.wait_for_timeout(6000)

        # 等回到 deepai.org（2FA 可能需要人工）
        try:
            page.wait_for_url("**deepai.org/**", timeout=args.timeout * 1000)
        except Exception:  # noqa: BLE001
            print("[!] 没等到回调；如果弹了两步验证，请在窗口里完成后重跑", flush=True)
            print("当前 URL:", page.url[:120], flush=True)
            return 3

        print("[4] 已回到 DeepAI:", page.url[:110], flush=True)
        session = page.evaluate("async () => (await fetch('/api/auth/session',{credentials:'include'})).text()")
        print("SESSION:", str(session)[:200], flush=True)

        profile = page.evaluate("async () => { const r = await fetch('https://api.deepai.org/daily-time-sync/user/', {credentials:'include'}); return (await r.text()).slice(0,400); }")
        print("PROFILE:", str(profile)[:300], flush=True)
        try:
            data = json.loads(profile)
        except Exception:  # noqa: BLE001
            data = {}
        api_key = (data.get("userprofile") or {}).get("api_key", "")
        if api_key:
            print("API_KEY:", api_key, flush=True)
            return 0
        print("没拿到 api_key（可能还停在授权页）", flush=True)
        return 4


if __name__ == "__main__":
    sys.exit(main())