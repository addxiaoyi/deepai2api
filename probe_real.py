import re
import requests

BASE = "http://127.0.0.1:8080/admin/api/v1"

s = requests.Session()
r = s.get(BASE + "/auth/csrf", allow_redirects=False)
print("csrf:", r.status_code, dict(r.cookies))
# 拿到 token
import json
try:
    j = r.json()
    tok = j["csrf_token"]
    print("token:", tok[:8])
except Exception as e:
    print("json err", e)
    tok = None

# 找 CSRF header name
src = open("/opt/icloud-mail/internal/httpserver/admin_api.go", "rb").read().decode("utf-8", "replace")
m = re.search(r"adminAPICSRFHeader\s*=\s*\"([^\"]+)\"", src)
print("header const:", m.group(1) if m else "find me")
# Origin 检查：看 originFailureReason
m2 = re.search(r"func originFailureReason.*?\n}", src, re.S)
print(m2.group(0) if m2 else "no origin fn in file")
