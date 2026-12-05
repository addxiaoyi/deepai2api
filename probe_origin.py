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


def run(cmd: str, timeout: int = 60) -> str:
    ch = t.open_session()
    ch.settimeout(timeout)
    ch.exec_command(cmd)
    return ch.makefile("rb").read().decode("utf-8", "replace")


print(run("grep -rn 'func originFailureReason' /opt/icloud-mail/internal/httpserver/ | head")[:300])
print("\n== 实现 ==")
print(run("grep -rn -A 30 'func originFailureReason' /opt/icloud-mail/internal/httpserver/*.go")[:1200])
t.close()
j.close()