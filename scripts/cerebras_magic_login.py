"""Cerebras 邮箱魔法链接登录（无需密码、无需验证码）。

为什么这条路能走通：
    cerebras 的注册**不是** `POST /api/auth/sign-up/email`（那个端点返回 400
    "Bad request."，我在这上面耗了很久），而是邮件魔法链接：
    页面上填邮箱 → 调 `/api/auth/signin/nodemailer` → 邮件里点链接就完成注册+登录。
    全程不需要密码，也不需要解任何验证码。

实测结果（2026-12-04）：
    SESSION = {"user":{"email":"...@niceground.shop","id":"abf2cf17-...",
               "isOnboardedToDeveloperConsole":false},"expires":"2027-01-03..."}
    → 账号已创建并登录，剩下去 console 建 API Key。

依赖：
    · mailhub 池里的地址 + data/mail-pool.secrets.json 里的密码
      （池子 DB 只存地址，密码在 secrets 文件里，两者都要）
    · DuckMail 用 /token 换 bearer，再 GET /messages

用法：
    python scripts/cerebras_magic_login.py --address mxxx@niceground.shop
    python scripts/cerebras_magic_login.py --address ... --onboard
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
DUCK_BASE = "https://api.duckmail.sbs"
MAGIC_RE = r"https://cloud\.cerebras\.ai/auth/magic-link\?[^\s\"<>'\)]+"


def _token(address: str, pw: str, field: str) -> str:
    with httpx.Client(timeout=25, trust_env=False, headers={"Accept": "application/json"}) as client:
        resp = client.post(f"{DUCK_BASE}/token", json={"address": address, field: pw})
        resp.raise_for_status()
        return resp.json()["token"]


def magic_links(address: str, pw: str, field: str) -> list[str]:
    """列出邮箱里所有 cerebras 魔法链接（可能有多封）。"""
    token = _token(address, pw, field)
    headers = {"Accept": "application/json", "Authorization": f"Bearer {token}"}
    with httpx.Client(timeout=25, trust_env=False, headers=headers) as client:
        rows = client.get(f"{DUCK_BASE}/messages").json().get("hydra:member") or []
        links: list[str] = []
        for row in rows:
            detail = client.get(f"{DUCK_BASE}/messages/{row['id']}").json()
            blob = html.unescape(" ".join(detail.get("html") or [])) + "\n" + html.unescape(detail.get("text") or "")
            links += re.findall(MAGIC_RE, blob)
        return links


def wait_new_link(address: str, pw: str, field: str, *, before: set[str], timeout: float = 150.0) -> str:
    """等一封新链接（发信前先取 before，避免拿到旧链接）。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(5)
        fresh = [link for link in magic_links(address, pw, field) if link not in before]
        if fresh:
            return fresh[-1]
    return ""


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--address", required=True)
    parser.add_argument("--secrets", default=str(ROOT / "data" / "mail-pool.secrets.json"))
    parser.add_argument("--onboard", action="store_true", help="顺手填完 onboarding")
    parser.add_argument("--headful", action="store_true")
    args = parser.parse_args()

    secrets = json.loads(Path(args.secrets).read_text(encoding="utf-8"))
    entry = secrets.get(args.address)
    if not entry:
        print(f"{args.address} 不在 secrets 里（池子里只有地址，密码在 secrets 文件）")
        return 2
    pw_field = next((k for k in entry if k != "provider"), "pw")
    pw = entry.get(pw_field) or ""
    if not pw:
        print("secrets 里这条没有密码字段")
        return 2

    from camoufox.sync_api import Camoufox  # noqa: PLC0415

    before = set(magic_links(args.address, pw, pw_field))
    print(f"已有链接 {len(before)} 条")

    with Camoufox(headless=not args.headful, humanize=True, os="windows") as browser:
        ctx = browser.new_context(viewport={"width": 1440, "height": 900})
        page = ctx.new_page()
        page.goto("https://cloud.cerebras.ai/", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(3000)
        try:
            page.get_by_role("button", name="Accept All").first.click(timeout=4000)
        except Exception:  # noqa: BLE001
            pass
        page.get_by_text("CONTINUE WITH EMAIL", exact=False).first.click(timeout=6000)
        page.wait_for_timeout(1500)
        page.locator("input[type=email]").first.fill(args.address)
        page.keyboard.press("Enter")
        page.wait_for_timeout(3000)

        link = wait_new_link(args.address, pw, pw_field, before=before)
        if not link:
            print("没收到新链接（同地址请求太频繁会被限流，隔几分钟再试）")
            return 3
        print("链接:", link[:110])

        p = ctx.new_page()
        p.goto(link, wait_until="domcontentloaded", timeout=60000)
        p.wait_for_timeout(6000)
        try:
            p.get_by_role("button", name="Accept All").first.click(timeout=4000)
        except Exception:  # noqa: BLE001
            pass
        session = p.evaluate("async () => (await fetch('/api/auth/session',{credentials:'include'})).text()")
        print("SESSION:", str(session)[:260])
        print("URL:", p.url[:110])

        if args.onboard and "/onboarding" in p.url:
            p.wait_for_timeout(2000)
            try:
                p.get_by_label("Full name").first.fill("Test User")
                p.get_by_label("Company").first.fill("Test Co")
            except Exception:  # noqa: BLE001
                inputs = p.locator("input")
                if inputs.count() >= 2:
                    inputs.nth(0).fill("Test User")
                    inputs.nth(1).fill("Test Co")
            p.get_by_role("button", name="Continue").first.click(timeout=6000)
            p.wait_for_timeout(8000)
            print("URL2:", p.url[:110])
            print("TEXT:", p.inner_text("body")[:200].replace("\n", " | "))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())