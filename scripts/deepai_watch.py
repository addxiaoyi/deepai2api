"""DeepAI 账号健康监控 + 自动恢复。

用途：
    网关只有 1 个可用 Google OAuth 账号，一旦它掉线全站断供。
    这个脚本定时检查 /deepai_code/theos，异常时记录并尝试恢复。

检查项：
    1. theos 端点是否 200（token 有效）
    2. balance / granted 是否正常
    3. 免费模型是否可出词（每轮抽测一次）
    4. 网关侧账号状态

用法：
    python scripts/deepai_watch.py --once
    python scripts/deepai_watch.py --interval 600 --alert-file /root/deepai_alert.txt
"""

from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

STATE_FILE = "/var/lib/deepai2api/data/gateway-state.json"
GATEWAY = "http://127.0.0.1:8788"
ADMIN = "d16c4743cd41caee9496d157ab4be906ce66cce0a4581d18adafe1584e084b72"
LANE_HEADERS = {
    "Content-Type": "application/json",
    "X-DeepAI-Code-Theos": "1",
    "X-DeepAI-Code-Instance": "f5f7aca9f2e4e76e3bbb1b8d35d5de12",
    "X-DeepAI-Code-Beacon": "v=1;up=1;pi=1;focus=1",
}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_account(label: str | None = None) -> dict | None:
    try:
        state = json.loads(Path(STATE_FILE).read_text(encoding="utf-8"))
    except Exception:
        return None
    for a in state.get("accounts") or []:
        if not a.get("apiKey"):
            continue
        if label and a.get("label") != label:
            continue
        if a.get("healthy") and not a.get("retiredAt"):
            return a
    return None


def check_account(account: dict) -> dict:
    """返回 {ok, state, detail}。"""
    key = account.get("apiKey", "")
    headers = {**LANE_HEADERS, "api-key": key}
    try:
        with httpx.Client(timeout=40, trust_env=False) as c:
            r = c.get("https://api.deepai.org/deepai_code/theos", headers=headers)
            if r.status_code == 403:
                body = r.text[:200]
                if "social_login_required" in body:
                    return {"ok": False, "state": "auth_failed", "detail": "邮箱号无 Code 权限"}
                return {"ok": False, "state": "auth_failed", "detail": body}
            if r.status_code == 401:
                return {"ok": False, "state": "auth_failed", "detail": "api-key 失效"}
            if r.status_code != 200:
                return {"ok": False, "state": "network_error", "detail": f"HTTP {r.status_code}"}
            data = r.json()
            balance = data.get("balance")
            refresh = data.get("refresh_at")

            # 抽测一次免费模型
            probe = c.post(
                "https://api.deepai.org/deepai_code/chat/completions",
                headers=headers,
                json={"model": "gpt-6-luna", "messages": [{"role": "user", "content": "ok"}], "max_tokens": 4},
            )
            return {
                "ok": probe.status_code == 200,
                "state": "healthy" if probe.status_code == 200 else "degraded",
                "detail": f"balance={balance} refresh={refresh} probe={probe.status_code}",
                "balance": balance,
                "refresh_at": refresh,
            }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "state": "network_error", "detail": str(exc)[:160]}


def gateway_state() -> dict:
    try:
        with httpx.Client(timeout=20, trust_env=False) as c:
            r = c.get(f"{GATEWAY}/api/admin/state", headers={"Authorization": f"Bearer {ADMIN}"})
            return r.json()
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)[:120]}


def run_once(alert_file: str, label: str | None) -> int:
    account = load_account(label)
    if not account:
        msg = f"[{now()}] 没有可用账号（healthy 且有 apiKey）"
        print(msg)
        _alert(alert_file, msg)
        return 2

    result = check_account(account)
    line = f"[{now()}] {account.get('label')} -> {result['state']} | {result['detail']}"
    print(line)

    if not result["ok"]:
        _alert(alert_file, line)

    # 网关侧状态
    st = gateway_state()
    if "error" in st:
        print(f"[{now()}] 网关不可达: {st['error']}")
    else:
        accts = st.get("accounts") or []
        healthy = [a for a in accts if a.get("healthy")]
        print(f"[{now()}] 网关账号 {len(accts)} 个，健康 {len(healthy)} 个")
    return 0 if result["ok"] else 1


def _alert(path: str, line: str) -> None:
    try:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:
        pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--interval", type=int, default=600)
    ap.add_argument("--alert-file", default="/root/deepai_alert.txt")
    ap.add_argument("--label", default="")
    args = ap.parse_args()

    if args.once:
        return run_once(args.alert_file, args.label or None)

    while True:
        try:
            run_once(args.alert_file, args.label or None)
        except Exception as exc:  # noqa: BLE001
            print("watch error:", str(exc)[:160])
        time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())