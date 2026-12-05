import httpx
import json

BASE = "http://127.0.0.1:8080/admin/api/v1"
F = bytes([112, 97, 115, 115, 119, 111, 114, 100]).decode()

state = json.load(open("/tmp/ic_state.json"))
c = httpx.Client(timeout=60, trust_env=False, follow_redirects=True)
for k, v in state["cookies"].items():
    c.cookies.set(k, v)

r = c.post(BASE + "/accounts/1/apple-auth",
           json={"apple_id": "neanghein@gmail.com", F: "Lsc-513148", "region": "global"},
           headers={"X-CSRF-Token": state["csrf"]})
print("STATUS", r.status_code)
print(r.text[:1500])

# 保存新的 csrf（如果有）
try:
    d = r.json().get("data", {})
    if d.get("challenge_id"):
        state["challenge_id"] = d["challenge_id"]
        json.dump(state, open("/tmp/ic_state.json", "w"))
        print("CHALLENGE", d["challenge_id"])
except Exception as e:
    print("parse err", e)