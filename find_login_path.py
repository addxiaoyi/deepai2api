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


def run(cmd: str, timeout: int = 180) -> str:
    ch = t.open_session()
    ch.settimeout(timeout)
    ch.exec_command(cmd)
    return ch.makefile("rb").read().decode("utf-8", "replace")


# 从 OpenAPI 里找登录路径
print("== OpenAPI ==")
print(run("curl -s -m 15 http://127.0.0.1:8080/openapi.json | head -c 500")[:600])
print("\n== /docs/ ==")
print(run("curl -s -o /dev/null -w '%{http_code}\\n' -m 10 http://127.0.0.1:8080/docs/")[:60])
print("\n== 仓库里的 openapi ==")
print(run("ls /opt/icloud-mail/docs/ | head; grep -oE '\"/[a-z0-9/_{}-]*(login|session|auth)[a-z0-9/_{}-]*\"' /opt/icloud-mail/docs/openapi.yaml 2>/dev/null | sort -u | head -10")[:800])
t.close()
j.close()