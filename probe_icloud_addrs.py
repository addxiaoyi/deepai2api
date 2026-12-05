import httpx

ADDRS = [
    "10.bigger.condo@icloud.com",
    "ganders-prongs-5h@icloud.com",
    "sippers.pottage7x@icloud.com",
    "hood.clans_0n@icloud.com",
    "maples_yetis_7r@icloud.com",
    "carafes.rails.1u@icloud.com",
    "suffix_sensor_7a@icloud.com",
    "learn_amenity6s@icloud.com",
    "annual.robots-7k@icloud.com",
    "venus_holly.6n@icloud.com",
]

c = httpx.Client(
    timeout=30,
    trust_env=False,
    follow_redirects=True,
    headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/142.0.0.0 Safari/537.36",
        "Origin": "https://deepai.org",
        "Referer": "https://deepai.org/",
        "Content-Type": "application/x-www-form-urlencoded",
    },
)
c.get("https://deepai.org/")

for a in ADDRS:
    r = c.post("https://api.deepai.org/get_user_login_type", data={"email": a})
    print(a, "->", r.status_code, (r.text or "")[:120])