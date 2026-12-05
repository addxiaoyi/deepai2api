import httpx
import json

BASE = "http://127.0.0.1:8080/admin/api/v1"
state = json.load(open("/tmp/ic_state.json"))
c = httpx.Client(timeout=90, trust_env=False, follow_redirects=True)
for k, v in state["cookies"].items():
    c.cookies.set(k, v)

r = c.get(BASE + "/accounts/1")
print("GET", r.status_code)
print(json.dumps(r.json(), ensure_ascii=False)[:1200])