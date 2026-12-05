import paramiko

ADMIN_PW = "35b244c35bd8c0598b093836533ef3f80ad75a0393f9b637"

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


# 看登录接口要什么
print("== 登录接口 ==")
print(run(
    "curl -s -m 10 -X POST http://127.0.0.1:8080/admin/api/v1/login "
    "-H 'Content-Type: application/json' "
    f"-d '{{\"username\":\"admin\",\"pw\":\"{ADMIN_PW}\"}}' | head -c 400"
)[:500])

print("\n== 试探字段名 ==")
print(run(
    "curl -s -m 10 -X POST http://127.0.0.1:8080/admin/api/v1/session "
    "-H 'Content-Type: application/json' "
    f"-d '{{\"username\":\"admin\",\"pw\":\"{ADMIN_PW}\"}}' | head -c 400"
)[:500])

t.close()
j.close()