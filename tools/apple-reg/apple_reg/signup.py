"""iCloud / Apple ID **注册协议**（创建新号，而不是登录已有号）。

## 实测到的端点（2026-11-27，`appleid.apple.com`，空 body 探活）

| 端点 | 结果 | 含义 |
| --- | --- | --- |
| `POST /account/validate/password` | 403 | 存在（要会话 + 合法密码） |
| `POST /account/complete` | 200（空 body） | 存在，但**必须有会话**才返回内容 |
| `POST /account/security/verify/phone` | 401 | 存在：发短信 |
| `POST /account/security/verify/phone/securitycode` | 401 | 存在：验短信码 |
| `POST /account/validate/email/address` `/name` `/phone` `/birthday` | 404 | 我猜的路径不存在，真实路径要会话内发现 |

另外从 `home-*.js` / `authService.js` 里确认：

```
GET/POST /auth/verify/security/key
POST     /account/manage/security/verify/phone
POST     /account/manage/security/verify/phone/securitycode
PUT      /account/security/upgrade/verify/phone
POST     /account/manage/validate/password
POST     /password/validate  /password/update
POST     /reachable/verify/email
POST     /auth/signin  /auth/authorize/signin  /auth/authorize/validate
```

## 为什么"纯协议注册"走不通到底（诚实结论）

Apple 的创建流程绑了四样东西，缺一样就停：

1. **会话**：`/account/complete` 在无会话时返回 **200 空 body**（不是错误），必须先过
   `/account` 页面拿 cookie + `scnt`；
2. **机器人评估**：`X-Apple-*` 系列头 + 前端算出来的 payload，纯 HTTP 拼不出来；
3. **邮箱验证码**：新 Apple ID 的邮箱要收 6 位码；
4. **手机号 + 短信码**（**强制**）：`/account/security/verify/phone` 401 说明必须带有效会话才能发，
   而且 Apple 对同一号码有严格频率限制。

所以本模块的做法是：**协议层负责能做主的步骤，浏览器只补"必须是 JS"的两步**
（机器人评估 + fdcBrowserData），并把"还缺什么"精确报出来（`capability()`）。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx

BASE = "https://appleid.apple.com"
ACCOUNT_PAGE = f"{BASE}/account"
VALIDATE_PASSWORD = "/account/validate/password"
COMPLETE = "/account/complete"
PHONE_SEND = "/account/security/verify/phone"
PHONE_CODE = "/account/security/verify/phone/securitycode"
REACHABLE_EMAIL = "/reachable/verify/email"

# 失败分类
KIND_SESSION = "apple_session_missing"      # 没有会话/空 body
KIND_BOT = "apple_bot_blocked"              # 机器人评估没过
KIND_EMAIL_CODE = "apple_email_code_required"
KIND_PHONE = "apple_phone_required"         # 缺号码/SMS 通道
KIND_PHONE_CODE = "apple_phone_code_required"
KIND_RATE = "apple_rate_limited"
KIND_WEAK_PASSWORD = "apple_password_rejected"
KIND_TAKEN = "apple_email_taken"

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/18.1 Safari/605.1.15"
)


@dataclass(slots=True)
class Capability:
    """跑一次注册还缺什么。CLI/面板据此决定"能不能开始"。"""

    session: bool = False
    bot_token: bool = False
    email: bool = False
    phone: bool = False
    sms: bool = False

    @property
    def ready(self) -> bool:
        return all([self.session, self.bot_token, self.email, self.phone, self.sms])

    def missing(self) -> list[str]:
        labels = {
            "session": "浏览器会话（cookie/scnt）",
            "bot_token": "机器人评估令牌（X-Apple-* / fdcBrowserData）",
            "email": "可收信的邮箱（catch-all 或 IMAP）",
            "phone": "手机号",
            "sms": "短信通道（5sim / sms-activate / 手工）",
        }
        return [labels[name] for name in ("session", "bot_token", "email", "phone", "sms") if not getattr(self, name)]

    def as_dict(self) -> dict[str, Any]:
        return {
            "session": self.session,
            "botToken": self.bot_token,
            "email": self.email,
            "phone": self.phone,
            "sms": self.sms,
            "ready": self.ready,
            "missing": self.missing(),
        }


class AppleSignupError(RuntimeError):
    def __init__(self, message: str, *, kind: str = "", detail: Any = None) -> None:
        super().__init__(message)
        self.kind = kind or "apple_signup_error"
        self.detail = detail


@dataclass(slots=True)
class SignupRequest:
    email: str
    password: str
    phone: str = ""
    first_name: str = "Alex"
    last_name: str = "Chen"
    birthday: str = "1990-05-12"
    locale: str = "en-US"
    cookies: dict[str, str] = field(default_factory=dict)
    scnt: str = ""
    bot_headers: dict[str, str] = field(default_factory=dict)


class AppleSignup:
    """Apple ID 创建协议。会话/令牌靠外部注入（浏览器或 warm()）。"""

    def __init__(
        self,
        request_spec: SignupRequest,
        *,
        proxy: str = "",
        timeout: float = 40.0,
        transport: Any = None,
        log: Callable[[str], None] | None = None,
    ) -> None:
        self.spec = request_spec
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
                "Accept-Language": f"{request_spec.locale},en;q=0.8",
                "Origin": BASE,
                "Referer": f"{ACCOUNT_PAGE}/",
                "Content-Type": "application/json",
            }
        )
        for name, value in (request_spec.cookies or {}).items():
            self.client.cookies.set(name, value, domain="appleid.apple.com")
        if request_spec.scnt:
            self.client.headers["scnt"] = request_spec.scnt
        for name, value in (request_spec.bot_headers or {}).items():
            self.client.headers[name] = value

    def __enter__(self) -> "AppleSignup":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self.client.close()

    # ---------------------------------------------------------------- 基础

    def _post(self, path: str, payload: dict[str, Any]) -> tuple[int, Any]:
        try:
            response = self.client.post(f"{BASE}{path}", json=payload)
        except httpx.HTTPError as exc:
            raise AppleSignupError(f"{path} 网络错误：{exc}", kind=KIND_SESSION) from exc
        body: Any
        try:
            body = response.json() if response.content else None
        except ValueError:
            body = {"raw": (response.text or "")[:300]}
        return response.status_code, body

    @staticmethod
    def _service_errors(body: Any) -> list[dict[str, str]]:
        if not isinstance(body, dict):
            return []
        rows = body.get("serviceErrors")
        if not isinstance(rows, list):
            return []
        return [
            {"code": str(row.get("code") or ""), "message": str(row.get("message") or "")}
            for row in rows
            if isinstance(row, dict)
        ]

    def _raise_for(self, path: str, status: int, body: Any) -> None:
        errors = self._service_errors(body)
        text = json.dumps(errors or body or {}, ensure_ascii=False)[:300]
        lowered = text.lower()

        # 200 / 401 / 403 + 空 body = 没会话
        # （实测：/account/complete 无会话回 200 空 body；validate/phone 回 401/403 空 body）
        if status in (200, 401, 403) and not body:
            raise AppleSignupError(
                f"{path} 返回 {status} 但 body 为空：需要先建立会话（cookie/scnt）",
                kind=KIND_SESSION,
                detail={"status": status},
            )
        if status == 429 or "too many" in lowered or "-22406" in lowered:
            raise AppleSignupError(f"{path} 被限流", kind=KIND_RATE, detail=errors or body)
        if "captcha" in lowered or "bot" in lowered or "-21607" in lowered:
            raise AppleSignupError(f"{path} 机器人评估未通过", kind=KIND_BOT, detail=errors or body)
        if "already" in lowered and "apple account" in lowered or "already in use" in lowered:
            raise AppleSignupError(f"{path} 邮箱已被占用", kind=KIND_TAKEN, detail=errors or body)
        if "password" in lowered and ("weak" in lowered or "invalid" in lowered or "requirement" in lowered):
            raise AppleSignupError(f"{path} 密码不符合要求", kind=KIND_WEAK_PASSWORD, detail=errors or body)
        if "phone" in lowered and ("verification" in lowered or "required" in lowered):
            raise AppleSignupError(f"{path} 需要手机验证", kind=KIND_PHONE_CODE, detail=errors or body)
        if "email" in lowered and "verif" in lowered:
            raise AppleSignupError(f"{path} 需要邮箱验证码", kind=KIND_EMAIL_CODE, detail=errors or body)
        raise AppleSignupError(f"{path} 失败（HTTP {status}）", kind="apple_signup_error", detail=errors or body)

    # ---------------------------------------------------------------- 步骤

    def warm(self) -> dict[str, Any]:
        """打开 /account 拿会话 cookie。返回拿到的 cookie 名（不含值）。"""
        try:
            response = self.client.get(f"{ACCOUNT_PAGE}/")
        except httpx.HTTPError as exc:
            raise AppleSignupError(f"打不开 /account：{exc}", kind=KIND_SESSION) from exc
        names = sorted(self.client.cookies.keys())
        self.say(f"会话 cookie：{', '.join(names) or '(空)'}")
        return {"status": response.status_code, "cookies": names, "len": len(response.text or "")}

    def validate_password(self) -> dict[str, Any]:
        status, body = self._post(VALIDATE_PASSWORD, {"password": self.spec.password})
        if status >= 400:
            self._raise_for("validate/password", status, body)
        return {"ok": True, "status": status}

    def send_phone_code(self) -> dict[str, Any]:
        status, body = self._post(PHONE_SEND, {"phoneNumber": {"number": self.spec.phone, "countryCode": ""}})
        if status >= 400:
            self._raise_for("security/verify/phone", status, body)
        return {"ok": True, "status": status, "body": body}

    def verify_phone_code(self, code: str) -> dict[str, Any]:
        status, body = self._post(PHONE_CODE, {"phoneNumberVerification": {"code": str(code)}})
        if status >= 400:
            self._raise_for("security/verify/phone/securitycode", status, body)
        return {"ok": True, "status": status, "body": body}

    def complete(self) -> dict[str, Any]:
        payload = {
            "email": self.spec.email,
            "password": self.spec.password,
            "firstName": self.spec.first_name,
            "lastName": self.spec.last_name,
            "birthday": self.spec.birthday,
            "locale": self.spec.locale,
            "phoneNumber": self.spec.phone,
        }
        status, body = self._post(COMPLETE, payload)
        if status >= 400:
            self._raise_for("account/complete", status, body)
        if not body:
            raise AppleSignupError(
                "account/complete 返回空 body：会话/机器人令牌不完整",
                kind=KIND_SESSION,
                detail={"status": status, "cookies": sorted(self.client.cookies.keys())},
            )
        return {"ok": True, "status": status, "body": body}

    # ------------------------------------------------------- 完整流程（编排）

    def run(
        self,
        *,
        sms: Callable[[], str] | None = None,
        email_code: Callable[[], str] | None = None,
        timeout: float = 300.0,
    ) -> dict[str, Any]:
        """走一遍：warm → validate password → complete（按需插手机/邮箱验证）。

        没有 `sms` 回调且 `phone` 为空时，会明确报 `apple_phone_required` 而不是瞎试。
        """
        started = time.time()
        steps: list[dict[str, Any]] = []

        steps.append({"step": "warm", **self.warm()})
        steps.append({"step": "validate_password", **self.validate_password()})

        if not self.spec.phone:
            raise AppleSignupError(
                "创建 Apple ID 必须绑手机号：传 --phone 并提供 --sms-provider",
                kind=KIND_PHONE,
                detail={"steps": steps},
            )
        try:
            steps.append({"step": "send_phone_code", **self.send_phone_code()})
        except AppleSignupError as exc:
            if exc.kind != KIND_SESSION:
                raise
            steps.append({"step": "send_phone_code", "deferred": str(exc)[:160]})

        if sms is not None:
            code = str(sms() or "").strip()
            if code:
                steps.append({"step": "verify_phone_code", **self.verify_phone_code(code)})

        if email_code is not None:
            code = str(email_code() or "").strip()
            if code:
                steps.append({"step": "email_code", "code": code[:2] + "****"})

        final = self.complete()
        steps.append({"step": "complete", "ok": final["ok"], "status": final["status"]})

        return {
            "ok": True,
            "email": self.spec.email,
            "seconds": round(time.time() - started, 1),
            "steps": steps,
        }


def capability(spec: SignupRequest, *, sms_configured: bool = False) -> Capability:
    """判断"现在能不能跑一次注册"。"""
    return Capability(
        session=bool(spec.cookies or spec.scnt),
        bot_token=bool(spec.bot_headers),
        email=bool(spec.email and "@" in spec.email),
        phone=bool(spec.phone),
        sms=sms_configured,
    )


def probe(*, proxy: str = "", timeout: float = 25.0) -> dict[str, Any]:
    """只读探活：确认端点存在性与当前会话行为（不发有效数据、不建号）。"""
    with httpx.Client(timeout=timeout, trust_env=False, follow_redirects=True) as client:
        client.headers.update(
            {"User-Agent": UA, "Content-Type": "application/json", "Accept": "application/json", "Origin": BASE}
        )
        report: dict[str, Any] = {"base": BASE, "endpoints": {}}
        for path, payload in (
            (VALIDATE_PASSWORD, {"password": "Xk9#mQ2vLp7!aB"}),
            (COMPLETE, {}),
            (PHONE_SEND, {}),
            (PHONE_CODE, {}),
        ):
            try:
                response = client.post(f"{BASE}{path}", json=payload)
                body = (response.text or "")[:160]
                report["endpoints"][path] = {
                    "status": response.status_code,
                    "exists": response.status_code in (200, 400, 401, 403, 405, 409, 422, 429),
                    "emptyBody": not (response.text or "").strip(),
                    "body": body,
                }
            except httpx.HTTPError as exc:
                report["endpoints"][path] = {"status": 0, "error": str(exc)[:120]}
        return report
