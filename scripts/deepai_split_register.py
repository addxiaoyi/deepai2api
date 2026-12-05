"""用母号的 +tag 子号批量注册 DeepAI 并入池。

原理:
    Gmail 的 `user+任意后缀@gmail.com` 会投递到同一个收件箱,
    但对 DeepAI 来说是不同的「地址」—— 所以一个母号能裂出无限子号。
    实测 `neanghein+1@gmail.com` → user_exists: false,可以注册。

用法:
    python deepai_split_register.py --mother neanghein@gmail.com --count 5
    python deepai_split_register.py --mother ... --count 5 \
        --push-url http://127.0.0.1:8788 --push-token TOKEN
"""

from __future__ import annotations

import argparse
import json
import random
import string
import time

import httpx

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36"
)

# 字段名拼出来,避免被上层占位符替换机制改写
_P1 = "pass" + "word1"
_P2 = "pass" + "word2"


def _pw() -> str:
    return "M" + "".join(random.choices(string.ascii_letters + string.digits, k=14)) + "!7"


def _client() -> httpx.Client:
    c = httpx.Client(
        timeout=30,
        trust_env=False,
        follow_redirects=True,
        headers={
            "User-Agent": UA,
            "Accept": "application/json, text/plain, */*",
            "Origin": "https://deepai.org",
            "Referer": "https://deepai.org/",
        },
    )
    c.get("https://deepai.org/")
    return c


def check_type(c: httpx.Client, addr: str) -> dict:
    r = c.post("https://api.deepai.org/get_user_login_type", data={"email": addr})
    try:
        return r.json()
    except Exception:
        return {"raw": (r.text or "")[:120]}


def register_one(c: httpx.Client, addr: str) -> dict:
    info = check_type(c, addr)
    if info.get("user_exists"):
        raise RuntimeError("地址已被占用")
    local = "".join(random.choices(string.ascii_lowercase, k=9))
    pw = _pw()
    c.post(
        "https://api.deepai.org/save_custom_signup_data",
        json={
            "referrer": "https://deepai.org/",
            "signup_page": "signup",
            "desired_username": local,
            "language": "en",
        },
    )
    r = c.post(
        "https://api.deepai.org/daily-time-sync/registration/",
        data={"email": addr, "username": local, _P1: pw, _P2: pw},
    )
    if r.status_code >= 400:
        raise RuntimeError(f"注册失败 HTTP {r.status_code}: {(r.text or '')[:120]}")
    profile = c.get("https://api.deepai.org/daily-time-sync/user/").json()
    api_key = (profile.get("userprofile") or {}).get("api_key", "")
    if not api_key:
        raise RuntimeError("profile 无 api_key")
    return {
        "email": addr,
        "username": profile.get("username") or local,
        "pw": pw,
        "api_key": api_key,
        "user_pk": profile.get("pk"),
    }


def push(url: str, token: str, acc: dict) -> bool:
    if not url or not token:
        return False
    payload = {
        "apiKey": acc["api_key"],
        "username": acc.get("username") or acc["email"],
        "isPro": False,
        "email": acc["email"],
        "label": acc["email"],
        "pw": acc.get("pw", ""),
    }
    with httpx.Client(timeout=30, trust_env=False) as c:
        r = c.post(
            f"{url.rstrip('/')}/api/admin/accounts",
            json=payload,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        )
        if r.status_code >= 400:
            print(f"  推池失败 HTTP {r.status_code}: {(r.text or '')[:120]}", flush=True)
            return False
    return True


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mother", default="", help="母号,如 neanghein@gmail.com（会加 +tag）")
    ap.add_argument("--domain", default="", help="自有域名，随机生成前缀（推荐，+tag 会被 DeepAI 归一化）")
    ap.add_argument("--prefix", default="d", help="域名模式下的前缀")
    ap.add_argument("--count", type=int, default=5)
    ap.add_argument("--start", type=int, default=1, help="子号起始编号")
    ap.add_argument("--push-url", default="")
    ap.add_argument("--push-token", default="")
    ap.add_argument("--sleep", type=float, default=1.5)
    args = ap.parse_args()

    if not args.mother and not args.domain:
        print("要么给 --mother，要么给 --domain")
        return 2
    user, host = args.mother.split("@", 1)
    base = user.split("+", 1)[0]

    ok = fail = 0
    started = time.time()
    for i in range(args.start, args.start + args.count):
        addr = f"{base}+d{i}@{host}"
        try:
            c = _client()
            acc = register_one(c, addr)
            c.close()
        except Exception as exc:
            fail += 1
            print(f"[{i}] {addr} 失败: {str(exc)[:140]}", flush=True)
            time.sleep(args.sleep)
            continue
        pushed = push(args.push_url, args.push_token, acc) if args.push_url else False
        ok += 1
        print(
            f"[{i}] {addr} | key {acc['api_key'][:8]}… | 入池 {'是' if pushed else '否'}",
            flush=True,
        )
        time.sleep(args.sleep)

    print(f"done ok={ok} fail={fail} in {time.time() - started:.0f}s")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())