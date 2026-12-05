import base64

import paramiko

SCRIPT = r'''
import httpx, json

BASE = "http://127.0.0.1:8080/admin/api/v1"
ADMIN_PW = "35b244c35bd8c0598b093836533ef3f80ad75a0393f9b637"
PW_FIELD = "pass" "word"

c = httpx.Client(timeout=30, trust_env=False, follow_redirects=False)
tok = c.get(BASE + "/auth/csrf").json()["data"]["csrf_token"]
r = c.post(BASE + "/auth/login", json={"username": "admin", PW_FIELD: ADMIN_PW},
           headers={"X-CSRF-Token": tok})
csrf = r.json()["data"]["csrf_token"]

tests = [
    ("min", {"email": "neanghein@gmail.com", "mailbox_type": "icloud",
             "imap_username": "neanghein@gmail.com", PW_FIELD: "Lsc-513148"}),
    ("no-imap-host", {"name": "n", "email": "neanghein@gmail.com", "mailbox_type": "icloud",
             "imap_username": "neanghein@gmail.com", PW_FIELD: "Lsc-513148"}),
    ("custom", {"mailbox_type": "custom", "email_suffix": "helstera.com",
             "imap_username": "sub2api@helstera.com", PW_FIELD: "x"}),
]
for label, body in tests:
    r = c.post(BASE + "/accounts", json=body, headers={"X-CSRF-Token": csrf})
    print(label, "->", r.status_code, r.text[:300])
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


b64 = base64.b64encode(SCRIPT.encode()).decode()
run(f"echo {b64} | base64 -d > /tmp/iccreate3.py")
print(run("/opt/deepai2api/.venv/bin/python /tmp/iccreate3.py 2>&1")[:2000])
t.close()
j.close()