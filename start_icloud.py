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


print("== up ==")
print(run("cd /opt/icloud-mail && docker-compose up -d 2>&1 | tail -10", 600)[:1200])

print("== ps ==")
print(run("cd /opt/icloud-mail && docker-compose ps 2>&1 | tail -8", 120)[:800])

print("== healthz ==")
print(run("sleep 15; curl -s -m 10 http://127.0.0.1:8080/healthz; echo", 120)[:300])

t.close()
j.close()