import base64

import paramiko

SCRIPT = r'''
import re
src = open("/opt/icloud-mail/docs/openapi.yaml", encoding="utf-8").read()
i = src.find("AdminCreateAccountRequest:")
print(src[i:i+3000])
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


def run(cmd: str, timeout: int = 60) -> str:
    ch = t.open_session()
    ch.settimeout(timeout)
    ch.exec_command(cmd)
    return ch.makefile("rb").read().decode("utf-8", "replace")


b64 = base64.b64encode(SCRIPT.encode()).decode()
run(f"echo {b64} | base64 -d > /tmp/schema.py")
print(run("/opt/deepai2api/.venv/bin/python /tmp/schema.py 2>&1")[:3200])
t.close()
j.close()