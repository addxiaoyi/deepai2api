"""验证码取值：腾讯云验证码（ticket + randstr）/ Turnstile。

两种来源：

``manual``   调用方直接给 `--ticket` / `--randstr`（或 `--turnstile`），最可控。
``browser``  Camoufox 打开注册页、填邮箱、点"发送验证码"，**拦截发码请求**把
             `ticket` / `randstr` 从 query 里抓出来 —— 相当于让真人浏览器替我们把
             验证码做完，然后把票交回协议链路。
"""

from __future__ import annotations

import time
from typing import Any
from urllib.parse import parse_qs, urlparse

from .errors import CaptchaRequired, LineError
from .site import Site


def manual(values: dict[str, str] | None = None) -> dict[str, str]:
    return {k: str(v).strip() for k, v in (values or {}).items() if str(v or "").strip()}


def from_browser(
    site: Site,
    *,
    email: str,
    proxy: str = "",
    headless: bool = True,
    timeout: float = 120.0,
) -> dict[str, str]:
    """打开登录页，点发码，从网络请求里取 ticket/randstr。"""
    try:
        from camoufox.sync_api import Camoufox  # type: ignore import-not-found
    except ImportError as exc:  # pragma: no cover - 取决于环境
        raise CaptchaRequired(
            "camoufox 没装（pip install 'camoufox[geoip]'），或改用 --captcha manual --ticket/--randstr"
        ) from exc

    import re as _re

    login_url = site.login_url or site.base_url
    marker = (site.verify_code_path or "/api/verification").split("?")[0]
    found: dict[str, str] = {}
    kwargs: dict[str, Any] = {"headless": headless, "humanize": True, "os": "windows"}
    if proxy:
        kwargs["proxy"] = {"server": proxy}

    with Camoufox(**kwargs) as browser:
        page = browser.new_page()

        def on_request(request: Any) -> None:
            url = request.url
            if marker not in url:
                return
            # 票据可能在 query 里，也可能在 POST body 里（腾讯云验证码两种都有）
            sources = [parse_qs(urlparse(url).query)]
            try:
                body = request.post_data or ""
                if body:
                    sources.append(parse_qs(body))
            except Exception:  # noqa: BLE001
                pass
            for name in site.captcha_params or ("ticket", "randstr"):
                for source in sources:
                    value = (source.get(name) or [""])[0]
                    if value:
                        found[name] = value
                        break

        page.on("request", on_request)
        page.goto(login_url, wait_until="domcontentloaded", timeout=timeout * 1000)
        page.wait_for_timeout(2500)

        def click_first(candidates: list[Any], label: str) -> bool:
            """按顺序试着点，成功返回 True。候选可以是字符串，也可以是正则。"""
            for cand in candidates:
                try:
                    loc = page.get_by_text(cand, exact=False).first
                    if loc.count():
                        loc.click(timeout=3000)
                        return True
                except Exception:  # noqa: BLE001
                    continue
            return False

        # 0) 有些站（agnes）默认在登录态，要先切到注册表单
        click_first([_re.compile(r"注\s*册"), "Sign up", "Register"], "register-tab")
        page.wait_for_timeout(1200)

        # 1) 邮箱输入框：不同站 placeholder 不同，挨个试
        for selector in (
            "input[type='email']",
            "input#email",
            "input[name='email']",
            "input[placeholder*='mail' i]",
            "input[placeholder*='邮箱']",
        ):
            try:
                box = page.locator(selector).first
                if box.count():
                    box.fill(email, timeout=5000)
                    break
            except Exception:  # noqa: BLE001
                continue

        # 邮箱填完到图标变成「可发送」有延迟：直接点会点空，
        # 然后落到「继续」上，页面只弹"请输入验证码"，请求根本不会发出去。
        try:
            page.wait_for_selector("img[alt='can send']", timeout=8000)
        except Exception:  # noqa: BLE001
            try:
                page.locator("input#email").first.blur()
            except Exception:  # noqa: BLE001
                pass
            page.wait_for_timeout(1500)

        # 2) 有些站把发码做成输入框右侧的小图标（agnes: img[alt="send"]），
        #    比文字按钮更隐蔽，先单独试一遍。
        # 注意图标有两态：邮箱没填好是 alt="send"，填好后变成 alt="can send"。
        # 只认 "send" 会在填完邮箱后正好点空（元素已经被替换掉了）。
        for selector in (
            "img[alt='can send']",
            "img[alt='send']",
            "#verification_code ~ * img",
            ".ant-input-suffix img",
        ):
            try:
                icon = page.locator(selector).first
                if icon.count():
                    icon.click(timeout=3000)
                    break
            except Exception:  # noqa: BLE001
                continue

        # 3) 点「继续 / 发送验证码」触发验证码与发码请求。
        #    注意中文按钮常带空格（"继 续"），必须用正则匹配，纯文本匹配会落空。
        deadline = time.time() + timeout
        clicked = False
        while time.time() < deadline:
            if not clicked:
                clicked = click_first(
                    [
                        _re.compile(r"继\s*续"),
                        _re.compile(r"发\s*送\s*验\s*证\s*码"),
                        _re.compile(r"获\s*取\s*验\s*证\s*码"),
                        "Send code",
                        "Send verification",
                        "Continue",
                        "Next",
                    ],
                    "submit",
                )
            if found:
                break
            page.wait_for_timeout(1000)

    if not found:
        raise LineError("浏览器没抓到验证码票据（页面结构可能变了）")
    return found


