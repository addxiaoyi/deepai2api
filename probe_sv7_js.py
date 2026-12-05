import re

import httpx

BASE = "https://sv7.cn"
c = httpx.Client(timeout=30, trust_env=False, follow_redirects=True,
                 headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/142.0.0.0 Safari/537.36"})

html = c.get(BASE + "/inbox/L3IDL23zPvELfU-PDo85zg").text
scripts = re.findall(r'<script[^>]+src="([^"]+)"', html)
print("SCRIPTS:", scripts[:10])

found = set()
for src in scripts[:6]:
    url = src if src.startswith("http") else BASE + src
    try:
        js = c.get(url).text
    except Exception as exc:
        print("skip", src, str(exc)[:60])
        continue
    for m in re.findall(r'["\'`](/?api/[a-zA-Z0-9/_\-{}.$:]*)["\'`]', js):
        found.add(m)
print("API PATHS:")
for p in sorted(found)[:40]:
    print(" ", p)