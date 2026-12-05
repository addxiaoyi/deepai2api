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


txt = run("grep -n -A 8 'securitySchemes:' /opt/icloud-mail/docs/openapi.yaml")
print(txt[:1200])

# 搜索 openapi 所有 /api/v1 下的 post 且 operationId 含 admin
print("== post 的 admin 操作 ==")
import re
for m in re.finditer(r"operationId: (\w+Admin\w*)", txt):
    print(m.group(1))
t.close()
j.close()