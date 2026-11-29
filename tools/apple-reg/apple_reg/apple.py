"""Apple ID → DeepAI：Camoufox 过 Apple 登录（含 2FA），协议层换 api_key。

DeepAI 只对 Google/Apple 登录的账号开放（邮箱注册的号一律 `social_login_required`）。
这条线用 **Apple ID**（icloud.com）走同一套 desktop_auth 流程：

    GET  https://deepai.org/deepai_code/desktop_auth/?state=&port=&code_challenge=…
      → 点 "Continue with Apple"
      → appleid.apple.com 登录（邮箱 + 密码 + 6 位 2FA）
      → 授权后回到 https://deepai.org/... → 302 到 http://127.0.0.1:<port>/?code=<code>
    POST https://deepai.org/deepai_code/desktop_auth/exchange/  {code, code_verifier}
      → {"api_key": "…"}   ← 这就是 DeepAI 的 Key，直接能用 /v1 反代

分工与 Google 路线一致：浏览器只负责"登录 + 拿 code"，换 Key 走协议层（快、可重试）。
2FA 码本地用 `totp.py` 算（RFC 6238），不需要 2fa.fun 之类的外部服务。
"""

from __future__ import annotations

import base64
import hashlib
import re
import secrets
import time
from typing import Any, Callable
from urllib.parse import quote

from . import accounts as accounts_mod
from . import totp as totp_mod
from .errors import (
    AppleError,
    KIND_2FA,
    KIND_BLOCKED,
    KIND_CODE_MISSING,
    KIND_DISABLED,
    KIND_LOCKED,
    KIND_LOGIN_FAILED,
)

DESKTOP_AUTH = "https://deepai.org/deepai_code/desktop_auth/"
EXCHANGE = "https://deepai.org/deepai_code/desktop_auth/exchange/"
PROFILE = "https://api.deepai.org/daily-time-sync/user/"

# Apple 页面上的按钮文案（中英都试）
APPLE_BUTTON_TEXTS = (
    "Continue with Apple",
    "Sign in with Apple",
    "Sign up with Apple",
    "使用 Apple 继续",
    "通过 Apple 登录",
    "Apple",
)

# ---- 自动逆向 overlay（scripts/rev-watch.mjs 产出，revcache 读取）----
def _overlay(data_dir: str = "data", line: str = "apple"):
    try:
        import sys
        from pathlib import Path as _Path

        root = _Path(__file__).resolve().parents[2] / "revcache"
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        from revcache import Overlay  # type: ignore import-not-found

        return Overlay(data_dir, line)
    except Exception:  # noqa: BLE001
        return None


def _pick(overlay, needles: tuple[str, ...], defaults: tuple[str, ...]) -> tuple[str, ...]:
    """overlay 命中值放最前，再接默认值（去重）。"""
    chain: list[str] = []
    if overlay is not None:
        hit = overlay.selector(*needles, default="")
        if hit:
            chain.append(hit)
    for item in defaults:
        if item and item not in chain:
            chain.append(item)
    return tuple(chain)


APPLE_EMAIL_SELECTORS = (
    "#account_name_text_field",
    "input[name='accountName']",
    "input[type='email']",
    "input[autocomplete='username']",
)

APPLE_PASSWORD_SELECTORS = (
    "#password_text_field",
    "input[type='password']",
    "input[name='password']",
)

APPLE_CODE_SELECTORS = (
    "input[type='tel']",
    "input[name='verificationCode']",
    "input[autocomplete='one-time-code']",
    "#char-0",
    "input[id^='char-']",
)

SUBMIT_TEXTS = ("Continue", "Next", "Sign In", "Verify", "继续", "下一步", "登录")


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def build_auth_url(*, port: int = 0, state: str = "", verifier: str = "") -> dict[str, Any]:
    """拼 DeepAI desktop_auth URL（PKCE S256），返回 url/verifier/state/port。"""
    verifier = verifier or _b64url(secrets.token_bytes(32))
    challenge = _b64url(hashlib.sha256(verifier.encode()).digest())
    state = state or secrets.token_hex(32)
    port = port or (secrets.randbelow(20000) + 45000)
    url = (
        f"{DESKTOP_AUTH}?state={quote(state)}&port={port}"
        f"&code_challenge={quote(challenge)}&code_challenge_method=S256"
    )
    return {"url": url, "verifier": verifier, "state": state, "port": port}


