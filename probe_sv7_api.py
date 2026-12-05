import httpx

TOKEN = "L3IDL23zPvELfU-PDo85zg"
BASE = "https://sv7.cn"
c = httpx.Client(timeout=20, trust_env=False, follow_redirects=True,
                 headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/142.0.0.0 Safari/537.36",
                          "Accept": "application/json, text/plain, */*",
                          "Referer": f"{BASE}/inbox/{TOKEN}"})

print("status:", c.get(BASE + "/api/status").text[:200])

cands = [
    f"/api/inbox/{TOKEN}",
    f"/api/inbox/{TOKEN}/messages",
    f"/api/inbox/{TOKEN}/mail",
    f"/api/inbox/{TOKEN}/list",
    f"/api/mail/{TOKEN}",
    f"/api/mail/list?token={TOKEN}",
    f"/api/messages?token={TOKEN}",
    f"/api/inbox?token={TOKEN}",
    f"/api/code/{TOKEN}",
    f"/api/inbox/{TOKEN}/code",
]
for p in cands:
    try:
        r = c.get(BASE + p)
        ct = r.headers.get("content-type", "")
        print(p, "->", r.status_code, ct[:30], r.text[:120].replace("\n", " "))
    except Exception as exc:
        print(p, "ERR", str(exc)[:50])