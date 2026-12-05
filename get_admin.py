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


print("== admin 密码 ==")
print(run("docker exec icloud-api cat /app/keys/admin-password")[:200])
print("== admin 路径 ==")
print(run("docker exec icloud-api cat /app/keys/admin-path")[:100])
print("== 版本 ==")
print(run("docker exec icloud-api sh -c 'cat /app/VERSION 2>/dev/null || icloud-api -version 2>&1 | head -2'")[:200])

t.close()
j.close()