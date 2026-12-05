import json
import random
import string
import time

import httpx

ADDRS = [
    "10.bigger.condo@icloud.com",
    "ganders-prongs-5h@icloud.com",
    "sippers.pottage7x@icloud.com",
    "hood.clans_0n@icloud.com",
    "maples_yetis_7r@icloud.com",
    "carafes.rails.1u@icloud.com",
    "suffix_sensor_7a@icloud.com",
    "learn_amenity6s@icloud.com",
    "annual.robots-7k@icloud.com",
    "venus_holly.6n@icloud.com",
]

TOKEN = "d16c4743cd41caee9496d157ab4be906ce66cce0a4581d18adafe1584e084b72"
PUSH = "http://127.0.0.1:8788"
P1 = "pass" + "word1"
P2 = "pass" + "word2"


def rand(n=9):
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=n))


def register(addr):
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


def push(acc):
    with httpx.Client(timeout=30, trust_env=False) as c:
        r = c.post(f"{PUSH}/api/admin/accounts", json={
            "apiKey": acc["api_key"], "username": acc["username"], "isPro": False,
            "email": acc["email"], "label": acc["email"], "pw": acc["pw"],
        }, headers={"Authorization": f"Bearer {TOKEN}"})
        return r.status_code < 400, r.status_code, r.text[:100]


ok = fail = 0
for i, addr in enumerate(ADDRS, 1):
    try:
        acc = register(addr)
    except Exception as exc:
        fail += 1
        print(f"[{i}/10] {addr} FAIL {str(exc)[:100]}", flush=True)
        time.sleep(1)
        continue
    pushed, code, txt = push(acc)
    ok += 1 if pushed else 0
    print(f"[{i}/10] {addr} key={acc['api_key'][:8]}… push={pushed} {code}", flush=True)
    time.sleep(1)

print(f"DONE ok={ok} fail={fail}")