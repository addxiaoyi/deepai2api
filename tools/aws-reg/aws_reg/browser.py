"""浏览器腿：AWS 注册向导的"半自动开号"。

为什么需要它（重要）：实测 hCaptcha **不在页面加载时挂载**，而是点 Continue 提交后才出现。
所以"先取 token 再发协议请求"这条路在 AWS 上走不通 —— 正确顺序是：

```
填邮箱/密码/姓名  →  点 Continue  →  hCaptcha 出现  →  过验证  →  手机验证  →  完成
```

本模块把这条链跑成 **assisted（半自动）**：

* 自动：填字段、点按钮、点 hCaptcha 复选框、抓 cookie / localStorage / accountId
* 需要人：验证码偶尔要手点、手机验证码要人填（或由 `--phone-code` 提供）

跑完把会话落盘，进 `Store`，后续可用来复登或对接 OAuth。
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

SIGNUP_URL = "https://signup.aws.amazon.com/billing/signup"

# ---- 自动逆向产出的 overlay（scripts/rev-watch.mjs 写，revcache 读）----
def _overlay(data_dir: str = "data", line: str = "aws"):
    """读 `data/introspect/aws-overlay.json`：有就用上游最新值，没有就返回 None。"""
    try:
        import sys
        from pathlib import Path as _Path

        cache_root = _Path(__file__).resolve().parents[2] / "revcache"
        if str(cache_root) not in sys.path:
            sys.path.insert(0, str(cache_root))
        from revcache import Overlay  # type: ignore import-not-found

        return Overlay(data_dir, line)
    except Exception:  # noqa: BLE001
        return None


def _sel(overlay, needles, defaults, data_dir: str = "data"):
    """overlay 优先、默认值兜底的"选择器链"。"""
    chain: list[str] = []
    if overlay is not None:
        hit = overlay.selector(*needles, default="")
        if hit:
            chain.append(hit)
    for item in defaults:
        if item and item not in chain:
            chain.append(item)
    return tuple(chain)


# 真机 dump 出来的选择器（2026-11-28，signin.aws.amazon.com/signup）
EMAIL_SELECTORS = ("#emailAddress", "input[name='emailAddress']", "input[type='email']")
ACCOUNT_NAME_SELECTORS = ("#accountName", "input[name='accountName']")
EMAIL_SUBMIT_SELECTORS = (
    "[data-testid='collect-email-submit-button']",
    "button:has-text('Verify email address')",
)
OTP_SELECTORS = ("#otp", "input[name='otp']", "input[autocomplete='one-time-code']")
OTP_SUBMIT_SELECTORS = (
    "[data-testid='verify-email-submit-button']",
    "button:has-text('Verify')",
)
PASSWORD_SELECTORS = ("input[type='password']", "#password", "input[name='password']")
SUBMIT_SELECTORS = ("[data-testid='signup-submit-button']", "button[type='submit']", "button:has-text('Continue')")
PHONE_SELECTORS = ("#phoneNumber", "input[name='phoneNumber']", "input[type='tel']")
CONTINUE_TEXTS = ("Continue", "Next", "Create account", "Submit", "继续", "下一步")

SUCCESS_MARKERS = (
    "congratulations",
    "account has been created",
    "your account is ready",
    "welcome to aws",
    "verify your email",
    "account created",
)

SIGNUP_BODY_HOOK_JS = """
() => {
  if (window.__dcgSignupHook) return 'already';
  window.__dcgSignupBody = null;
  const capture = (body) => {
    try {
      if (!body) return;
      const text = typeof body === 'string' ? body : JSON.stringify(body);
      if (text.indexOf('metadata1') >= 0 || text.indexOf('captchaStatusToken') >= 0) {
        window.__dcgSignupBody = text.slice(0, 200000);
      }
    } catch (e) {}
  };
  const of = window.fetch;
  window.fetch = function (...args) {
    try {
      const url = String(args[0] && (args[0].url || args[0]) || '');
      if (/\\/signup/i.test(url)) capture(args[1] && args[1].body);
    } catch (e) {}
    return of.apply(this, args);
  };
  const os = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.send = function (body) {
    try {
      if (/\\/signup/i.test(this.__url || '')) capture(body);
    } catch (e) {}
    return os.apply(this, arguments);
  };
  const oo = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function (method, url) {
    this.__url = String(url || '');
    return oo.apply(this, arguments);
  };
  window.__dcgSignupHook = true;
  return 'hooked';
}
"""

READ_SIGNUP_BODY_JS = "() => window.__dcgSignupBody || ''"


def extract_fingerprint(body_text: str) -> dict[str, str]:
    """从抓到的 /signup 请求体里取 metadata1 与 captchaStatusToken。"""
    import json as _json

    out = {"metadata1": "", "captchaStatusToken": "", "csrf": "", "step": ""}
    text = str(body_text or "")
    if not text:
        return out
    payload: dict = {}
    try:
        payload = _json.loads(text)
    except ValueError:
        # 表单编码兜底
        for pair in text.split("&"):
            if "=" in pair:
                key, _, value = pair.partition("=")
                payload[key] = value
    for key in out:
        if isinstance(payload, dict) and key in payload:
            value = payload[key]
            out[key] = value if isinstance(value, str) else _json.dumps(value)
    return out


CLICK_CAPTCHA_JS = """
() => {
  const frames = [...document.querySelectorAll('iframe')];
  const f = frames.find(x => /hcaptcha|recaptcha|arkose/i.test(x.src || '') || /captcha/i.test(x.id || ''));
  if (!f) return null;
  const r = f.getBoundingClientRect();
  if (!r.width || !r.height) return null;
  return { x: r.x + 30, y: r.y + 30, w: Math.round(r.width), h: Math.round(r.height) };
}
"""

READ_STATE_JS = """
() => {
  const text = (document.body && document.body.innerText || '').slice(0, 3000);
  const storage = {};
  try { for (let i = 0; i < localStorage.length; i++) { const k = localStorage.key(i); storage[k] = String(localStorage.getItem(k)).slice(0, 200); } } catch (e) {}
  const inputs = [...document.querySelectorAll('input')].map(el => ({ id: el.id || '', name: el.name || '', type: el.type || '' }));
  const buttons = [...document.querySelectorAll('button')].map(el => ({ id: el.id || '', text: (el.innerText || '').trim().slice(0, 30), disabled: el.disabled }));
  return { url: location.href, text, storage, inputs, buttons };
}
"""


@dataclass(slots=True)
class AssistResult:
    ok: bool
    stage: str
    url: str = ""
    email: str = ""
    account_id: str = ""
    cookies: dict[str, str] = field(default_factory=dict)
    storage: dict[str, str] = field(default_factory=dict)
    rewards: list[str] = field(default_factory=list)
    metadata1: str = ""
    captcha_status_token: str = ""
    note: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "stage": self.stage,
            "url": self.url,
            "email": self.email,
            "accountId": self.account_id,
            "cookies": self.cookies,
            "storage": self.storage,
            "rewards": self.rewards,
            "metadata1": self.metadata1,
            "captchaStatusToken": self.captcha_status_token,
            "note": self.note,
        }

    def public(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "stage": self.stage,
            "email": self.email,
            "accountId": self.account_id,
            "cookieNames": sorted(self.cookies.keys())[:12],
            "hasFingerprint": bool(self.metadata1),
            "hasCaptchaToken": bool(self.captcha_status_token),
            "note": self.note,
        }


ACCOUNT_ID_RE = re.compile(r"\b(\d{4}-\d{4}-\d{4})\b")


def find_account_id(text: str) -> str:
    """AWS 账号 ID 形如 1234-5678-9012。"""
    match = ACCOUNT_ID_RE.search(text or "")
    return match.group(1) if match else ""


def looks_like_success(text: str) -> bool:
    lowered = (text or "").lower()
    return any(marker in lowered for marker in SUCCESS_MARKERS)


def classify_stage(text: str) -> str:
    """判断现在停在哪一步，便于 CLI 提示用户。"""
    lowered = (text or "").lower()
    if "verification code" in lowered or "verify your phone" in lowered:
        return "phone_code"
    if "captcha" in lowered or "verify you are human" in lowered:
        return "captcha"
    if "password" in lowered and "email" in lowered:
        return "credentials"
    if "payment" in lowered or "credit card" in lowered:
        return "payment"
    if looks_like_success(lowered):
        return "done"
    return "unknown"


def _goto(page: Any, url: str, *, tries: int = 4, log: Callable[[str], None] | None = None) -> None:
    """打开页面并重试：signin.aws.amazon.com 偶发 NS_ERROR_NET_RESET。"""
    say = log or (lambda _m: None)
    last: Exception | None = None
    for attempt in range(tries):
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            return
        except Exception as exc:  # noqa: BLE001
            last = exc
            say(f"打开注册页失败（第 {attempt + 1} 次）：{str(exc)[:70]}")
            page.wait_for_timeout(2500)
    if last is not None:
        raise last


def _first(page: Any, selectors: tuple[str, ...]) -> str:
    for selector in selectors:
        try:
            if page.locator(selector).first.count():
                return selector
        except Exception:  # noqa: BLE001
            continue
    return ""


def _click_first(page: Any, selectors: tuple[str, ...], *, log: Callable[[str], None] | None = None) -> bool:
    say = log or (lambda _m: None)
    selector = _first(page, selectors)
    if not selector:
        return False
    try:
        loc = page.locator(selector).first
        # 按钮可能是 disabled（比如 OTP 没填），等它变可用
        for _ in range(10):
            if loc.is_enabled():
                break
            page.wait_for_timeout(500)
        loc.click(timeout=6000)
        say(f"点击 {selector}")
        return True
    except Exception as exc:  # noqa: BLE001
        say(f"点击失败 {selector}: {str(exc)[:60]}")
        return False


def _fill(page: Any, selectors: tuple[str, ...], value: str) -> bool:
    if not value:
        return False
    for selector in selectors:
        try:
            locator = page.locator(selector).first
            if locator.count():
                locator.click(timeout=4000)
                page.keyboard.press("Control+A")
                for char in str(value):
                    page.keyboard.type(char, delay=30)
                page.keyboard.press("Tab")
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def _click_continue(page: Any) -> bool:
    for text in CONTINUE_TEXTS:
        for selector in (
            f"button:has-text('{text}')",
            f"[role='button']:has-text('{text}')",
            f"input[type='submit'][value='{text}']",
        ):
            try:
                locator = page.locator(selector).first
                if locator.count() and locator.is_enabled():
                    locator.click(timeout=4000)
                    return True
            except Exception:  # noqa: BLE001
                continue
    return False


def _click_captcha(page: Any, log: Callable[[str], None]) -> bool:
    try:
        rect = page.evaluate(CLICK_CAPTCHA_JS)
    except Exception:  # noqa: BLE001
        rect = None
    if not rect:
        return False
    log(f"发现验证码 iframe（{rect['w']}x{rect['h']}），点复选框")
    try:
        page.mouse.click(rect["x"], rect["y"])
        return True
    except Exception:  # noqa: BLE001
        return False


def run_assisted(
    *,
    email: str,
    password: str,
    full_name: str = "",
    phone: str = "",
    account_name: str = "",
    headless: bool = False,
    proxy: str = "",
    profile_dir: str = "",
    timeout: float = 900.0,
    otp_provider: Callable[[], str] | None = None,
    data_dir: str = "data",
    line: str = "aws",
    log: Callable[[str], None] | None = None,
) -> AssistResult:
    """跑 AWS 注册向导（真机选择器）。

    实测流程（2026-11-28）：

        邮箱 + 账号名  → [Verify email address]  →  邮件 OTP  →  [Verify]
        →  密码  →  [Continue]  →  AMS captcha  →  手机  →  完成

    因此 `otp_provider` 是硬需求：没有收信通道就走不下去。
    """
    say = log or (lambda _m: None)
    try:
        from camoufox.sync_api import Camoufox  # type: ignore import-not-found
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("camoufox 没装：pip install 'camoufox[geoip]'") from exc

    kwargs: dict[str, Any] = {"headless": headless, "humanize": True, "os": "windows", "geoip": False, "locale": "en-US"}
    if proxy:
        kwargs["proxy"] = {"server": proxy}
    if profile_dir:
        Path(profile_dir).mkdir(parents=True, exist_ok=True)
        kwargs["persistent_context"] = True
        kwargs["user_data_dir"] = profile_dir

    account = account_name or re.sub(r"[^a-zA-Z0-9]", "", email.split("@")[0])[:20] or "dcguser"
    deadline = time.time() + timeout

    # 上次被 WAF 挑战/拒绝的话，先等冷却 —— 连续硬打只会把出口 IP 彻底打黑
    wait_left = challenge_mod.cooldown_remaining(data_dir, line=line)
    if wait_left > 0:
        say(f"出口 IP 冷却中，还需 {int(wait_left)}s（跳过本次）")
        return AssistResult(
            ok=False,
            stage="cooldown",
            email=email,
            note=f"冷却 {int(wait_left)}s：上次被安全验证拒绝，等一会儿再跑",
        )

    # 自动逆向：优先用 overlay 里最新的锚点（上游改版后无需改代码）
    overlay = _overlay(data_dir, line)
    sel_email = _sel(overlay, ("emailAddress",), EMAIL_SELECTORS)
    sel_account = _sel(overlay, ("accountName",), ACCOUNT_NAME_SELECTORS)
    sel_email_submit = _sel(overlay, ("email", "submit"), EMAIL_SUBMIT_SELECTORS)
    sel_otp = _sel(overlay, ("otp",), OTP_SELECTORS)
    sel_otp_submit = _sel(overlay, ("verify", "email", "submit"), OTP_SUBMIT_SELECTORS)
    sel_password = PASSWORD_SELECTORS
    # 自动逆向抓到的密码提交键（`create-password-submit-button`）
    sel_password_submit = _sel(overlay, ("create", "password", "submit"), SUBMIT_SELECTORS)
    if overlay is not None and overlay.loaded:
        say(f"overlay：{len(overlay.selectors)} 个锚点 / {len(overlay.fields)} 个字段")

    with Camoufox(**kwargs) as browser:
        page = browser.new_page()
        _goto(page, SIGNUP_URL, log=say)
        page.wait_for_timeout(5000)
        try:
            page.evaluate(SIGNUP_BODY_HOOK_JS)
        except Exception:  # noqa: BLE001
            pass
        say(f"打开注册页：{page.url[:80]}")

        # ---- 第一步：邮箱 + 账号名
        # Next.js 首屏是客户端渲染，慢网下 5 秒可能还没挂出输入框 —— 轮询等
        for _ in range(25):
            if _first(page, sel_email):
                break
            page.wait_for_timeout(1000)
        if not _fill(page, sel_email, email):
            say("找不到邮箱输入框，页面结构可能变了")
            return AssistResult(ok=False, stage="no_email_field", url=page.url, email=email, note="选择器失效")
        _fill(page, sel_account, account)
        say("已填邮箱 + 账号名")
        page.wait_for_timeout(600)

        # AWS 的 "Security check / Please click verify to start your security challenge"
        # 必须先过，否则表单静默不提交（没报错、没邮件）
        challenge = challenge_mod.solve(page, timeout=60.0, log=say)
        say(f"安全验证：{challenge.state}")
        if not challenge.ok:
            challenge_mod.record_block(data_dir, line=line, seconds=900)
            return AssistResult(
                ok=False,
                stage="challenge_blocked",
                url=page.url,
                email=email,
                note=f"安全验证未通过（{challenge.state}）：换出口 IP 或 headful 重试；已冷却 15 分钟",
            )

        if not _click_first(page, sel_email_submit, log=say):
            say("点不到 Verify email address")
        page.wait_for_timeout(6000)

        # ---- 第二步：邮件 OTP
        otp_selector = _first(page, sel_otp)
        if otp_selector:
            say("进入邮件验证码阶段")
            if otp_provider is None:
                return AssistResult(
                    ok=False,
                    stage="email_otp",
                    url=page.url,
                    email=email,
                    note="需要 OTP：提供 --otp 或 IMAP 收信通道",
                )
            try:
                code = str(otp_provider() or "").strip()
            except Exception as exc:  # noqa: BLE001
                return AssistResult(ok=False, stage="email_otp", url=page.url, email=email, note=f"取码失败：{str(exc)[:120]}")
            if not code:
                return AssistResult(ok=False, stage="email_otp", url=page.url, email=email, note="没取到验证码")
            say(f"填验证码 {code[:2]}****")
            _fill(page, sel_otp, code)
            page.wait_for_timeout(500)
            _click_first(page, sel_otp_submit, log=say)
            page.wait_for_timeout(6000)

        # ---- 第三步：密码
        if _first(page, sel_password):
            say("进入密码阶段")
            _fill(page, sel_password, password)
            page.wait_for_timeout(400)
            if not _click_first(page, sel_password_submit, log=say):
                for text in CONTINUE_TEXTS:
                    if _click_continue(page):
                        break
            page.wait_for_timeout(6000)

        # ---- 第四步：captcha / 手机 / 完成
        clicked = 0
        last_stage = ""
        while time.time() < deadline:
            page.wait_for_timeout(2000)
            try:
                state = page.evaluate(READ_STATE_JS)
            except Exception:  # noqa: BLE001
                continue
            stage = classify_stage(state.get("text", ""))
            if stage != last_stage:
                say(f"阶段：{stage}")
                last_stage = stage

            if stage == "captcha" and clicked < 6:
                if _click_captcha(page, say):
                    clicked += 1
                    page.wait_for_timeout(3000)
                    continue

            if stage == "done" or looks_like_success(state.get("text", "")):
                page.wait_for_timeout(2000)
                cookies = {c["name"]: c["value"] for c in page.context.cookies()}
                text = state.get("text", "")
                fp = extract_fingerprint(read_signup_body(page))
                return AssistResult(
                    ok=True,
                    stage="done",
                    url=state.get("url", ""),
                    email=email,
                    account_id=find_account_id(text),
                    cookies=cookies,
                    storage=state.get("storage", {}),
                    metadata1=fp["metadata1"],
                    captcha_status_token=fp["captchaStatusToken"],
                    note="注册完成（会话+指纹已抓）",
                )

            if stage == "phone_code":
                say("等你填手机验证码（或中断后用 --phone-code 重跑）")

        fp = extract_fingerprint(read_signup_body(page))
        state = {}
        try:
            state = page.evaluate(READ_STATE_JS)
        except Exception:  # noqa: BLE001
            pass
        return AssistResult(
            ok=False,
            stage=classify_stage(state.get("text", "")) if state else "unknown",
            url=state.get("url", page.url),
            email=email,
            cookies={c["name"]: c["value"] for c in page.context.cookies()} if hasattr(page, "context") else {},
            storage=state.get("storage", {}) if state else {},
            metadata1=fp["metadata1"],
            captcha_status_token=fp["captchaStatusToken"],
            note=f"超时（{int(timeout)}s），stage 见上",
        )


def dump(result: AssistResult, path: str | Path) -> str:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(result.as_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    return str(target)


def read_signup_body(page: Any) -> str:
    """读 hook 抓到的 /signup 请求体。"""
    try:
        return str(page.evaluate(READ_SIGNUP_BODY_JS) or "")
    except Exception:  # noqa: BLE001
        return ""
