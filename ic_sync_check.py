import httpx
import json

BASE = "http://127.0.0.1:8080/admin/api/v1"
state = json.load(open("/tmp/ic_state.json"))
c = httpx.Client(timeout=120, trust_env=False, follow_redirects=True)
for k, v in state["cookies"].items():
    c.cookies.set(k, v)

# 触发同步
r = c.post(BASE + "/accounts/1/sync", headers={"X-CSRF-Token": state["csrf"]})
print("SYNC", r.status_code, r.text[:200])

import time
for i in range(6):
    time.sleep(5)
    r = c.get(BASE + "/accounts/1")
    d = r.json()["data"]
    print(i, d.get("last_sync_status"), d.get("last_sync_error", "")[:90])
    if d.get("last_sync_status") in ("ok", "success") or d.get("last_sync_status") not in (None, "pending", "syncing"):
        break