def extract_code(url: str) -> str:
    match = re.search(r"[?&#]code=([A-Za-z0-9._~%-]+)", url or "")
    return match.group(1) if match else ""


def _text_of(page: Any) -> str:
    try:
        return str(page.evaluate("() => document.body ? document.body.innerText.slice(0, 4000) : ''") or "")
    except Exception:  # noqa: BLE001
        return ""


# 各语种的"卡点"关键词（Apple 会按 Accept-Language / IP 决定语言，实测出现过西语）
_DISABLED = ("has been disabled", "is disabled", "已停用", "被停用", "deshabilitada", "desactivada", "deaktiviert")
_BLOCKED = ("too many", "demasiados intentos", "zu viele", "尝试次数过多")
_LOGIN_FAILED = (
    "incorrect",
    "wrong",
    "did not recognize",
    "密码错误",
    "vuelve a intentarlo",
    "revisa la informaci",
    "no es correcta",
    "contraseña incorrecta",
    "falsch",
    "incorrecto",
)
_NEED_2FA = (
    "verification code",
    "two-factor",
    "two factor",
    "6-digit",
    "验证码",
    "código de verificación",
    "codigo de verificacion",
    "verificación",
    "verificacion",
    "bestätigungscode",
    "code de vérification",
    "認証コード",
)


# Apple 的 `signin/complete` 用 403 + serviceErrors 说明原因，比页面文案准确得多
SERVICE_ERROR_KINDS = {
    "-20209": KIND_LOCKED,        # This Apple Account has been locked for security reasons
    "-20101": KIND_LOGIN_FAILED,  # 账号或密码不正确
    "-22406": KIND_BLOCKED,       # 尝试次数过多
    "-20208": KIND_2FA,
    "-20706": KIND_2FA,
}


def parse_service_errors(body: str) -> list[dict[str, str]]:
    """从 `{"serviceErrors":[{"code":"-20209","message":"…"}]}` 里取错误。"""
    import json as _json

    try:
        payload = _json.loads(body or "{}")
    except (ValueError, TypeError):
        return []
    rows = payload.get("serviceErrors") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return []
    out: list[dict[str, str]] = []
    for row in rows:
        if isinstance(row, dict):
            out.append({"code": str(row.get("code") or ""), "message": str(row.get("message") or "")})
    return out


def classify_service_errors(errors: list[dict[str, str]]) -> tuple[str, str]:
    """错误码列表 → (kind, message)。没命中返回 ("", "")。"""
    for row in errors or []:
        kind = SERVICE_ERROR_KINDS.get(row.get("code", ""))
        if kind:
            return kind, row.get("message", "")
    for row in errors or []:
        if row.get("code"):
            return KIND_LOGIN_FAILED, row.get("message", "")
    return "", ""


def classify_page(text: str) -> str:
    """从页面文案判断卡在哪（返回空串=继续走）。"""
    lowered = (text or "").lower()
    if any(word in lowered for word in _DISABLED):
        return KIND_DISABLED
    if any(word in lowered for word in _BLOCKED):
        return KIND_BLOCKED
    if any(word in lowered for word in _LOGIN_FAILED):
        return KIND_LOGIN_FAILED
    if any(word in lowered for word in _NEED_2FA):
        return KIND_2FA
    return ""


def _visible(page: Any, selectors: tuple[str, ...]) -> bool:
    for selector in selectors:
        try:
            if page.locator(selector).first.count():
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def _click_text(page: Any, texts: tuple[str, ...], *, timeout_ms: int = 6000) -> bool:
    for text in texts:
        for selector in (
            f"button:has-text('{text}')",
            f"a:has-text('{text}')",
            f"div[role='button']:has-text('{text}')",
            f"text={text}",
        ):
            try:
                locator = page.locator(selector).first
                if locator.count():
                    locator.click(timeout=timeout_ms)
                    return True
            except Exception:  # noqa: BLE001
                continue
    return False


