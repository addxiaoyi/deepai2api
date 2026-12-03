"""Croli 网关的 HTTP 客户端（同步）。

职责边界刻意收得很窄：本模块只回答「一条请求怎么发、失败怎么归类」，
不负责选号（provider.py）、不负责签名（signing.py）、不负责 CLI 展示。

为什么签名放在外部模块：
    网关从 2026-11-26 起要求每条请求带官方客户端的设备身份（4 个 ``x-croli-*``
    头）。签名是「读本机凭据 + 逐请求 ECDSA」的纯密码学动作，和 HTTP 传输解耦
    后可以离线验签单测；client.py 只按约定调用
    ``identity.sign_headers(method, url, body)``，不自己碰私钥，避免两处实现漂移。

为什么每个请求都要重新签名：
    签名串第 3/4 行是 timestamp + nonce，服务端拿它做防重放。复用一份头就等于
    重放，第二个请求必被拒。所以签名发生在 ``_build`` 里，一次请求一次签。

为什么不用 ``httpx.Client(base_url=...)``：
    base 里带 ``/v1`` 路径，而额度接口在另一个前缀（``/credits/v1/...``），
    两个前缀拼在同一个 base_url 上会互相污染。这里显式传绝对 URL，
    路径写错时错误信息里能直接看到完整地址。

错误不吞、不重试：
    429/5xx 的重试策略属于号池层（provider.py 决定换号还是退避）。客户端
    一旦自作主张重试，一次 429 就会被放大成 N 次，账号更早被限流。
    所以这里只做「分类 + 抛出」，把决定权交回调用方。
"""

from __future__ import annotations

import inspect
import json
from typing import Any

import httpx

from .signing import DeviceIdentity, load_device_identity

__all__ = ["CroliClient", "CroliError", "DEFAULT_BASE", "USER_AGENT"]

# 契约里的默认 base；调用方可整体覆盖（自建中转、内网 mock）。
DEFAULT_BASE = "https://ds.croli.net/v1"

# 额度接口不在 /v1 下，路径单独常量：改契约时只需要改这一处。
CREDITS_PATH = "/credits/v1/account/balance"

# 必须用完整 Chrome UA：网关按 UA 判断「是不是官方客户端流量」，
# 用 ``包名/版本`` 这种非浏览器串会被直接判成脚本流量。
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36"
)

# 错误体只保留前 2000 字符：网关 5xx 有时会回整页 HTML，
# 全塞进异常会让日志和终端都不可读。
_MAX_DETAIL = 2000

# 403 且 body 提到这个头，说明是设备签名被拒，不是 Key 权限问题。
_DEVICE_AUTH_MARK = "x-croli-device-auth"


class CroliError(RuntimeError):
    """一次 Croli 调用的失败，带可编程判断的三元组。

    ``code`` 是稳定枚举（AUTH / DEVICE_SIGN / MODEL_NOT_FOUND / RATE_LIMIT /
    UPSTREAM / TIMEOUT / NETWORK / REDIRECT / FORBIDDEN / HTTP / PROTOCOL），
    上层按 code 分支；``status`` 是原始 HTTP 状态码（超时/网络错误时为 None）；
    ``detail`` 是响应体摘要或异常原文，给人看。

    为什么继承 RuntimeError 而不是 Exception：
    号池层（provider.py）已经按 RuntimeError 家族处理失败，这样老代码不改也能接。
    """

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        code: str = "",
        detail: str = "",
        response: httpx.Response | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.detail = detail
        # 保留原始响应，方便调用方读 Retry-After 之类的头；不参与 str()。
        self.response = response

    def __str__(self) -> str:
        parts = [super().__str__()]
        if self.code:
            parts.append(f"code={self.code}")
        if self.status is not None:
            parts.append(f"status={self.status}")
        if self.detail:
            parts.append(f"detail={self.detail}")
        return " | ".join(parts)


def _truncate(text: str) -> str:
    if len(text) <= _MAX_DETAIL:
        return text
    return text[:_MAX_DETAIL] + "…(truncated)"


def _classify(status: int, body: str) -> str:
    """把 HTTP 结果映射成稳定 code。

    顺序有意义：403 要先看 body 里的设备签名标记再落到通用 FORBIDDEN，
    否则「签名被拒」和「Key 无权限」在上层会被当成同一件事，排查方向全错。
    """
    lowered = body.lower()
    if status == 401:
        return "AUTH"
    if status == 403:
        return "DEVICE_SIGN" if _DEVICE_AUTH_MARK in lowered else "FORBIDDEN"
    if status == 404:
        return "MODEL_NOT_FOUND"
    if status == 429:
        return "RATE_LIMIT"
    if 300 <= status < 400:
        return "REDIRECT"
    if status >= 500:
        return "UPSTREAM"
    return "HTTP"


