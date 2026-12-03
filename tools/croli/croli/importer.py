"""Croli「账号接入」：从本机 Croli 客户端的登录态换出网关 Key（csk_）。

一句话流程：
    读本机客户端落盘的 auth.json → 取出 Clerk JWT（access_token）→
    带 `Authorization: Bearer` 打 relay/search → 按规则挑一条合格资源 → 拿到 csk_。

为什么是「接入」而不是「重新登录」：
    Croli 的账号创建走 Clerk 网页 + 邮箱验证，没有公开注册接口；
    而登录态本来就由官方客户端写在磁盘上。我们不重新走登录，只复用它，
    所以本模块只做「读本机文件 + 打一个带 Bearer 的 GET」，
    不写文件、不改环境、不落任何明文凭据到日志里。

三个必须严的地方：
    1. 文件路径要按平台找全。客户端在不同系统上目录名不一样，Windows 上
       还同时存在 `Croli` / `croli` 两种大小写目录，漏掉一个就等于「明明登录了
       却说找不到 auth.json」。
    2. 换 Key 的接口是账号侧的鉴权面。401/403 必须立刻区分成「会话过期」，
       不能和「网络不通」混在一起 —— 前者要人去重新登录客户端，后者重试就行，
       两者的处理人和处理动作完全不同。
    3. 换出来的 csk_ 是敏感凭据。任何日志、异常、返回值之外的地方，
       只允许出现 `csk_xxxx…` 这种前 8 位的形态，见 `mask_key`。
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import ntpath
import os
import posixpath
import re
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping
from urllib.parse import urlsplit

import httpx

__all__ = [
    "CroliImportError",
    "CORE_MODELS",
    "RELAY_ENDPOINT",
    "RELAY_SEARCH_URL",
    "default_auth_files",
    "read_auth_document",
    "jwt_payload",
    "exchange_relay_key",
    "import_desktop_account",
    "mask_key",
]

_log = logging.getLogger(__name__)

# 账号接入必须能打通的模型。少一个就说明这条中转资源不是我们要的：
# DeepSeek-V4.1-Flash 是主力对话模型，claude-opus-5.5 是长文/推理档，
# 两者同时在线才说明这条资源是「完整可用」的，缺一不可。
CORE_MODELS = ("DeepSeek-V4.1-Flash", "claude-opus-5.5")

# 合格资源的唯一端点。规范化（小写 scheme/host、去掉尾部斜杠）后必须精确等于它。
RELAY_ENDPOINT = "https://ds.croli.net/v1"

# 换 Key 的入口。用 GET 而不是 POST：它只做「用会话换资源清单」，没有副作用。
RELAY_SEARCH_URL = "https://api.croli.net/relay/api/relay/search"

# 客户端落盘的登录态文件名。三个平台都一样，只有父目录不同。
_AUTH_FILENAME = "auth.json"

# 默认请求超时（秒）。30 秒是「够长不至于误杀慢网关、够短不至于让 CLI 挂死」的折中：
# 换 Key 是一次性操作，人就在终端前等着，卡住 30 秒就报错比无限等下去好。
_DEFAULT_TIMEOUT = 30.0

# relay 是账号侧接口，会和官方客户端走同一个入口。用完整浏览器 UA 而不是
# `product/version` 形态：后者在 Croli 的网关风控里会被当成第三方客户端，
# 表现为 403 `TM.00000001`（见 docs/CROLI-CONTRACT.md §1.2）。
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36"
)

# JWT 形态判据。Clerk 的 JWT payload 段 base64url 解码后以 `{` 开头，
# 编码出来必然是 `eyJ...`，所以用 `^eyJ` 做快速判据，再用「两段点」确认结构。
# 不写成裸的 `"eyJ" in token`：那会把 `xxxeyJxxx` 这种前缀无关的串也当成 JWT。
_JWT_RE = re.compile(r"^eyJ[A-Za-z0-9_-]*\.[A-Za-z0-9_-]*\.[A-Za-z0-9_-]*$")


class CroliImportError(RuntimeError):
    """账号接入失败的统一异常。

    名字刻意避开内置的 `ImportError`：本模块确实做「导入」，但异常类型如果叫
    `ImportError`，调用方 `except ImportError` 会顺手把它和模块导入失败混在一起，
    排查时会误以为是包路径写错了。

    code 是给上层（CLI、面板）做分支用的粗粒度桶，message 才是给人看的精确原因，
    detail 放结构化上下文（状态码、路径、候选列表），方便日志和排查，
    里面绝不能出现完整 Key 或完整 JWT。
    """

    def __init__(self, message: str, *, code: str = "IMPORT_FAILED", detail: Any = None) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.detail = detail


# --------------------------------------------------------------------- 工具


def mask_key(key: Any) -> str:
    """凭据脱敏：只保留前 8 位，形如 `csk_xxxx…`。

    为什么是前 8 位而不是完全不打：排障时需要确认「换到的是不是同一个号的 Key」，
    前缀够用且不可逆。任何要打印 Key 的地方都必须走这里，不要手写切片，
    否则很容易某处漏掉、把完整 csk_ 写进日志。
    """
    text = str(key or "")
    if not text:
        return ""
    return text[:8] + "…"


def _normalize_endpoint(url: Any) -> str:
    """把资源里的 url 规范化，用于和 RELAY_ENDPOINT 精确比对。

    只比对「协议 + 主机 + 路径」，不比对 query/fragment：
    - 协议和主机大小写不影响实际指向；
    - 尾部斜杠是客户端写法差异（`/v1` 和 `/v1/` 是同一个端点），
      不归一就会把合格资源误判成不合格，报出 NO_RESOURCE 让人白找半天。
    """
    text = str(url or "").strip()
    if not text:
        return ""
    parts = urlsplit(text)
    if not parts.scheme or not parts.netloc:
        return ""
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}{parts.path.rstrip('/')}"


def _model_list(raw: Any) -> list[str]:
    """把资源的 models 字段归一成去重、保序、去空的字符串列表。

    兼容三种真实写法：list（正常）、字符串（单模型名）、逗号分隔串（手改数据）。
    不去重会让「匹配模型数最多」的比较被重复项放大，挑错资源。
    """
    if raw is None:
        return []
    if isinstance(raw, str):
        items: Iterable[Any] = raw.replace(",", "\n").splitlines()
    elif isinstance(raw, (list, tuple, set)):
        items = raw
    else:
        return []
    seen: set[str] = set()
    models: list[str] = []
    for item in items:
        name = str(item or "").strip()
        if not name or name.lower() in seen:
            continue
        seen.add(name.lower())
        models.append(name)
    return models


def _has_model(models: list[str], wanted: str) -> bool:
    """models 里是否包含核心模型。

    大小写不敏感：上游中转资源偶尔写 `Deepseek-v4.1-flash`，为此把一条
    实际可用的资源判成不合格，代价是账号接入直接失败，不值得。
    """
    target = wanted.strip().lower()
    if not target:
        return False
    return any(m.lower() == target for m in models)


def _b64url_decode(segment: str) -> bytes:
    """base64url 段 → 字节。补足 padding 再解。"""
    padding = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + padding)


def _safe_text(value: Any, limit: int = 200) -> str:
    """把任意值压成一行短文本，用于异常 detail。

    截断是硬要求：上游的错误响应可能很长，塞进 detail 会把日志刷爆；
    而且响应体属于不可信数据，不能原样落盘。
    """
    text = value if isinstance(value, str) else str(value or "")
    text = " ".join(text.split())
    return text[:limit]


# --------------------------------------------------------------- 文件定位


def default_auth_files(env: Mapping[str, str] | None = None, platform: str = "", home: str = "") -> list[str]:
    """按平台给出 Croli 客户端登录态文件的候选路径，优先级从高到低。

    参数都可以注入（env / platform / home），是为了让测试不必真的改机器环境：
    直接传 `env={"CROLI_AUTH_FILE": "..."}` 或 `platform="linux"` 就能验证分支。

    设置了 `CROLI_AUTH_FILE` 时只返回它：显式覆盖是「我知道文件在哪」的声明，
    不该再混入按平台猜的默认路径，否则会悄悄导入另一个账号的登录态。
    """
    environ: Mapping[str, str] = os.environ if env is None else env
    # 统一小写再比较：sys.platform 是 "win32"/"darwin"/"linux"，但调用方
    # 手工传 "Windows"/"Darwin" 也不该走错分支。
    sysname = str(sys.platform if not platform else platform).lower()
    user_home = os.path.expanduser("~") if not home else home

    # 显式覆盖优先，且只认这一个：运维/用户既然用环境变量指定了文件，
    # 就说明他知道登录态在哪。找不到时报 AUTH_FILE_MISSING 比悄悄回退到
    # 另一个账号的 auth.json 安全得多（回退会导入一个他没想导入的号）。
    # 这与 registrar._resolve_auth_files 对 CROLI_AUTH_FILE 的处理保持一致。
    override = str(environ.get("CROLI_AUTH_FILE") or "").strip()
    if override:
        return [override]

    files: list[str] = []

    if sysname.startswith("win"):
        # Windows 客户端把登录态写在 Roaming 下，且历史上存在 `Croli` 与 `croli`
        # 两种目录名。两个都列出来，先试大写再试小写 —— 只列一个会漏掉
        # 用小写目录装的老版本客户端。
        #
        # 路径拼接用 ntpath/posixpath 而不是当前机器的 Path：这个函数允许
        # 注入 platform（测试会在 Windows 上模拟 darwin），用主机自己的 Path
        # 拼会把 `/Users/x/Library/...` 变成 `\Users\x\Library\...`，
        # 得到一条在目标平台上根本不存在的路径。
        roaming = str(environ.get("APPDATA") or "").strip()
        if roaming:
            files.append(ntpath.join(roaming, "Croli", _AUTH_FILENAME))
            files.append(ntpath.join(roaming, "croli", _AUTH_FILENAME))
    elif sysname == "darwin":
        files.append(posixpath.join(user_home, "Library", "Application Support", "Croli", _AUTH_FILENAME))
    else:
        # Linux 及其余类 Unix：走 XDG 约定。XDG_CONFIG_HOME 优先于 ~/.config ——
        # 少了这一步会和 Node 侧 defaultCroliAuthFiles 出现「Node 能导入、Python 导不进」
        # 的漂移（同一台机器同一份配置，两套代码看到两个路径）。
        xdg = str(environ.get("XDG_CONFIG_HOME") or "").strip()
        config_root = xdg or posixpath.join(user_home, ".config")
        files.append(posixpath.join(config_root, "Croli", _AUTH_FILENAME))
        files.append(posixpath.join(config_root, "croli", _AUTH_FILENAME))

    # 去重保序：显式覆盖和默认路径可能指向同一个文件，
    # 重复项会让 read_auth_document 里的「第一个可读」判断变得含糊。
    seen: set[str] = set()
    ordered: list[str] = []
    for item in files:
        path = str(item)
        if path not in seen:
            seen.add(path)
            ordered.append(path)
    return ordered


def _parse_auth_file(path: str) -> dict:
    """读取并解析单个 auth.json，返回完整文档。

    解析失败也归到 AUTH_FILE_MISSING：调用方拿到这个码就知道「登录态不可用，
    得去客户端重新登录」，而不是「网络或账号的问题」。把坏文件拆成单独的码
    只会让上层多写一个分支，而处理动作和文件不存在完全一样。
    """
    target = Path(str(path)).expanduser()
    try:
        raw = target.read_text(encoding="utf-8")
    except OSError as exc:
        raise CroliImportError(
            f"auth.json 读取失败：{target}（{exc}）",
            code="AUTH_FILE_MISSING",
            detail={"path": str(target), "reason": _safe_text(exc)},
        ) from exc

    try:
        document = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CroliImportError(
            f"auth.json 不是合法 JSON：{target}（{exc}）",
            code="AUTH_FILE_MISSING",
            detail={"path": str(target), "reason": "invalid_json"},
        ) from exc

    if not isinstance(document, dict):
        # 根节点是数组/字符串时，多半是客户端写坏了或被人手工改过。
        # 不猜字段，直接按「登录态不可用」处理。
        raise CroliImportError(
            f"auth.json 根节点不是对象：{target}",
            code="AUTH_FILE_MISSING",
            detail={"path": str(target), "reason": "bad_root"},
        )

    return document


def read_auth_document(path: str = "") -> dict:
    """找到第一个可读的 auth.json 并解析，返回完整文档。

    path 为空时按 `default_auth_files()` 的顺序逐个探测，返回第一个**存在且可读**
    的。这样做的原因：一台机器上可能装了多个 Croli 客户端（或多用户共用），
    谁先命中就用谁的登录态，不用调用方自己去拼路径。

    文档里的 access_token / refresh_token 都是敏感凭据，调用方拿回去用即可，
    任何日志或回显都不要整份打印。
    """
    explicit = str(path or "").strip()
    if explicit:
        return _parse_auth_file(explicit)

    candidates = default_auth_files()
    for candidate in candidates:
        if not Path(candidate).is_file():
            continue
        return _parse_auth_file(candidate)

    raise CroliImportError(
        "没有找到可读的 Croli auth.json（可设置环境变量 CROLI_AUTH_FILE 指定）",
        code="AUTH_FILE_MISSING",
        detail={"candidates": candidates},
    )


# ------------------------------------------------------------------ JWT


def jwt_payload(token: str) -> dict:
    """解出 JWT 的 payload 段（第二段），返回其内容。

    只解 payload、不解签名：我们只需要里面的 `sub`（账号 uid），
    验签是 Croli 服务端的事，客户端侧验不了（没有公钥），硬做只会引入假失败。

    失败一律 BAD_TOKEN：形态不对或解不出来，调用方都该去检查登录态。
    """
    raw = str(token or "").strip()
    segments = raw.split(".")
    if len(segments) != 3 or not segments[1]:
        raise CroliImportError(
            "access_token 不是 JWT 形态（应为 header.payload.signature 三段）",
            code="BAD_TOKEN",
            detail={"segments": len(segments)},
        )
    try:
        payload = json.loads(_b64url_decode(segments[1]).decode("utf-8", errors="replace"))
    except (binascii.Error, ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CroliImportError(
            "access_token 的 payload 段无法解析",
            code="BAD_TOKEN",
            detail={"reason": _safe_text(exc)},
        ) from exc
    if not isinstance(payload, dict):
        raise CroliImportError(
            "access_token 的 payload 段不是对象",
            code="BAD_TOKEN",
            detail={"reason": "payload_not_object"},
        )
    return payload


def _require_jwt(token: Any, *, where: str) -> str:
    """入口统一做 JWT 形态校验，返回去掉首尾空白的 token。

    放一个函数而不是在两个调用点各写一遍：`exchange_relay_key` 和
    `import_desktop_account` 都可能被单独调用，两处判据不一致的话，
    同一个坏 token 会在两条路径上给出不同的错误码。
    """
    text = str(token or "").strip()
    if not _JWT_RE.match(text):
        raise CroliImportError(
            f"{where}不是 JWT 形态（应以 eyJ 开头且含两段分隔点）",
            code="BAD_TOKEN",
            detail={"reason": "not_a_jwt"},
        )
    return text


# ------------------------------------------------------------- 换网关 Key


def exchange_relay_key(access_token: str, *, transport: httpx.BaseTransport | None = None, timeout: float = _DEFAULT_TIMEOUT) -> dict:
    """用 access_token 向 Croli 换网关 Key。

    返回 `{"key", "endpoint", "matched_models", "uid"}`：
    - key:           csk_ 开头的网关 Key（敏感，日志只允许 `mask_key` 形态）
    - endpoint:      命中的资源端点，规范化后就是 RELAY_ENDPOINT
    - matched_models:命中资源声明支持的模型列表（已去重保序）
    - uid:           JWT `sub`，账号标识，用来和 auth.json 对账

    transport 用来注入 `httpx.MockTransport`：换 Key 是整个流程里唯一出网的一步，
    把它做成可注入的，测试就能在不碰真实网络的情况下覆盖 401/403、超时、
    空资源列表等分支。
    """
    token = _require_jwt(access_token, where="access_token ")

    # uid 从 JWT 里直接取，先算出来：即使后面网络失败，异常里也能带上「哪个账号」的信息，
    # 排查时不用回读 auth.json 再解一次。
    payload = jwt_payload(token)
    uid = str(payload.get("sub") or "")

    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "User-Agent": _USER_AGENT,
    }

    try:
        with httpx.Client(transport=transport, timeout=timeout, follow_redirects=True) as client:
            response = client.get(RELAY_SEARCH_URL, headers=headers)
    except httpx.TimeoutException as exc:
        # 超时单列一个码：它是「稍后重试」的语义，和「根本连不上」不同。
        raise CroliImportError(
            f"relay/search 请求超时：{_safe_text(exc)}",
            code="TIMEOUT",
            detail={"url": RELAY_SEARCH_URL},
        ) from exc
    except httpx.HTTPError as exc:
        # TransportError / InvalidURL / 其它 httpx 异常都归到网络面。
        # 注意这里绝不把 token 放进消息或 detail —— 异常会被上层原样打日志。
        raise CroliImportError(
            f"relay/search 请求失败：{_safe_text(exc)}",
            code="NETWORK",
            detail={"url": RELAY_SEARCH_URL, "reason": _safe_text(exc)},
        ) from exc

    status = int(response.status_code)
    if status in (401, 403):
        # 会话过期：Key 换不出来不是网络问题，是登录态失效，需要重新登录客户端。
        # 这条码直接决定上层是「提示重登」还是「自动重试」，所以必须和网络类分开。
        raise CroliImportError(
            f"Croli 登录态已失效（relay/search 返回 {status}），需要重新登录客户端",
            code="SESSION_EXPIRED",
            detail={"status": status, "uid": uid or None},
        )
    if status >= 400:
        # 其它 4xx/5xx 属于服务端/网关异常，重试有用，归到网络面。
        raise CroliImportError(
            f"relay/search 返回异常状态 {status}",
            code="NETWORK",
            detail={"status": status, "body": _safe_text(response.text)},
        )

    try:
        body = response.json()
    except ValueError as exc:
        # 200 但返回的不是 JSON，通常是网关/代理插进来的页面。
        # 对调用方来说结果一样：没拿到任何可用资源。
        raise CroliImportError(
            "relay/search 响应不是合法 JSON",
            code="NO_RESOURCE",
            detail={"url": RELAY_SEARCH_URL, "reason": _safe_text(exc)},
        ) from exc

    resources = body.get("resources") if isinstance(body, dict) else None
    rows = [item for item in resources if isinstance(item, dict)] if isinstance(resources, list) else []

    qualified: list[tuple[int, list[str], dict]] = []
    for index, item in enumerate(rows):
        # 字段名以实际响应为准：官方插件的源码里 sk 也认 `apiKey`、
        # url 也认 `endpoint`（docs/CROLI-CONTRACT.md §3.3）。只读一个名字
        # 会在上游改字段时把整批账号判成 NO_RESOURCE。
        raw_url = item.get("url")
        if raw_url in (None, ""):
            raw_url = item.get("endpoint")
        # 规则一：端点必须精确命中。中转资源可能挂好几个域名/路径，
        # 端点不对意味着拿这个 Key 打过去根本不是我们要的网关。
        if _normalize_endpoint(raw_url) != RELAY_ENDPOINT:
            continue
        models = _model_list(item.get("models"))
        # 规则二：核心模型必须同时包含。只含一个的说明这条资源能力不全，
        # 接进来会在跑模型时报「模型不存在」，不如在接入阶段就挡掉。
        if not all(_has_model(models, core) for core in CORE_MODELS):
            continue
        qualified.append((index, models, item))

    if not qualified:
        raise CroliImportError(
            f"relay/search 没有返回合格资源（url 需为 {RELAY_ENDPOINT}，且同时包含核心模型 {list(CORE_MODELS)}）",
            code="NO_RESOURCE",
            detail={"resources": len(rows), "endpoint": RELAY_ENDPOINT},
        )

    # 规则三：多条合格资源里选「匹配模型数最多」的一条。
    # 比较键是 (模型数, -下标)：模型数相同时取下标小的那条，即原始顺序里靠前的。
    # 用 -下标而不是随机挑，是为了让同样的响应永远得到同样的结果 ——
    # 接入结果要能复现，否则同一个账号每次导入可能绑到不同资源上。
    _, models, item = max(qualified, key=lambda row: (len(row[1]), -row[0]))

    key = str(item.get("sk") or item.get("apiKey") or "").strip()
    if not key:
        raise CroliImportError(
            "合格资源里没有 sk（网关 Key）字段",
            code="NO_RESOURCE",
            detail={"endpoint": RELAY_ENDPOINT, "models": models},
        )

    # 日志只写脱敏后的 Key：完整 csk_ 一旦进日志，就等于把账号凭据留在了磁盘上。
    _log.info(
        "Croli relay 换 Key 成功 uid=%s endpoint=%s models=%d key=%s",
        uid or "-",
        RELAY_ENDPOINT,
        len(models),
        mask_key(key),
    )

    return {"key": key, "endpoint": RELAY_ENDPOINT, "matched_models": models, "uid": uid}


# ------------------------------------------------------------- 账号接入


def _resolve_auth_path(auth_file: str = "", *, env: Mapping[str, str] | None = None, platform: str = "", home: str = "") -> str:
    """确定要用哪个 auth.json，返回其绝对路径。

    显式给了 auth_file 就只认它，不做「找不到再退回默认路径」的兜底：
    显式指定代表调用方（面板/CLI）已经挑明了要哪个文件，
    悄悄换到默认路径上会拿到另一个账号的登录态，属于典型的静默错配。
    """
    explicit = str(auth_file or "").strip()
    if explicit:
        path = Path(explicit).expanduser()
        if not path.is_file():
            raise CroliImportError(
                f"指定的 auth.json 不存在：{path}",
                code="AUTH_FILE_MISSING",
                detail={"path": str(path)},
            )
        return str(path)

    candidates = default_auth_files(env=env, platform=platform, home=home)
    for candidate in candidates:
        path = Path(candidate)
        if path.is_file():
            return str(path)

    raise CroliImportError(
        "没有找到 Croli 客户端的 auth.json（可设置环境变量 CROLI_AUTH_FILE 指定）",
        code="AUTH_FILE_MISSING",
        detail={"candidates": candidates},
    )


def import_desktop_account(
    *,
    auth_file: str = "",
    transport: httpx.BaseTransport | None = None,
    env: Mapping[str, str] | None = None,
    platform: str = "",
    home: str = "",
) -> dict:
    """从本机 Croli 客户端登录态换出网关 Key，返回账号接入结果。

    返回 `{key, endpoint, uid, expires_at, models, source}`：
    - key / endpoint / uid / models 来自 relay/search 的命中资源；
    - expires_at 原样透传 auth.json 里的过期时间（unix 秒，可能为 None），
      不归一化是因为号池和面板要拿它做判断，改动口径会让老数据对不上；
    - source 是实际读取的 auth.json 路径，用于对账「这个号是哪台机器上登录的」。

    任何一步失败都抛 `CroliImportError`，错误码见各分支注释。
    """
    path = _resolve_auth_path(auth_file, env=env, platform=platform, home=home)
    document = read_auth_document(path)

    token = document.get("access_token")
    if not isinstance(token, str) or not token.strip():
        # 文件找到了但里面没有 token：文件本身是可用的，坏的是内容，
        # 用 BAD_TOKEN 而不是 AUTH_FILE_MISSING，避免把「文件路径错」和
        # 「登录态内容不可用」这两种排查方向混在一起。
        raise CroliImportError(
            "auth.json 里没有可用的 access_token",
            code="BAD_TOKEN",
            detail={"path": path, "reason": "missing_access_token"},
        )

    exchanged = exchange_relay_key(token, transport=transport)

    return {
        "key": exchanged["key"],
        "endpoint": exchanged["endpoint"],
        "uid": exchanged["uid"],
        "expires_at": document.get("expires_at"),
        "models": exchanged["matched_models"],
        "source": path,
    }
