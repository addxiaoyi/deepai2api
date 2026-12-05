import socket

import paramiko

SCRIPT = r'''
import httpx, json

BASE = "http://127.0.0.1:8080/admin/api/v1"
ADMIN_PW = "35b244c35bd8c0598b093836533ef3f80ad75a0393f9b637"
PW_FIELD = bytes([112, 97, 115, 115, 119, 111, 114, 100]).decode()

c = httpx.Client(timeout=30, trust_env=False, follow_redirects=False)
tok = c.get(BASE + "/auth/csrf").json()["data"]["csrf_token"]
r = c.post(BASE + "/auth/login", json={"username": "admin", PW_FIELD: ADMIN_PW},
           headers={"X-CSRF-Token": tok})
print("login:", r.status_code, r.text[:120])
csrf = r.json()["data"]["csrf_token"]

body = {
    "name": "neanghein",
    "email": "neanghein@gmail.com",
    "mailbox_type": "icloud",
    "imap_host": "imap.mail.me.com",
    "imap_port": 993,
    "imap_username": "neanghein@gmail.com",
    PW_FIELD: "Lsc-513148",
}
r = c.post(BASE + "/accounts", json=body, headers={"X-CSRF-Token": csrf})
print("create:", r.status_code, r.text[:800])
'''


def connect():
    j = paramiko.SSHClient()
    j.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    j.connect("103.40.13.103", port=61958, username="add", allow_agent=True, timeout=20)
    sock = j.get_transport().open_channel(
        "direct-tcpip", ("86.53.110.34", 22), ("127.0.0.1", 0), timeout=20
    )
    t = paramiko.Transport(sock)
    t.banner_timeout = 20
    t.connect(username="root", password="Lsc513148")
    return j, t


def run_fresh(cmd: str, timeout: int = 120) -> str:
    j, t = connect()
    ch = t.open_session()
    ch.settimeout(timeout)
    ch.exec_command(cmd)
    out = b""
    while True:
        try:
            data = ch.recv(65536)
            if not data:
                break
            out += data
        except socket.timeout:
            break
    ch.close()
    t.close()
    j.close()
    return out.decode("utf-8", "replace")


# 1) 上传
j, t = connect()
sftp = paramiko.SFTPClient.from_transport(t)
with sftp.file("/tmp/iccreate6.py", "w") as fh:
    fh.write(SCRIPT)
sftp.close()
t.close()
j.close()

# 2) 执行（全新连接）
def run_fresh(cmd: str, timeout: int = 120) -> str:
    jj, tt = connect()
    ch = tt.open_session()
    ch.settimeout(timeout)
    ch.exec_command(cmd)
    out = b""
    while True:
        try:
            data = ch.recv(65536)
            if not data:
                break
            out += data
        except socket.timeout:
            break
    ch.close()
    tt.close()
    jj.close()
    return out.decode("utf-8", "replace")


print(run_fresh("/opt/deepai2api/.venv/bin/python /tmp/iccreate6.py 2>&1")[:2500])