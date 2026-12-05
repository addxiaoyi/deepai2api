import base64

import paramiko

PROBE = r'''
import httpx, random, string
c = httpx.Client(timeout=30, trust_env=False, follow_redirects=True, headers={
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/142.0.0.0 Safari/537.36",
    "Origin": "https://deepai.org", "Referer": "https://deepai.org/",
    "Content-Type": "application/x-www-form-urlencoded"})
c.get("https://deepai.org/")
for i in range(3):
    addr = "probe" + "".join(random.choices(string.ascii_lowercase + string.digits, k=10)) + "@star-web.com"
    r = c.post("https://api.deepai.org/get_user_login_type", data={"email": addr})
    print(addr, "->", r.status_code, (r.text or "")[:150])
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


def run(cmd: str, timeout: int = 300) -> str:
    ch = t.open_session()
    ch.settimeout(timeout)
    ch.exec_command(cmd)
    return ch.makefile("rb").read().decode("utf-8", "replace")


b64 = base64.b64encode(PROBE.encode()).decode()
run(f"echo {b64} | base64 -d > /tmp/probe_sw.py")
print(run("cd /opt/deepai2api && .venv/bin/python /tmp/probe_sw.py")[:1000])

t.close()
j.close()