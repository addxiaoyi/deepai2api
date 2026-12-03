"""把多个短信通道串成一条链：主力挂了自动换备用。

这是「单点」问题的解法：以前 `smshub.json` 只能填一个 provider，
那家挂了整条注册链就停。现在可以填一个有序列表，`acquire` 时按顺序试，
第一个成功的记住（sticky），下次先用它。

设计取舍：

* **只在 acquire 阶段换** —— 号码已经拿到就不用换平台了（验证码在那边）
* **sticky**：成功过的一家优先，避免每个号都在几家之间来回打
* **冷却**：连续失败 N 次的平台暂时跳过 `cooldown` 秒，别一直撞
* 换平台失败不抛，继续试下一个；全失败才抛，并把每家的原因带上
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable


class ChainError(RuntimeError):
    def __init__(self, message: str, *, attempts: list[dict[str, Any]] | None = None) -> None:
        super().__init__(message)
        self.attempts = attempts or []


@dataclass
class _Health:
    failures: int = 0
    cooldown_until: float = 0.0
    ok: int = 0
    last_error: str = ""


@dataclass
class ProviderChain:
    """按顺序试 providers；拿不到号就换下一家。"""

    providers: list[Any] = field(default_factory=list)
    failure_threshold: int = 2
    cooldown: float = 120.0
    now: Callable[[], float] = time.time
    _health: dict[int, _Health] = field(default_factory=dict)
    _sticky: int | None = None

    def __post_init__(self) -> None:
        for index in range(len(self.providers)):
            self._health.setdefault(index, _Health())

    # ---------------------------------------------------------------- 状态

    @property
    def names(self) -> list[str]:
        return [getattr(p, "name", f"provider-{i}") for i, p in enumerate(self.providers)]

    def snapshot(self) -> list[dict[str, Any]]:
        rows = []
        for index, provider in enumerate(self.providers):
            health = self._health[index]
            rows.append(
                {
                    "index": index,
                    "name": getattr(provider, "name", f"provider-{index}"),
                    "ok": health.ok,
                    "failures": health.failures,
                    "cooling": health.cooldown_until > self.now(),
                    "cooldownLeft": max(0, round(health.cooldown_until - self.now())),
                    "lastError": health.last_error,
                }
            )
        return rows

    # ---------------------------------------------------------------- 内部

    def _order(self) -> list[int]:
        """按「sticky 优先 → 未冷却 → 冷却中」排。"""
        indexes = list(range(len(self.providers)))
        now = self.now()

        def key(index: int) -> tuple[int, int]:
            health = self._health[index]
            cooling = 1 if health.cooldown_until > now else 0
            sticky = 0 if index == self._sticky else 1
            return (cooling, sticky)

        return sorted(indexes, key=key)

    def _mark_ok(self, index: int) -> None:
        health = self._health[index]
        health.ok += 1
        health.failures = 0
        health.cooldown_until = 0.0
        health.last_error = ""
        self._sticky = index

    def _mark_fail(self, index: int, error: str) -> None:
        health = self._health[index]
        health.failures += 1
        health.last_error = str(error)[:200]
        if health.failures >= self.failure_threshold:
            health.cooldown_until = self.now() + self.cooldown
        if self._sticky == index:
            self._sticky = None

    # ---------------------------------------------------------------- 接口

    def acquire(self, *, service: str = "apple", country: str = "") -> str:
        attempts: list[dict[str, Any]] = []
        for index in self._order():
            provider = self.providers[index]
            name = getattr(provider, "name", f"provider-{index}")
            try:
                handle = provider.acquire(service=service, country=country)
            except Exception as exc:  # noqa: BLE001 - 不同 provider 抛不同类型
                self._mark_fail(index, str(exc))
                attempts.append({"provider": name, "error": str(exc)[:160]})
                continue
            if not handle:
                self._mark_fail(index, "empty handle")
                attempts.append({"provider": name, "error": "empty handle"})
                continue
            self._mark_ok(index)
            # 记住这个 handle 属于哪家，后续 wait_code / release 要用
            self._owners[handle] = index
            return handle

        raise ChainError(
            "所有短信通道都拿不到号：" + "；".join(f"{row['provider']}={row['error']}" for row in attempts),
            attempts=attempts,
        )

    _owners: dict[str, int] = field(default_factory=dict)

    def _owner(self, handle: str) -> Any:
        index = self._owners.get(handle)
        if index is None:
            return None
        return self.providers[index]

    def wait_code(self, handle: str, *, timeout: float = 300.0, poll: float = 5.0) -> str:
        owner = self._owner(handle)
        if owner is None:
            raise ChainError(f"不认识的号码句柄：{handle}")
        return owner.wait_code(handle, timeout=timeout, poll=poll)

    def release(self, handle: str, *, ok: bool = True) -> None:
        owner = self._owner(handle)
        if owner is None:
            return
        try:
            owner.release(handle, ok=ok)
        except Exception:  # noqa: BLE001
            pass
        finally:
            self._owners.pop(handle, None)

    def close(self) -> None:
        for provider in self.providers:
            try:
                provider.close()
            except Exception:  # noqa: BLE001
                pass


def build_chain(
    entries: Iterable[dict[str, Any]],
    factory: Callable[[str, dict[str, Any]], Any],
    *,
    failure_threshold: int = 2,
    cooldown: float = 120.0,
) -> ProviderChain:
    """按配置造链。

    entries 形如 ``[{"provider": "1024sms", "api_key": "...", "base": ""}, ...]``；
    factory 负责把一条配置变成 provider 实例（各注册机自己实现，避免循环依赖）。
    """
    providers = []
    for entry in entries:
        name = str(entry.get("provider") or "").strip()
        if not name:
            continue
        providers.append(factory(name, entry))
    if not providers:
        raise ChainError("短信通道链是空的")
    return ProviderChain(providers=providers, failure_threshold=failure_threshold, cooldown=cooldown)
