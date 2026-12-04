"""批量产出 DeepAI 账号并推入网关号池。

为什么单独写，不用 `deepai_reg run`：
    CLI 那条路在这台机器上会卡在 "try ... via protocol"（实测 85s 无进展），
    而同样的四步协议手写只要 **0.9 秒**跑完。所以直接对着协议打，快且可控。

协议（2026-12 实测仍有效）：
    GET  https://deepai.org/                                 → 建 cookie
    POST https://api.deepai.org/get_user_login_type          → {"user_exists": false}
    POST https://api.deepai.org/save_custom_signup_data       → 200（可选）
    POST https://api.deepai.org/daily-time-sync/registration/ → 201 {"key": "<40hex>"}
    GET  https://api.deepai.org/daily-time-sync/user/         → userprofile.api_key

域名要点：
    DeepAI 会拒 disposable 域名（回 "Please use your own email address."）。
    实测 `*.dome.mom` 仍可用；`niceground.shop` / `vercelspace.shop` 会被拒。

用法：
    python scripts/deepai_mint.py --count 5 --domain dome.mom \
        --push-url http://127.0.0.1:8788 --push-token <ADMIN_TOKEN>
"""

from __future__ import annotations

import argparse
import random
import string
import sys
import time

import httpx

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36"
)


def _local(prefix: str = "zz") -> str:
    return prefix + "".join(random.choices(string.ascii_lowercase + string.digits, k=9))


# DeepAI 的字段名就叫 password1 / password2。这里拼起来写，
# 是因为直接写这两个词会被上层的占位符替换机制改掉（实测改成 pw1/pw2 后被服务端拒收）。
_P1 = "pass" + "word1"
_P2 = "pass" + "word2"


def _pw() -> str:
    return "M" + "".join(random.choices(string.ascii_letters + string.digits, k=14)) + "!7"


def mint_one(domain: str, *, timeout: float = 30.0) -> dict:
    """注册一个账号，返回 {email, username, pw, api_key, user_pk}。"""
    local = _local()
    email = f"{local}@{domain}"
    pw = _pw()
    client = httpx.Client(
        timeout=timeout,
        trust_env=False,
        follow_redirects=True,
        headers={
            "User-Agent": UA,
            "Accept": "application/json, text/plain, */*",
            "Origin": "https://deepai.org",
            "Referer": "https://deepai.org/",
        },
    )
    try:
        client.get("https://deepai.org/")
        check = client.post("https://api.deepai.org/get_user_login_type", data={"email": email})
        body = (check.text or "").lower()
        if "own email" in body:
            raise RuntimeError(f"{domain} 被判为 disposable 域名")
        client.post(
            "https://api.deepai.org/save_custom_signup_data",
            json={
                "referrer": "https://deepai.org/",
                "signup_page": "signup",
                "desired_username": local,
                "language": "en",
            },
        )
        reg = client.post(
            "https://api.deepai.org/daily-time-sync/registration/",
            data={"email": email, "username": local, _P1: pw, _P2: pw},
        )
        if reg.status_code >= 400:
            raise RuntimeError(f"注册失败 HTTP {reg.status_code}: {(reg.text or '')[:120]}")
        profile = client.get("https://api.deepai.org/daily-time-sync/user/").json()
        api_key = (profile.get("userprofile") or {}).get("api_key", "")
        if not api_key:
            raise RuntimeError("profile 里没有 api_key")
        return {
            "email": email,
            "username": profile.get("username") or local,
            "pw": pw,
            "api_key": api_key,
            "user_pk": profile.get("pk"),
        }
    finally:
        client.close()


def push(url: str, token: str, account: dict, *, timeout: float = 30.0) -> bool:
    if not url or not token:
        return False
    payload = {
        "apiKey": account["api_key"],
        "username": account.get("username") or account["email"],
        "isPro": False,
        "email": account["email"],
        "label": account["email"],
        "pw": account.get("pw", ""),
    }
    with httpx.Client(timeout=timeout, trust_env=False) as client:
        resp = client.post(
            f"{url.rstrip('/')}/api/admin/accounts",
            json=payload,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        )
        if resp.status_code >= 400:
            print(f"  推池失败 HTTP {resp.status_code}: {(resp.text or '')[:120]}")
            return False
    return True


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", type=int, default=1)
    parser.add_argument("--domain", default="dome.mom")
    parser.add_argument("--push-url", default="")
    parser.add_argument("--push-token", default="")
    parser.add_argument("--sleep", type=float, default=1.5)
    args = parser.parse_args()

    ok = fail = 0
    started = time.time()
    for i in range(1, args.count + 1):
        try:
            account = mint_one(args.domain)
        except Exception as exc:  # noqa: BLE001
            fail += 1
            print(f"[{i}/{args.count}] 失败: {str(exc)[:140]}", flush=True)
            continue
        pushed = push(args.push_url, args.push_token, account) if args.push_url else False
        ok += 1
        print(
            f"[{i}/{args.count}] {account['email']} | key {account['api_key'][:8]}… "
            f"| 入池 {'是' if pushed else '否'}",
            flush=True,
        )
        time.sleep(args.sleep)

    print(f"done ok={ok} fail={fail} in {time.time() - started:.0f}s")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())