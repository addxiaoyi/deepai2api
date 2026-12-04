"""NexCaptcha MCP provider（腾讯防水墙）。

为什么单独写一个而不是复用 ExternalProvider：
    NexCaptcha 对外**只有 MCP 接口**（`https://app.nexcaptcha.net/mcp`），
    它文档里那个 `api.nexcaptcha.net/createTask` 域名在全球 DNS 里都是 NXDOMAIN。
    协议也完全不同 —— JSON-RPC 的 tools/call，不是 2captcha 的 createTask。

调用链：
    initialize → tools/call create_task {productCode, requestId, adapter}
              → tools/call get_task {id}   轮询到 state=SUCCEEDED
    结果：solution.ticket + solution.randstr（STRUCTURED_PROOF）

费用：$0.004485/次（= $4.485/千次），成功才计费。
"""

from __future__ import annotations

import json
import os
import time
import uuid
from typing import Any

import httpx

from .kinds import TENCENT, KindSpec
from .providers import OK, PROVIDER_FAILED, PROVIDER_UNAVAILABLE, TIMEOUT, Provider, ProviderResult


class NexMcpProvider(Provider):
    name = "nexmcp"
    kinds = (TENCENT,)

    def __init__(
        self,
        client_key: str = "",
        *,
        url: str = "",
        timeout: float = 200.0,
        poll: float = 3.0,
        transport: Any = None,
    ) -> None:
        # 支持两个环境变量名，方便和别的平台共存
        self.client_key = client_key or os.environ.get("NEXCAPTCHA_KEY") or os.environ.get("CAPTCHA_KEY", "")
        self.url = url or os.environ.get("NEXCAPTCHA_MCP_URL") or "https://app.nexcaptcha.net/mcp"
        self.timeout = timeout
        self.poll = poll
        self.client = httpx.Client(
            timeout=60.0,
            trust_env=False,
            follow_redirects=True,
            headers={
                "Authorization": f"Bearer {self.client_key}",
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
            **({"transport": transport} if transport is not None else {}),
        )
        self._ready = False

    def close(self) -> None:
        self.client.close()

    # ---- MCP 底座 ----
    def _rpc(self, method: str, params: dict[str, Any] | None = None, *, rid: int = 1) -> dict[str, Any]:
        body: dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            body["params"] = params
        resp = self.client.post(self.url, json=body)
        if resp.status_code >= 400:
            raise RuntimeError(f"MCP HTTP {resp.status_code}: {(resp.text or '')[:160]}")
        return resp.json()

    def _init(self) -> None:
        if self._ready:
            return
        self._rpc(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "deepai-gateway", "version": "1.0"},
            },
            rid=0,
        )
        self._ready = True

    def _call(self, name: str, args: dict[str, Any], *, rid: int = 1) -> dict[str, Any]:
        self._init()
        payload = self._rpc("tools/call", {"name": name, "arguments": args}, rid=rid)
        if "error" in payload:
            raise RuntimeError(str(payload["error"])[:200])
        result = payload.get("result") or {}
        blocks = result.get("content") or []
        for block in blocks:
            if block.get("type") == "text":
                try:
                    return json.loads(block["text"])
                except Exception:  # noqa: BLE001
                    return {"raw": block.get("text", "")}
        return result

    # ---- Provider ----
    def solve(self, kind: str, spec: KindSpec, params: dict[str, Any], *, timeout: float = 200.0) -> ProviderResult:
        started = time.time()
        if not self.client_key:
            return ProviderResult(status=PROVIDER_UNAVAILABLE, detail="没有 NEXCAPTCHA_KEY / CAPTCHA_KEY", seconds=0.0)

        adapter = {"websiteURL": params.get("url", "")}
        app_id = str(params.get("app_id") or os.environ.get("TENCENT_APP_ID", "") or "")
        if not app_id:
            return ProviderResult(status=PROVIDER_FAILED, detail="腾讯任务需要 app_id（CaptchaAppId）", seconds=0.0)
        adapter["appId"] = app_id
        # 代理是一等公民：腾讯票据和出口 IP 绑定，注册走代理就必须带上
        if params.get("proxy"):
            from .providers import _split_proxy  # noqa: PLC0415

            host, port, login, password = _split_proxy(params["proxy"])
            # proxyType 是必填的，缺了会 PARAM_INVALID（实测）
            adapter.update({"proxyType": "http", "proxyAddress": host, "proxyPort": int(port or 0)})
            if login:
                adapter["proxyLogin"] = login
                adapter["proxyPassword"] = password

        request_id = f"dcg-{uuid.uuid4().hex[:16]}"
        try:
            created = self._call(
                "create_task",
                {"productCode": "TENCENT", "requestId": request_id, "adapter": adapter},
                rid=1,
            )
        except Exception as exc:  # noqa: BLE001
            return ProviderResult(status=PROVIDER_FAILED, detail=str(exc)[:200], seconds=time.time() - started)

        task_id = str(created.get("id") or created.get("taskId") or "")
        if not task_id:
            return ProviderResult(status=PROVIDER_FAILED, detail=created, seconds=time.time() - started)

        budget = timeout or self.timeout
        deadline = time.time() + budget
        delay = self.poll
        while time.time() < deadline:
            time.sleep(delay)
            try:
                state = self._call("get_task", {"id": task_id}, rid=2)
            except Exception:  # noqa: BLE001 - 单次轮询失败不该终止
                continue
            status = str(state.get("state") or state.get("status") or "").upper()
            solution = state.get("solution") or {}
            ticket = str(solution.get("ticket") or "")
            randstr = str(solution.get("randstr") or "")
            if status in ("SUCCEEDED", "SUCCESS", "READY") and ticket:
                return ProviderResult(
                    token=f"{ticket}#{randstr}",
                    status=OK,
                    detail=task_id,
                    seconds=time.time() - started,
                )
            if status in ("FAILED", "ERROR", "CANCELLED"):
                return ProviderResult(
                    status=PROVIDER_FAILED,
                    detail=state.get("error") or state.get("failureReason") or state,
                    seconds=time.time() - started,
                )
            delay = min(delay * 1.2, 8.0)

        return ProviderResult(status=TIMEOUT, detail=f"{task_id} 超时", seconds=time.time() - started)