"""Google 登录路线：Camoufox 过 Google，协议层换 api_key。

为什么这条路可行（已核对本仓 `protocol.py`）：

    DESKTOP_AUTH = https://deepai.org/deepai_code/desktop_auth/
    EXCHANGE     = https://deepai.org/deepai_code/desktop_auth/exchange/

DeepAI 的桌面端用 **loopback + PKCE**：带 `state/port/code_challenge` 打开
`desktop_auth/`，页面让你选登录方式；用 Google 登录成功后，它会 302 到
`http://127.0.0.1:<port>/?code=…`。拿到 `code` 再 POST `exchange/`
（body `{code, code_verifier}`）就换回 `api_key`。

所以分工是：

    Camoufox  → 只负责"Google 那一段"（含人机验证/2FA），把 code 带回来
    协议层    → 负责换 Key + 拉 profile（快、可重试、指纹干净）

这和"邮箱注册"那条线的差别只在第一步：邮箱号会被 `social_login_required` 拒绝，
Google 号才是 DeepAI 认的账号。
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import quote, urlparse

from .errors import SignupError
from .protocol import API, DESKTOP_AUTH, EXCHANGE, ORIGIN

# 明确的失败分类：这三种都需要人介入，不该在批量里无脑重试
GOOGLE_BLOCKED = "google_blocked"          # "This browser or app may not be secure"
GOOGLE_CAPTCHA = "google_captcha"          # reCAPTCHA / "unusual traffic"
GOOGLE_2FA = "google_2fa"                  # 要 TOTP / 备用码 / 设备确认
GOOGLE_LOGIN_FAILED = "google_login_failed"
GOOGLE_CODE_MISSING = "google_code_missing"


class GoogleError(SignupError):
    """Google 路线失败（`kind` 用于批量决策）。"""

    def __init__(self, message: str, *, kind: str = GOOGLE_LOGIN_FAILED, detail: Any = None) -> None:
        super().__init__(message, detail=detail)
        self.kind = kind


@dataclass(slots=True)
class GoogleAccount:
    """一个可登录的 Google 账号（tempgmail / 已购号 / 自有号都长这样）。"""

    email: str
    password: str
    totp_secret: str = ""
    recovery_email: str = ""
    note: str = ""

    def as_dict(self) -> dict[str, str]:
        return {
            "email": self.email,
            "password": self.password,
            "totp_secret": self.totp_secret,
            "recovery_email": self.recovery_email,
            "note": self.note,
        }


def parse_accounts(text: str) -> list[GoogleAccount]:
    """一行一个：`email:password` 或 `email:password:totp`，`#` 开头跳过。"""
    out: list[GoogleAccount] = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split(":")]
        if len(parts) < 2:
            continue
        out.append(
            GoogleAccount(
                email=parts[0],
                password=parts[1],
                totp_secret=parts[2] if len(parts) > 2 else "",
            )
        )
    return out


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def build_auth_url(*, port: int = 0, state: str = "", verifier: str = "") -> dict[str, Any]:
    """拼 desktop-auth URL（PKCE S256），返回 url + verifier/state/port 供换 Key。"""
    verifier = verifier or _b64url(secrets.token_bytes(32))
    challenge = _b64url(hashlib.sha256(verifier.encode()).digest())
    state = state or secrets.token_hex(32)
    port = port or (secrets.randbelow(20000) + 45000)
    url = (
        f"{DESKTOP_AUTH}?state={quote(state)}&port={port}"
        f"&code_challenge={quote(challenge)}&code_challenge_method=S256"
    )
    return {"url": url, "verifier": verifier, "state": state, "port": port, "redirect": f"http://127.0.0.1:{port}/"}


def extract_code(url: str) -> str:
    match = re.search(r"[?&#]code=([A-Za-z0-9._~%-]+)", url or "")
    return match.group(1) if match else ""


# ---------------------------------------------------------------- 浏览器驱动


GOOGLE_BUTTON_TEXTS = (
    "Continue with Google",
    "Sign in with Google",
    "Google",
    "使用 Google 继续",
    "使用 Google 登录",
)

GOOGLE_EMAIL_SELECTORS = (
    "input[type='email']",
    "input[name='identifier']",
    "#identifierId",
)

GOOGLE_PASSWORD_SELECTORS = (
    "input[type='password']",
    "input[name='Passwd']",
    "#password input",
)


def _text_of(page: Any) -> str:
    try:
        return str(page.evaluate("() => document.body ? document.body.innerText.slice(0, 4000) : ''") or "")
    except Exception:  # noqa: BLE001
        return ""


def classify_page(text: str) -> str:
    """从页面文案判断卡在哪一步（只用小写关键词，避免误伤中文）。"""
    lowered = (text or "").lower()
    if "this browser or app may not be secure" in lowered:
        return GOOGLE_BLOCKED
    if "unusual traffic" in lowered or "recaptcha" in lowered or "verify you are human" in lowered:
        return GOOGLE_CAPTCHA
    if "2-step" in lowered or "verification code" in lowered or "authenticator" in lowered or "try another way" in lowered:
        return GOOGLE_2FA
    if "couldn't find your google account" in lowered or "wrong password" in lowered or "incorrect" in lowered:
        return GOOGLE_LOGIN_FAILED
    return ""


def click_google(page: Any, *, timeout_ms: int = 8000) -> bool:
    """在 desktop-auth 页上点 "Continue with Google"（文案/属性两路兜底）。"""
    for text in GOOGLE_BUTTON_TEXTS:
        for selector in (
            f"button:has-text('{text}')",
            f"a:has-text('{text}')",
            f"text={text}",
        ):
            try:
                locator = page.locator(selector).first
                if locator.count():
                    locator.click(timeout=timeout_ms)
                    return True
            except Exception:  # noqa: BLE001
                continue
    # 结构兜底：Google 按钮常带 aria-label / data-provider
    for selector in ("[aria-label*='Google' i]", "[data-provider='google']", "a[href*='google']"):
        try:
            locator = page.locator(selector).first
            if locator.count():
                locator.click(timeout=timeout_ms)
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def fill_google_login(page: Any, account: GoogleAccount, *, totp: Callable[[str], str] | None = None,
                      timeout_ms: int = 15000) -> str:
    """把 Google 的邮箱/密码（可选 TOTP）输完；返回 `""` 表示继续往下走。"""
    # 邮箱
    filled = False
    for selector in GOOGLE_EMAIL_SELECTORS:
        try:
            locator = page.locator(selector).first
            if locator.count():
                locator.fill(account.email, timeout=timeout_ms)
                filled = True
                break
        except Exception:  # noqa: BLE001
            continue
    if not filled:
        return classify_page(_text_of(page)) or GOOGLE_LOGIN_FAILED

    for text in ("Next", "下一步", "继续"):
        try:
            page.locator(f"button:has-text('{text}')").first.click(timeout=4000)
            break
        except Exception:  # noqa: BLE001
            continue
    page.wait_for_timeout(1500)

    # 密码
    for selector in GOOGLE_PASSWORD_SELECTORS:
        try:
            locator = page.locator(selector).first
            if locator.count():
                locator.fill(account.password, timeout=timeout_ms)
                for text in ("Next", "下一步", "继续"):
                    try:
                        page.locator(f"button:has-text('{text}')").first.click(timeout=4000)
                        break
                    except Exception:  # noqa: BLE001
                        continue
                page.wait_for_timeout(2000)
                break
        except Exception:  # noqa: BLE001
            continue

    # TOTP（有 secret 就自己算，没有就交给分类器）
    text = _text_of(page)
    kind = classify_page(text)
    if kind == GOOGLE_2FA and account.totp_secret and totp is not None:
        try:
            code = totp(account.totp_secret)
        except Exception as exc:  # noqa: BLE001
            raise GoogleError(f"TOTP 计算失败：{exc}", kind=GOOGLE_2FA) from exc
        for selector in ("input[type='tel']", "input[name='totpPin']", "input[inputmode='numeric']"):
            try:
                locator = page.locator(selector).first
                if locator.count():
                    locator.fill(str(code), timeout=8000)
                    for label in ("Next", "下一步", "Verify"):
                        try:
                            page.locator(f"button:has-text('{label}')").first.click(timeout=4000)
                            break
                        except Exception:  # noqa: BLE001
                            continue
                    page.wait_for_timeout(2000)
                    kind = classify_page(_text_of(page))
                    break
            except Exception:  # noqa: BLE001
                continue
    return kind


def _launch_browser(*, headless: bool, proxy: str, geoip: bool = True) -> Any:
    try:
        from camoufox.sync_api import Camoufox  # type: ignore import-not-found
    except ImportError as exc:  # pragma: no cover - 取决于环境
        raise SignupError("camoufox 没装：pip install 'camoufox[geoip]'") from exc
    kwargs: dict[str, Any] = {"headless": headless, "humanize": True, "os": "windows", "geoip": geoip}
    if proxy:
        kwargs["proxy"] = {"server": proxy}
    return Camoufox(**kwargs)


def run_google_flow(
    account: GoogleAccount,
    *,
    headless: bool = True,
    proxy: str = "",
    timeout: float = 180.0,
    totp: Callable[[str], str] | None = None,
    log: Callable[[str], None] | None = None,
    exchange_in_page: bool = False,
) -> dict[str, Any]:
    """Camoufox 走 Google → 拿 code → 换 api_key。返回与邮箱线同形状的记录。"""
    say = log or (lambda _m: None)
    auth = build_auth_url()
    deadline = time.time() + timeout
    code = ""

    with _launch_browser(headless=headless, proxy=proxy) as browser:
        page = browser.new_page()
        page.goto(auth["url"], wait_until="domcontentloaded", timeout=int(timeout * 1000))
        page.wait_for_timeout(2500)

        if not click_google(page):
            kind = classify_page(_text_of(page)) or GOOGLE_LOGIN_FAILED
            raise GoogleError("desktop-auth 页上找不到 Google 登录按钮", kind=kind, detail=_text_of(page)[:200])

        say("已点击 Google 登录")
        kind = fill_google_login(page, account, totp=totp)
        if kind:
            raise GoogleError(f"Google 登录卡住：{kind}", kind=kind, detail=_text_of(page)[:300])

        # 等 loopback 重定向把 code 带回来
        while time.time() < deadline:
            page.wait_for_timeout(1500)
            current = page.url or ""
            code = extract_code(current)
            if code:
                break
            if auth["port"] and str(auth["port"]) in current:
                code = extract_code(current)
                if code:
                    break
            text = _text_of(page)
            if "allow" in text.lower() or "continue" in text.lower():
                for label in ("Continue", "Allow", "继续", "允许"):
                    try:
                        page.locator(f"button:has-text('{label}')").first.click(timeout=2500)
                        break
                    except Exception:  # noqa: BLE001
                        continue
            kind = classify_page(text)
            if kind in (GOOGLE_BLOCKED, GOOGLE_CAPTCHA, GOOGLE_2FA, GOOGLE_LOGIN_FAILED):
                raise GoogleError(f"Google 登录失败：{kind}", kind=kind, detail=text[:300])

        if not code:
            raise GoogleError("没拿到 desktop-auth code（Google 登录可能没走完）", kind=GOOGLE_CODE_MISSING)

        say(f"拿到 code {code[:8]}…")
        payload: dict[str, Any] = {}
        if exchange_in_page:
            try:
                payload = page.evaluate(
                    """async ({code, verifier, url}) => {
                        const r = await fetch(url, {
                            method: 'POST',
                            credentials: 'include',
                            headers: {'Content-Type': 'application/json'},
                            body: JSON.stringify({code, code_verifier: verifier}),
                        });
                        return await r.json();
                    }""",
                    {"code": code, "verifier": auth["verifier"], "url": EXCHANGE},
                )
            except Exception as exc:  # noqa: BLE001
                say(f"页内交换失败，改走协议层：{exc}")

    api_key = str((payload or {}).get("api_key") or "")
    if not api_key:
        # 协议层交换（更快、可重试）
        from .protocol import DeepAI

        with DeepAI(proxy=proxy) as client:
            payload = client.exchange_code(code, auth["verifier"])
            api_key = str(payload.get("api_key") or "")
            if not api_key:
                raise GoogleError("exchange 没有返回 api_key", kind=GOOGLE_LOGIN_FAILED)

    return {
        "email": account.email,
        "password": account.password,
        "auth": "google",
        "api_key": api_key,
        "api_key_source": "google_desktop_auth",
        "sessionid": "",
        "csrftoken": "",
        "note": account.note,
        "profile": {},
    }


def verify_key(api_key: str, *, proxy: str = "", timeout: float = 30.0) -> dict[str, Any]:
    """用 api_key 打一次 profile / 生成接口，确认号是活的。"""
    from .net import build_client, request

    client = build_client(proxy=proxy, timeout=timeout)
    try:
        response = request(
            client,
            "GET",
            f"{API}/daily-time-sync/user/",
            headers={"api-key": api_key, "Accept": "application/json"},
        )
        ok = response.status_code < 400
        payload: dict[str, Any] = {}
        try:
            payload = response.json()
        except ValueError:
            payload = {"raw": (response.text or "")[:200]}
        return {"ok": ok, "status": response.status_code, "profile": payload if ok else None, "body": payload if not ok else None}
    finally:
        client.close()
