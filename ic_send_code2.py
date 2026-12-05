import httpx
import json

BASE = "http://127.0.0.1:8080/admin/api/v1"
state = json.load(open("/tmp/ic_state.json"))
c = httpx.Client(timeout=90, trust_env=False, follow_redirects=True)
for k, v in state["cookies"].items():
    c.cookies.set(k, v)

body = {
    "challenge_id": state["challenge_id"],
    "method": "sms",
    "phone_id": 1,
}
r = c.post(BASE + "/accounts/1/apple-auth/code", json=body,
           headers={"X-CSRF-Token": state["csrf"]})
print("CODE", r.status_code)
print(r.text[:1200])