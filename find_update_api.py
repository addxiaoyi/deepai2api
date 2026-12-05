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

cmd = "grep -rn 'PUT.*accounts\\|PATCH.*accounts\\|UpdateAccount\\|accounts/{id}' /opt/icloud-mail/internal/httpserver/*.go | grep -i 'HandleFunc\\|router\\|group' > /tmp/g3.txt 2>&1; cat /tmp/g3.txt"
ch = t.open_session()
ch.settimeout(90)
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
print(out.decode("utf-8", "replace")[:2000])