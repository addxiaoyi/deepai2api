import httpx

BASE = "https://sv7.cn/inbox/L3IDL23zPvELfU-PDo85zg"

c = httpx.Client(timeout=30, trust_env=False, follow_redirects=True,
                 headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/142.0.0.0 Safari/537.36"})

r = c.get(BASE)
print("PAGE", r.status_code, len(r.text))
print("CT:", r.headers.get("content-type"))
print(r.text[:1500])
print("=" * 40)
# 猜 API 端点
for path in ("/api/messages", "/api/inbox", "/messages", "/api/v1/messages"):
    try:
        rr = c.get(BASE.rstrip("/") + path)
        print(path, rr.status_code, rr.text[:200])
    except Exception as exc:
        print(path, "ERR", str(exc)[:60])