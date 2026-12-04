"""打码平台识别器：给一个 API key，逐个平台探测它到底属于哪家。

背景：用户给了一个 32 位十六进制的 key，不知道是哪家的。手工试了六个平台全不认，
所以把这套流程固化成工具 —— 下次拿到 key 先跑一遍，省得来回猜。

用法：
    python tools/captchahub/probe.py --key 7a0b...
    python tools/captchahub/probe.py --key ... --json

判定逻辑：
    · 2captcha 兼容平台：POST /getBalance {clientKey} → 200 + 有 balance/errorId=0 即命中
    · 自有协议平台：各自的探测路径写在 PLATFORMS 里
    · DNS 解析不了的直接标 unreachable（不是 key 的问题，是平台挂了）
"""

from __future__ import annotations

import argparse
import json as jsonlib
import socket
import sys
from dataclasses import dataclass, field
from typing import Any

import httpx


@dataclass(slots=True)
class Platform:
    name: str
    base: str
    path: str = "/getBalance"
    kind: str = "2captcha"          # 2captcha | custom
    extra: dict[str, Any] = field(default_factory=dict)
    tencent: str = ""                # 该平台腾讯任务类型（空 = 不支持）

    def probe(self, key: str, timeout: float = 15.0) -> dict[str, Any]:
        host = self.base.split("//")[-1].split("/")[0]
        try:
            socket.gethostbyname(host)
        except Exception:
            return {"platform": self.name, "status": "unreachable", "detail": f"{host} 解析失败"}

        client = httpx.Client(timeout=timeout, trust_env=False, follow_redirects=True)
        try:
            if self.kind == "2captcha":
                resp = client.post(self.base + self.path, json={"clientKey": key, **self.extra})
            else:
                resp = client.post(
                    self.base + self.path,
                    json={"token": key, **self.extra},
                    headers={"Authorization": f"Bearer {key}"} if self.extra.get("_bearer") else {},
                )
        except Exception as exc:  # noqa: BLE001
            return {"platform": self.name, "status": "error", "detail": str(exc)[:120]}
        finally:
            client.close()

        body = (resp.text or "")[:300]
        verdict = _verdict(self.name, resp.status_code, body)
        return {"platform": self.name, "status": verdict, "http": resp.status_code, "detail": body[:160]}


def _verdict(name: str, code: int, body: str) -> str:
    """把各家五花八门的错误串归一成 valid / invalid / unknown。"""
    low = body.lower()
    if name == "everyinfra":
        if code == 401:
            return "invalid"
        if code in (200, 202, 402, 422, 429):
            return "valid"
        return "unknown"
    if code == 200:
        if "does_not_exist" in low or "invalid" in low or "密钥错误" in body or "token有误" in body:
            return "invalid"
        return "valid"
    if "does_not_exist" in low or "invalid" in low or "密钥错误" in body or "token有误" in body:
        return "invalid"
    if code in (400, 401, 403):
        return "invalid"
    return "unknown"


PLATFORMS: tuple[Platform, ...] = (
    Platform("yescaptcha", "https://api.yescaptcha.com", tencent=""),
    Platform("yescaptcha-cn", "https://cn.yescaptcha.com"),
    Platform("capsolver", "https://api.capsolver.com"),
    Platform("2captcha", "https://api.2captcha.com"),
    Platform("everyinfra", "https://api.everyinfra.com", path="/api/v1/captcha", kind="custom",
             extra={"type": "tencent_tendi", "website_url": "https://example.com", "website_key": "1", "_bearer": True},
             tencent="tencent_tendi"),
    Platform("jfbym", "https://api.jfbym.com", path="/api/YmServer/customApi", kind="custom",
             extra={"type": "GET_BALANCE"}, tencent="TENCENT_TICKET"),
    Platform("captcha.run", "https://api.captcha.run"),
    Platform("nexcaptcha", "https://api.nexcaptcha.net", tencent="TencentTaskProxyless"),
    Platform("nexcaptcha-gw", "https://gateway.nexcaptcha.net", tencent="TencentTaskProxyless"),
)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--key", required=True)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--timeout", type=float, default=15.0)
    args = parser.parse_args()

    rows = [p.probe(args.key, args.timeout) for p in PLATFORMS]
    if args.json:
        print(jsonlib.dumps(rows, ensure_ascii=False, indent=2))
    else:
        width = max(len(r["platform"]) for r in rows)
        for row in rows:
            mark = {"valid": "✔", "invalid": "✘", "unreachable": "…", "error": "!", "unknown": "?"}[row["status"]]
            print(f"  {mark} {row['platform']:<{width}}  {row['status']:<11} {row.get('detail', '')[:90]}")

    hits = [r for r in rows if r["status"] == "valid"]
    if hits:
        print(f"\n命中：{hits[0]['platform']}")
        return 0
    print("\n没有平台认这个 key。")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())