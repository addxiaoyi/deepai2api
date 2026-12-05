import httpx
import json

BASE = "http://127.0.0.1:8080/admin/api/v1"
state = json.load(open("/tmp/ic_state.json"))
c = httpx.Client(timeout=90, trust_env=False, follow_redirects=True)
for k, v in state["cookies"].items():
    c.cookies.set(k, v)

body = {
    "enabled": True,
    "name": "neanghein",
    "email": "neanghein@gmail.com",
    "imap_username": "neanghein@gmail.com",
    "imap_password": "nmqc-aaia-dzbv-ezay",
    "imap_host": "imap.mail.me.com",
    "imap_port": 993,
}
r = c.put(BASE + "/accounts/1", json=body,
          headers={"X-CSRF-Token": state["csrf"]})
print("PUT", r.status_code)
print(r.text[:600])

r = c.get(BASE + "/accounts/1")
d = r.json().get("data", {})
print("acct:", d.get("imap_host"), d.get("imap_username"), d.get("last_sync_status"),
      d.get("last_sync_error", "")[:80])