def _message_for(code: str, status: int) -> str:
    return {
        "AUTH": "鉴权失败：csk_ Key 无效或已吊销",
        "DEVICE_SIGN": "设备签名被拒：本机设备身份未注册、时钟偏差或签名串不匹配",
        "MODEL_NOT_FOUND": "模型或接口不存在：检查模型名与 base 路径",
        "RATE_LIMIT": "被限流：调用方应退避或换号",
        "UPSTREAM": "网关上游错误",
        "REDIRECT": "被重定向：签名绑定 pathname，重定向后必然验签失败，请直接改 base",
        "FORBIDDEN": "无权限访问该资源",
    }.get(code, f"请求失败（HTTP {status}）")


def _parse_json(raw: bytes, what: str) -> Any:
    """解析 JSON；空体/坏 JSON 归为 PROTOCOL，而不是让 json 的 ValueError 裸奔。"""
    if not raw:
        raise CroliError(f"{what} 响应为空", code="PROTOCOL", detail="")
    try:
        return json.loads(raw)
    except ValueError as exc:
        raise CroliError(
            f"{what} 响应不是合法 JSON",
            code="PROTOCOL",
            detail=_truncate(raw.decode("utf-8", "replace")),
        ) from exc


def _sign_accepts_api_key(func: Any) -> bool:
    """探测 sign_headers 是否接受第 4 个 api_key 参数。

    签名串第 6 行是 ``sha256(csk)``，Key 必须传进去。约定接口是
    ``(method, url, body)``，实现可能把 Key 绑在实例上，也可能允许显式传；
    这里两种都兼容，避免 client 和 signing 两边改动时互相踩空。
    内省失败（C 实现/装饰器）时按「不支持」处理，走实例绑定那条路。
    """
    try:
        params = inspect.signature(func).parameters
    except (TypeError, ValueError):
        return False
    if "api_key" in params:
        return True
    return any(p.kind is inspect.Parameter.VAR_POSITIONAL for p in params.values())


def _bind_api_key(identity: DeviceIdentity, api_key: str) -> DeviceIdentity:
    """把 Key 绑到设备身份上，供 sign_headers 计算第 6 行摘要。

    优先 ``with_api_key``（返回副本，多 Key 并发共享同一把设备私钥时安全）；
    退而用属性 setter；都没有就保持原样，由 ``_sign`` 显式传参兜底。
    """
    binder = getattr(identity, "with_api_key", None)
    if callable(binder):
        return binder(api_key)
    descriptor = getattr(type(identity), "api_key", None)
    if isinstance(descriptor, property) and descriptor.fset is not None:
        identity.api_key = api_key
    return identity


def _origin_of(base: str) -> str:
    """取 scheme://host:port，丢掉路径。

    额度接口挂在站点根下（/credits/v1/...），如果直接用 base（.../v1）拼，
    会得到 /v1/credits/... 这种不存在的地址。
    """
    parts = httpx.URL(base)
    return str(parts.copy_with(path="/", query=None, fragment=None)).rstrip("/")


def _aggregate_sse(raw: bytes) -> dict[str, Any]:
    """把 SSE 增量拼成一条非流式 completion。

    服务端在 ``stream=false`` 时理论上回 JSON，但中转层偶尔无视该字段仍回 SSE。
    与其抛「不是合法 JSON」让调用方去猜，不如就地拼好——语义和非流式一致。
    """
    text_parts: list[str] = []
    reasoning_parts: list[str] = []
    last: dict[str, Any] = {}

    for line in raw.splitlines():
        line = line.strip()
        if not line.startswith(b"data:"):
            continue
        chunk = line[5:].strip()
        if chunk == b"[DONE]":
            break
        try:
            event = json.loads(chunk)
        except ValueError:
            # 单条坏事件（心跳、注释、被截断的块）不该毁掉整段内容。
            continue
        if not isinstance(event, dict):
            continue
        last = event
        for choice in event.get("choices") or []:
            delta = choice.get("delta") or choice.get("message") or {}
            if isinstance(delta.get("content"), str):
                text_parts.append(delta["content"])
            if isinstance(delta.get("reasoning_content"), str):
                reasoning_parts.append(delta["reasoning_content"])

    message: dict[str, Any] = {"role": "assistant", "content": "".join(text_parts)}
    if reasoning_parts:
        message["reasoning_content"] = "".join(reasoning_parts)

    finish_reason = None
    for choice in last.get("choices") or []:
        if choice.get("finish_reason"):
            finish_reason = choice["finish_reason"]

    return {
        "id": last.get("id", ""),
        "object": "chat.completion",
        "created": last.get("created"),
        "model": last.get("model", ""),
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
        "usage": last.get("usage") or {},
    }


