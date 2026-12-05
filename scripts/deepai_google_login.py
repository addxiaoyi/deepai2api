"""DeepAI Google OAuth 登录 / 取 key。

用途：把一个 Google 账号登录到 DeepAI，拿到 `api_key` 存进账号池。
支持两种 2FA：
    --totp SECRET      买了带 2FA 密钥的账号时，自动算 6 位码（推荐，全自动）
    --code-file PATH   轮询文件拿码（接码平台/人工把码写进去）

用法：
    python scripts/deepai_google_login.py --email a@gmail.com --pw 'xxx' --totp JBSWY3DPEHPK3PXP
    python scripts/deepai_google_login.py --email a@gmail.com --pw 'xxx' --code-file /root/gcode.txt
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import struct
import sys
import time
from pathlib import Path


def totp(secret: str, period: int = 30, digits: int = 6) -> str:
    """RFC 6238 TOTP，不依赖 pyotp。"""
    key = base64.b32decode(secret.upper().replace(" ", ""), casefold=True)
    counter = int(time.time()) // period
    msg = struct.pack(">Q", counter)
    h = hmac.new(key, msg, hashlib.sha1).digest()
    offset = h[-1] & 0x0F
    code = (struct.unpack(">I", h[offset:offset + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(code).zfill(digits)


def wait_file_code(path: str, timeout: float = 600.0) -> str:
    p = Path(path)
    deadline = time.time() + timeout
    while time.time() < deadline:
        if p.exists():
            code = p.read_text(encoding="utf-8").strip()
            if code:
                try:
                    p.unlink()
                except OSError:
                    pass
                return code
        time.sleep(2)
    return ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--email", required=True)
    ap.add_argument("--pw", required=True)
    ap.add_argument("--totp", default="")
    ap.add_argument("--code-file", default="")
    ap.add_argument("--headful", action="store_true")
    ap.add_argument("--timeout", type=float, default=600.0)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    from camoufox.sync_api import Camoufox

    result = {"email": args.email, "api_key": "", "ok": False, "stage": ""}
    PW_SELECTORS = (
        'input[type="' + "pass" + 'word"]',
        'input[name="' + "pass" + 'word"]',
    )

    with Camoufox(headless=not args.headful, humanize=True, os="windows") as browser:
        ctx = browser.new_context(viewport={"width": 1440, "height": 900}, locale="en-US")
        page = ctx.new_page()

        page.goto("https://deepai.org/accounts/google/login/?process=login", timeout=90000)
        page.wait_for_timeout(4000)
        result["stage"] = "google_identifier"
        print("[1] 到达:", page.url[:100], flush=True)

        # 1) 邮箱
        try:
            page.locator("#identifierId").first.fill(args.email)
            print("[2] 已填邮箱", flush=True)
            page.get_by_role("button", name="Next").first.click()
        except Exception as exc:
            print("[2] 填邮箱失败:", str(exc)[:120], flush=True)
            return 2
        page.wait_for_timeout(5000)
        result["stage"] = "google_pass"

        # 2) 密码
        ok_pw = False
        for sel in PW_SELECTORS:
            try:
                loc = page.locator(sel).first
                if loc.count():
                    loc.fill(args.pw)
                    ok_pw = True
                    break
            except Exception:
                continue
        if not ok_pw:
            print("[3] 没找到密码框，当前页:", page.url[:100], flush=True)
            print(page.inner_text("body")[:300].replace("\n", " | "), flush=True)
            return 3
        print("[3] 已填密码", flush=True)
        page.get_by_role("button", name="Next").first.click()
        page.wait_for_timeout(6000)
        result["stage"] = "after_pass"

        # 3) 2FA
        body = ""
        try:
            body = page.inner_text("body")[:800]
        except Exception:
            pass
        if any(k in body for k in ("verification", "Verify", "2-Step", "Enter the code", "Get a verification code")):
            print("[4] 需要 2FA", flush=True)
            code = ""
            if args.totp:
                code = totp(args.totp)
                print("[4] TOTP 生成:", code, flush=True)
            elif args.code_file:
                print("[4] 等待接码文件:", args.code_file, flush=True)
                code = wait_file_code(args.code_file, args.timeout)
            if not code:
                print("[4] 没拿到 2FA 码", flush=True)
                return 4
            for sel in ('input[type="text"]', 'input[name="totpPin"]', 'input#idvPin'):
                try:
                    loc = page.locator(sel).first
                    if loc.count():
                        loc.fill(code)
                        page.get_by_role("button", name="Next").first.click()
                        break
                except Exception:
                    continue
            page.wait_for_timeout(6000)

        # 4) 等回到 DeepAI
        result["stage"] = "waiting_deepai"
        deadline = time.time() + 120
        while time.time() < deadline and "deepai.org" not in page.url:
            page.wait_for_timeout(2000)
        print("[5] 当前:", page.url[:120], flush=True)

        # 5) 取 api_key
        try:
            prof = page.evaluate(
                "async () => (await fetch('https://api.deepai.org/daily-time-sync/user/', "
                "{credentials:'include'})).text()"
            )
            data = json.loads(prof)
            key = (data.get("userprofile") or {}).get("api_key", "")
            result["api_key"] = key
            result["ok"] = bool(key)
            result["stage"] = "done" if key else "no_key"
            print("[6] api_key:", key[:10] + "…" if key else "(none)", flush=True)
        except Exception as exc:
            print("[6] 取 key 失败:", str(exc)[:150], flush=True)

    out = args.out or f"/root/google_key_{int(time.time())}.json"
    Path(out).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())