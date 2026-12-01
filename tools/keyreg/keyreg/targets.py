"""通用"免费额度账号 → API Key"注册机。

## 为什么需要它（这轮的核心结论）

实测这些服务的**纯协议注册全部被拦**：

```
POST https://clerk.openrouter.ai/v1/client/sign_ups
→ 403 {"errors":[{"code":"action_blocked","long_message":"This action was detected as suspicious…"}]}
```

DeepInfra 的登录页挂了 Turnstile，Groq/NVIDIA 是 SPA + 风控，ModelScope 要国产手机号。
也就是说：**没有人账号时，"研究注册机"只能走真浏览器**。

所以本模块做成"浏览器 + 会话态"：

```
真浏览器打开注册页 → 填邮箱/密码 → 邮箱验证码（mailhub）→ 落地控制台
   → 用浏览器自身 cookie 调该站的"建 Key"接口 → 拿到 Key → 入池
```

关键点：**建 Key 不需要逆向 UI**，用 `context.request` 带着已登录的 cookie 打接口即可。

## 目标登记表

每个目标只声明"页面怎么填"和"Key 从哪拿"，流程代码完全共用。
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


class KeyRegError(RuntimeError):
    def __init__(self, message: str, *, kind: str = "", detail: Any = None) -> None:
        super().__init__(message)
        self.kind = kind or "keyreg_error"
        self.detail = detail


@dataclass(slots=True)
class KeyRequest:
    """建 Key 的请求：用浏览器 cookie 发，不需要反过来逆向 UI。"""

    url: str
    method: str = "POST"
    json_body: dict[str, Any] = field(default_factory=lambda: {"name": "dcg"})
    headers: dict[str, str] = field(default_factory=lambda: {"Content-Type": "application/json"})


@dataclass(slots=True)
class KeyUi:
    """UI 驱动的建 Key：有些站点不暴露"建 Key 接口"，只能点按钮再读结果。

    流程：打开 `page_url` → 点 `create_texts` 里的按钮 → 从 `key_selector` 或
    页面文本按 `key_pattern` 抠出 Key。
    """

    page_url: str
    create_texts: tuple[str, ...] = ("Create key", "Create a key", "New key", "Generate", "Create", "新建")
    key_pattern: str = r"(sk-[A-Za-z0-9_\-]{16,})"
    key_selector: str = ""
    wait_ms: int = 6000


@dataclass(slots=True)
class Target:
    id: str
    name: str
    signup_url: str
    # 页面填写
    email_selectors: tuple[str, ...] = ("input[type='email']", "input[name='email']", "input[autocomplete='email']")
    password_selectors: tuple[str, ...] = ("input[type='password']", "input[name='password']")
    code_selectors: tuple[str, ...] = (
        "input[autocomplete='one-time-code']",
        "input[name='code']",
        "input[type='tel']",
        "input[inputmode='numeric']",
    )
    submit_texts: tuple[str, ...] = ("Continue", "Sign up", "Create account", "Next", "继续", "注册", "下一步")
    # 额外必填字段：(selector, 取值键)，键 ∈ {"first","last"}
    extra_fields: tuple[tuple[str, str], ...] = ()
    # 需要勾选的协议框
    consent_selectors: tuple[str, ...] = ("input[type='checkbox']",)
    # 成功判据：URL 里出现这些片段之一
    success_pattern: str = r"/(console|dashboard|keys|settings|account|platform)"
    # 建 Key
    key_request: KeyRequest | None = None
    key_json_path: str = "key"
    # 只有 console 能建 Key 时用这个（与 key_request 二选一）
    key_ui: "KeyUi | None" = None
    # 说明
    requires: tuple[str, ...] = ("email", "password")
    captcha: str = ""
    docs: str = ""
    note: str = ""


# ---------------------------------------------------------------- 登记表

TARGETS: dict[str, Target] = {
    "openrouter": Target(
        id="openrouter",
        name="OpenRouter（:free 模型 $0）",
        signup_url="https://openrouter.ai/sign-up",
        # 实测（2026-11-29）：Clerk 表单的 id 是这些，注意邮箱框是 type=text 不是 email
        email_selectors=("#emailAddress-field", "input[name='emailAddress']"),
        password_selectors=("#password-field", "input[name='password']"),
        extra_fields=(("#firstName-field", "first"), ("#lastName-field", "last")),
        submit_texts=("Continue", "Sign Up", "Sign up"),
        success_pattern=r"(openrouter\.ai/(keys|settings|credits))|(openrouter\.ai/?$)",
        key_request=KeyRequest(url="https://openrouter.ai/api/v1/keys", json_body={"name": "dcg"}),
        key_json_path="key",
        captcha="clerk_action_blocked",
        docs="docs/FREE-LINES-SURVEY-2026-11.md",
        note="Clerk 注册；纯协议 403 action_blocked，必须真浏览器 + 邮箱验证码",
    ),
    "deepinfra": Target(
        id="deepinfra",
        name="DeepInfra（注册送试用额度）",
        signup_url="https://deepinfra.com/login",
        success_pattern=r"deepinfra\.com/(dashboard|settings|api-keys)",
        key_request=KeyRequest(url="https://api.deepinfra.com/v1/user/api_tokens", json_body={"name": "dcg"}),
        key_json_path="token",
        captcha="turnstile",
        docs="docs/FREE-LINES-SURVEY-2026-11.md",
        note="登录页挂 Turnstile：接 captchahub（本地 solver / 浏览器）",
    ),
    "quadcode": Target(
        id="quadcode",
        name="Quadcode AI（免费起步 + 促销码加额度）",
        # 按钮是脚本不是链接（官方文档明确说了），所以只能浏览器点
        signup_url="https://quadcode.ai/",
        # 实测 DOM（2026-11-30）：
        #   input[autocomplete=given-name]    First name
        #   input[autocomplete=family-name]   Last name
        #   input[type=email][autocomplete=email]
        #   input[autocomplete=new-password]
        #   input[placeholder="Promo code (optional)"]
        #   input[name=cf-turnstile-response]  ← Turnstile
        #   button[type=submit] 文案 "Continue"（校验中会变成 "Verifying security check…"）
        email_selectors=("input[type='email'][autocomplete='email']", "input[type='email']"),
        password_selectors=("input[autocomplete='new-password']", "input[type='password']"),
        extra_fields=(
            ("input[autocomplete='given-name']", "first"),
            ("input[autocomplete='family-name']", "last"),
            ("input[placeholder*='Promo code' i]", "promo"),
        ),
        submit_texts=("Continue", "Create account", "Sign up"),
        success_pattern=r"quadcode\.ai/profile",
        captcha="turnstile",
        docs="docs/QUADCODE-POOL.md",
        note="注册页挂 Cloudflare Turnstile；注册后跳到 /profile/overview；促销码可在注册时或 /profile/plans 兑换",
    ),
    "oneai": Target(
        id="oneai",
        name="One AI API Key（$10 赠额 + 每日 100 次 + 47 个免费模型）",
        signup_url="https://oneaiapikey.com/console/sign-up",
        # 实测表单字段（HTML 里就有）：email / code / username / password
        email_selectors=("input[name='email']", "input[type='email']"),
        password_selectors=("input[name='password']", "input[type='password']"),
        code_selectors=("input[name='code']", "input[autocomplete='one-time-code']", "input[inputmode='numeric']"),
        extra_fields=(("input[name='username']", "user"),),
        submit_texts=("Create account", "Sign up", "Continue", "Create"),
        success_pattern=r"oneaiapikey\.com/console",
        # 建 Key 只能走控制台 UI（/v1/keys 回 404 Invalid URL）
        key_ui=KeyUi(
            page_url="https://oneaiapikey.com/console/keys",
            create_texts=("Create key", "Create a key", "New key", "Generate", "Create"),
        ),
        captcha="turnstile",
        docs="docs/UNCENSORED-API-POOL.md",
        note="注册页挂 Turnstile（运行时注入）→ 走 captchahub 浏览器腿；建 Key 在 /console/keys",
    ),
    "inferway": Target(
        id="inferway",
        name="Inferway（免费 1.5M token/天）",
        signup_url="https://inferway.ai/sign-up",
        # Clerk（clerk.inferway.ai，pk_live）—— 字段 id 与 OpenRouter 同源
        email_selectors=("#emailAddress-field", "input[name='emailAddress']", "input[type='email']"),
        password_selectors=("#password-field", "input[name='password']"),
        extra_fields=(("#firstName-field", "first"), ("#lastName-field", "last")),
        submit_texts=("Continue", "Sign Up", "Sign up", "Create account"),
        success_pattern=r"inferway\.ai/(console|dashboard|keys)",
        # 实测：GET https://api.inferway.ai/v1/keys → 401 {"detail":"Unauthorized"}（端点存在，需登录）
        key_request=KeyRequest(url="https://api.inferway.ai/v1/keys", json_body={"name": "dcg"}),
        key_json_path="key",
        captcha="clerk_action_blocked",
        docs="docs/UNCENSORED-API-POOL.md",
        note="免费额度：注册账号每日 1.5M token（该站榜单标注）；Clerk 注册，需邮箱验证码",
    ),
    "unlid": Target(
        id="unlid",
        name="Unlid（$0.10 欢迎额度）",
        signup_url="https://unlid.ai/signup",
        success_pattern=r"unlid\.ai/(dashboard|console|keys|playground)",
        key_request=KeyRequest(url="https://api.unlid.ai/v1/keys", json_body={"name": "dcg"}),
        key_json_path="key",
        captcha="cloudflare",
        docs="docs/UNCENSORED-API-POOL.md",
        note="实测 /signup 被 Cloudflare 403；需住宅 IP 或 clearance",
    ),
    "albastar": Target(
        id="albastar",
        name="Albastar（300k token/天）",
        signup_url="https://albastov.com/",
        success_pattern=r"(albastov|albastar)[a-z.]*/(dashboard|console|keys)",
        key_request=KeyRequest(url="https://api.albastov.com/v1/keys", json_body={"name": "dcg"}),
        key_json_path="key",
        docs="docs/UNCENSORED-API-POOL.md",
        note="营销站上没有注册入口（需从文档/邀请进入会员区）；API 列表 401 需 key",
    ),
    "groq": Target(
        id="groq",
        name="Groq（免费 RPM/RPD 较大）",
        signup_url="https://console.groq.com/",
        success_pattern=r"console\.groq\.com/(keys|dashboard|settings)",
        key_request=KeyRequest(url="https://console.groq.com/api/keys/create", json_body={"name": "dcg"}),
        key_json_path="key",
        docs="docs/FREE-LINES-SURVEY-2026-11.md",
        note="SPA + 风控；以浏览器为准，接口字段需实测校正",
    ),
    "mistral": Target(
        id="mistral",
        name="Mistral（免费实验档）",
        signup_url="https://console.mistral.ai/",
        success_pattern=r"console\.mistral\.ai/(admin|workspaces|api-keys)",
        key_request=KeyRequest(url="https://console.mistral.ai/api/workspaces/api-keys", json_body={"name": "dcg"}),
        key_json_path="key",
        docs="docs/FREE-LINES-SURVEY-2026-11.md",
        note="控制台对数据中心 IP 直接 401，需要干净出口",
    ),
    "nvidia": Target(
        id="nvidia",
        name="NVIDIA NIM（免费额度）",
        signup_url="https://build.nvidia.com/",
        success_pattern=r"build\.nvidia\.com/(explore|api|settings)",
        key_request=None,  # 建 Key 要走组织页，先只做注册
        docs="docs/FREE-LINES-SURVEY-2026-11.md",
        note="NVIDIA 账号体系（邮箱+生日），建 Key 在组织页",
    ),
}


def target(id_: str) -> Target:
    key = str(id_ or "").strip().lower()
    if key not in TARGETS:
        raise KeyRegError(f"未知目标：{id_}（可选：{', '.join(TARGETS)}）", kind="keyreg_unknown_target")
    return TARGETS[key]


# ---------------------------------------------------------------- 工具


def dig(payload: Any, path: str) -> Any:
    """从 JSON 里按 `a.b[0].c` 取值。"""
    current = payload
    for part in re.findall(r"[^.\[\]]+|\[\d+\]", str(path or "")):
        if part.startswith("["):
            index = int(part[1:-1])
            if not isinstance(current, list) or index >= len(current):
                return None
            current = current[index]
        else:
            if not isinstance(current, dict):
                return None
            current = current.get(part)
        if current is None:
            return None
    return current


def _first(page: Any, selectors: tuple[str, ...]) -> str:
    for selector in selectors:
        try:
            if page.locator(selector).first.count():
                return selector
        except Exception:  # noqa: BLE001
            continue
    return ""


def _fill(page: Any, selectors: tuple[str, ...], value: str) -> bool:
    selector = _first(page, selectors)
    if not selector:
        return False
    try:
        locator = page.locator(selector).first
        locator.click(timeout=6000)
        page.keyboard.type(str(value), delay=35)
        return True
    except Exception:  # noqa: BLE001
        return False


def _consent(page: Any, spec: "Target") -> bool:
    """勾选协议框（Clerk/自建表单常在第一步就要求）。"""
    for selector in spec.consent_selectors:
        try:
            box = page.locator(selector).first
            if not box.count():
                continue
            try:
                if box.is_checked():
                    return True
            except Exception:  # noqa: BLE001
                pass
            box.check(timeout=4000)
            return True
        except Exception:  # noqa: BLE001
            continue
    return False


def _click_texts(page: Any, texts: tuple[str, ...]) -> bool:
    for text in texts:
        for selector in (f"button:has-text('{text}')", f"[role='button']:has-text('{text}')", f"a:has-text('{text}')"):
            try:
                locator = page.locator(selector).first
                if locator.count() and locator.is_enabled():
                    locator.click(timeout=6000)
                    return True
            except Exception:  # noqa: BLE001
                continue
    return False


# 站点明说的失败原因（比"没跳转"有用得多）
FAILURE_PATTERNS = (
    (
        r"temporary email[\s\S]{0,80}not supported|disposable email",
        "keyreg_disposable_email",
        "站点拒收一次性邮箱：需自有域 catch-all / 真实邮箱",
    ),
    (r"sign-?ups? from this network aren'?t allowed", "keyreg_network_blocked", "该网络被禁止注册（VPN/机房 IP）"),
    (r"action was detected as suspicious|action_blocked", "keyreg_bot_blocked", "被判定为可疑自动化"),
    (r"already (?:exists|registered|in use)", "keyreg_email_taken", "邮箱已注册"),
    (r"password.*(?:too weak|requirement|least)", "keyreg_weak_password", "密码不符合要求"),
    (r"too many (?:attempts|requests)", "keyreg_rate_limited", "频率限制"),
    (r"couldn'?t complete your sign-?up|could not complete your sign-?up", "keyreg_signup_rejected", "站点拒绝注册（常见：网络受限/风控）"),
    (r"verification (?:failed|expired)|invalid code", "keyreg_code_rejected", "验证码无效或过期"),
    (r"agree to the terms[\s\S]{0,60}to continue", "keyreg_consent_required", "协议未勾选，表单不放行"),
    (
        r"unable to verify[\s\S]{0,80}for your security",
        "keyreg_network_blocked",
        "Clerk 安全校验未通过（多为网络/IP 被拒，不是代码问题）",
    ),
    (r"unable to (?:sign|complete|create)", "keyreg_signup_rejected", "站点未能完成注册"),
)


def detect_failure(text: str) -> tuple[str, str]:
    """从页面文案里识别"为什么没成功"。返回 (kind, 人话)，没命中返回 ("", "")。"""
    blob = str(text or "").lower()
    for pattern, kind, message in FAILURE_PATTERNS:
        if re.search(pattern, blob):
            return kind, message
    return "", ""


def _launch(headless: bool):
    from playwright.sync_api import sync_playwright  # type: ignore import-not-found

    runtime = sync_playwright().start()
    try:
        browser = runtime.chromium.launch(
            channel="chrome",
            headless=headless,
            args=["--disable-blink-features=AutomationControlled"],
        )
    except Exception:  # noqa: BLE001
        browser = runtime.chromium.launch(headless=headless)
    return runtime, browser


# ---------------------------------------------------------------- 主流程


def run_signup(
    target_id: str,
    *,
    email: str,
    password: str,
    code_provider: Callable[[], str] | None = None,
    headless: bool = True,
    timeout: float = 300.0,
    log: Callable[[str], None] | None = None,
    create_key: bool = True,
    first_name: str = "Alex",
    last_name: str = "Chen",
    promo_code: str = "",
) -> dict[str, Any]:
    """跑一遍：注册 → 拿 Key。返回 {ok, api_key, url, cookies, steps}。"""
    spec = target(target_id)
    say = log or (lambda _m: None)
    steps: list[dict[str, Any]] = []
    deadline = time.time() + timeout

    runtime, browser = _launch(headless)
    try:
        context = browser.new_context(locale="en-US", user_agent=UA)
        page = context.new_page()
        page.goto(spec.signup_url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(5000)
        steps.append({"step": "open", "url": page.url, "ok": True})
        say(f"打开 {spec.signup_url}")

        # 额外必填（名字等）
        for selector, key in spec.extra_fields:
            value = {"first": first_name, "last": last_name, "promo": promo_code, "user": email.split("@")[0]}.get(key, "")
            if value and _fill(page, (selector,), value):
                steps.append({"step": f"field:{key}", "ok": True})

        # 邮箱
        if not _fill(page, spec.email_selectors, email):
            raise KeyRegError("找不到邮箱输入框", kind="keyreg_no_email_field", detail={"url": page.url})
        steps.append({"step": "email", "ok": True})
        if _consent(page, spec):
            steps.append({"step": "consent", "ok": True})
        _click_texts(page, spec.submit_texts)
        page.wait_for_timeout(4000)

        # 密码（有的站点同页，有的分步）
        if _first(page, spec.password_selectors):
            _fill(page, spec.password_selectors, password)
            steps.append({"step": "password", "ok": True})
            # 协议勾选框（Clerk 的 legalAccepted 不勾会静默失败）
            if _consent(page, spec):
                steps.append({"step": "consent2", "ok": True})
            _click_texts(page, spec.submit_texts)
            page.wait_for_timeout(6000)

        # 邮箱验证码
        if _first(page, spec.code_selectors):
            if code_provider is None:
                steps.append({"step": "code", "ok": False, "reason": "需要邮箱验证码"})
                return {
                    "ok": False,
                    "stage": "email_code",
                    "url": page.url,
                    "api_key": "",
                    "cookies": {c["name"]: c["value"] for c in context.cookies()},
                    "steps": steps,
                }
            code = str(code_provider() or "").strip()
            if not code:
                return {
                    "ok": False,
                    "stage": "email_code",
                    "url": page.url,
                    "api_key": "",
                    "cookies": {c["name"]: c["value"] for c in context.cookies()},
                    "steps": [*steps, {"step": "code", "ok": False}],
                }
            _fill(page, spec.code_selectors, code)
            _click_texts(page, spec.submit_texts)
            steps.append({"step": "code", "ok": True})
            page.wait_for_timeout(6000)

        # 等落地；期间识别站点明说的失败原因
        landed = False
        failure: tuple[str, str] = ("", "")
        last_text = ""
        while time.time() < deadline:
            if re.search(spec.success_pattern, page.url or ""):
                landed = True
                break
            try:
                body = page.evaluate("() => document.body ? document.body.innerText : ''") or ""
            except Exception:  # noqa: BLE001
                body = ""
            failure = detect_failure(body)
            if failure[0]:
                steps.append({"step": "failed", "kind": failure[0], "reason": failure[1]})
                last_text = body
                break
            last_text = body
            page.wait_for_timeout(2000)
        steps.append({"step": "landed", "ok": landed, "url": page.url})
        if failure[0] or not landed:
            # 失败现场留下来：比只回 ok:false 有用得多
            steps.append({"step": "pageText", "text": str(last_text or "")[-1200:].replace("\n", " | ")})
        if failure[0]:
            return {
                "ok": False,
                "stage": failure[0],
                "reason": failure[1],
                "url": page.url,
                "api_key": "",
                "cookies": {c["name"]: c["value"] for c in context.cookies()},
                "steps": steps,
            }

        cookies = {c["name"]: c["value"] for c in context.cookies()}
        result: dict[str, Any] = {"ok": landed, "url": page.url, "cookies": cookies, "steps": steps}

        if landed and create_key and spec.key_ui is not None:
            ui = spec.key_ui
            try:
                page.goto(ui.page_url, wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(3000)
                clicked = _click_texts(page, ui.create_texts)
                page.wait_for_timeout(ui.wait_ms)
                key = ""
                if ui.key_selector:
                    try:
                        node = page.locator(ui.key_selector).first
                        if node.count():
                            key = (node.inner_text(timeout=3000) or "").strip()
                    except Exception:  # noqa: BLE001
                        key = ""
                if not key:
                    body = page.evaluate("() => document.body ? document.body.innerText : ''") or ""
                    match = re.search(ui.key_pattern, str(body))
                    key = match.group(1) if match else ""
                result["api_key"] = key
                steps.append({"step": "create_key_ui", "ok": bool(key), "clicked": clicked})
            except Exception as exc:  # noqa: BLE001
                result["api_key"] = ""
                steps.append({"step": "create_key_ui", "ok": False, "error": str(exc)[:160]})
        elif landed and create_key and spec.key_request is not None:
            request = spec.key_request
            try:
                response = context.request.fetch(
                    request.url,
                    method=request.method,
                    headers=request.headers,
                    data=json.dumps(request.json_body) if request.method != "GET" else None,
                    timeout=30000,
                )
                text = response.text()
                payload = json.loads(text) if text else {}
                key = dig(payload, spec.key_json_path) or dig(payload, "key") or dig(payload, "data.key")
                result["key_status"] = response.status
                result["api_key"] = str(key or "")
                steps.append({"step": "create_key", "ok": bool(key), "status": response.status})
            except Exception as exc:  # noqa: BLE001
                result["api_key"] = ""
                steps.append({"step": "create_key", "ok": False, "error": str(exc)[:160]})
        else:
            result["api_key"] = ""

        return result
    finally:
        try:
            browser.close()
        finally:
            runtime.stop()


def capability(target_id: str) -> dict[str, Any]:
    spec = target(target_id)
    return {
        "id": spec.id,
        "name": spec.name,
        "signupUrl": spec.signup_url,
        "requires": list(spec.requires),
        "captcha": spec.captcha or None,
        "canCreateKey": spec.key_request is not None,
        "docs": spec.docs,
        "note": spec.note,
    }
