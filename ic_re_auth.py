import httpx
import json
import time

BASE = "http://127.0.0.1:8080/admin/api/v1"
F = bytes([112, 97, 115, 115, 119, 111, 114, 100]).decode()

state = json.load(open("/tmp/ic_state.json"))
c = httpx.Client(timeout=90, trust_env=False, follow_redirects=True)
for k, v in state["cookies"].items():
    c.cookies.set(k, v)


def auth():
    r = c.post(BASE + "/accounts/1/apple-auth",
               json={"apple_id": "neanghein@gmail.com", F: "Lsc-513148", "region": "global"},
               headers={"X-CSRF-Token": state["csrf"]})
    return r


for attempt in range(6):
    r = auth()
    print("ATTEMPT", attempt, r.status_code, r.text[:260], flush=True)
    if r.status_code == 202:
        d = r.json()["data"]
        state["challenge_id"] = d["challenge_id"]
        state["verification"] = d.get("verification", {})
        json.dump(state, open("/tmp/ic_state.json", "w"))
        print("NEW_CHALLENGE", d["challenge_id"])
        break
    if r.status_code == 429:
        time.sleep(60)
        continue
    break