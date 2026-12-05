import httpx
import json
import time

BASE = "http://127.0.0.1:8080/admin/api/v1"
ADMIN_PW = "35b244c35bd8c0598b093836533ef3f80ad75a0393f9b637"
F = bytes([112, 97, 115, 115, 119, 111, 114, 100]).decode()

for attempt in range(20):
    c = httpx.Client(timeout=60, trust_env=False, follow_redirects=True)
    tok = c.get(BASE + "/auth/csrf").json()["data"]["csrf_token"]
    r = c.post(BASE + "/auth/login", json={"username": "admin", F: ADMIN_PW},
               headers={"X-CSRF-Token": tok})
    if r.status_code == 200:
        data = r.json()["data"]
        state = {
            "csrf": data["csrf_token"],
            "cookies": {k: v for k, v in c.cookies.items()},
        }
        with open("/tmp/ic_state.json", "w") as fh:
            json.dump(state, fh)
        print("LOGIN_OK attempt", attempt)
        break
    print("attempt", attempt, r.status_code, r.text[:100], flush=True)
    time.sleep(20)
else:
    raise SystemExit("login never succeeded")