# 站点声明的验证码字段 → captchahub 的种类
HUB_FIELDS = {
    # 腾讯防水墙：ticket + randstr 两个字段，打码服务一次给全
    "ticket": "tencent",
    "randstr": "tencent",
    "cf-turnstile-response": "turnstile",
    "h-captcha-response": "hcaptcha",
    "g-recaptcha-response": "recaptcha_v2",
    "fc-token": "funcaptcha",
}


def hub_kind(site: Site) -> tuple[str, str]:
    """从 site.captcha_params 推断 captchahub 种类；返回 (kind, 字段名)。"""
    for field_name in site.captcha_params or ():
        kind = HUB_FIELDS.get(str(field_name).strip())
        if kind:
            return kind, str(field_name)
    return "", ""


def _hub():
    """把仓库里的 tools/captchahub 挂上 sys.path 并导入（可选依赖）。"""
    try:
        import sys
        from pathlib import Path as _Path

        root = _Path(__file__).resolve().parents[2] / "captchahub"
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        import captchahub  # type: ignore import-not-found

        return captchahub
    except Exception:  # noqa: BLE001
        return None


def from_hub(
    site: Site,
    *,
    proxy: str = "",
    headless: bool = True,
    timeout: float = 120.0,
) -> dict[str, str]:
    """走统一验证码层：浏览器 → 本地 solver → 外部服务 → 手工（带缓存）。

    只为 turnstile / hcaptcha / recaptcha_v2 / funcaptcha 这四类服务；
    Tencent 那种 ticket+randstr 仍交给 `from_browser`。
    """
    kind, field_name = hub_kind(site)
    if not kind:
        return {}
    hub = _hub()
    if hub is None:
        return {}

    # 腾讯：一次 solve 拿回 ticket + randstr，直接返回两个字段
    if kind == "tencent":
        try:
            payload = hub.solve(
                "tencent",
                {
                    "url": site.login_url or site.base_url,
                    "app_id": getattr(site, "captcha_app_id", "") or "",
                    # 腾讯票据和出口 IP 绑定：打码必须和提交用同一个代理，
                    # 否则解出来的 ticket 一定被判无效（实测踩过）
                    "proxy": proxy,
                },
                # 腾讯产品自身超时 144s，hub 给 120 会把它掐断（实测 121s 失败）
                timeout=max(timeout, 240.0),
            )
        except Exception as exc:  # noqa: BLE001
            raise LineError(f"打码服务调用失败：{exc}") from exc
        token = str(payload.get("token") or "")
        if not payload.get("ok") or "#" not in token:
            raise LineError(f"打码服务没返回 ticket/randstr：{str(payload.get('detail') or payload)[:160]}")
        ticket, randstr = token.split("#", 1)
        if not ticket or not randstr:
            raise LineError("打码服务返回的 ticket/randstr 为空")
        return {"ticket": ticket, "randstr": randstr}

    sitekey = ""
    for key, value in (site.captcha_params or {}).items():
        if "sitekey" in str(key).lower():
            sitekey = str(value)
            break
    params = {
        "url": site.login_url or site.base_url,
        "sitekey": sitekey,
        "proxy": proxy,
        "user_agent": "",
    }
    try:
        engine = hub.Hub()
        engine.providers = [
            hub.BrowserProvider(headless=headless),
            hub.LocalSolverProvider(),
            hub.ExternalProvider(),
            hub.ManualProvider(),
        ]
        outcome = engine.solve(kind, params, timeout=timeout)
    except Exception:  # noqa: BLE001
        return {}
    if not outcome.ok or not outcome.token:
        return {}
    return {field_name: outcome.token}


def resolve(
    site: Site,
    *,
    provider: str = "auto",
    values: dict[str, str] | None = None,
    email: str = "",
    proxy: str = "",
    headless: bool = True,
) -> dict[str, str]:
    """按 provider 取验证码参数；`auto` = 有手填用手填，否则开浏览器。"""
    # 这条线没有验证码门槛：直接返回空，别去开浏览器
    if not site.captcha_params:
        return {}
    mode = (provider or "auto").strip().lower()
    given = manual(values)
    if mode in ("none", ""):
        return {}
    if mode == "manual":
        missing = [name for name in site.captcha_params if not given.get(name)]
        if missing:
            raise CaptchaRequired(f"缺少验证码参数：{', '.join(missing)}（--ticket/--randstr）")
        return given
    if given:
        return given
    if mode == "hub":
        bridged = from_hub(site, proxy=proxy, headless=headless)
        if not bridged:
            raise CaptchaRequired("统一验证码层没拿到 token（检查 CAPTCHA_KEY / solver）")
        return bridged
    if mode in ("auto", "browser"):
        # auto：先用统一层（带缓存、可走外部服务），拿不到再开浏览器
        if mode == "auto":
            bridged = from_hub(site, proxy=proxy, headless=headless)
            if bridged:
                return bridged
        return from_browser(site, email=email, proxy=proxy, headless=headless)
    raise CaptchaRequired(f"未知的 captcha provider：{provider}")
