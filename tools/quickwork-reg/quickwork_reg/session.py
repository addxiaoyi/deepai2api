"""AWS Quick（Amazon Quick / quickwork）逆向结论 + 会话探针。

## 逆向结果（`app.asar` 194MB，逐文件抽出来的）

| 项 | 值 |
| --- | --- |
| 应用 | `AWS Quick` v1.2.4759（Electron，`resources/app.asar`） |
| 主进程 | `dist/main/index.js`（218KB）、`nook-auth.js`（74KB，SigV4 + AgentCore 中继） |
| 前端 | `dist/renderer/assets/startup-*.js`（7.4MB bundle） |
| 站点 | `quick.aws.com` → **302 到 `/sn/start`**（ServiceNow SSO） |
| 内部域 | `aws-quick-work.beta.harmony.a2z.com`（Amazon 内部）、`code.amazon.com` |
| 模型侧 | `bedrock-agentcore.us-west-2.amazonaws.com`（SigV4 签名） |
| 数据侧 | `quicksight.aws.amazon.com`、`us-east-1.quicksight.aws.amazon.com` |

### 认证模型（关键）

不是 API Key，而是**实例令牌 + 本地 outpost**：

```
渲染进程  →  http://localhost:8780  (outpost，QUICKWORK_OUTPOST_PORT)
                 │  Authorization: Bearer <instance token>
                 ↓
           SigV4 签名  →  bedrock-agentcore / quicksight
```

`nook-auth.js` 里写得很清楚：

```js
const token = _instanceToken;
if (!token) return { error: 'no_session', detail: 'no_instance_token' };
const outpostUrl = `http://localhost:${process.env.QUICKWORK_OUTPOST_PORT || '8780'}`;
fetch(..., { headers: { Authorization: `Bearer ${token}` } })
```

本地还跑着 asset / sandbox / hypervisor(agent WS) 三个服务，路由形如
`/local/invoke_tool`、`/local/disabled-skills`、`/local/dev-mode/pty`。

## 结论：这条线**没有注册机**

| 问题 | 答案 |
| --- | --- |
| 能邮箱注册吗？ | ❌ `quick.aws.com` 直接 302 到 `/sn/start`（ServiceNow SSO），没有注册入口 |
| 有公开 API Key 吗？ | ❌ 只有 instance token + SigV4，`x-api-key` 只用于第三方 MCP 连接器 |
| 能批量开号吗？ | ❌ 账号来自企业 IdP / 内部 harmony 域 |
| 那能做什么？ | ✅ **会话中继**：复用已登录的 Quick（instance token + 本地 outpost），包成网关一条线 |

所以本 worker 提供的是 `session-relay` 模式：**入池的是会话**，不是账号密码。
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

OUTPOST_DEFAULT = "http://localhost:8780"
QUICK_WEB = "https://quick.aws.com"
# 已知的本地路由（逆向所得）
LOCAL_ROUTES = (
    "/local/invoke_tool",
    "/local/disabled-skills",
    "/local/code-mode/credentials",
    "/local/code-mode/grants",
    "/local/dev-mode/pty",
    "/local/device_shell/",
)

KIND_NO_SESSION = "quick_no_session"      # 没有 instance token
KIND_NO_OUTPOST = "quick_no_outpost"      # 本地 outpost 没起
KIND_UNAUTHORIZED = "quick_unauthorized"  # token 失效
KIND_SSO_ONLY = "quick_sso_only"          # 注册不存在（SSO 专属）


class QuickError(RuntimeError):
    def __init__(self, message: str, *, kind: str = "", detail: Any = None) -> None:
        super().__init__(message)
        self.kind = kind or "quick_error"
        self.detail = detail


@dataclass(slots=True)
class Session:
    """一条 Quick 会话：instance token + 本地 outpost 地址。"""

    token: str
    outpost: str = OUTPOST_DEFAULT
    label: str = ""
    email: str = ""
    tenant: str = ""
    created_at: str = field(default_factory=lambda: time.strftime("%Y-%m-%dT%H:%M:%S%z"))

    @property
    def masked(self) -> str:
        return f"{self.token[:8]}…{self.token[-4:]}" if len(self.token) > 14 else "…"

    def as_dict(self) -> dict[str, str]:
        return {
            "token": self.token,
            "outpost": self.outpost,
            "label": self.label,
            "email": self.email,
            "tenant": self.tenant,
            "createdAt": self.created_at,
        }

    def public(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "email": self.email,
            "tenant": self.tenant,
            "outpost": self.outpost,
            "tokenPreview": self.masked,
            "createdAt": self.created_at,
        }


def parse_sessions(text: str) -> list[Session]:
    """一行一条：`token` 或 `token<TAB>outpost` 或 `label|token|outpost|email`。"""
    out: list[Session] = []
    for line in str(text or "").splitlines():
        raw = line.strip()
        if not raw or raw.startswith("#"):
            continue
        if "|" in raw:
            parts = [p.strip() for p in raw.split("|")]
            label = parts[0] if len(parts) > 0 else ""
            token = parts[1] if len(parts) > 1 else ""
            outpost = parts[2] if len(parts) > 2 and parts[2] else OUTPOST_DEFAULT
            email = parts[3] if len(parts) > 3 else ""
        elif "\t" in raw:
            parts = [p.strip() for p in raw.split("\t")]
            label, token = "", parts[0]
            outpost = parts[1] if len(parts) > 1 and parts[1] else OUTPOST_DEFAULT
            email = ""
        else:
            label, token, outpost, email = "", raw, OUTPOST_DEFAULT, ""
        if not token:
            continue
        out.append(Session(token=token, outpost=outpost, label=label or f"quick-{len(out) + 1}", email=email))
    return out


@dataclass(slots=True)
class Capability:
    session: bool = False
    outpost: bool = False
    signup: bool = False  # 永远 False：这条线没有注册入口

    @property
    def ready(self) -> bool:
        return self.session and self.outpost

    def missing(self) -> list[str]:
        rows: list[str] = []
        if not self.session:
            rows.append("Quick 实例令牌（instance token）")
        if not self.outpost:
            rows.append("本地 outpost（Quick 客户端需在运行，默认 :8780）")
        return rows

    def as_dict(self) -> dict[str, Any]:
        return {
            "session": self.session,
            "outpost": self.outpost,
            "signup": self.signup,
            "ready": self.ready,
            "missing": self.missing(),
            "note": "AWS Quick 走 ServiceNow/企业 SSO，没有公开注册入口；只能复用已登录会话",
        }


def outpost_url(session: Session | None = None) -> str:
    if session and session.outpost:
        return session.outpost.rstrip("/")
    return (os.environ.get("QUICKWORK_OUTPOST_URL") or OUTPOST_DEFAULT).rstrip("/")


def probe_session(session: Session, *, timeout: float = 10.0) -> dict[str, Any]:
    """探一条会话：outpost 通不通、token 认不认。"""
    base = outpost_url(session)
    headers = {"Authorization": f"Bearer {session.token}", "Accept": "application/json"}
    report: dict[str, Any] = {"outpost": base, "reachable": False, "authorized": None, "routes": []}

    try:
        with httpx.Client(timeout=timeout, trust_env=False) as client:
            for route in LOCAL_ROUTES:
                try:
                    response = client.get(f"{base}{route}", headers=headers)
                except httpx.HTTPError:
                    continue
                report["reachable"] = True
                report["routes"].append({"route": route, "status": response.status_code})
                if response.status_code == 401:
                    report["authorized"] = False
                elif response.status_code < 500:
                    report["authorized"] = report["authorized"] is not False
            if not report["reachable"]:
                # 至少能连上端口
                response = client.get(f"{base}/")
                report["reachable"] = True
                report["rootStatus"] = response.status_code
    except httpx.HTTPError as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"[:160]
        raise QuickError(f"outpost 连不上（{base}）：{exc}", kind=KIND_NO_OUTPOST) from exc
    return report


def capability(sessions: list[Session], *, outpost_up: bool = False) -> Capability:
    return Capability(session=bool(sessions), outpost=bool(outpost_up), signup=False)


def probe_cloud(*, timeout: float = 20.0) -> dict[str, Any]:
    """探云端：确认 quick.aws.com 是不是 SSO 入口（证明没有注册口）。"""
    with httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False) as client:
        report: dict[str, Any] = {}
        for path in ("/", "/signup", "/login", "/api/v1/connect", "/api/v1/oauth/token"):
            try:
                response = client.get(f"{QUICK_WEB}{path}")
                report[path] = {
                    "status": response.status_code,
                    "location": (response.headers.get("location") or "")[:120],
                }
            except httpx.HTTPError as exc:
                report[path] = {"status": 0, "error": str(exc)[:120]}
        return report


def signup(*_args: Any, **_kwargs: Any) -> None:
    """这条线没有注册。保留函数是为了让调用方拿到明确原因，而不是 AttributeError。"""
    raise QuickError(
        "AWS Quick 没有公开注册入口：quick.aws.com 直接 302 到 /sn/start（ServiceNow SSO），"
        "账号来自企业 IdP。可做的是复用已登录会话（session-relay）",
        kind=KIND_SSO_ONLY,
        detail={"probe": "python -m quickwork_reg probe"},
    )


def dump(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)
