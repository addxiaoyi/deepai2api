import httpx
import json

BASE = "http://127.0.0.1:8080/admin/api/v1"
state = json.load(open("/tmp/ic_state.json"))
c = httpx.Client(timeout=90, trust_env=False, follow_redirects=True)
for k, v in state["cookies"].items():
    c.cookies.set(k, v)

CH = state["challenge_id"]
CODE = "078421"

tries = [
    {"challenge_id": CH, "code": CODE},
    {"challenge_id": CH, "code": CODE, "method": "sms"},
    {"challenge_id": CH, "code": CODE, "phone_id": 1},
]
for body in tries:
    r = c.post(BASE + "/accounts/1/apple-auth/verify", json=body,
               headers={"X-CSRF-Token": state["csrf"]})
    print("VERIFY", list(body.keys()), "->", r.status_code, r.text[:700], flush=True)
    if r.status_code < 300:
        break