"""人机验证种类登记表：每种要什么参数、token 落在哪、怎么判失败。

统一在这里定义，避免每个 worker 各写一套字段名（历史上就出过
`hcaptchaToken` / `captchaToken` / `h-captcha-response` 三种写法互相不认的问题）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

# ---- 种类 ----
TURNSTILE = "turnstile"          # Cloudflare Turnstile
HCAPTCHA = "hcaptcha"            # hCaptcha（含 AWS 的变体）
RECAPTCHA_V2 = "recaptcha_v2"    # Google reCAPTCHA v2 / invisible
FUNCAPTCHA = "funcaptcha"        # Arkose Labs
AWS_WAF = "aws_waf"              # AWS WAF Challenge（token.awswaf.com）
PERIMETERX = "px"                # PerimeterX（Outlook 那套）
IMAGE_GRID = "image_grid"        # 点图题（AMS / Arkose 图片 / hCaptcha 九宫格）
CF_CLEARANCE = "cf_clearance"    # Cloudflare 整页质询（拿 Cookie，不是 token）
TENCENT = "tencent"              # 腾讯防水墙 tcaptcha（点选，返回 ticket + randstr 两个字段）

KINDS = (TURNSTILE, HCAPTCHA, RECAPTCHA_V2, FUNCAPTCHA, AWS_WAF, PERIMETERX, IMAGE_GRID, CF_CLEARANCE, TENCENT)


@dataclass(slots=True)
class KindSpec:
    id: str
    label: str
    # 必须提供的参数
    required: tuple[str, ...] = ("sitekey", "url")
    # 可选参数
    optional: tuple[str, ...] = ("action", "cdata", "proxy", "user_agent", "invisible", "blob")
    # token 在请求里的位置
    token_field: str = ""
    # 第三方服务用的类型名（2captcha 兼容）
    external_type: str = ""
    # 能不能用真浏览器直接过（不需要打码服务）
    browser_capable: bool = False
    # 说明
    note: str = ""

    def validate(self, params: dict[str, Any]) -> tuple[bool, str]:
        missing = [key for key in self.required if not str(params.get(key) or "").strip()]
        if missing:
            return False, f"{self.id} 缺少参数：{', '.join(missing)}"
        return True, ""


SPECS: dict[str, KindSpec] = {
    TENCENT: KindSpec(
        id=TENCENT,
        label="腾讯防水墙（tcaptcha 点选）",
        # 腾讯的 sitekey 是页面里 tcaptcha.load 的 appid，很多服务自动从页面拿，
        # 所以只有 url 是必填。
        required=("url",),
        optional=("sitekey", "proxy", "user_agent", "app_id"),
        token_field="ticket",
        external_type="TencentTaskProxyless",
        browser_capable=False,
        note="返回两个字段：ticket + randstr。yescaptcha / capsolver / 云码 都支持",
    ),
    TURNSTILE: KindSpec(
        id=TURNSTILE,
        label="Cloudflare Turnstile",
        required=("sitekey", "url"),
        token_field="cf-turnstile-response",
        external_type="TurnstileTaskProxyless",
        browser_capable=True,
        note="本地 tools/captcha-solver 已支持；浏览器腿也能过",
    ),
    HCAPTCHA: KindSpec(
        id=HCAPTCHA,
        label="hCaptcha",
        required=("sitekey", "url"),
        token_field="h-captcha-response",
        external_type="HCaptchaTaskProxyless",
        browser_capable=True,
        note="站点级；点图题需要外部服务或人工",
    ),
    RECAPTCHA_V2: KindSpec(
        id=RECAPTCHA_V2,
        label="reCAPTCHA v2",
        required=("sitekey", "url"),
        token_field="g-recaptcha-response",
        external_type="RecaptchaV2TaskProxyless",
        browser_capable=True,
        note="invisible 变体要带 action",
    ),
    FUNCAPTCHA: KindSpec(
        id=FUNCAPTCHA,
        label="Arkose / FunCaptcha",
        required=("sitekey", "url"),
        token_field="fc-token",
        external_type="FunCaptchaTaskProxyless",
        browser_capable=False,
        note="必须外部服务（图/音频题）",
    ),
    AWS_WAF: KindSpec(
        id=AWS_WAF,
        label="AWS WAF Challenge",
        required=("url",),
        optional=("sitekey", "proxy", "user_agent"),
        token_field="aws-waf-token",
        external_type="",
        browser_capable=True,
        note="只能真浏览器：混淆 JS + 指纹现场算 aws-waf-token（我们已实测）",
    ),
    PERIMETERX: KindSpec(
        id=PERIMETERX,
        label="PerimeterX",
        required=("sitekey", "url"),
        optional=("uuid", "vid", "proxy", "user_agent"),
        token_field="px3",
        external_type="PxCaptcha2",
        browser_capable=False,
        note="Outlook 那套：silent→press 两步，必须与注册同会话代理",
    ),
    IMAGE_GRID: KindSpec(
        id=IMAGE_GRID,
        label="点图题（AMS / 九宫格）",
        required=("url",),
        optional=("image", "instruction", "sitekey", "proxy"),
        token_field="",
        external_type="",
        browser_capable=True,
        note="交互层自己做；识别需要外部服务或人工",
    ),
    CF_CLEARANCE: KindSpec(
        id=CF_CLEARANCE,
        label="Cloudflare 整页质询（cf_clearance Cookie）",
        required=("url",),
        optional=("proxy", "user_agent"),
        token_field="cf_clearance",
        external_type="",
        browser_capable=True,
        note="整页 5 秒盾；本地浏览器经常过不去，靠 Pigeonw 这类专门服务换 Cookie",
    ),
}


def spec(kind: str) -> KindSpec:
    key = str(kind or "").strip().lower()
    if key not in SPECS:
        raise KeyError(f"未知验证码种类：{kind}（可选：{', '.join(SPECS)}）")
    return SPECS[key]


def validate(kind: str, params: dict[str, Any]) -> tuple[bool, str]:
    try:
        return spec(kind).validate(params)
    except KeyError as exc:
        return False, str(exc)


def describe() -> list[dict[str, Any]]:
    return [
        {
            "id": item.id,
            "label": item.label,
            "required": list(item.required),
            "token_field": item.token_field,
            "external_type": item.external_type,
            "browserCapable": item.browser_capable,
            "note": item.note,
        }
        for item in SPECS.values()
    ]


# ---- 失败分类 ----
OK = "ok"
NEED_MANUAL = "need_manual"
PROVIDER_FAILED = "provider_failed"
PROVIDER_UNAVAILABLE = "provider_unavailable"
TIMEOUT = "timeout"
INVALID_PARAMS = "invalid_params"
BLOCKED = "blocked"

RETRYABLE = {PROVIDER_FAILED, TIMEOUT}
FATAL = {INVALID_PARAMS, BLOCKED}


@dataclass(slots=True)
class SolveOutcome:
    ok: bool
    kind: str
    token: str = ""
    provider: str = ""
    status: str = OK
    seconds: float = 0.0
    attempts: list[dict[str, Any]] = field(default_factory=list)
    detail: Any = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "kind": self.kind,
            "provider": self.provider,
            "status": self.status,
            "tokenLength": len(self.token),
            "seconds": round(self.seconds, 1),
            "attempts": [
                {"provider": a.get("provider"), "status": a.get("status"), "error": a.get("error")} for a in self.attempts
            ],
        }


def mask_token(token: str, keep: int = 6) -> str:
    text = str(token or "")
    if len(text) <= keep * 2:
        return "***"
    return f"{text[:keep]}…{text[-4:]}"
