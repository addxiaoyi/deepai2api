"""打码 provider：手工 / 本地 Turnstile 求解器 / 2captcha 兼容服务 / 真浏览器。

顺序建议（hub 默认）：浏览器 → 本地 solver → 外部服务 → 手工。
理由是：浏览器不花钱、token 最"干净"（同 IP 同 UA）；外部服务花钱但最稳。
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx

from .kinds import (
    AWS_WAF,
    BLOCKED,
    FUNCAPTCHA,
    HCAPTCHA,
    IMAGE_GRID,
    INVALID_PARAMS,
    NEED_MANUAL,
    OK,
    PERIMETERX,
    PROVIDER_FAILED,
    PROVIDER_UNAVAILABLE,
    RECAPTCHA_V2,
    TIMEOUT,
    TENCENT,
    TURNSTILE,
    KindSpec,
)

Apply = Callable[[str, dict[str, Any]], Any]


@dataclass(slots=True)
class ProviderResult:
    token: str = ""
    status: str = OK
    detail: Any = None
    seconds: float = 0.0
    # 点图题 / 图片识别没有 token，但有结构化答案（objects / text）。
    # 这类结果也算成功，只是不能进 token 缓存。
    structured: bool = False

    @property
    def ok(self) -> bool:
        return (bool(self.token) or self.structured) and self.status == OK


class Provider:
    name = "base"
    kinds: tuple[str, ...] = ()

    def supports(self, kind: str) -> bool:
        return kind in self.kinds

    def solve(self, kind: str, spec: KindSpec, params: dict[str, Any], *, timeout: float = 120.0) -> ProviderResult:
        raise NotImplementedError


# ------------------------------------------------------------------ manual


class ManualProvider(Provider):
    """把 token 交给人工/环境变量。批量时这层是"最后兜底 + 调试入口"。"""

    name = "manual"

    def __init__(self, token: str = "", *, prompt: Callable[[str], str] | None = None) -> None:
        self.token = str(token or os.environ.get("CAPTCHA_TOKEN", "")).strip()
        self.prompt = prompt

    def supports(self, kind: str) -> bool:
        return True

    def solve(self, kind: str, spec: KindSpec, params: dict[str, Any], *, timeout: float = 120.0) -> ProviderResult:
        if self.token:
            return ProviderResult(token=self.token, status=OK, detail="env/arg")
        if self.prompt is not None:
            started = time.time()
            token = str(self.prompt(f"{kind} @ {params.get('url', '')}") or "").strip()
            if token:
                return ProviderResult(token=token, status=OK, detail="prompt", seconds=time.time() - started)
        return ProviderResult(status=NEED_MANUAL, detail="没有手工 token")


# ------------------------------------------------------------- local solver


class LocalSolverProvider(Provider):
    """仓库内 `tools/captcha-solver`（Turnstile）。协议：GET /turnstile → /result?id="""

    name = "local-solver"
    kinds = (TURNSTILE,)

    def __init__(self, base: str = "", *, timeout: float = 40.0, transport: Any = None) -> None:
        self.base = (base or os.environ.get("CAPTCHA_SOLVER_URL") or "http://127.0.0.1:5000").rstrip("/")
        self.client = httpx.Client(
            timeout=timeout,
            trust_env=False,
            **({"transport": transport} if transport is not None else {}),
        )

    def close(self) -> None:
        self.client.close()

    def solve(self, kind: str, spec: KindSpec, params: dict[str, Any], *, timeout: float = 120.0) -> ProviderResult:
        started = time.time()
        try:
            created = self.client.get(
                f"{self.base}/turnstile",
                params={"url": params.get("url", ""), "sitekey": params.get("sitekey", ""), "action": params.get("action", "")},
            )
        except httpx.HTTPError as exc:
            return ProviderResult(status=PROVIDER_UNAVAILABLE, detail=str(exc)[:120], seconds=time.time() - started)
        if created.status_code >= 400:
            return ProviderResult(status=PROVIDER_FAILED, detail=created.text[:160], seconds=time.time() - started)
        task_id = ""
        try:
            task_id = str((created.json() or {}).get("task_id") or "")
        except ValueError:
            return ProviderResult(status=PROVIDER_FAILED, detail="返回不是 JSON", seconds=time.time() - started)
        if not task_id:
            return ProviderResult(status=PROVIDER_FAILED, detail="没有 task_id", seconds=time.time() - started)

        deadline = time.time() + timeout
        while time.time() < deadline:
            time.sleep(1.5)
            try:
                polled = self.client.get(f"{self.base}/result", params={"id": task_id})
            except httpx.HTTPError:
                continue
            if polled.status_code >= 400:
                continue
            try:
                payload = polled.json() or {}
            except ValueError:
                continue
            token = str(payload.get("value") or "")
            if token:
                return ProviderResult(token=token, status=OK, detail=task_id, seconds=time.time() - started)
            if payload.get("status") == BLOCKED:
                return ProviderResult(status=BLOCKED, detail=payload, seconds=time.time() - started)
        return ProviderResult(status=TIMEOUT, detail=f"{task_id} 超时", seconds=time.time() - started)


# -------------------------------------------------------------- 2captcha 系


class ExternalProvider(Provider):
    """2captcha 兼容协议（captcha.run / capsolver / ezcaptcha / 2captcha 都近似）：

        POST {base}/createTask   {"clientKey":…, "task": {"type":…, …}} -> {taskId}
        POST {base}/getTaskResult{"clientKey":…, "taskId":…}            -> {status, solution:{…}}

    少数服务用 `POST /in.php` + `GET /res.php`，这里用 `paths` 兼容。
    """

    name = "external"

    def __init__(
        self,
        client_key: str = "",
        *,
        base: str = "",
        timeout: float = 60.0,
        transport: Any = None,
        create_path: str = "/createTask",
        result_path: str = "/getTaskResult",
    ) -> None:
        self.client_key = client_key or os.environ.get("CAPTCHA_KEY", "")
        self.base = (base or os.environ.get("CAPTCHA_BASE") or "https://api.2captcha.com").rstrip("/")
        self.create_path = create_path
        self.result_path = result_path
        self.client = httpx.Client(
            timeout=timeout,
            trust_env=False,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            **({"transport": transport} if transport is not None else {}),
        )

    def close(self) -> None:
        self.client.close()

    def supports(self, kind: str) -> bool:
        return kind in (TURNSTILE, HCAPTCHA, RECAPTCHA_V2, FUNCAPTCHA, PERIMETERX, TENCENT)

    def _task(self, kind: str, spec: KindSpec, params: dict[str, Any]) -> dict[str, Any]:
        task: dict[str, Any] = {
            "type": spec.external_type,
            "websiteURL": params.get("url", ""),
        }
        # 腾讯的 websiteKey 可以留空（服务自己从页面取 appid）；其它种类必须带
        if params.get("sitekey") or kind != TENCENT:
            task["websiteKey"] = params.get("sitekey", "")
        # 腾讯要求 CaptchaAppId（9~10 位数字），字段名是 appId
        if params.get("app_id"):
            task["appId"] = str(params["app_id"])
        for key in ("action", "cdata", "userAgent", "uuid", "vid"):
            if params.get(key):
                task[key] = params[key]
        if params.get("proxy"):
            task["proxyType"] = "http"
            task["proxyAddress"], task["proxyPort"], task["proxyLogin"], task["proxyPassword"] = _split_proxy(params["proxy"])
        return task

    def solve(self, kind: str, spec: KindSpec, params: dict[str, Any], *, timeout: float = 120.0) -> ProviderResult:
        started = time.time()
        if not self.client_key:
            return ProviderResult(status=PROVIDER_UNAVAILABLE, detail="没有 CAPTCHA_KEY", seconds=0.0)
        body = {"clientKey": self.client_key, "task": self._task(kind, spec, params)}
        try:
            created = self.client.post(f"{self.base}{self.create_path}", json=body)
        except httpx.HTTPError as exc:
            return ProviderResult(status=PROVIDER_UNAVAILABLE, detail=str(exc)[:120], seconds=time.time() - started)
        if created.status_code >= 400:
            return ProviderResult(status=PROVIDER_FAILED, detail=created.text[:160], seconds=time.time() - started)
        payload = created.json() if created.content else {}
        task_id = payload.get("taskId") or payload.get("task_id")
        if not task_id:
            return ProviderResult(status=PROVIDER_FAILED, detail=payload, seconds=time.time() - started)

        deadline = time.time() + timeout
        while time.time() < deadline:
            time.sleep(2.0)
            try:
                polled = self.client.post(f"{self.base}{self.result_path}", json={"clientKey": self.client_key, "taskId": task_id})
            except httpx.HTTPError:
                continue
            if polled.status_code >= 400:
                continue
            data = polled.json() if polled.content else {}
            status = str(data.get("status") or "").lower()
            solution = data.get("solution") or {}
            if kind == TENCENT:
                # 腾讯要两个字段，用 # 拼起来，调用方拆开
                ticket = str(solution.get("ticket") or solution.get("token") or "")
                randstr = str(solution.get("randstr") or "")
                token = f"{ticket}#{randstr}" if ticket else ""
            else:
                token = str(solution.get("token") or solution.get("gRecaptchaResponse") or solution.get("px3") or "")
            if token:
                return ProviderResult(token=token, status=OK, detail=task_id, seconds=time.time() - started)
            if data.get("errorId") or status == "error":
                return ProviderResult(status=PROVIDER_FAILED, detail=data.get("errorCode") or data, seconds=time.time() - started)
        return ProviderResult(status=TIMEOUT, detail=f"{task_id} 超时", seconds=time.time() - started)


class PxProvider(Provider):
    """PerimeterX（Outlook 那套）：**同一个 task 两步** —— silent → press。

    协议（captcha.run 形态，其它平台类似）：

        POST {base}/v2/tasks/            {clientKey, task:{type:"PxCaptcha2", …}}  → taskId
        GET  {base}/v2/tasks/{id}?captchaType=silent   → px3（给 risk/verify #1）
        GET  {base}/v2/tasks/{id}?captchaType=press    → px3（给 risk/verify #2）

    成功判据：返回的 px3 里带 `:1000:`。**必须与注册同一会话代理**，否则 token 与
    微软会话 IP 不一致，扣费但不认。
    """

    name = "px"
    kinds = (PERIMETERX,)

    def __init__(
        self,
        client_key: str = "",
        *,
        base: str = "",
        timeout: float = 60.0,
        transport: Any = None,
    ) -> None:
        self.client_key = client_key or os.environ.get("PX_KEY", "") or os.environ.get("CAPTCHA_KEY", "")
        self.base = (base or os.environ.get("PX_BASE") or "https://apicn.captcha.run").rstrip("/")
        self.client = httpx.Client(
            timeout=timeout,
            trust_env=False,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            **({"transport": transport} if transport is not None else {}),
        )

    def close(self) -> None:
        self.client.close()

    def _task(self, params: dict[str, Any]) -> dict[str, Any]:
        return {
            "type": params.get("captchaType") or "PxCaptcha2",
            "websiteURL": params.get("url", ""),
            "appId": params.get("sitekey", ""),
            "uaid": params.get("uaid", params.get("uuid", "")),
            "uuid": params.get("uuid", ""),
            "vid": params.get("vid", ""),
            "cookies": params.get("cookies", ""),
            "challengeUrl": params.get("challenge_url", ""),
            "userAgent": params.get("user_agent", ""),
        }

    def _poll(self, task_id: str, mode: str, deadline: float) -> str:
        while time.time() < deadline:
            time.sleep(1.5)
            try:
                polled = self.client.get(f"{self.base}/v2/tasks/{task_id}", params={"captchaType": mode})
            except httpx.HTTPError:
                continue
            if polled.status_code >= 400:
                continue
            data = polled.json() if polled.content else {}
            solution = data.get("solution") or {}
            token = str(solution.get("px3") or solution.get("token") or "")
            if token:
                return token
            if data.get("errorId") or str(data.get("status") or "").lower() == "error":
                return ""
        return ""

    def solve_two_step(self, params: dict[str, Any], *, timeout: float = 180.0) -> dict[str, Any]:
        """返回 {"silent","press","ok"}；`ok` 以 `:1000:` 判据为准。"""
        if not self.client_key:
            return {"silent": "", "press": "", "ok": False, "status": PROVIDER_UNAVAILABLE, "detail": "没有 PX_KEY/CAPTCHA_KEY"}
        started = time.time()
        try:
            created = self.client.post(f"{self.base}/v2/tasks/", json={"clientKey": self.client_key, "task": self._task(params)})
        except httpx.HTTPError as exc:
            return {"silent": "", "press": "", "ok": False, "status": PROVIDER_UNAVAILABLE, "detail": str(exc)[:120]}
        if created.status_code >= 400:
            return {"silent": "", "press": "", "ok": False, "status": PROVIDER_FAILED, "detail": created.text[:160]}
        payload = created.json() if created.content else {}
        task_id = str(payload.get("taskId") or payload.get("task_id") or "")
        if not task_id:
            return {"silent": "", "press": "", "ok": False, "status": PROVIDER_FAILED, "detail": payload}

        deadline = time.time() + timeout
        silent = self._poll(task_id, "silent", deadline)
        press = self._poll(task_id, "press", deadline)
        ok = ":1000:" in press or ":1000:" in silent
        return {
            "silent": silent,
            "press": press,
            "ok": ok,
            "status": OK if ok else (TIMEOUT if not (silent or press) else PROVIDER_FAILED),
            "detail": f"task={task_id} {round(time.time() - started, 1)}s",
            "taskId": task_id,
        }

    def solve(self, kind: str, spec: KindSpec, params: dict[str, Any], *, timeout: float = 120.0) -> ProviderResult:
        started = time.time()
        result = self.solve_two_step(params, timeout=timeout)
        # 单步调用方默认要 press（verify #2 用）
        token = result.get("press") or result.get("silent") or ""
        return ProviderResult(
            token=token,
            status=result.get("status", PROVIDER_FAILED) if token else result.get("status", PROVIDER_FAILED),
            detail=result.get("detail"),
            seconds=time.time() - started,
        )


def _split_proxy(proxy: str) -> tuple[str, int, str, str]:
    """`http://user:pass@host:port` → (host, port, user, pass)。"""
    from urllib.parse import urlparse

    text = proxy if "://" in proxy else f"http://{proxy}"
    parsed = urlparse(text)
    return (parsed.hostname or "", parsed.port or 0, parsed.username or "", parsed.password or "")


# ------------------------------------------------------------ 真浏览器


CLICK_ENTRY_JS = """
(needles) => {
  const nodes = [...document.querySelectorAll('button,[role=button],a,div,span')];
  for (const el of nodes) {
    const text = (el.innerText || '').trim();
    if (!text || text.length > 90) continue;
    if (!needles.some(n => text.includes(n))) continue;
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height) continue;
    el.click();
    return { clicked: true, text: text.slice(0, 60), x: r.x + r.width / 2, y: r.y + r.height / 2 };
  }
  return { clicked: false };
}
"""

READ_STATE_JS = """
() => {
  const cookies = document.cookie || '';
  const grab = (name) => {
    const el = document.querySelector(`textarea[name="${name}"],input[name="${name}"],[id="${name}"]`);
    return el && el.value && el.value.length > 20 ? el.value : '';
  };
  let widget = '';
  try { widget = window.turnstile?.getResponse?.() || window.hcaptcha?.getResponse?.() || ''; } catch (e) {}
  const frames = [...document.querySelectorAll('iframe')].map(f => (f.src || '').slice(0, 140));
  return {
    cookies,
    turnstile: grab('cf-turnstile-response'),
    hcaptcha: grab('h-captcha-response'),
    recaptcha: grab('g-recaptcha-response'),
    widget,
    frames,
    text: (document.body && document.body.innerText || '').slice(0, 600),
  };
}
"""

WAF_ENTRY = (
    "Please click verify to start your security challenge",
    "click verify to start",
    "请点击验证",
    "verify you are human",
    "Security check",
)


class BrowserProvider(Provider):
    """用真浏览器过挑战（不花钱，token 与出口 IP 一致）。

    * `aws_waf`  → 点入口，等 `aws-waf-token` cookie
    * `turnstile`/`hcaptcha`/`recaptcha_v2` → 等隐藏域或 widget.getResponse()
    * `image_grid` → 只截图并返回坐标，交人工/外部服务（`NEED_MANUAL`）
    """

    name = "browser"
    kinds = (AWS_WAF, TURNSTILE, HCAPTCHA, RECAPTCHA_V2, IMAGE_GRID)

    def __init__(
        self,
        *,
        headless: bool = True,
        engine: str = "chromium",
        profile_dir: str = "",
        log: Callable[[str], None] | None = None,
    ) -> None:
        self.headless = headless
        self.engine = engine
        self.profile_dir = profile_dir
        self.say = log or (lambda _m: None)

    def _launch(self):
        if self.engine == "camoufox":
            from camoufox.sync_api import Camoufox  # type: ignore import-not-found

            kwargs: dict[str, Any] = {"headless": self.headless, "humanize": True, "os": "windows", "geoip": False, "locale": "en-US"}
            if self.profile_dir:
                kwargs["persistent_context"] = True
                kwargs["user_data_dir"] = self.profile_dir
            return Camoufox(**kwargs)

        from playwright.sync_api import sync_playwright  # type: ignore import-not-found

        runtime = sync_playwright().start()
        browser = runtime.chromium.launch(headless=self.headless, args=["--disable-blink-features=AutomationControlled"])
        browser._dcg_runtime = runtime  # type: ignore[attr-defined]
        return browser

    def solve(self, kind: str, spec: KindSpec, params: dict[str, Any], *, timeout: float = 120.0) -> ProviderResult:
        started = time.time()
        url = str(params.get("url") or "")
        if not url:
            return ProviderResult(status=INVALID_PARAMS, detail="缺少 url")

        ctx = None
        try:
            ctx = self._launch()
            page = ctx.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(4000)

            if kind == AWS_WAF:
                page.evaluate(CLICK_ENTRY_JS, list(WAF_ENTRY))
            elif kind in (TURNSTILE, HCAPTCHA, RECAPTCHA_V2):
                page.evaluate(CLICK_ENTRY_JS, list(WAF_ENTRY) + ("Verify", "Continue", "继续"))

            deadline = time.time() + timeout
            while time.time() < deadline:
                page.wait_for_timeout(2000)
                state = page.evaluate(READ_STATE_JS) or {}
                cookies = str(state.get("cookies") or "")
                if kind == AWS_WAF:
                    if "aws-waf-token" in cookies:
                        token = _cookie_value(cookies, "aws-waf-token")
                        return ProviderResult(token=token, status=OK, detail="cookie", seconds=time.time() - started)
                else:
                    for key in ("turnstile", "hcaptcha", "recaptcha", "widget"):
                        token = str(state.get(key) or "")
                        if len(token) > 20:
                            return ProviderResult(token=token, status=OK, detail=key, seconds=time.time() - started)

            if kind == IMAGE_GRID:
                return ProviderResult(status=NEED_MANUAL, detail="点图题需人工/外部服务", seconds=time.time() - started)
            return ProviderResult(status=TIMEOUT, detail="浏览器未拿到 token", seconds=time.time() - started)
        except Exception as exc:  # noqa: BLE001
            return ProviderResult(status=PROVIDER_UNAVAILABLE, detail=str(exc)[:160], seconds=time.time() - started)
        finally:
            try:
                if ctx is not None:
                    if hasattr(ctx, "close"):
                        ctx.close()
                    runtime = getattr(ctx, "_dcg_runtime", None)
                    if runtime is not None:
                        runtime.stop()
            except Exception:  # noqa: BLE001
                pass


def _cookie_value(cookies: str, name: str) -> str:
    for part in str(cookies or "").split(";"):
        key, _, value = part.strip().partition("=")
        if key.strip() == name:
            return value.strip()
    return ""