def click_apple(page: Any, *, timeout_ms: int = 8000) -> bool:
    """在 DeepAI 的 desktop_auth 页点 Apple 登录（文案 + 结构兜底）。"""
    if _click_text(page, APPLE_BUTTON_TEXTS, timeout_ms=timeout_ms):
        return True
    for selector in (
        "[aria-label*='Apple' i]",
        "button[data-provider='apple']",
        "a[href*='appleid.apple.com']",
        "svg[aria-label*='Apple' i]",
    ):
        try:
            locator = page.locator(selector).first
            if locator.count():
                locator.click(timeout=timeout_ms)
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def _fill_first(page: Any, selectors: tuple[str, ...], value: str, *, timeout_ms: int = 15000) -> bool:
    """填值。先 click + 逐字符键入（Apple 的 SRP 客户端依赖真实键盘事件），失败再退回 fill。"""
    for selector in selectors:
        try:
            locator = page.locator(selector).first
            if not locator.count():
                continue
            try:
                locator.click(timeout=timeout_ms)
                page.keyboard.press("Control+A")
                page.keyboard.press("Delete")
                for char in str(value):
                    page.keyboard.type(char, delay=25)
                    page.wait_for_timeout(8)
                # 触发一次 blur，让 Apple 的校验器跑起来
                page.keyboard.press("Tab")
                return True
            except Exception:  # noqa: BLE001
                locator.fill(value, timeout=timeout_ms)
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


# Apple 登录页真正的提交键：`button#sign-in`（文案是 Continue，输入合法前是 disabled）
# 注意 `button:has-text("Sign In")` 会误命中 `#swp` "Sign in with iPhone"，所以必须精确。
APPLE_SUBMIT_SELECTORS = (
    "button#sign-in",
    "#sign-in",
    "button.signin-v2__button",
    "button[type='submit'][id='sign-in']",
)


def _wait_enabled(page: Any, selector: str, *, timeout_ms: int = 8000) -> bool:
    """等按钮从 disabled 变可点（Apple 会在两个输入都填好后才启用）。"""
    deadline = timeout_ms / 1000
    waited = 0.0
    while waited < deadline:
        try:
            locator = page.locator(selector).first
            if locator.count() and locator.is_enabled():
                return True
        except Exception:  # noqa: BLE001
            pass
        page.wait_for_timeout(500)
        waited += 0.5
    return False


def _click_by_rect(page: Any, selector: str) -> bool:
    """按坐标点：Apple 的按钮外面套了层容器，locator.click 有时被吞掉，
    真实鼠标坐标（mouse.click）实测才稳定触发 signin/complete。"""
    try:
        rect = page.evaluate(
            """(sel) => {
                const el = document.querySelector(sel);
                if (!el) return null;
                const r = el.getBoundingClientRect();
                if (!r.width || !r.height) return null;
                return {x: r.x + r.width / 2, y: r.y + r.height / 2};
            }""",
            selector,
        )
    except Exception:  # noqa: BLE001
        return False
    if not rect:
        return False
    try:
        page.mouse.click(rect["x"], rect["y"])
        return True
    except Exception:  # noqa: BLE001
        return False


def _submit(page: Any, *, timeout_ms: int = 5000) -> bool:
    """点 Apple 的提交键。返回是否点到了。

    顺序：`#sign-in` 等启用 → locator.click → **坐标点击兜底** → 精确文案 → 表单键 → 回车。
    """
    for selector in APPLE_SUBMIT_SELECTORS:
        try:
            locator = page.locator(selector).first
            if not locator.count():
                continue
            _wait_enabled(page, selector, timeout_ms=timeout_ms + 4000)
            try:
                locator.click(timeout=timeout_ms)
                return True
            except Exception:  # noqa: BLE001
                if _click_by_rect(page, selector):
                    return True
        except Exception:  # noqa: BLE001
            continue

    # 精确文案（exact=True 才不会命中 "Sign in with iPhone"）
    for name in ("Continue", "Sign In", "Next", "继续", "下一步"):
        try:
            locator = page.get_by_role("button", name=name, exact=True).first
            if locator.count() and locator.is_enabled():
                locator.click(timeout=timeout_ms)
                return True
        except Exception:  # noqa: BLE001
            continue

    # 表单里的提交键（跳过导航栏那两个 globalnav）
    try:
        buttons = page.locator("form button[type='submit']")
        count = buttons.count()
        for index in range(count):
            candidate = buttons.nth(index)
            try:
                aria = (candidate.get_attribute("aria-label") or "").lower()
                cls = (candidate.get_attribute("class") or "").lower()
                if "menu" in aria or "globalnav" in cls:
                    continue
                if candidate.is_enabled():
                    candidate.click(timeout=timeout_ms)
                    return True
            except Exception:  # noqa: BLE001
                continue
    except Exception:  # noqa: BLE001
        pass

    # 兜底：在密码框回车
    for selector in APPLE_PASSWORD_SELECTORS:
        try:
            locator = page.locator(selector).first
            if locator.count():
                locator.click(timeout=timeout_ms)
                page.keyboard.press("Enter")
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def _state(page: Any) -> str:
    """页面状态：error / 2fa / form（还停在登录表单）/ moved（已离开）"""
    kind = classify_page(_text_of(page))
    if kind in (KIND_DISABLED, KIND_BLOCKED, KIND_LOGIN_FAILED):
        return "error"
    if kind == KIND_2FA:
        return "2fa"
    if _visible(page, APPLE_PASSWORD_SELECTORS) or _visible(page, APPLE_EMAIL_SELECTORS):
        return "form"
    return "moved"


