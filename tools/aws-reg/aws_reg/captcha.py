"""hCaptcha 取 token（两种方式）+ 手机号规范化。

为什么 `hcaptcha.getResponse()` 常常拿不到：AWS 注册页把 hCaptcha 放在 **iframe** 里，
`window.hcaptcha` 属于 iframe 的 window，父页面拿不到；页面也可能用自有 wrapper 把
token 塞进 `h-captcha-response` 隐藏域或直接进请求体。

所以这里按"从稳到不稳"的顺序取：

1. 拦网络请求：页面提交时 body 里就有 `hcaptchaToken` / `captchaToken`（**最可靠**）
2. 读隐藏域：`textarea[name="h-captcha-response"]` / `[name="g-recaptcha-response"]`
3. 调 widget：`window.hcaptcha.getResponse()`（在**主框架内**有效）
4. 遍历 iframe 找 widget（hCaptcha 的 callback 会把 token 交回父页）

浏览器腿用 Camoufox（一致指纹），headful 下你也能自己点一下验证码。
"""

from __future__ import annotations

import json
import re
import time
from typing import Any, Callable

SIGNUP_URL = "https://signup.aws.amazon.com/billing/signup"

# 在页面里装的钩子：捕获任何形似 captcha token 的请求体字段
HOOK_JS = """
() => {
  if (window.__dcgCaptchaHook) return 'already';
  window.__dcgCaptcha = '';
  const KEYS = ['hcaptchaToken', 'hCaptchaToken', 'captchaToken', 'hcaptcha_response',
                'h-captcha-response', 'captcha', 'token'];
  const pick = (obj) => {
    try {
      if (!obj) return '';
      const text = typeof obj === 'string' ? obj : JSON.stringify(obj);
      for (const k of KEYS) {
        const m = new RegExp('"' + k + '"\\\\s*:\\\\s*"([^"]{20,})"', 'i').exec(text);
        if (m) return m[1];
      }
    } catch (e) {}
    return '';
  };
  const origFetch = window.fetch;
  window.fetch = function (...args) {
    try {
      const body = args[1] && args[1].body;
      const hit = pick(body);
      if (hit) window.__dcgCaptcha = hit;
    } catch (e) {}
    return origFetch.apply(this, args);
  };
  const origOpen = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.send = function (body) {
    try {
      const hit = pick(body);
      if (hit) window.__dcgCaptcha = hit;
    } catch (e) {}
    return origOpen.apply(this, arguments);
  };
  window.__dcgCaptchaHook = true;
  return 'hooked';
}
"""

READ_JS = """
() => {
  const out = { fromHook: window.__dcgCaptcha || '', fromHidden: '', fromWidget: '', fromFrames: '' };
  for (const name of ['h-captcha-response', 'g-recaptcha-response', 'hcaptcha-response']) {
    const el = document.querySelector(`textarea[name="${name}"], input[name="${name}"], [id="${name}"]`);
    if (el && el.value && el.value.length > 20) { out.fromHidden = el.value; break; }
  }
  try {
    if (window.hcaptcha && typeof window.hcaptcha.getResponse === 'function') {
      const r = window.hcaptcha.getResponse();
      if (r) out.fromWidget = r;
    }
  } catch (e) {}
  try {
    for (const frame of document.querySelectorAll('iframe')) {
      try {
        const w = frame.contentWindow;
        if (w && w.hcaptcha && typeof w.hcaptcha.getResponse === 'function') {
          const r = w.hcaptcha.getResponse();
          if (r) { out.fromFrames = r; break; }
        }
      } catch (e) {}
    }
  } catch (e) {}
  return out;
}
"""


