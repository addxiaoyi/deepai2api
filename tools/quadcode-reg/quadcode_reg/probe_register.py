"""枚举注册端点：找"存在但要参数"的那一个（400/422 且带 required）。"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0.0.0 Safari/537.36"

HOSTS = ["https://api.neteragen.ai", "https://quadcode.ai"]
PATHS = [
    "/engine/v1/register",
    "/engine/v1/signup",
    "/engine/v1/sign-up",
    "/engine/v1/registration",
    "/engine/v1/users/register",
    "/engine/v1/users/signup",
    "/engine/v1/users",
    "/engine/v1/account/register",
    "/engine/v1/auth/register",
    "/engine/v1/auth/signup",
    "/engine/v1/auth/sign-up",
    "/api/register",
    "/api/signup",
    "/api/sign-up",
    "/api/auth/register",
    "/api/auth/signup",
    "/api/auth/sign-up",
    "/api/user/register",
    "/api/users/register",
    "/api/v1/register",
    "/api/engine/register",
]

PAYLOAD = {
    "login": "probe@example.com",
    "email": "probe@example.com",
    "password": "Xq7#mZ2vLp9!aBx",
    "first_name": "Probe",
    "last_name": "User",
}


def post(url: str, payload: dict, timeout: float = 8.0) -> tuple[int, str]:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"User-Agent": UA, "Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read(300).decode("utf-8", "ignore")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(300).decode("utf-8", "ignore")
    except Exception as exc:  # noqa: BLE001
        return 0, str(exc)[:60]


def main() -> int:
    found = []
    for host in HOSTS:
        for path in PATHS:
            code, body = post(host + path, PAYLOAD)
            body_flat = " ".join(body.split())
            if code in (0, 404, 405):
                continue
            print(f"{code:4} {host + path:52} {body_flat[:90]}")
            if code in (400, 422) or "required" in body_flat.lower():
                found.append(host + path)
    print("\n候选注册端点:", found or "（无）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())