def fill_apple_login(
    page: Any,
    account: accounts_mod.AppleAccount,
    *,
    code_provider: Callable[[], str] | None = None,
    timeout_ms: int = 15000,
    email_selectors: tuple[str, ...] | None = None,
    password_selectors: tuple[str, ...] | None = None,
    submit_selectors: tuple[str, ...] | None = None,
) -> str:
    """填邮箱 → 密码 → （需要时）2FA。返回空串表示应继续等待跳转。

    关键：新版 Apple 登录页把"邮箱 + 密码"放在**同一页**，如果分两次提交，
    第一次会因为没有密码而报"检查你输入的账号信息"，看起来像密码错。
    所以先探测是否同页，再决定"一次提交"还是"分两步"。
    """
    # 等页面渲染出第一个输入框（弹窗加载慢）
    for _ in range(20):
        if _visible(page, email_selectors or APPLE_EMAIL_SELECTORS) or _visible(page, password_selectors or APPLE_PASSWORD_SELECTORS):
            break
        page.wait_for_timeout(1000)

    has_email = _fill_first(page, email_selectors or APPLE_EMAIL_SELECTORS, account.email, timeout_ms=timeout_ms)
    has_password = _fill_first(page, password_selectors or APPLE_PASSWORD_SELECTORS, account.password, timeout_ms=timeout_ms)

    if not has_email and not has_password:
        return classify_page(_text_of(page)) or KIND_LOGIN_FAILED

    if has_email and has_password:
        _submit(page)
        page.wait_for_timeout(4000)
    elif has_email:
        _submit(page)
        page.wait_for_timeout(3000)
        if not _fill_first(page, password_selectors or APPLE_PASSWORD_SELECTORS, account.password, timeout_ms=timeout_ms):
            return classify_page(_text_of(page)) or KIND_LOGIN_FAILED
        _submit(page)
        page.wait_for_timeout(4000)
    else:
        _submit(page)
        page.wait_for_timeout(4000)

    # 提交后必须"离开表单"才算真的进去。停在表单 = 根本没提交成功（或凭据被拒）
    state = _state(page)
    if state == "form":
        # 再试一次：坐标点击提交键（locator.click 可能被容器吞掉）
        for selector in APPLE_SUBMIT_SELECTORS:
            if _click_by_rect(page, selector):
                page.wait_for_timeout(4000)
                state = _state(page)
                break
    if state == "form":
        # 再试一次：重新填密码 + 回车（Apple 的表单有时只认回车）
        _fill_first(page, APPLE_PASSWORD_SELECTORS, account.password, timeout_ms=timeout_ms)
        for selector in APPLE_PASSWORD_SELECTORS:
            try:
                box = page.locator(selector).first
                if box.count():
                    box.click(timeout=4000)
                    page.keyboard.press("Enter")
                    break
            except Exception:  # noqa: BLE001
                continue
        page.wait_for_timeout(4000)
        state = _state(page)
    if state == "error":
        return KIND_LOGIN_FAILED
    if state == "form":
        return KIND_LOGIN_FAILED

    # 2FA：轮询几秒，避免页面还在转圈就判定"没 2FA"
    kind = ""
    for _ in range(8):
        kind = classify_page(_text_of(page))
        if kind:
            break
        page.wait_for_timeout(1000)
    if kind != KIND_2FA:
        return kind

    if not account.has_totp:
        return KIND_2FA
    provider = code_provider or (lambda: totp_mod.wait_fresh(account.totp_secret))
    code = str(provider() or "").strip()
    if not code:
        return KIND_2FA

    if _fill_first(page, APPLE_CODE_SELECTORS[:3], code, timeout_ms=8000):
        _submit(page)
    else:
        digits = [c for c in code if c.isdigit()]
        typed = 0
        for index, digit in enumerate(digits):
            try:
                box = page.locator(f"#char-{index}").first
                if box.count():
                    box.fill(digit, timeout=4000)
                    typed += 1
            except Exception:  # noqa: BLE001
                continue
        if typed < len(digits):
            try:
                page.locator("input[id^='char-'], input[type='tel']").first.click(timeout=4000)
                for digit in digits:
                    page.keyboard.type(digit)
            except Exception:  # noqa: BLE001
                pass
        _submit(page)
    page.wait_for_timeout(3500)

    # 2FA 之后也可能报错（码错/过期）
    for _ in range(6):
        kind = classify_page(_text_of(page))
        if kind:
            return kind
        page.wait_for_timeout(1000)
    return ""


