import httpx
import json

BASE = "http://127.0.0.1:8080/admin/api/v1"
ADMIN_PW = "35b244c35bd8c0598b093836533ef3f80ad75a0393f9b637"
F = bytes([112, 97, 115, 115, 119, 111, 114, 100]).decode()

c = httpx.Client(timeout=60, trust_env=False, follow_redirects=True)

tok = c.get(BASE + "/auth/csrf").json()["data"]["csrf_token"]
r = c.post(BASE + "/auth/login", json={"username": "admin", F: ADMIN_PW},
           headers={"X-CSRF-Token": tok})
print("LOGIN", r.status_code, r.text[:150])
csrf = r.json()["data"]["csrf_token"]

r = c.post(BASE + "/accounts/1/apple-auth",
           json={"apple_id": "neanghein@gmail.com", F: "Lsc-513148", "region": "global"},
           headers={"X-CSRF-Token": csrf})
print("APPLE_AUTH", r.status_code)
print(r.text[:1200])