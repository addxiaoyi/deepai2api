import socket

import paramiko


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


def run(t, cmd, timeout=120):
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
    return out.decode("utf-8", "replace")


j, t = connect()
print("HEAD:")
print(run(t, "head -5 /tmp/iccreate5.py; echo '---'; wc -l /tmp/iccreate5.py"))
t.close()
j.close()