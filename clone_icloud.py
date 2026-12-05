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


def run(cmd: str, timeout: int = 300) -> str:
    ch = t.open_session()
    ch.settimeout(timeout)
    ch.exec_command(cmd)
    return ch.makefile("rb").read().decode("utf-8", "replace")


print(run("rm -rf /opt/icloud-mail && git clone --depth 1 https://github.com/t508708/icloud-mail /opt/icloud-mail 2>&1 | tail -3"))
print("== 文件 ==")
print(run("ls /opt/icloud-mail")[:600])
print("== compose 端口 ==")
print(run("grep -nE 'ports|8788|5432' /opt/icloud-mail/compose.yaml | head -20")[:800])
print("== .env.example ==")
print(run("head -30 /opt/icloud-mail/.env.example")[:800])
t.close()
j.close()