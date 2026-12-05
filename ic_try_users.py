import httpx
import json
import time

BASE = "http://127.0.0.1:8080/admin/api/v1"
state = json.load(open("/tmp/ic_state.json"))
c = httpx.Client(timeout=120, trust_env=False, follow_redirects=True)
for k, v in state["cookies"].items():
    c.cookies.set(k, v)

for user in ("neanghein@icloud.com", "neanghein@me.com"):
    body = {
        "enabled": True,
        "name": "neanghein",
        "email": "neanghein@gmail.com",
        "imap_username": user,
        "imap_password": "nmqc-aaia-dzbv-ezay",
        "imap_host": "imap.mail.me.com",
        "imap_port": 993,
    }
    r = c.put(BASE + "/accounts/1", json=body, headers={"X-CSRF-Token": state["csrf"]})
    print("SET", user, r.status_code)
    r = c.post(BASE + "/accounts/1/sync", headers={"X-CSRF-Token": state["csrf"]})
    print("  sync", r.status_code)
    time.sleep(6)
    d = c.get(BASE + "/accounts/1").json()["data"]
    acc = d.get("account", d)
    print("  status:", acc.get("last_sync_status"), "|", (acc.get("last_sync_error") or "")[:90])