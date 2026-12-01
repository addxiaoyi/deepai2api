"""执行 spec：变量替换 → 发请求 → 存变量 → 取 Key。

刻意做成"哑执行器"：不认识任何具体站点，只认 JSON 里声明的步骤。
这样新增一条线 = 加一份 spec，而不是改代码。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import urlencode, urljoin

import httpx

from .spec import SiteSpec, SpecError, Step

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

PLACEHOLDER = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")


class RunError(RuntimeError):
    def __init__(self, message: str, *, kind: str = "protoreg_error", detail: Any = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.detail = detail


@dataclass(slots=True)
class RunResult:
    ok: bool = False
    key: str = ""
    api_base: str = ""
    vars: dict[str, Any] = field(default_factory=dict)
    steps: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "apiBase": self.api_base,
            "keyLength": len(self.key),
            "steps": self.steps,
        }


def dig(payload: Any, path: str) -> Any:
    """按 `a.b[0].c` 取值（与 keyreg 同语义）。"""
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


def render(value: Any, variables: dict[str, Any]) -> Any:
    """递归替换 `{var}`；未知变量原样保留（便于发现 spec 写错）。"""
    if isinstance(value, str):
        def repl(match: re.Match[str]) -> str:
            name = match.group(1)
            return str(variables[name]) if name in variables else match.group(0)

        return PLACEHOLDER.sub(repl, value)
    if isinstance(value, dict):
        return {key: render(item, variables) for key, item in value.items()}
    if isinstance(value, list):
        return [render(item, variables) for item in value]
    return value


def missing_vars(spec: SiteSpec, variables: dict[str, Any]) -> list[str]:
    """按**步骤顺序**算"这一跑还缺哪些外部变量"。

    上一步 `save` 出来的变量不算缺（例如 `session` 由 signup 产出、mint 才用）。
    `code` / `captcha` 由外部钩子提供，算缺——批量前先知道要不要邮箱/打码。
    """
    produced = set(variables)
    pending: list[str] = []
    for step in spec.steps:
        blob = json.dumps(
            {
                "url": step.url,
                "json": step.json_body,
                "form": step.form_body,
                "query": step.query,
                "headers": step.headers,
            },
            ensure_ascii=False,
        )
        used = {match.group(1) for match in PLACEHOLDER.finditer(blob)}
        for name in sorted(used - produced):
            if name not in ("email", "password", "base", "apiBase") and name not in pending:
                pending.append(name)
        produced |= set((step.save or {}).keys())
    return pending


def _prepare(step: Step, spec: SiteSpec, variables: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    url = render(step.url, variables)
    if not url.startswith("http"):
        base = str(variables.get("base") or spec.base or "")
        url = urljoin(base.rstrip("/") + "/", url.lstrip("/"))
    query = render(step.query or {}, variables)
    if query:
        url = f"{url}{'&' if '?' in url else '?'}{urlencode(query)}"
    return url, render(step.headers or {}, variables)


def run(
    spec: SiteSpec,
    *,
    email: str,
    password: str,
    code_provider: Callable[[], str] | None = None,
    captcha_solver: Callable[[], str] | None = None,
    proxy: str = "",
    timeout: float = 30.0,
    transport: Any = None,
    log: Callable[[str], None] | None = None,
) -> RunResult:
    """按 spec 跑一遍。返回的 `key` 为空表示没拿到。"""
    say = log or (lambda _m: None)
    result = RunResult(api_base=spec.api_base, vars={"email": email, "password": password})
    variables = result.vars
    variables["base"] = spec.base or spec.api_base
    variables["apiBase"] = spec.api_base

    kwargs: dict[str, Any] = {"timeout": timeout, "trust_env": False, "follow_redirects": True}
    if proxy:
        kwargs["proxy"] = proxy
    if transport is not None:
        kwargs["transport"] = transport

    with httpx.Client(**kwargs) as client:
        client.headers.update({"User-Agent": UA, "Accept": "application/json"})

        for step in spec.steps:
            # 需要验证码 / 邮箱码时，按需取一次（同一个值复用）
            if "code" in str(step.json_body or step.form_body or step.query or "") and "code" not in variables:
                if code_provider is None:
                    raise RunError(f"步骤 {step.name} 需要邮箱验证码，但没有提供 code_provider", kind="protoreg_code_required")
                code = str(code_provider() or "").strip()
                if not code:
                    raise RunError(f"步骤 {step.name} 取不到邮箱验证码", kind="protoreg_code_missing")
                variables["code"] = code
                say(f"邮箱验证码 {code[:2]}****")

            if "captcha" in str(step.json_body or {}) and "captcha" not in variables:
                if captcha_solver is None:
                    raise RunError(f"步骤 {step.name} 需要验证码 token", kind="protoreg_captcha_required")
                token = str(captcha_solver() or "").strip()
                if not token:
                    raise RunError(f"步骤 {step.name} 验证码未解出", kind="protoreg_captcha_failed")
                variables["captcha"] = token
                say("验证码 token 已获取")

            url, headers = _prepare(step, spec, variables)
            body_json = render(step.json_body, variables) if step.json_body else None
            body_form = render(step.form_body, variables) if step.form_body else None

            try:
                response = client.request(
                    step.method,
                    url,
                    json=body_json,
                    data=body_form,
                    headers=headers,
                )
            except httpx.HTTPError as exc:
                if step.optional:
                    result.steps.append({"step": step.name, "ok": False, "error": str(exc)[:120], "optional": True})
                    continue
                raise RunError(f"步骤 {step.name} 网络错误：{exc}", kind="protoreg_transport", detail={"step": step.name}) from exc

            payload: Any
            try:
                payload = response.json() if response.content else {}
            except ValueError:
                payload = {"raw": (response.text or "")[:200]}

            ok = response.status_code in step.expect
            row: dict[str, Any] = {"step": step.name, "status": response.status_code, "ok": ok}
            if step.optional:
                row["optional"] = True
            result.steps.append(row)
            if not ok:
                if step.optional:
                    continue
                raise RunError(
                    f"步骤 {step.name} 失败（HTTP {response.status_code}）",
                    kind="protoreg_step_failed",
                    detail={"step": step.name, "status": response.status_code, "body": payload},
                )

            for name, path in (step.save or {}).items():
                value = dig(payload, path)
                if value is not None:
                    variables[name] = value

            if step.key:
                key = dig(payload, step.key)
                if isinstance(key, str) and key.strip():
                    result.key = key.strip()
                    result.ok = True
                    say(f"拿到 Key：{result.key[:8]}…")
                    break
                if not step.optional:
                    raise RunError(f"步骤 {step.name} 没有返回 Key（路径 {step.key}）", kind="protoreg_no_key", detail=payload)

    if not result.ok:
        result.steps.append({"step": "done", "ok": False, "reason": "所有步骤走完但没取到 Key"})
    return result


def dry_run(spec: SiteSpec, *, email: str = "probe@example.com", password: str = "pw") -> dict[str, Any]:
    """不联网，只检查变量是否齐、URL 能否拼出来。"""
    issues = spec.validate()
    variables = {"email": email, "password": password, "base": spec.base or spec.api_base, "apiBase": spec.api_base}
    pending = [name for name in missing_vars(spec, variables) if name not in ("code", "captcha")]
    rendered = []
    for step in spec.steps:
        try:
            url, _ = _prepare(step, spec, variables)
        except (SpecError, ValueError) as exc:
            url = f"<render error: {exc}>"
        rendered.append({"step": step.name, "url": url, "producesKey": bool(step.key)})
    return {"id": spec.id, "issues": issues, "pendingVars": pending, "steps": rendered}
