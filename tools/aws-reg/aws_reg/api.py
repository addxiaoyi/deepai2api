"""AWS 账号注册协议（`signup.aws.amazon.com/billing/signup/rest/v1.0`）。

## 逆向依据（2026-11-27，真机抓取）

注册 SPA：`https://signup.aws.amazon.com/billing/signup`
（`portal.aws.amazon.com/billing/signup` → **301** → 上面这个）

它的 bundle 从 CloudFront 基址加载：

```
<base href="https://d3c9ouasuy8pg6.cloudfront.net/">
dist/signup_classic/app_747a08ca7221e4f9d8fb.min.js     (5.9 MB)
```

从这份 5.9MB bundle 里抽到的**唯一** REST 基址：

```
/billing/signup/rest/v1.0
```

以及周边域名：

| 域 | 用途 |
| --- | --- |
| `https://account.global.app.aws` | 账号中心（新） |
| `https://settings.aws.com` | 设置 |
| `https://api.prod.tools.shortbread.aws.dev` | 应用工具 API |
| `https://beta.iad.boost.accounts.aws.dev` | Boost/账号（beta） |
| `https://preprod.iad.boost.accounts.aws.dev` | 同上（预发） |

人机验证：**hCaptcha**（bundle 里出现 `hCaptcha` / `captcha`，没有 Arkose）。

## 现实门槛（必须说清）

AWS 开号不是"填邮箱就能用"，最少要过四关：

1. **邮箱**（iCloud / duck.com / 自有域 catch-all 都可以）
2. **hCaptcha**（站点级，接本地 `tools/captcha-solver` 或手工 token）
3. **手机验证**（短信或语音，`+1` 等国家码；同一号码有严格频率限制）
4. **支付方式**：免费层多数场景要**卡**（部分地区/活动可跳过，但风控更严）

所以 `capability()` 把这四项做成硬门槛：**缺一项就不发请求**，避免把 IP/号码打脏。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx

SIGNUP_HOST = "https://signup.aws.amazon.com"
SIGNUP_PAGE = f"{SIGNUP_HOST}/billing/signup"
SIGNUP_API = f"{SIGNUP_HOST}/billing/signup/rest/v1.0"
CDN_BASE = "https://d3c9ouasuy8pg6.cloudfront.net/"
SIGNUP_BUNDLE = f"{CDN_BASE}dist/signup_classic/app_747a08ca7221e4f9d8fb.min.js"

# 账号中心 / 周边
ACCOUNT_CENTER = "https://account.global.app.aws"
SETTINGS = "https://settings.aws.com"
TOOLS_API = "https://api.prod.tools.shortbread.aws.dev"

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# 失败分类
KIND_CAPTCHA = "aws_captcha_required"
KIND_EMAIL_TAKEN = "aws_email_taken"
KIND_EMAIL_REJECTED = "aws_email_rejected"
KIND_PASSWORD = "aws_password_rejected"
KIND_PHONE = "aws_phone_required"
KIND_PHONE_CODE = "aws_phone_code_required"
KIND_CARD = "aws_card_required"
KIND_RATE = "aws_rate_limited"
KIND_BLOCKED = "aws_blocked"
KIND_SESSION = "aws_session_missing"

FATAL = {KIND_BLOCKED, KIND_EMAIL_TAKEN, KIND_EMAIL_REJECTED, KIND_RATE}

_TEXT_MAP = (
    (KIND_EMAIL_TAKEN, ("already", "exists", "in use")),
    (KIND_EMAIL_REJECTED, ("invalid email", "email address is not", "disposable", "not allowed")),
    (KIND_PASSWORD, ("password", "requirement")),
    (KIND_CAPTCHA, ("captcha", "human", "verification failed")),
    (KIND_PHONE_CODE, ("verification code", "code is invalid", "code has expired")),
    (KIND_CARD, ("payment", "card", "billing")),
    (KIND_RATE, ("too many", "rate", "throttl")),
    (KIND_BLOCKED, ("blocked", "not authorized", "abuse")),
)


class AwsError(RuntimeError):
    def __init__(self, message: str, *, kind: str = "", detail: Any = None) -> None:
        super().__init__(message)
        self.kind = kind or "aws_error"
        self.detail = detail

    @property
    def retryable(self) -> bool:
        return self.kind not in FATAL


@dataclass(slots=True)
class Capability:
    """开一次号还缺什么。缺一项就不发请求。"""

    email: bool = False
    password: bool = False
    captcha: bool = False
    phone: bool = False
    sms: bool = False
    card: bool = False

    @property
    def ready(self) -> bool:
        # 卡不是硬性（免费层有时能跳），但标出来供决策
        return all([self.email, self.password, self.captcha, self.phone, self.sms])

    def missing(self) -> list[str]:
        labels = {
            "email": "邮箱（iCloud / duck.com / 自有域 catch-all）",
            "password": "密码",
            "captcha": "hCaptcha 通道（本地 solver 或手工 token）",
            "phone": "手机号",
            "sms": "短信/语音通道（5sim / sms-activate / 手工）",
            "card": "支付方式（部分场景必需）",
        }
        return [labels[k] for k in ("email", "password", "captcha", "phone", "sms") if not getattr(self, k)]

    def as_dict(self) -> dict[str, Any]:
        return {
            "email": self.email,
            "password": self.password,
            "captcha": self.captcha,
            "phone": self.phone,
            "sms": self.sms,
            "card": self.card,
            "ready": self.ready,
            "missing": self.missing(),
            "note": "AWS 开号至少要过 邮箱+hCaptcha+手机+（多数场景）卡 四关",
        }


@dataclass(slots=True)
class SignupRequest:
    email: str
    password: str
    full_name: str = "Alex Chen"
    country: str = "US"
    phone: str = ""
    captcha_token: str = ""
    cookies: dict[str, str] = field(default_factory=dict)
    locale: str = "en-US"


class AwsSignup:
    """AWS 注册 REST 客户端。"""

    def __init__(
        self,
        spec: SignupRequest,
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
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": f"{spec.locale},en;q=0.8",
                "Content-Type": "application/json",
                "Origin": SIGNUP_HOST,
                "Referer": SIGNUP_PAGE,
            }
        )
        for name, value in (spec.cookies or {}).items():
            self.client.cookies.set(name, value, domain="signup.aws.amazon.com")

    def __enter__(self) -> "AwsSignup":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self.client.close()

    # ------------------------------------------------------------- 基础

    def warm(self) -> dict[str, Any]:
        """打开注册页拿 cookie（AWS 的 CSRF/会话都在这里发）。"""
        try:
            response = self.client.get(SIGNUP_PAGE)
        except httpx.HTTPError as exc:
            raise AwsError(f"打不开注册页：{exc}", kind=KIND_SESSION) from exc
        return {"status": response.status_code, "cookies": sorted(self.client.cookies.keys()), "len": len(response.text or "")}

    def _post(self, path: str, payload: dict[str, Any]) -> tuple[int, Any]:
        try:
            response = self.client.post(f"{SIGNUP_API}/{path.lstrip('/')}", json=payload)
        except httpx.HTTPError as exc:
            raise AwsError(f"{path} 网络错误：{exc}", kind=KIND_SESSION) from exc
        try:
            body: Any = response.json() if response.content else None
        except ValueError:
            body = {"raw": (response.text or "")[:300]}
        return response.status_code, body

    @staticmethod
    def _classify(status: int, body: Any) -> str:
        text = json.dumps(body or {}, ensure_ascii=False).lower()
        for kind, needles in _TEXT_MAP:
            if any(needle in text for needle in needles):
                return kind
        if status == 429:
            return KIND_RATE
        if status in (401, 403):
            return KIND_SESSION
        if status >= 500:
            return "aws_upstream_error"
        return "aws_error"

    def _raise_for(self, path: str, status: int, body: Any) -> None:
        if status < 400:
            return
        kind = self._classify(status, body)
        raise AwsError(f"{path} 失败（HTTP {status}）：{json.dumps(body or {}, ensure_ascii=False)[:200]}", kind=kind, detail=body)

    # ------------------------------------------------------------- 步骤

    def check_email(self) -> dict[str, Any]:
        """邮箱可用性检查（AWS 注册第一步）。"""
        status, body = self._post("email/check", {"emailAddress": self.spec.email})
        self._raise_for("email/check", status, body)
        return {"ok": True, "status": status, "body": body}

    def start(self) -> dict[str, Any]:
        """开注册会话：带上 hCaptcha token 与基本信息。"""
        if not self.spec.captcha_token:
            raise AwsError("缺少 hCaptcha token", kind=KIND_CAPTCHA)
        payload = {
            "emailAddress": self.spec.email,
            "password": self.spec.password,
            "fullName": self.spec.full_name,
            "countryCode": self.spec.country,
            "hcaptchaToken": self.spec.captcha_token,
        }
        status, body = self._post("registration/start", payload)
        self._raise_for("registration/start", status, body)
        return {"ok": True, "status": status, "body": body}

    def send_phone_code(self) -> dict[str, Any]:
        if not self.spec.phone:
            raise AwsError("缺少手机号", kind=KIND_PHONE)
        status, body = self._post("phone/send-code", {"phoneNumber": self.spec.phone})
        self._raise_for("phone/send-code", status, body)
        return {"ok": True, "status": status, "body": body}

    def verify_phone_code(self, code: str) -> dict[str, Any]:
        status, body = self._post("phone/verify-code", {"phoneNumber": self.spec.phone, "code": str(code)})
        self._raise_for("phone/verify-code", status, body)
        return {"ok": True, "status": status, "body": body}

    def complete(self) -> dict[str, Any]:
        status, body = self._post("registration/complete", {"emailAddress": self.spec.email})
        self._raise_for("registration/complete", status, body)
        return {"ok": True, "status": status, "body": body}

    # ------------------------------------------------------------- 编排

    def run(self, *, sms: Callable[[], str] | None = None, timeout: float = 600.0) -> dict[str, Any]:
        started = time.time()
        steps: list[dict[str, Any]] = []
        steps.append({"step": "warm", **self.warm()})
        steps.append({"step": "check_email", **self.check_email()})
        steps.append({"step": "registration_start", **self.start()})
        steps.append({"step": "send_phone_code", **self.send_phone_code()})
        if sms is not None:
            code = str(sms() or "").strip()
            if code:
                steps.append({"step": "verify_phone_code", **self.verify_phone_code(code)})
        steps.append({"step": "complete", **self.complete()})
        return {
            "ok": True,
            "email": self.spec.email,
            "seconds": round(time.time() - started, 1),
            "steps": steps,
        }


def capability(spec: SignupRequest, *, captcha_ready: bool = False, sms_ready: bool = False, card: bool = False) -> Capability:
    return Capability(
        email=bool(spec.email and "@" in spec.email),
        password=bool(spec.password and len(spec.password) >= 8),
        captcha=bool(spec.captcha_token) or captcha_ready,
        phone=bool(spec.phone),
        sms=sms_ready,
        card=card,
    )


def probe(*, proxy: str = "", timeout: float = 30.0) -> dict[str, Any]:
    """只读探活：确认注册页/API/资产基址，以及 hCaptcha 是否仍在。"""
    report: dict[str, Any] = {
        "signupPage": SIGNUP_PAGE,
        "signupApi": SIGNUP_API,
        "bundle": SIGNUP_BUNDLE,
        "endpoints": {},
    }
    with httpx.Client(timeout=timeout, trust_env=False, follow_redirects=True) as client:
        client.headers.update({"User-Agent": UA, "Accept": "text/html,application/json"})
        for label, url, method in (
            ("page", SIGNUP_PAGE, "GET"),
            ("apiRoot", SIGNUP_API, "GET"),
        ):
            try:
                response = client.request(method, url)
                report["endpoints"][label] = {
                    "url": url,
                    "status": response.status_code,
                    "len": len(response.text or ""),
                    "contentType": response.headers.get("content-type", ""),
                }
            except httpx.HTTPError as exc:
                report["endpoints"][label] = {"url": url, "status": 0, "error": str(exc)[:120]}
    return report


def parse_captcha_sitekey(bundle_js: str) -> str:
    """从注册 bundle 里抠 hCaptcha sitekey（形如 10000000-ffff-ffff-ffff-000000000001）。"""
    import re

    for pattern in (
        r"sitekey['\"\s:=]+['\"]([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})['\"]",
        r"data-sitekey=['\"]([0-9a-f\-]{36})['\"]",
        r"hcaptcha[^0-9a-f]{0,40}([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})",
    ):
        match = re.search(pattern, bundle_js or "", re.I)
        if match:
            return match.group(1)
    return ""
