import httpx

TOKEN = "d16c4743cd41caee9496d157ab4be906ce66cce0a4581d18adafe1584e084b72"
c = httpx.Client(timeout=30, trust_env=False)
d = c.get("http://127.0.0.1:8788/api/admin/lines",
           headers={"Authorization": f"Bearer {TOKEN}"}).json()
for line in d.get("lines", []):
    if line.get("id") == "deepai":
        print("deepai:", line.get("stats"))
h = c.get("http://127.0.0.1:8788/health").json()
print("health:", {k: h.get(k) for k in ("ok", "accounts", "keys", "requests")})