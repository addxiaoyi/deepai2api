import httpx

TOKEN = "L3IDL23zPvELfU-PDo85zg"
MB = 149070
BASE = "https://sv7.cn"
c = httpx.Client(timeout=20, trust_env=False, follow_redirects=True,
                 headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/142.0.0.0 Safari/537.36",
                          "Accept": "application/json",
                          "Referer": f"{BASE}/inbox/{TOKEN}"})

cands = [
    f"/api/inbox/{TOKEN}/mails",
    f"/api/inbox/{TOKEN}/emails",
    f"/api/inbox/{TOKEN}/latest",
    f"/api/inbox/{TOKEN}/detail",
    f"/api/inbox/{TOKEN}?page=1",
    f"/api/inbox/{TOKEN}?include=1",
    f"/api/mailbox/{MB}",
    f"/api/mailbox/{MB}/messages",
    f"/api/mailbox/{MB}/mails",
    f"/api/mailboxes/{MB}/messages",
]
for p in cands:
    try:
        r = c.get(BASE + p)
        print(p, "->", r.status_code, r.text[:160].replace("\n", " "))
    except Exception as exc:
        print(p, "ERR", str(exc)[:50])