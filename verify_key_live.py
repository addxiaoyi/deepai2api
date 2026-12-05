import httpx

TOKEN = "d16c4743cd41caee9496d157ab4be906ce66cce0a4581d18adafe1584e084b72"
c = httpx.Client(timeout=60, trust_env=False)

# 从网关拿一个 iCloud 注册的账号
r = c.get("http://127.0.0.1:8788/api/admin/accounts",
          headers={"Authorization": f"Bearer {TOKEN}"}, params={"line": "deepai"})
data = r.json()
items = data.get("accounts") or data.get("data") or []
target = None
for it in items:
    if "icloud.com" in str(it.get("email", "")):
        target = it
        break
print("picked:", target.get("email") if target else None)
if not target:
    print("sample keys:", list(items[0].keys()) if items else "empty")
    raise SystemExit(0)

key = target.get("apiKey") or target.get("api_key")
# 调 DeepAI 的账户信息接口验证 key 有效
v = c.get("https://api.deepai.org/my_account", headers={"api-key": key})
print("my_account:", v.status_code, v.text[:300])