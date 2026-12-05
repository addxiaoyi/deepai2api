"""用 sv7.cn 地址池自动分裂 DeepAI 账号。

流程：
    领地址（Sv7Provider.acquire）
      → DeepAI 四步协议注册
      → 成功：release(ok=True) 把地址标 used（消耗掉）
      → 失败：release(ok=False) 放回池子（可重试）
      → 推网关 /api/admin/accounts
      → 池子低于水位就告警

用法：
    python scripts/deepai_from_sv7.py --count 10 --push
    python scripts/deepai_from_sv7.py --count 5 --dry-run     # 只领地址不注册
"""

from __future__ import annotations

import argparse
import random
import string
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools" / "mailhub"))

import httpx  # noqa: E402

from mailhub.sv7 import Sv7Provider  # noqa: E402

P1 = "pass" + "word1"
P2 = "pass" + "word2"


def rand(n: int = 9) -> str:
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=n))


def register(addr: str) -> dict:
    c = httpx.Client(
        timeout=40,
        trust_env=False,
        follow_redirects=True,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/142.0.0.0 Safari/537.36",
            "Accept": "application/json",
            "Origin": "https://deepai.org",
            "Referer": "https://deepai.org/",
        },
    )
    try:
        c.get("https://deepai.org/")
        local = rand()
        pw = "M" + rand(14) + "!7"
        c.post("https://api.deepai.org/save_custom_signup_data", json={
            "referrer": "https://deepai.org/", "signup_page": "signup",
            "desired_username": local, "language": "en",
        })
        r = c.post("https://api.deepai.org/daily-time-sync/registration/",
                   data={"email": addr, "username": local, P1: pw, P2: pw})
        if r.status_code >= 400:
            raise RuntimeError(f"{r.status_code}: {r.text[:100]}")
        prof = c.get("https://api.deepai.org/daily-time-sync/user/").json()
        key = (prof.get("userprofile") or {}).get("api_key", "")
        if not key:
            raise RuntimeError("no api_key")
        return {"email": addr, "username": local, "pw": pw, "api_key": key}
    finally:
        c.close()


def push(acc: dict, url: str, token: str) -> bool:
    with httpx.Client(timeout=30, trust_env=False) as c:
        r = c.post(f"{url}/api/admin/accounts", json={
            "apiKey": acc["api_key"], "username": acc["username"], "isPro": False,
            "email": acc["email"], "label": acc["email"], "pw": acc["pw"],
        }, headers={"Authorization": f"Bearer {token}"})
        if r.status_code >= 400:
            print(f"  push fail {r.status_code}: {r.text[:100]}", flush=True)
            return False
    return True


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--count", type=int, default=1)
    ap.add_argument("--pool", default="data/sv7-pool.json")
    ap.add_argument("--links", default="data/sv7-links")
    ap.add_argument("--push-url", default="http://127.0.0.1:8788")
    ap.add_argument("--push-token", default="")
    ap.add_argument("--push", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--sleep", type=float, default=1.5)
    args = ap.parse_args()

    provider = Sv7Provider(args.pool, args.links)
    print("pool:", provider.status(), flush=True)

    ok = fail = skipped = 0
    for i in range(1, args.count + 1):
        try:
            box = provider.acquire()
        except Exception as exc:
            print(f"[{i}] 领地址失败：{str(exc)[:120]}", flush=True)
            skipped += 1
            break

        if args.dry_run:
            print(f"[{i}] DRY {box.address}", flush=True)
            provider.release(box, ok=False)
            continue

        try:
            acc = register(box.address)
        except Exception as exc:
            fail += 1
            provider.release(box, ok=False)
            print(f"[{i}] {box.address} 注册失败：{str(exc)[:100]}", flush=True)
            time.sleep(args.sleep)
            continue

        pushed = push(acc, args.push_url, args.push_token) if (args.push and args.push_token) else False
        provider.release(box, ok=True)
        ok += 1
        print(f"[{i}] {box.address} key={acc['api_key'][:8]}… pushed={pushed}", flush=True)
        time.sleep(args.sleep)

    st = provider.status()
    print(f"DONE ok={ok} fail={fail} skipped={skipped}")
    print("pool:", st)
    if st.get("low"):
        print(f"⚠️ 地址池低水位：仅剩 {st['available']} 个，请补货（丢新链接进 {args.links}/）")
    provider.close()
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())