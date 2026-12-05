import paramiko

REMOTE = "/opt/deepai2api"

j = paramiko.SSHClient()
j.set_missing_host_key_policy(paramiko.AutoAddPolicy())
j.connect(
    "103.40.13.103",
    port=61958,
    username="add",
    allow_agent=True,
    timeout=20,
)

sock = j.get_transport().open_channel(
    "direct-tcpip", ("86.53.110.34", 22), ("127.0.0.1", 0), timeout=20
)
t = paramiko.Transport(sock)
t.banner_timeout = 20
t.connect(username="root", password="Lsc513148")

sftp = paramiko.SFTPClient.from_transport(t)
sftp.put(r"D:\qwq\项目\deepaiapi\scripts\_probe_apple_dom.py", REMOTE + "/scripts/_probe_apple_dom.py")
sftp.close()


def run(cmd: str, timeout: int = 300) -> str:
    ch = t.open_session()
    ch.settimeout(timeout)
    ch.exec_command(cmd)
    return ch.makefile("rb").read().decode("utf-8", "replace")


# 不带任何引号/管道，避免 shell 解析问题
run("cd " + REMOTE + " && timeout 280 .venv/bin/python scripts/_probe_apple_dom.py > /tmp/apidom.log 2>&1")
print(run("cat /tmp/apidom.log")[:2500])

t.close()
j.close()