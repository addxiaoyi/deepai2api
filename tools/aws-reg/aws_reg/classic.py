"""AWS 注册的**真实**前端（`signin.aws.amazon.com/signup`，Next.js）。

## 为什么推翻了第一版

第一版我按 `signup.aws.amazon.com/billing/signup` + `rest/v1.0` 写的，真机一跑发现
那个 SPA 会 **302 到 `signin.aws.amazon.com/signup?request_type=register`**，
而后者是一个 **Next.js 应用**（`/v2/assets/_next/...`），提交协议完全不同。

## 从 `pages/signup-*.js` 里挖到的真东西

```js
let tg = async e => {
  let r = { ...e, csrf: rm(), metadata1: await D$() };   // meta csrf_token + 设备指纹
  let n = Om(r);
  t = await fetch("signup" + (funnel ? "?targetSignUpFunnel=" + funnel : ""), { method: "POST", ... });
}
```

以及：

```js
{ body: new URLSearchParams({ metadata1: e }).toString(),
  endpoint: "/signup-confirm/create", method: "POST" }        // 确认创建
{ endpoint: "/signup-confirm/sign-in", method: "POST", credentials: "include" }
```

人机验证是 **Amazon 自家的 AMS captcha**（不是 hCaptcha，也不是 Arkose）：

```jsx
<div id="captcha" data-testid="ams-captcha" data-callback="initAMS" />
<script src={amsCDN} />
```

它产出 `captchaStatusToken` / `amsAccessCode` / `amsRedemptionToken` 三个值。

## 关键结论

| 项 | 结论 |
| --- | --- |
| 提交端点 | `POST https://signin.aws.amazon.com/signup` |
| CSRF | 页面 `<meta name="csrf_token">`（服务端渲染，可直接抓） |
| **`metadata1`** | 设备指纹，由页面内 `D$()` 生成 —— **纯 HTTP 拼不出来** |
| 验证 | AMS captcha → `captchaStatusToken`（也要浏览器） |

所以：CSRF/端点可以纯协议做，**`metadata1` 与 `captchaStatusToken` 必须来自浏览器**。
本模块把协议层做完整，把这两个值设计成"注入参数"，由 `browser.py` 提供。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx

SIGNIN_HOST = "https://signin.aws.amazon.com"
SIGNUP_PAGE = f"{SIGNIN_HOST}/signup?request_type=register"
SIGNUP_POST = f"{SIGNIN_HOST}/signup"
CONFIRM_CREATE = f"{SIGNIN_HOST}/signup-confirm/create"
CONFIRM_SIGNIN = f"{SIGNIN_HOST}/signup-confirm/sign-in"

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

CSRF_RE = re.compile(r'<meta\s+name="csrf_token"\s+content="([^"]+)"', re.I)


class ClassicError(RuntimeError):
    def __init__(self, message: str, *, kind: str = "", detail: Any = None) -> None:
        super().__init__(message)
        self.kind = kind or "aws_error"
        self.detail = detail


@dataclass(slots=True)
class ClassicRequest:
    email: str
    password: str
    account_name: str = ""
    captcha_status_token: str = ""
    metadata1: str = ""
    step: str = "CODE"
    locale: str = "en-US"

    def full_name(self) -> str:
        return self.account_name or self.email.split("@")[0].replace(".", " ").title()


def extract_csrf(html: str) -> str:
    match = CSRF_RE.search(html or "")
    return match.group(1) if match else ""


def build_payload(spec: ClassicRequest, csrf: str) -> dict[str, Any]:
    """按 bundle 里的字段名拼提交体。"""
    return {
        "csrf": csrf,
        "metadata1": spec.metadata1,
        "email": spec.email,
        "emailAddress": spec.email,
        "accountName": spec.account_name or spec.full_name(),
        "password": spec.password,
        "captchaStatusToken": spec.captcha_status_token,
        "step": spec.step,
        "timeSpentOnPage": "12000",
    }


class AwsClassic:
    """Next.js 注册页的协议客户端（csrf 自动抓，指纹/验证码注入）。"""

    def __init__(
        self,
        spec: ClassicRequest,
        *,
        proxy: str = "",
        timeout: float = 45.0,
        transport: Any = None,
        log: Callable[[str], None] | None = None,
    ) -> None:
        self.spec = spec
        self.say = log or (lambda _m: None)
        kwargs: dict[str, Any] = {"timeout": timeout, "trust_env": False, "follow_redirects": True}
        if proxy:
            kwargs["proxy"] = proxy
        if transport is not None:
            kwargs["transport"] = transport
        self.client = httpx.Client(**kwargs)
        self.client.headers.update(
            {
                "User-Agent": UA,
                "Accept": "application/json, text/html",
                "Accept-Language": f"{spec.locale},en;q=0.8",
                "Origin": SIGNIN_HOST,
                "Referer": SIGNUP_PAGE,
            }
        )
        self.csrf = ""

    def __enter__(self) -> "AwsClassic":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self.client.close()

    # ------------------------------------------------------------- 步骤

    def warm(self) -> dict[str, Any]:
        """打开注册页：拿 csrf_token + 会话 cookie。"""
        try:
            response = self.client.get(SIGNUP_PAGE)
        except httpx.HTTPError as exc:
            raise ClassicError(f"打不开注册页：{exc}", kind="aws_session_missing") from exc
        self.csrf = extract_csrf(response.text or "")
        self.say(f"csrf={'有' if self.csrf else '没有'}")
        return {
            "status": response.status_code,
            "finalUrl": str(response.url),
            "csrf": bool(self.csrf),
            "cookies": sorted(self.client.cookies.keys()),
            "len": len(response.text or ""),
        }

    def submit(self) -> dict[str, Any]:
        """POST /signup（真正创建）。需要 metadata1 + captchaStatusToken。"""
        if not self.csrf:
            self.warm()
        if not self.spec.metadata1:
            raise ClassicError("缺少 metadata1（设备指纹，必须由浏览器给出）", kind="aws_fingerprint_required")
        if not self.spec.captcha_status_token:
            raise ClassicError("缺少 captchaStatusToken（AMS captcha，必须由浏览器给出）", kind="aws_captcha_required")

        payload = build_payload(self.spec, self.csrf)
        try:
            response = self.client.post(SIGNUP_POST, json=payload)
        except httpx.HTTPError as exc:
            raise ClassicError(f"/signup 网络错误：{exc}", kind="aws_transport") from exc
        body: Any
        try:
            body = response.json() if response.content else None
        except ValueError:
            body = {"raw": (response.text or "")[:300]}
        if response.status_code >= 400:
            raise ClassicError(
                f"/signup 失败（HTTP {response.status_code}）",
                kind=classify_classic(response.status_code, body),
                detail=body,
            )
        return {"ok": True, "status": response.status_code, "body": body}

    def confirm_create(self) -> dict[str, Any]:
        """POST /signup-confirm/create（表单编码，要 metadata1）。"""
        if not self.spec.metadata1:
            raise ClassicError("缺少 metadata1", kind="aws_fingerprint_required")
        try:
            response = self.client.post(
                CONFIRM_CREATE,
                content=f"metadata1={httpx.QueryParams({'m': self.spec.metadata1})['m']}",
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
        except httpx.HTTPError as exc:
            raise ClassicError(f"/signup-confirm/create 网络错误：{exc}", kind="aws_transport") from exc
        body: Any
        try:
            body = response.json() if response.content else None
        except ValueError:
            body = None
        if response.status_code >= 400:
            raise ClassicError(
                f"/signup-confirm/create 失败（HTTP {response.status_code}）",
                kind=classify_classic(response.status_code, body),
                detail=body,
            )
        return {"ok": True, "status": response.status_code, "redirectUrl": (body or {}).get("redirectUrl") if isinstance(body, dict) else None}

    def confirm_sign_in(self) -> dict[str, Any]:
        try:
            response = self.client.post(CONFIRM_SIGNIN, json={})
        except httpx.HTTPError as exc:
            raise ClassicError(f"/signup-confirm/sign-in 网络错误：{exc}", kind="aws_transport") from exc
        return {"ok": response.status_code < 400, "status": response.status_code}


_TEXT_MAP = (
    ("aws_email_taken", ("already", "exists", "in use")),
    ("aws_email_rejected", ("invalid email", "not allowed", "disposable")),
    ("aws_captcha_required", ("captcha", "human", "ams")),
    ("aws_fingerprint_required", ("metadata", "fingerprint", "bot")),
    ("aws_password_rejected", ("password", "leaked", "requirement")),
    ("aws_phone_required", ("phone",)),
    ("aws_rate_limited", ("too many", "throttl", "rate")),
    ("aws_blocked", ("blocked", "abuse")),
)


def classify_classic(status: int, body: Any) -> str:
    text = json.dumps(body or {}, ensure_ascii=False).lower()
    for kind, needles in _TEXT_MAP:
        if any(needle in text for needle in needles):
            return kind
    if status == 429:
        return "aws_rate_limited"
    if status in (401, 403):
        return "aws_session_missing"
    return "aws_error"


def capability(spec: ClassicRequest, *, csrf: bool = False) -> dict[str, Any]:
    missing = []
    if not csrf:
        missing.append("csrf_token（GET 注册页自动拿）")
    if not spec.metadata1:
        missing.append("metadata1 设备指纹（必须浏览器）")
    if not spec.captcha_status_token:
        missing.append("captchaStatusToken（AMS captcha，必须浏览器）")
    return {
        "email": bool(spec.email),
        "password": bool(spec.password),
        "csrf": csrf,
        "metadata1": bool(spec.metadata1),
        "captchaStatusToken": bool(spec.captcha_status_token),
        "ready": not missing,
        "missing": missing,
        "note": "端点/CSRF 可纯协议；metadata1 与 captchaStatusToken 只能由浏览器产出",
    }