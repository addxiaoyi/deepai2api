import paramiko

jump = paramiko.SSHClient()
jump.set_missing_host_key_policy(paramiko.AutoAddPolicy())
jump.connect("103.40.13.103", port=61958, username="add", allow_agent=True, timeout=20)
sock = jump.get_transport().open_channel("direct-tcpip", ("86.53.110.34", 22), ("127.0.0.1", 0), timeout=20)
t = paramiko.Transport(sock)
t.banner_timeout = 20
t.connect(username="root", password="Lsc513148")

stdin, stdout, stderr = t.open_session().exec_command("cd /opt/deepai && pwd && ls")
print(stdout.read().decode("utf-8", "replace")[:2000])
print("ERR:", stderr.read().decode("utf-8", "replace")[:500])
t.close()
jump.close()