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


def run(cmd: str, timeout: int = 900) -> str:
    ch = t.open_session()
    ch.settimeout(timeout)
    ch.exec_command(cmd)
    return ch.makefile("rb").read().decode("utf-8", "replace")


# 1) 造 .env，端口改成 8080 避开 deepai 网关的 8788
setup = (
    "cd /opt/icloud-mail && cp -n .env.example .env && "
    "sed -i 's/^ICLOUD_API_PORT=.*/ICLOUD_API_PORT=8080/' .env && "
    "grep -E '^ICLOUD_API_PORT|^ICLOUD_API_ADMIN_PATH' .env"
)
print("== .env ==")
print(run(setup)[:400])

# 2) 拉镜像（可能较久）
print("== pull ==")
print(run("cd /opt/icloud-mail && docker-compose pull 2>&1 | tail -8")[:1500])

t.close()
j.close()