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


txt = run("sed -n '/^  \\/api\\/v1\\/accounts:/,/^  \\/api\\/v1\\/accounts\\/proxy-test:/p' /opt/icloud-mail/docs/openapi.yaml")
# 找 post 参数/请求体
import re
seg = txt[txt.find("post:"):]
for m in re.findall(r"- name: (\w+)[^\\n]*", seg):
    print(m)
print("---- post 请求 schema ----")
i = seg.find("requestBody")
if i>=0: print(seg[i:i+900])
t.close()
j.close()