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


print("== openapi.yaml 里的 login/auth 路径 ==")
print(run(
    "grep -nE '^\\s{2}/' /opt/icloud-mail/docs/openapi.yaml | grep -iE 'login|session|auth|token' | head -10"
)[:800])

print("\n== 所有 admin 路径（前 30）==")
print(run(
    "grep -oE '^  /[a-zA-Z0-9/_{}.-]+' /opt/icloud-mail/docs/openapi.yaml | head -30"
)[:1200])

t.close()
j.close()