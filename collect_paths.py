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


# 1) openapi 里所有 api 路径（去参数）
paths = set()
import re
txt = run("cat /opt/icloud-mail/docs/openapi.yaml")
for m in re.findall(r"^  /api/v1/[a-zA-Z0-9/{}_-]+", txt, re.M):
    paths.add(m)
print("== openapi 全部 api 路径 ==")
for p in sorted(paths):
    print(p)

# 2) JS 资产找登录 fetch
print("\n== JS 里出现 login 的字符串 ==")
js = run("docker exec icloud-api sh -c 'curl -s -m 10 http://localhost:8080/admin/assets/index-Dhi0kWdg.js | grep -oE \"(/api/v1/[a-zA-Z0-9/{}_-]+|login|session|csrf)\" | sort -u'")[:800]
print(js)

t.close()
j.close()