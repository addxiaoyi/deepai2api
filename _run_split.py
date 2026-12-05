import paramiko

LOCAL = r"D:\qwq\项目\deepaiapi\scripts\deepai_split_register.py"
REMOTE = "/opt/deepai2api/scripts/deepai_split_register.py"
TOKEN = "d16c4743cd41caee9496d157ab4be906ce66cce0a4581d18adafe1584e084b72"

j = paramiko.SSHClient()
j.set_missing_host_key_policy(paramiko.AutoAddPolicy())
j.connect("103.40.13.103", port=61958, username="add", allow_agent=True, timeout=20)

sock = j.get_transport().open_channel(
    "direct-tcpip", ("86.53.110.34", 22), ("127.0.0.1", 0), timeout=20
)
t = paramiko.Transport(sock)
t.banner_timeout = 20
t.connect(username="root", password="Lsc513148")

sftp = paramiko.SFTPClient.from_transport(t)
sftp.put(LOCAL, REMOTE)
sftp.close()


def run(cmd: str, timeout: int = 600) -> str:
    ch = t.open_session()
    ch.settimeout(timeout)
    ch.exec_command(cmd)
    return ch.makefile("rb").read().decode("utf-8", "replace")


cmd = (
    f"cd /opt/deepai2api && timeout 550 .venv/bin/python scripts/deepai_split_register.py "
    f"--mother neanghein@gmail.com --count 5 "
    f"--push-url http://127.0.0.1:8788 --push-token {TOKEN}"
)
print(run(cmd)[:3000])
t.close()
j.close()