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


# 直接用本地 curl 拉所有 js 并 grep login
print(run(
    "for f in /tmp/icweb/assets/*.js; do echo \"=== $f\"; grep -oE '(/api/v1/[a-zA-Z0-9/_{}.-]+|login|session|csrf[A-Za-z]*)' \"$f\" | sort -u | head -15; done"
)[:3000])

t.close()
j.close()