import socket

import paramiko

LOCAL = r"D:\qwq\项目\deepaiapi\verify_key_live.py"
REMOTE = "/opt/deepai2api/scripts/verify_key_live.py"

j = paramiko.SSHClient()
j.set_missing_host_key_policy(paramiko.AutoAddPolicy())
j.connect("103.40.13.103", port=61958, username="add", allow_agent=True, timeout=20)
sock = j.get_transport().open_channel(
    "direct-tcpip", ("86.53.110.34", 22), ("127.0.0.1", 0), timeout=20
)
t = paramiko.Transport(sock)
t.banner_timeout = 20
t.connect(username="root", password="Lsc513148")

sftp = paramiko.SFTPClient.from_transport(t)
sftp.put(LOCAL, REMOTE)
sftp.close()

ch = t.open_session()
ch.settimeout(240)
ch.exec_command(f"cd /opt/deepai2api && .venv/bin/python {REMOTE} > /tmp/keylive.out 2>&1; cat /tmp/keylive.out")
out = b""
while True:
    try:
        d = ch.recv(65536)
        if not d:
            break
        out += d
    except socket.timeout:
        break
ch.close()
t.close()
j.close()
print(out.decode("utf-8", "replace")[:2500])