def _handle_apple_prompts(page: Any, *, rounds: int = 4) -> None:
    """信任浏览器 / 授权共享邮箱 之类的中间页。"""
    for _ in range(rounds):
        clicked = _click_text(
            page,
            ("Trust", "Trust This Browser", "Continue", "Allow", "Share My Email", "继续", "允许", "信任"),
            timeout_ms=3000,
        )
        page.wait_for_timeout(1500)
        if not clicked:
            return


def exchange_code(code: str, verifier: str, *, proxy: str = "", timeout: float = 30.0) -> dict[str, Any]:
    """用 code + PKCE verifier 换 DeepAI api_key。"""
    import httpx

    kwargs: dict[str, Any] = {"timeout": timeout, "trust_env": False}
    if proxy:
        kwargs["proxy"] = proxy
    with httpx.Client(**kwargs) as client:
        last: httpx.Response | None = None
        for path in ("v2/", ""):
            last = client.post(
                f"{EXCHANGE}{path}",
                json={"code": code, "code_verifier": verifier},
                headers={"Content-Type": "application/json", "Accept": "application/json"},
            )
            if last.status_code == 404 and path == "v2/":
                continue
            break
        assert last is not None
        if last.status_code >= 400:
            raise AppleError(f"exchange 失败（HTTP {last.status_code}）", detail=last.text[:200])
        payload = last.json() if last.content else {}
        key = payload.get("api_key") if isinstance(payload, dict) else None
        if not isinstance(key, str) or not key.strip():
            raise AppleError("exchange 没有返回 api_key", kind=KIND_CODE_MISSING)
        return payload


def verify_key(api_key: str, *, proxy: str = "", timeout: float = 30.0) -> dict[str, Any]:
    """用 api_key 打一次 profile，确认号是活的。"""
    import httpx

    kwargs: dict[str, Any] = {"timeout": timeout, "trust_env": False}
    if proxy:
        kwargs["proxy"] = proxy
    with httpx.Client(**kwargs) as client:
        response = client.get(PROFILE, headers={"api-key": api_key, "Accept": "application/json"})
        ok = response.status_code < 400
        try:
            payload: Any = response.json()
        except ValueError:
            payload = {"raw": (response.text or "")[:200]}
        return {"ok": ok, "status": response.status_code, "profile": payload if ok else None, "body": None if ok else payload}


def _launch(*, headless: bool, proxy: str, geoip: bool = True) -> Any:
    try:
        from camoufox.sync_api import Camoufox  # type: ignore import-not-found
    except ImportError as exc:  # pragma: no cover
        raise AppleError("camoufox 没装：pip install 'camoufox[geoip]'") from exc
    kwargs: dict[str, Any] = {
        "headless": headless,
        "humanize": True,
        "os": "windows",
        # geoip 会把时区/语言跟着出口 IP 走（实测出现过西语页面），登录流程用英文更稳
        "geoip": False,
        "locale": "en-US",
    }
    if proxy:
        kwargs["proxy"] = {"server": proxy}
    return Camoufox(**kwargs)


