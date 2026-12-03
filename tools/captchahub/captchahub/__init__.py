"""captchahub — 统一人机验证层（种类登记 + 多 provider + 缓存 + 分类）。

    from captchahub import Hub
    hub = Hub()
    out = hub.solve("turnstile", {"url": "https://x", "sitekey": "0x4AAA…"})
    out.ok, out.token, out.provider, out.status

默认 provider 顺序：**浏览器 → 本地 solver → 外部服务（2captcha 兼容）→ 手工**。
浏览器优先的理由：不花钱，且 token 与出口 IP 一致（绝大多数站点校验 IP）。
"""

from __future__ import annotations

__version__ = "0.1.0"

from .cache import Entry, TokenCache, cache_key  # noqa: F401
from .hub import Hub, default_providers, solve  # noqa: F401
from .kinds import (  # noqa: F401
    AWS_WAF,
    BLOCKED,
    FUNCAPTCHA,
    HCAPTCHA,
    IMAGE_GRID,
    INVALID_PARAMS,
    KINDS,
    NEED_MANUAL,
    OK,
    PERIMETERX,
    PROVIDER_FAILED,
    PROVIDER_UNAVAILABLE,
    RECAPTCHA_V2,
    TIMEOUT,
    TURNSTILE,
    KindSpec,
    SolveOutcome,
    describe,
    mask_token,
    spec,
    validate,
)
from .ohmy import OhMyCaptchaProvider  # noqa: F401
from .pigeonw import PigeonwProvider  # noqa: F401
from .providers import (  # noqa: F401
    BrowserProvider,
    ExternalProvider,
    LocalSolverProvider,
    ManualProvider,
    Provider,
    ProviderResult,
    PxProvider,
)

__all__ = [
    "__version__",
    "AWS_WAF",
    "BLOCKED",
    "CF_CLEARANCE",
    "BrowserProvider",
    "Entry",
    "ExternalProvider",
    "FUNCAPTCHA",
    "HCAPTCHA",
    "Hub",
    "IMAGE_GRID",
    "INVALID_PARAMS",
    "KINDS",
    "KindSpec",
    "LocalSolverProvider",
    "ManualProvider",
    "NEED_MANUAL",
    "OK",
    "OhMyCaptchaProvider",
    "PERIMETERX",
    "PigeonwProvider",
    "PROVIDER_FAILED",
    "PROVIDER_UNAVAILABLE",
    "Provider",
    "ProviderResult",
    "PxProvider",
    "RECAPTCHA_V2",
    "SolveOutcome",
    "TIMEOUT",
    "TURNSTILE",
    "TokenCache",
    "cache_key",
    "default_providers",
    "describe",
    "mask_token",
    "solve",
    "spec",
    "validate",
]
