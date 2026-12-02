"""OhMyCaptcha provider：本地自建的 YesCaptcha 兼容打码服务。

为什么单独一个类而不是复用 ExternalProvider：

  · 它是**本地**的 —— 不需要 API key，也不该被当成"外部付费服务"
  · 任务类型名和 2captcha 不完全一样（`TurnstileTaskProxylessM1` 这类变体）
  · 多了图片分类 / 图片识别（`*Classification` / `ImageToTextTask`），
    这些不是 token 类，要把 `objects` / `text` 一起带回来

协议本身和 YesCaptcha 一样：

    POST /createTask      {clientKey, task:{type, websiteURL, websiteKey, …}}
    POST /getTaskResult   {clientKey, taskId}  → {status:"ready", solution:{token|gRecaptchaResponse}}
    POST /getBalance      {clientKey}          → {errorId:0, balance:N}

所以这里继承 ExternalProvider，只覆盖「任务类型映射」和「结果字段」。

仓库：https://github.com/shenhao-stu/ohmycaptcha
本地启动：scripts/ohmycaptcha.mjs（见 docs/OHMYCAPTCHA.md）
"""

from __future__ import annotations

import time
from typing import Any

import httpx

from .kinds import (
    AWS_WAF,
    HCAPTCHA,
    IMAGE_GRID,
    OK,
    PROVIDER_FAILED,
    PROVIDER_UNAVAILABLE,
    RECAPTCHA_V2,
    TIMEOUT,
    TURNSTILE,
    KindSpec,
)
from .providers import ExternalProvider, ProviderResult

# 我们的 kind → OhMyCaptcha 的 task.type
#
# 注意 funcaptcha / px 没有对应的 token 任务类型：OhMyCaptcha 只提供
# `FunCaptchaClassification`（返回要点的图块），不能直接换 token。
TASK_TYPES: dict[str, str] = {
    TURNSTILE: "TurnstileTaskProxyless",
    HCAPTCHA: "HCaptchaTaskProxyless",
    RECAPTCHA_V2: "RecaptchaV2TaskProxyless",
}

# 点图题：按站点族选分类任务
CLASSIFY_TYPES: dict[str, str] = {
    "hcaptcha": "HCaptchaClassification",
    "recaptcha": "ReCaptchaV2Classification",
    "recaptcha_v2": "ReCaptchaV2Classification",
    "funcaptcha": "FunCaptchaClassification",
    "arkose": "FunCaptchaClassification",
    "aws": "AwsClassification",
    "aws_waf": "AwsClassification",
}

# 这些任务返回结构化对象，不是 token
STRUCTURED_TYPES = {
    "HCaptchaClassification",
    "ReCaptchaV2Classification",
    "FunCaptchaClassification",
    "AwsClassification",
    "ImageToTextTask",
    "ImageToTextTaskMuggle",
    "ImageToTextTaskM1",
}