def _force_english(page: Any) -> None:
    """让 Apple 的页面按英文渲染（它的语言由 Accept-Language 决定）。"""
    try:
        page.set_extra_http_headers(
            {"Accept-Language": "en-US,en;q=0.9", "User-Agent": page.evaluate("() => navigator.userAgent")}
        )
    except Exception:  # noqa: BLE001
        pass


def run_apple_flow(
    account: accounts_mod.AppleAccount,
    *,
    headless: bool = True,
    proxy: str = "",
    timeout: float = 240.0,
    code_provider: Callable[[], str] | None = None,
    data_dir: str = "data",
    line: str = "apple",
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Apple 登录 → code → api_key。返回可直接入池的记录。"""
    say = log or (lambda _m: None)
    overlay = _overlay(data_dir, line)
    sel_email = _pick(overlay, ("account_name",), APPLE_EMAIL_SELECTORS)
    sel_password = _pick(overlay, ("password",), APPLE_PASSWORD_SELECTORS)
    sel_submit = _pick(overlay, ("sign-in",), APPLE_SUBMIT_SELECTORS)
    if overlay is not None and overlay.loaded:
        say(f"overlay：{len(overlay.selectors)} 个锚点 / {len(overlay.fields)} 个字段")
    auth = build_auth_url()
    deadline = time.time() + timeout
    code = ""
    seen_urls: list[str] = []

    def note_url(url: str) -> str:
        """记录并解析任何"可能带 code 的 URL"（请求/跳转/弹窗都算）。"""
        if not url:
            return ""
        if len(seen_urls) < 200 and url not in seen_urls:
            seen_urls.append(url[:300])
        found = extract_code(url)
        if found:
            return found
        # 有些实现把 code 放在 fragment 或 JSON 里
        return ""

    with _launch(headless=headless, proxy=proxy) as browser:
        page = browser.new_page()
        _force_english(page)
        # 打开 desktop_auth：网络抖动很常见（实测出现过 NS_ERROR_CONNECTION_REFUSED），重试两次
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                page.goto(auth["url"], wait_until="domcontentloaded", timeout=int(timeout * 1000))
                last_error = None
                break
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                say(f"打开 desktop_auth 失败（第 {attempt + 1} 次）：{str(exc)[:80]}")
                page.wait_for_timeout(2500)
        if last_error is not None:
            raise AppleError(f"打不开 desktop_auth：{str(last_error)[:120]}", kind=KIND_LOGIN_FAILED)
        page.wait_for_timeout(2500)

        # Apple 的 JS SDK 可能开 **弹窗**（window.open）而不是同页跳转，两种都要跟
        context = getattr(page, "context", None)
        pages_before = set(getattr(context, "pages", []) or [])

        # 网络层：request 抓 code；response 抓 Apple 的 serviceErrors（失败原因在这里）
        apple_errors: list[dict[str, str]] = []

        def on_request(request: Any) -> None:
            nonlocal code
            if code:
                return
            url = getattr(request, "url", "") or ""
            found = note_url(url)
            if found:
                code = found
                say("从网络请求里抓到 code")

        def on_response(response: Any) -> None:
            url = getattr(response, "url", "") or ""
            if "appleauth/auth/signin/complete" not in url and "appleauth/auth/verify" not in url:
                return
            try:
                body = response.text()
            except Exception:  # noqa: BLE001
                return
            errors = parse_service_errors(body)
            if errors:
                apple_errors.extend(errors)
                say(f"Apple 服务端错误 {errors[0].get('code')}：{errors[0].get('message', '')[:80]}")

        try:
            context.on("request", on_request) if context is not None else page.on("request", on_request)
        except Exception:  # noqa: BLE001
            pass
        try:
            context.on("response", on_response) if context is not None else page.on("response", on_response)
        except Exception:  # noqa: BLE001
            pass

        if not click_apple(page):
            raise AppleError(
                "desktop-auth 页上找不到 Apple 登录按钮",
                kind=KIND_LOGIN_FAILED,
                detail=_text_of(page)[:200],
            )
        say("已点击 Apple 登录")
        page.wait_for_timeout(3000)

        target = page
        if context is not None:
            for _ in range(6):
                fresh = [p for p in (getattr(context, "pages", []) or []) if p not in pages_before]
                if fresh:
                    target = fresh[-1]
                    say("Apple 登录在弹窗里，已切过去")
                    break
                page.wait_for_timeout(1000)
        if target is not page:
            try:
                target.wait_for_load_state("domcontentloaded", timeout=20000)
            except Exception:  # noqa: BLE001
                pass

        kind = fill_apple_login(
            target,
            account,
            code_provider=code_provider,
            email_selectors=sel_email,
            password_selectors=sel_password,
            submit_selectors=sel_submit,
        )
        mapped, apple_message = classify_service_errors(apple_errors)
        if mapped:
            kind = mapped
        if kind:
            hint = ""
            if kind == KIND_LOCKED:
                hint = "：账号被 Apple 锁定，需要去 https://iforgot.apple.com 解锁后再试"
            elif kind == KIND_BLOCKED:
                hint = "：尝试次数过多，换出口并等 1-2 小时"
            detail = {
                "kind": kind,
                "serviceErrors": apple_errors,
                "appleMessage": apple_message,
                "pageUrl": getattr(page, "url", "")[:200],
                "popupUrl": getattr(target, "url", "")[:200],
                "popupText": _text_of(target)[:1200],
                "seenUrls": seen_urls[-20:],
            }
            diag_path = _write_diag(detail)
            errors_text = "；".join(f"{e['code']} {e['message'][:60]}" for e in apple_errors[:2])
            raise AppleError(
                f"Apple 登录卡住：{kind}{hint}"
                + (f"（Apple: {errors_text}）" if errors_text else "")
                + f" 诊断 {diag_path}",
                kind=kind,
                detail=detail,
            )
        say("Apple 账号已通过（含 2FA）")

        while time.time() < deadline:
            page.wait_for_timeout(1500)
            for candidate in (target, page):
                code = code or note_url(getattr(candidate, "url", "") or "")
            if code:
                break
            _handle_apple_prompts(target)
            _handle_apple_prompts(page)
            for candidate in (target, page):
                code = code or note_url(getattr(candidate, "url", "") or "")
            if code:
                break
            # 弹窗自己关了也说明流程走完了，回到主窗看跳转
            closed = False
            try:
                closed = bool(getattr(target, "is_closed", lambda: False)())
            except Exception:  # noqa: BLE001
                closed = False
            if closed:
                say("Apple 弹窗已关闭，等主窗跳转")
                target = page
            kind = classify_page(_text_of(target)) or classify_page(_text_of(page))
            if kind in (KIND_DISABLED, KIND_BLOCKED, KIND_LOGIN_FAILED):
                raise AppleError(f"Apple 登录失败：{kind}", kind=kind, detail=_text_of(target)[:300])

        if not code:
            diag = {
                "authUrl": auth["url"],
                "pageUrl": getattr(page, "url", ""),
                "popupUrl": getattr(target, "url", ""),
                "popupClosed": _safe_closed(target),
                "seenUrls": seen_urls[-40:],
                "popupText": _text_of(target)[:1500],
                "pageText": _text_of(page)[:1500],
            }
            diag_path = _write_diag(diag)
            raise AppleError(
                f"没拿到 desktop-auth code（授权可能没走完）诊断已写 {diag_path}",
                kind=KIND_CODE_MISSING,
                detail=diag,
            )

        say(f"拿到 code {code[:8]}…")

    payload = exchange_code(code, auth["verifier"], proxy=proxy)
    api_key = str(payload.get("api_key") or "")
    if not api_key:
        raise AppleError("exchange 没有返回 api_key", kind=KIND_CODE_MISSING)

    return {
        "email": account.email,
        "password": account.password,
        "auth": "apple",
        "api_key": api_key,
        "api_key_source": "apple_desktop_auth",
        "totp_secret": account.totp_secret,
        "note": account.note,
    }


def _safe_closed(page: Any) -> bool:
    try:
        return bool(getattr(page, "is_closed", lambda: False)())
    except Exception:  # noqa: BLE001
        return False


def _write_diag(payload: dict[str, Any]) -> str:
    """把失败现场写进 out/apple/diag-<ts>.json，方便下次调选择器。"""
    import json
    import os
    import time as _time
    from pathlib import Path

    out_dir = Path(os.environ.get("APPLE_DIAG_DIR", "out/apple"))
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"diag-{int(_time.time())}.json"
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return str(path)
    except Exception:  # noqa: BLE001
        return "(写诊断失败)"