class CroliClient:
    """一个 Key + 一台设备身份 = 一个客户端实例。

    ``transport`` 是为了测试：传 ``httpx.MockTransport(handler)`` 就能在不起服务
    的情况下断言请求头（含签名）和错误分类。``identity`` 同理，测试里可以塞一个
    自己生成的 P-256 身份，完全不碰系统凭据存储。
    """

    def __init__(
        self,
        api_key: str,
        *,
        base: str = "",
        identity: DeviceIdentity | None = None,
        transport: httpx.BaseTransport | None = None,
        timeout: float | httpx.Timeout = 60.0,
    ) -> None:
        key = (api_key or "").strip()
        if not key:
            # 空 Key 会在服务端变成 401，不如在本地就说清楚是哪个参数空。
            raise ValueError("api_key 不能为空（需要 csk_ 开头的网关 Key）")

        self._api_key = key
        self._base = (base or DEFAULT_BASE).rstrip("/")
        # identity 为 None 时才读系统凭据；测试/多实例场景由调用方注入。
        # 读不到时 load_device_identity 抛 DeviceKeyMissing，原样上抛：
        # 那是「没装客户端」这种可操作信息，包一层反而丢细节。
        self._identity = _bind_api_key(
            identity if identity is not None else load_device_identity(), key
        )
        self._sign_takes_api_key = _sign_accepts_api_key(self._identity.sign_headers)
        self._credits_url = _origin_of(self._base) + CREDITS_PATH

        # follow_redirects 保持关闭：签名覆盖 pathname，跟着 3xx 跳到新路径后
        # 签名必然对不上，只会把「配置错了 base」伪装成一个 403。
        self._client = httpx.Client(
            timeout=timeout if isinstance(timeout, httpx.Timeout) else httpx.Timeout(timeout),
            transport=transport,
            follow_redirects=False,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/json",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            },
        )

    # -- 只读属性 ---------------------------------------------------------

    @property
    def device_id(self) -> str:
        """当前设备身份 id（hex），排查 403 时第一个要看的值。"""
        return self._identity.device_id

    @property
    def base(self) -> str:
        return self._base

    def __repr__(self) -> str:  # Key 永不出现在日志/回溯里
        return f"CroliClient(base={self._base!r}, device_id={self.device_id[:12]}…)"

    # -- 内部：签名与发送 -------------------------------------------------

    def _sign(self, method: str, url: str, body: bytes | None) -> dict[str, str]:
        """一次请求一次签：nonce/timestamp 每次重生成，复用等于重放。"""
        if self._sign_takes_api_key:
            return self._identity.sign_headers(method, url, body, self._api_key)
        return self._identity.sign_headers(method, url, body)

    def _build(
        self,
        method: str,
        url: str,
        payload: dict[str, Any] | None = None,
        *,
        accept: str = "",
    ) -> httpx.Request:
        """构造请求。

        关键点：body 只序列化一次，签名用同一份字节，发出去的也是同一份字节。
        序列化两次（比如一次 ensure_ascii=True 一次 False）会让 sha256 对不上，
        服务端只回一个笼统的签名错误，极难查。
        """
        body: bytes | None = None
        headers: dict[str, str] = {"Authorization": f"Bearer {self._api_key}"}
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if accept:
            headers["Accept"] = accept

        headers.update(self._sign(method, url, body))
        return self._client.build_request(method, url, headers=headers, content=body)

    def _send(
        self,
        method: str,
        url: str,
        payload: dict[str, Any] | None = None,
        *,
        stream: bool = False,
        accept: str = "",
    ) -> httpx.Response:
        """发请求并做失败分类；成功时返回响应，失败时抛 CroliError。

        stream=True 时正常响应不读 body，直接把连接交给调用方迭代
        （SSE 必须这样，否则 ``iter_lines`` 拿不到增量）；错误响应则一定读完再抛，
        否则连接泄漏在池里，下一次请求会拿到一个「半开」的连接。
        """
        request = self._build(method, url, payload, accept=accept)
        try:
            response = self._client.send(request, stream=stream)
        except httpx.TimeoutException as exc:
            # 超时单独归类：它不代表 Key/模型有问题，重试通常立刻有效。
            raise CroliError(
                f"请求超时（{method} {url}）",
                code="TIMEOUT",
                detail=_truncate(f"{type(exc).__name__}: {exc}"),
            ) from exc
        except httpx.HTTPError as exc:
            # 连接失败/DNS/TLS 一律 NETWORK；不重试，重试策略归号池层。
            raise CroliError(
                f"网络错误（{method} {url}）",
                code="NETWORK",
                detail=_truncate(f"{type(exc).__name__}: {exc}"),
            ) from exc

        if response.status_code >= 300:
            try:
                if stream:
                    # 流式响应此刻 body 还没读，不读就走会把连接卡在池里。
                    response.read()
            finally:
                response.close()
            raise self._to_error(response)
        return response

    def _to_error(self, response: httpx.Response) -> CroliError:
        raw = response.content or b""
        body = raw.decode("utf-8", "replace")
        code = _classify(response.status_code, body)
        return CroliError(
            _message_for(code, response.status_code),
            status=response.status_code,
            code=code,
            detail=_truncate(body),
            response=response,
        )

    # -- 公开 API ---------------------------------------------------------

    def balance(self) -> dict[str, Any]:
        """额度查询：``{balance, trial:{active, dailyLimitCredits, usedCredits,
        remainingCredits, nextResetAt, endsAt}}``。

        注意这条走的是站点根下的 ``/credits/v1``，不是 base 的 ``/v1``；
        所以 URL 由 base 的 origin 重新拼，而不是直接 ``base + path``。

        鉴权按契约用 ``Bearer csk_``。docs/CROLI-CONTRACT.md 记了一条未验证项：
        官方源码这里用的是 Clerk JWT，纯 csk_ 有可能被拒——真被拒时会以
        code=AUTH 抛上来，调用方一眼能看出是「这条接口不认 csk_」而不是「号坏了」。

        签名头照发：契约要求签名覆盖 ``/v1/*``，对 /credits 只是多几个头，
        服务端不会因此拒绝；少发反而在网关收紧策略时变成难查的 403。
        """
        response = self._send("GET", self._credits_url)
        try:
            data = _parse_json(response.content, "额度")
        finally:
            # httpx 的 Response 没有 __enter__（0.28 起仍只有 close），
            # 所以这里显式 finally 归还连接，解析抛错也不泄漏。
            response.close()
        if not isinstance(data, dict):
            raise CroliError(
                "额度响应结构异常：期望 JSON 对象",
                status=response.status_code,
                code="PROTOCOL",
                detail=_truncate(str(data)),
            )
        return data

    def models(self) -> list[dict[str, Any]]:
        """可用模型列表。

        兼容两种形状：OpenAI 风格的 ``{"data": [...]}`` 和裸数组。
        网关换实现时不该把调用方一起拖崩，所以两种都收。
        """
        response = self._send("GET", f"{self._base}/models")
        try:
            data = _parse_json(response.content, "模型列表")
        finally:
            response.close()
        items = data.get("data") if isinstance(data, dict) else data
        if not isinstance(items, list):
            raise CroliError(
                "模型列表结构异常：既没有 data 数组也不是数组",
                status=response.status_code,
                code="PROTOCOL",
                detail=_truncate(str(data)),
            )
        # 过滤非对象元素：下游都按 dict 取 "id"，混进字符串会炸在很远的地方。
        return [item for item in items if isinstance(item, dict)]

    def chat(self, payload: dict[str, Any]) -> httpx.Response:
        """``POST {base}/chat/completions``，返回原始响应。

        流由调用方处理：
            stream=False → 响应体已读完，直接 ``.json()`` / ``.text``；
            stream=True  → 响应体未读，用 ``for line in resp.iter_lines()`` 迭代，
                           迭代完必须 ``resp.close()``（httpx 的 Response 不带
                           ``__enter__``，不能用 ``with``）。
        这里不替调用方判断该不该流式，也不解析 SSE——解析方式因下游而异。
        """
        want_stream = bool(payload.get("stream"))
        return self._send(
            "POST",
            f"{self._base}/chat/completions",
            payload,
            stream=want_stream,
            accept="text/event-stream" if want_stream else "application/json",
        )

    def chat_json(self, payload: dict[str, Any]) -> dict[str, Any]:
        """非流式便捷方法：强制 ``stream=False``，返回解析好的 JSON。

        为什么不直接 ``chat(payload).json()``：
        中转层偶尔无视 ``stream`` 字段仍回 SSE，``.json()`` 会抛一个和真实原因
        无关的解析错误。这里识别到 SSE 就拼成等价的 completion 结构，
        调用方拿到的形状始终一致。
        """
        body = dict(payload)
        body["stream"] = False
        response = self.chat(body)
        try:
            raw = response.content
            content_type = response.headers.get("content-type", "").lower()
        finally:
            response.close()

        if "event-stream" in content_type or raw.lstrip().startswith(b"data:"):
            return _aggregate_sse(raw)

        data = _parse_json(raw, "对话")
        if not isinstance(data, dict):
            raise CroliError(
                "对话响应结构异常：期望 JSON 对象",
                status=response.status_code,
                code="PROTOCOL",
                detail=_truncate(str(data)),
            )
        return data

    def close(self) -> None:
        """释放连接池。关掉之后再发请求，httpx 会抛 RuntimeError，不做静默重连。"""
        self._client.close()

    def __enter__(self) -> "CroliClient":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()
