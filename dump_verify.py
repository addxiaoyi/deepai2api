import socket

import paramiko

j = paramiko.SSHClient()
j.set_missing_host_key_policy(paramiko.AutoAddPolicy())
j.connect("103.40.13.103", port=61958, username="add", allow_agent=True, timeout=20)
sock = j.get_transport().open_channel(
    "direct-tcpip", ("86.53.110.34", 22), ("127.0.0.1", 0), timeout=20
)
t = paramiko.Transport(sock)
t.banner_timeout = 20
t.connect(username="root", password="Lsc513148")

cmd = (
    "grep -n -A 30 'func (s \\*Server) adminAPIVerifyAppleAuth' /opt/icloud-mail/internal/httpserver/admin_api.go > /tmp/v.txt 2>&1; "
    "sed -n '1,35p' /tmp/v.txt; echo '=== struct ==='; "
    "grep -n -B2 -A 12 'type adminAPIAppleVerifyRequest' /opt/icloud-mail/internal/httpserver/admin_api.go >> /tmp/v.txt 2>&1; tail -20 /tmp/v.txt"
)
ch = t.open_session()
ch.settimeout(60)
ch.exec_command(cmd)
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