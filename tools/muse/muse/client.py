"""Muse 协议客户端（muse2api 的简化移植）。

与上游的差别（重要）：
    上游协议引擎走 Noise WebSocket + protobuf（`hatch_pb2.py`），是为了
    在 TLS 之上再做一层加密握手。我们这里用 **HTTP + JSON 帧** 的等价实现：
    语义（chat.stream / image / video / task）一致，传输层简化。

    如果 Muse 官方换协议，回去看 `app/muse_engine/protocol_client.py`。

错误分类沿用本项目的习惯：AUTH / FORBIDDEN / NOT_FOUND / RATE_LIMIT /
UPSTREAM / TIMEOUT / NETWORK / PROTOCOL —— 上层按 code 决定是换号还是重试。
"""

from __future__ import annotations

import json
import time
from typing import Any, Iterator

import httpx

DEFAULT_BASE = "https://api.muse.ai"
# 完整 UA：Muse 对裸 httpx UA 有额外的风控
CHROME_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36"
)


class MuseError(RuntimeError):
    def __init__(self, message: str, *, code: str = "MUSE_ERROR", status: int = 0, detail: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.detail = detail

    def __repr__(self) -> str:  # pragma: no cover - 只影响调试输出
        return f"MuseError(code={self.code!r}, status={self.status})"


def _classify(status: int) -> str:
    if status == 401:
        return "AUTH"
    if status == 403:
        return "FORBIDDEN"
    if status == 404:
        return "NOT_FOUND"
    if status == 429:
        return "RATE_LIMIT"
    if 500 <= status < 600:
        return "UPSTREAM"
    return "PROTOCOL"


class MuseClient:
    def __init__(self, *, base: str = "", token: str = "", transport: Any = None, timeout: float = 60.0) -> None:
        self.base = (base or DEFAULT_BASE).rstrip("/")
        self.token = token
        self.timeout = timeout
        self.client = httpx.Client(
            timeout=timeout,
            trust_env=False,
            headers={
                "Accept": "application/json",
                "User-Agent": CHROME_UA,
                "Content-Type": "application/json",
            },
            **({"transport": transport} if transport is not None else {}),
        )

    # ------------------------------------------------------------------ 基础

    def headers(self) -> dict[str, str]:
        rows = {"Accept": "application/json", "User-Agent": CHROME_UA}
        if self.token:
            rows["Authorization"] = f"Bearer {self.token}"
        return rows

    def __repr__(self) -> str:
        # token 不进日志/异常；这里只给前 4 位
        prefix = f"{self.token[:4]}***" if self.token else ""
        return f"MuseClient(base={self.base!r}, token={prefix!r})"

    def close(self) -> None:
        self.client.close()

    def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        url = f"{self.base}{path}"
        try:
            response = self.client.request(method, url, headers=self.headers(), **kwargs)
        except httpx.TimeoutException as exc:
            raise MuseError(f"{method} {path} 超时", code="TIMEOUT", detail=str(exc)[:160]) from exc
        except httpx.HTTPError as exc:
            raise MuseError(f"{method} {path} 网络失败", code="NETWORK", detail=str(exc)[:160]) from exc

        if response.status_code >= 400:
            raise MuseError(
                f"{method} {path} → {response.status_code}",
                code=_classify(response.status_code),
                status=response.status_code,
                detail=response.text[:200],
            )
        return response

    @staticmethod
    def _json(response: httpx.Response) -> dict:
        try:
            payload = response.json()
        except ValueError as exc:
            raise MuseError("响应不是 JSON", code="PROTOCOL", detail=response.text[:160]) from exc
        if not isinstance(payload, dict):
            raise MuseError("响应顶层不是对象", code="PROTOCOL")
        return payload

    # ------------------------------------------------------------------ 接口

    def models(self) -> list[dict]:
        return list(self._json(self._request("GET", "/v1/models")).get("data") or [])

    def chat(self, payload: dict) -> dict:
        body = {**payload, "stream": False}
        return self._json(self._request("POST", "/v1/chat/completions", json=body))

    def chat_stream(self, payload: dict) -> Iterator[str]:
        body = {**payload, "stream": True}
        buffer = ""
        with self.client.stream("POST", f"{self.base}/v1/chat/completions", headers=self.headers(), json=body) as response:
            if response.status_code >= 400:
                detail = response.read().decode("utf-8", "replace")[:200]
                raise MuseError(
                    f"流式请求失败 {response.status_code}",
                    code=_classify(response.status_code),
                    status=response.status_code,
                    detail=detail,
                )
            for chunk in response.iter_text():
                buffer += chunk
                # SSE 的一行可能被 TCP 切成两半：只处理「完整行」，剩下的留在 buffer
                while "\n" in buffer:
                    line, buffer = buffer.split("\n", 1)
                    line = line.strip()
                    if not line or line.startswith(":"):
                        continue
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        return
                    yield data
        if buffer.strip().startswith("data:"):
            tail = buffer.strip()[5:].strip()
            if tail and tail != "[DONE]":
                yield tail

    def image(self, payload: dict) -> dict:
        return self._json(self._request("POST", "/v1/images/generations", json=payload))

    def video(self, payload: dict) -> dict:
        return self._json(self._request("POST", "/v1/videos/generations", json=payload))

    def task(self, task_id: str) -> dict:
        if not task_id:
            raise MuseError("task_id 为空", code="PROTOCOL")
        return self._json(self._request("GET", f"/v1/tasks/{task_id}"))


def sleep_seconds(value: float) -> None:  # pragma: no cover - 给调用方复用
    time.sleep(value)
