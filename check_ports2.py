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


print("== 8080/1993 占用 ==")
print(run("ss -lntp 2>/dev/null | grep -E ':(8080|1993) ' | head -5")[:400] or "  空闲")
print("== compose postgres 段 ==")
print(run("sed -n '/postgres:/,/^$/p' /opt/icloud-mail/compose.yaml | head -30")[:1200])
print("== .env.example 内容 ==")
print(run("cat /opt/icloud-mail/.env.example 2>/dev/null | head -40")[:800])
t.close()
j.close()