class OhMyCaptchaProvider(ExternalProvider):
    """本地 OhMyCaptcha，行为等价于一个 YesCaptcha 端点。"""

    name = "ohmycaptcha"

    def __init__(
        self,
        base: str = "http://127.0.0.1:8901",
        *,
        client_key: str = "",
        timeout: float = 90.0,
        transport: Any = None,
    ) -> None:
        super().__init__(
            client_key or "local",
            base=base or "http://127.0.0.1:8901",
            timeout=timeout,
            transport=transport,
        )

    # ---------------------------------------------------------------- 能力

    def supports(self, kind: str) -> bool:
        return kind in TASK_TYPES or kind in (IMAGE_GRID, AWS_WAF)

    # ---------------------------------------------------------------- 任务

    def _task(self, kind: str, spec: KindSpec, params: dict[str, Any]) -> dict[str, Any]:
        if kind == IMAGE_GRID:
            family = str(params.get("family") or params.get("flavor") or "recaptcha").lower()
            task_type = CLASSIFY_TYPES.get(family, "ReCaptchaV2Classification")
            task: dict[str, Any] = {"type": task_type}
            image = params.get("image") or params.get("body") or ""
            if image:
                task["image"] = image
            if params.get("question"):
                task["question"] = params["question"]
            if params.get("websiteURL"):
                task["websiteURL"] = params["websiteURL"]
            return task

        if kind == AWS_WAF:
            task = {"type": "AwsClassification"}
            image = params.get("image") or params.get("body") or ""
            if image:
                task["image"] = image
            if params.get("question"):
                task["question"] = params["question"]
            return task

        task_type = TASK_TYPES[kind]
        task = {
            "type": task_type,
            "websiteURL": params.get("url", ""),
            "websiteKey": params.get("sitekey", ""),
        }
        if params.get("action"):
            task["pageAction"] = params["action"]
        if params.get("cdata"):
            task["cdata"] = params["cdata"]
        if params.get("user_agent") or params.get("userAgent"):
            task["userAgent"] = params.get("user_agent") or params.get("userAgent")
        if params.get("proxy"):
            task["proxyType"] = "http"
            task["proxyAddress"] = params["proxy"]
        return task

    # ---------------------------------------------------------------- 求解

    def solve(self, kind: str, spec: KindSpec, params: dict[str, Any], *, timeout: float = 120.0) -> ProviderResult:
        started = time.time()
        body = {"clientKey": self.client_key, "task": self._task(kind, spec, params)}

        try:
            created = self.client.post(f"{self.base}/createTask", json=body)
        except httpx.HTTPError as exc:
            return ProviderResult(
                status=PROVIDER_UNAVAILABLE,
                detail=f"OhMyCaptcha 连不上（{self.base}）：{str(exc)[:100]}",
                seconds=time.time() - started,
            )

        if created.status_code >= 400:
            return ProviderResult(status=PROVIDER_FAILED, detail=created.text[:160], seconds=time.time() - started)

        payload = created.json() if created.content else {}
        if payload.get("errorId"):
            return ProviderResult(
                status=PROVIDER_FAILED,
                detail=f"{payload.get('errorCode')}: {payload.get('errorDescription')}",
                seconds=time.time() - started,
            )

        task_id = payload.get("taskId") or payload.get("task_id")
        if not task_id:
            return ProviderResult(status=PROVIDER_FAILED, detail=payload, seconds=time.time() - started)

        deadline = time.time() + timeout
        # OhMyCaptcha 是本地服务，轮询可以比外部服务密一点
        poll_interval = 1.0

        while time.time() < deadline:
            time.sleep(poll_interval)
            try:
                polled = self.client.post(f"{self.base}/getTaskResult", json={"clientKey": self.client_key, "taskId": task_id})
            except httpx.HTTPError:
                continue
            if polled.status_code >= 400:
                continue

            data = polled.json() if polled.content else {}
            status = str(data.get("status") or "").lower()

            if data.get("errorId"):
                return ProviderResult(
                    status=PROVIDER_FAILED,
                    detail=f"{data.get('errorCode')}: {data.get('errorDescription')}",
                    seconds=time.time() - started,
                )

            solution = data.get("solution") or {}
            token = str(
                solution.get("token")
                or solution.get("gRecaptchaResponse")
                or solution.get("recaptchaToken")
                or ""
            )
            if token:
                return ProviderResult(token=token, status=OK, detail=task_id, seconds=time.time() - started)

            # 结构化结果（点图题 / 图片识别）没有 token，但有 objects / text
            structured = solution.get("objects") or solution.get("answer") or solution.get("text")
            if structured:
                return ProviderResult(
                    token="",
                    status=OK,
                    detail={"taskId": task_id, "solution": solution},
                    seconds=time.time() - started,
                    structured=True,
                )

            if status in ("failed", "error"):
                return ProviderResult(
                    status=PROVIDER_FAILED,
                    detail=data.get("errorCode") or data,
                    seconds=time.time() - started,
                )

        return ProviderResult(status=TIMEOUT, detail=f"{task_id} 超时（{int(timeout)}s）", seconds=time.time() - started)

    # ---------------------------------------------------------------- 其它

    def balance(self) -> dict[str, Any]:
        """OhMyCaptcha 的余额是兼容值（本地自建没有真余额），用来探活。"""
        try:
            response = self.client.post(f"{self.base}/getBalance", json={"clientKey": self.client_key})
        except httpx.HTTPError as exc:
            return {"ok": False, "error": str(exc)[:160]}
        if response.status_code >= 400:
            return {"ok": False, "error": response.text[:160]}
        payload = response.json() if response.content else {}
        return {"ok": not payload.get("errorId"), "balance": payload.get("balance"), "raw": payload}

    def health(self) -> dict[str, Any]:
        try:
            response = self.client.get(f"{self.base}/api/v1/health")
        except httpx.HTTPError as exc:
            return {"ok": False, "error": str(exc)[:160]}
        if response.status_code >= 400:
            return {"ok": False, "error": response.text[:160]}
        return {"ok": True, "detail": response.json() if response.content else {}}
