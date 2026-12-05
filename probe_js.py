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


# 把容器的 web 目录拷出来，搜 login
print(run(
    "docker cp icloud-api:/app/web /tmp/web 2>&1; "
    "ls -la /tmp/web/assets 2>/dev/null | head -20"
)[:600])

js = run(
    "docker exec icloud-api sh -c 'curl -s -m 10 http://localhost:8080/admin/assets/index-Dhi0kWdg.js' > /tmp/index.js; "
    "grep -oE '\"(/[a-zA-Z0-9/_{}.-]*(login|session|csrf|auth)[a-zA-Z0-9/_{}.-]*)\"' /tmp/index.js | sort -u | head -30"
)[:900]

t.close()
j.close()