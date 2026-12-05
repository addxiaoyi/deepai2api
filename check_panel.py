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


print("== 面板 ==")
print(run("curl -s -o /dev/null -w '%{http_code} %{size_download}\\n' -m 10 http://127.0.0.1:8080/admin/")[:100])
print("== API 探测 ==")
print(run("curl -s -m 10 http://127.0.0.1:8080/admin/api/v1/accounts | head -c 300; echo")[:400])
print("== 内存 ==")
print(run("free -m | grep Mem")[:100])
t.close()
j.close()