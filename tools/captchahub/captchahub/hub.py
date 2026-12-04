"""调度层：参数校验 → 缓存 → 依次尝试 provider → 分类结果 → 回写缓存。"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Iterable

from .cache import TokenCache
from .kinds import (
    BLOCKED,
    FATAL,
    INVALID_PARAMS,
    NEED_MANUAL,
    OK,
    PROVIDER_FAILED,
    PROVIDER_UNAVAILABLE,
    RETRYABLE,
    TIMEOUT,
    SolveOutcome,
    spec,
    validate,
)
from .ohmy import OhMyCaptchaProvider
from .pigeonw import PigeonwProvider
from .nexmcp import NexMcpProvider
from .providers import (
    BrowserProvider,
    ExternalProvider,
    LocalSolverProvider,
    ManualProvider,
    Provider,
    ProviderResult,
    PxProvider,
)

__all__ = ["Hub", "default_providers", "solve"]


def default_providers(*, log=None, browser_headless: bool = True) -> list[Provider]:
    """默认顺序：浏览器 → 本地 OhMyCaptcha → 本地 solver → 外部服务 → 手工。

    浏览器排第一：不花钱，且 token 与出口 IP 一致（绝大多数站点校验 IP）。
    OhMyCaptcha 排第二：本机自建、也不花钱，且能处理浏览器过不去的点图题。
    """
    return [
        BrowserProvider(headless=browser_headless, log=log),
        OhMyCaptchaProvider(),
        # 备用：本地过不去（整页 cf_clearance / 本地没起）才轮到，按成功计费
        PigeonwProvider(),
        LocalSolverProvider(),
        NexMcpProvider(),   # 腾讯防水墙：只有它支持，走 MCP
        ExternalProvider(),
        PxProvider(),
        ManualProvider(),
    ]


@dataclass(slots=True)
class Hub:
    providers: list[Provider] = field(default_factory=list)
    cache: TokenCache | None = None
    timeout: float = 120.0
    log: Any = None

    def __post_init__(self) -> None:
        if not self.providers:
            self.providers = default_providers(log=self.log)
        if self.cache is None:
            self.cache = TokenCache()

    # ---------------------------------------------------------------- 查询

    def status(self) -> dict[str, Any]:
        rows = []
        for provider in self.providers:
            row = {"name": provider.name, "kinds": list(provider.kinds) if provider.kinds else "all"}
            if isinstance(provider, PigeonwProvider):
                row["configured"] = bool(provider.key)
                row["base"] = provider.base
            elif isinstance(provider, ExternalProvider):
                row["configured"] = bool(provider.client_key)
                row["base"] = provider.base
            elif isinstance(provider, LocalSolverProvider):
                row["base"] = provider.base
            elif isinstance(provider, ManualProvider):
                row["hasToken"] = bool(provider.token)
            elif isinstance(provider, BrowserProvider):
                row["engine"] = provider.engine
                row["headless"] = provider.headless
            rows.append(row)
        return {"providers": rows, "cache": self.cache.stats() if self.cache else None}

    # ---------------------------------------------------------------- 求解

    def solve(
        self,
        kind: str,
        params: dict[str, Any],
        *,
        timeout: float | None = None,
        use_cache: bool = True,
        providers: Iterable[Provider] | None = None,
        cache_ttl: float = 0.0,
    ) -> SolveOutcome:
        started = time.time()
        ok, error = validate(kind, params)
        if not ok:
            return SolveOutcome(ok=False, kind=kind, status=INVALID_PARAMS, detail=error, seconds=time.time() - started)

        limit = float(timeout or self.timeout)

        if use_cache and self.cache is not None:
            hit = self.cache.get(kind, params)
            if hit is not None:
                return SolveOutcome(
                    ok=True,
                    kind=kind,
                    token=hit.token,
                    provider=f"cache:{hit.provider}" if hit.provider else "cache",
                    status=OK,
                    seconds=time.time() - started,
                )

        attempts: list[dict[str, Any]] = []
        chosen = list(providers) if providers is not None else self.providers
        for provider in chosen:
            if not provider.supports(kind):
                continue
            try:
                result: ProviderResult = provider.solve(kind, spec(kind), params, timeout=limit)
            except Exception as exc:  # noqa: BLE001
                result = ProviderResult(status=PROVIDER_FAILED, detail=str(exc)[:160])
            attempts.append(
                {
                    "provider": provider.name,
                    "status": result.status,
                    "error": None if result.ok else str(result.detail)[:200],
                    "seconds": round(result.seconds, 1),
                }
            )
            if result.ok:
                # 结构化结果（点图题答案）是一次性的，缓存了也没用
                if use_cache and self.cache is not None and result.token:
                    self.cache.put(kind, params, result.token, ttl=cache_ttl, provider=provider.name)
                return SolveOutcome(
                    ok=True,
                    kind=kind,
                    token=result.token,
                    provider=provider.name,
                    status=OK,
                    seconds=time.time() - started,
                    attempts=attempts,
                    detail=result.detail,
                )
            # 明确"需要人工"或"被封"就不再往下试（换 provider 也没用）
            if result.status in FATAL or result.status == NEED_MANUAL:
                return SolveOutcome(
                    ok=False,
                    kind=kind,
                    provider=provider.name,
                    status=result.status,
                    seconds=time.time() - started,
                    attempts=attempts,
                    detail=result.detail,
                )

        status = TIMEOUT if any(a["status"] == TIMEOUT for a in attempts) else PROVIDER_FAILED
        if not attempts:
            status = PROVIDER_UNAVAILABLE
        # 全是"不可用"也算不可用
        if attempts and all(a["status"] == PROVIDER_UNAVAILABLE for a in attempts):
            status = PROVIDER_UNAVAILABLE
        return SolveOutcome(
            ok=False,
            kind=kind,
            status=status,
            seconds=time.time() - started,
            attempts=attempts,
            detail="所有 provider 都没拿到 token",
        )


def solve(kind: str, params: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    """便捷函数：一次性构造 Hub 并返回 dict（给 CLI/worker 直接用）。"""
    hub = Hub()
    outcome = hub.solve(kind, params, **kwargs)
    payload = outcome.as_dict()
    payload["token"] = outcome.token
    return payload
