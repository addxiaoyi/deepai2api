import paramiko

REMOTE = "/opt/deepai2api"
SCRIPT = r"/opt/deepai2api/scripts/deepai_split_register.py"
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


def run(cmd: str, timeout: int = 600) -> str:
    ch = t.open_session()
    ch.settimeout(timeout)
    ch.exec_command(cmd)
    return ch.makefile("rb").read().decode("utf-8", "replace")


# 1) 先测 star-web.com 是否被接受
probe = r'''
import httpx, random, string
c = httpx.Client(timeout=30, trust_env=False, follow_redirects=True, headers={
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/142.0.0.0 Safari/537.36",
    "Origin": "https://deepai.org", "Referer": "https://deepai.org/",
    "Content-Type": "application/x-www-form-urlencoded"})
c.get("https://deepai.org/")
for i in range(3):
    addr = "probe" + "".join(random.choices(string.ascii_lowercase + string.digits, k=10)) + "@star-web.com"
    r = c.post("https://api.deepai.org/get_user_login_type", data={"email": addr})
    print(addr, "->", r.status_code, (r.text or "")[:150])
'''
open("/tmp/probe_sw.py", "w").write(probe)
print(run("cd /opt/deepai2api && .venv/bin/python /tmp/probe_sw.py")[:800])

t.close()
j.close()