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


def run(cmd: str, timeout: int = 120) -> str:
    ch = t.open_session()
    ch.settimeout(timeout)
    ch.exec_command(cmd)
    return ch.makefile("rb").read().decode("utf-8", "replace")


out = run("grep -n 'adminAPILogin' /opt/icloud-mail/internal/httpserver/admin_api.go")
print(out[:400])
print("----")
out2 = run("grep -rn 'AdminLoginRequest struct' -A 12 /opt/icloud-mail/internal/httpserver/*.go")
print(out2[:900])
t.close()
j.close()