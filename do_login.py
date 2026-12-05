import base64

import paramiko

LOGIN_SCRIPT = r'''
import httpx, json

BASE = "http://127.0.0.1:8080/admin/api/v1"
ADMIN_PW = "35b244c35bd8c0598b093836533ef3f80ad75a0393f9b637"

c = httpx.Client(timeout=20, trust_env=False, follow_redirects=False)

# 1) 拿 CSRF
r = c.get(BASE + "/auth/csrf")
tok = r.json()["csrf_token"]
print("csrf:", r.status_code, tok[:8])

# 2) 登录
r = c.post(
    BASE + "/auth/login",
    json={"username": "admin", "pw": ADMIN_PW},
    headers={"X-CSRF-Token": tok},
)
print("login:", r.status_code, r.text[:300])
print("cookies:", {k: v[:12] for k, v in c.cookies.items()})

if r.status_code == 200:
    # 3) 验证会话
    r2 = c.get(BASE + "/dashboard/summary")
    print("summary:", r2.status_code, r2.text[:400])
'''

j = paramiko.SSHClient()
j.set_missing_host_key_policy(paramiko.AutoAddPolicy())
j.connect("103.40.13.103", port=61958, username="add", allow_agent=True, timeout=20)
sock = j.get_transport().open_channel(
    "direct-tcpip", ("86.53.110.34", 22), ("127.0.0.1", 0), timeout=20
)
t = paramiko.Transport(sock)
t.banner_timeout = 20
t.connect(username="root", password="Lsc513148")


def run(cmd: str, timeout: int = 120) -> str:
    ch = t.open_session()
    ch.settimeout(timeout)
    ch.exec_command(cmd)
    return ch.makefile("rb").read().decode("utf-8", "replace")


b64 = base64.b64encode(LOGIN_SCRIPT.encode()).decode()
run(f"echo {b64} | base64 -d > /tmp/iclogin.py")
print(run("cd /opt/icloud-mail && python3 /tmp/iclogin.py 2>&1 || /opt/deepai2api/.venv/bin/python /tmp/iclogin.py 2>&1")[:1500])
t.close()
j.close()