class CaptchaError(RuntimeError):
    def __init__(self, message: str, *, kind: str = "aws_captcha_required", detail: Any = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.detail = detail


def pick_token(payload: dict[str, Any]) -> str:
    """从一次读取的结果里挑一个最可信的 token。"""
    for key in ("fromHook", "fromHidden", "fromWidget", "fromFrames"):
        value = str((payload or {}).get(key) or "").strip()
        if len(value) > 20:
            return value
    return ""


def manual(token: str) -> str:
    text = str(token or "").strip()
    if len(text) < 20:
        raise CaptchaError("手工 token 太短，不像 hCaptcha response", detail={"len": len(text)})
    return text


CLICK_JS = """
() => {
  const frames = [...document.querySelectorAll('iframe')];
  const target = frames.find(f => /hcaptcha|recaptcha|arkose/i.test(f.src || '') || /captcha/i.test(f.id || ''));
  if (!target) return null;
  const r = target.getBoundingClientRect();
  if (!r.width || !r.height) return null;
  // hCaptcha 的复选框在 iframe 左上角约 (28, 28)
  return { x: r.x + 30, y: r.y + 30, w: r.width, h: r.height, src: (target.src || '').slice(0, 80) };
}
"""


def click_challenge(page: Any, *, log: Callable[[str], None] | None = None) -> bool:
    """点 hCaptcha 复选框。返回是否点到（不代表一定通过）。"""
    say = log or (lambda _m: None)
    try:
        rect = page.evaluate(CLICK_JS)
    except Exception:  # noqa: BLE001
        return False
    if not rect:
        return False
    say(f"发现验证码 iframe（{rect['w']:.0f}x{rect['h']:.0f}），点复选框")
    try:
        page.mouse.click(rect["x"], rect["y"])
        return True
    except Exception:  # noqa: BLE001
        return False


def challenge_present(page: Any) -> bool:
    try:
        return bool(page.evaluate(CLICK_JS))
    except Exception:  # noqa: BLE001
        return False


def from_browser(
    *,
    url: str = SIGNUP_URL,
    proxy: str = "",
    headless: bool = True,
    timeout: float = 180.0,
    profile_dir: str = "",
    log: Callable[[str], None] | None = None,
) -> str:
    """开 Fingerprint 浏览器拿 hCaptcha token。headful 时可以自己点验证。"""
    say = log or (lambda _m: None)
    try:
        from camoufox.sync_api import Camoufox  # type: ignore import-not-found
    except ImportError as exc:  # pragma: no cover
        raise CaptchaError("camoufox 没装：pip install 'camoufox[geoip]'") from exc

    kwargs: dict[str, Any] = {"headless": headless, "humanize": True, "os": "windows", "geoip": False, "locale": "en-US"}
    if proxy:
        kwargs["proxy"] = {"server": proxy}
    if profile_dir:
        # 持久化 profile：AWS 会看会话连续性，第二次起风控明显松
        kwargs["persistent_context"] = True
        kwargs["user_data_dir"] = profile_dir

    deadline = time.time() + timeout
    with Camoufox(**kwargs) as browser:
        page = browser.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=int(timeout * 1000))
        page.wait_for_timeout(3000)
        say(str(page.evaluate(HOOK_JS)))

        token = ""
        clicked = 0
        waited = 0.0
        while time.time() < deadline:
            page.wait_for_timeout(2000)
            waited += 2.0
            try:
                token = pick_token(page.evaluate(READ_JS))
            except Exception as exc:  # noqa: BLE001
                say(f"读取失败：{str(exc)[:80]}")
            if token:
                say("拿到 token")
                break
            # 每 6 秒尝试点一次复选框（最多 3 次，避免把 widget 点烦）
            if clicked < 3 and waited >= 6 and challenge_present(page):
                if click_challenge(page, log=say):
                    clicked += 1
                    waited = 0.0
                    continue
            if int(waited) % 10 == 0:
                say("还没拿到（headful 时可手动勾选；或 --captcha-token 手工给）")
        if not token:
            raise CaptchaError(
                "没拿到 hCaptcha token：headful 手动点一下验证码，或用 --captcha-token 手工给",
                detail={"url": url, "timeout": timeout},
            )
        return token


# --------------------------------------------------------------- 手机号

_CN_MOBILE = re.compile(r"^1[3-9]\d{9}$")


def normalize_phone(raw: str, *, default_region: str = "CN") -> str:
    """把各种写法统一成 E.164：`13800000000` → `+8613800000000`。

    规则：
      * 已带 `+` → 原样（只去空格/横线）
      * 11 位且 `1[3-9]` 开头 → 中国 +86
      * 其它纯数字 → 按 `default_region` 拼（CN→+86，US→+1）
    """
    text = re.sub(r"[\s\-()]", "", str(raw or ""))
    if not text:
        raise CaptchaError("手机号为空", kind="aws_phone_required")
    if text.startswith("+"):
        digits = re.sub(r"\D", "", text)
        if len(digits) < 8:
            raise CaptchaError(f"手机号太短：{raw}", kind="aws_phone_required")
        return f"+{digits}"
    if text.startswith("00"):
        return "+" + re.sub(r"\D", "", text)[2:]

    digits = re.sub(r"\D", "", text)
    if _CN_MOBILE.match(digits):
        return f"+86{digits}"
    if default_region.upper() == "CN":
        return f"+86{digits}"
    if default_region.upper() == "US":
        return f"+1{digits}"
    raise CaptchaError(f"无法判断国家码：{raw}（用 --phone +<国家码><号码>）", kind="aws_phone_required")


def phone_country(phone: str) -> str:
    """E.164 → 注册表单用的国家码（AWS 用 ISO-2）。"""
    mapping = {"+86": "CN", "+1": "US", "+44": "GB", "+81": "JP", "+65": "SG", "+49": "DE"}
    text = str(phone or "")
    for prefix in sorted(mapping, key=len, reverse=True):
        if text.startswith(prefix):
            return mapping[prefix]
    return "US"


def mask_phone(phone: str) -> str:
    text = str(phone or "")
    if len(text) <= 6:
        return "***"
    return f"{text[:4]}****{text[-2:]}"


def debug_snippet() -> str:
    """给用户贴在浏览器控制台的一行（父页/iframe 两路都试）。"""
    return json.dumps(
        {
            "console": (
                "(async () => { const t = []; "
                "try { t.push(window.hcaptcha?.getResponse?.() || ''); } catch(e){} "
                "document.querySelectorAll('textarea[name=\"h-captcha-response\"],textarea[name=\"g-recaptcha-response\"]')"
                ".forEach(el => t.push(el.value || '')); "
                "for (const f of document.querySelectorAll('iframe')) { try { "
                "const r = f.contentWindow?.hcaptcha?.getResponse?.(); if (r) t.push(r); } catch(e){} } "
                "console.log(t.filter(x => x && x.length > 20)); })()"
            ),
            "hint": "若返回空数组，说明 widget 在跨域 iframe：改用 Network 面板提交后搜 hcaptchaToken",
        },
        ensure_ascii=False,
    )
