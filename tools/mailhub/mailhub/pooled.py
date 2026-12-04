"""带租约的邮箱 provider：先从 MailPool 领一个号，再交给真正的 provider 收发。

为什么需要这一层：
    注册机一次跑几十个号，如果每次都用同一个邮箱，平台立刻判定撞号。
    邮箱池（MailPool）解决「谁在用哪个号」，这一层解决「领到的号怎么变成一个
    MailProvider」—— 两者职责分开，池可以单独测，provider 也可以单独测。

生命周期：
    acquire()  → pool.acquire(owner) → 拿到地址 → 造内层 provider
    wait_code() → 成功则 release(ok=True)（标记 used），失败则 release(ok=False)（计数+1）
    析构 / close() → 如果还持有租约，按失败释放，避免号被永久占着
"""

from __future__ import annotations

import os
from typing import Any, Callable, Iterable

from .providers import Mailbox, MailProvider
from .pool import MailPool, MailPoolError


class PooledMailError(RuntimeError):
    def __init__(self, message: str, *, code: str = "POOLED_MAIL_ERROR") -> None:
        super().__init__(message)
        self.code = code


class PooledProvider(MailProvider):
    """把 MailPool 和任意 MailProvider 组合起来。

    `inner_factory(address) -> MailProvider` 由调用方给：不同 provider 需要的
    host/密码/token 都不一样，这一层不该知道细节。
    """

    name = "pool"

    def __init__(
        self,
        pool: MailPool,
        inner_factory: Callable[[str], MailProvider],
        *,
        owner: str = "",
        release_on_close: bool = True,
    ) -> None:
        self.pool = pool
        self.inner_factory = inner_factory
        self.owner = owner or f"pid-{os.getpid()}"
        self.release_on_close = release_on_close
        self._account = None
        self._inner: MailProvider | None = None

    # ---------------------------------------------------------------- 内部

    def _ensure(self) -> MailProvider:
        if self._inner is not None:
            return self._inner
        account = self.pool.acquire(self.owner)
        if account is None:
            raise PooledMailError("邮箱池里没有可用账号（都租出去了或被禁用）", code="POOL_EMPTY")
        self._account = account
        self._inner = self.inner_factory(account.address)
        return self._inner

    def _release(self, ok: bool) -> None:
        if self._account is None:
            return
        try:
            self.pool.release(self._account.id, ok=ok)
        except MailPoolError:
            # 释放失败不该把调用方的异常盖掉
            pass
        finally:
            self._account = None
            self._inner = None

    # ---------------------------------------------------------------- 接口

    def acquire(self, prefix: str = "") -> Mailbox:
        inner = self._ensure()
        mailbox = inner.acquire(prefix)
        # 池里的地址是权威的：provider 自己的 address 可能是配置里的占位
        return Mailbox(
            address=self._account.address,
            provider=inner.name,
            password="",
            token=getattr(mailbox, "token", "") if mailbox else "",
            extra={"lease": self._account.id},
        )

    def wait_code(
        self,
        mailbox: Mailbox | str,
        *,
        kind: str = "generic",
        keywords: Iterable[str] = (),
        timeout: float = 300.0,
        poll: float = 5.0,
        after: float = 0.0,
    ) -> str:
        inner = self._ensure()
        try:
            code = inner.wait_code(mailbox, kind=kind, keywords=keywords, timeout=timeout, poll=poll, after=after)
        except Exception:
            self._release(ok=False)
            raise
        self._release(ok=True)
        return code

    def wait_link(
        self,
        mailbox: Mailbox | str,
        *,
        keywords: Iterable[str] = (),
        timeout: float = 300.0,
        poll: float = 5.0,
        after: float = 0.0,
    ) -> str:
        inner = self._ensure()
        try:
            link = inner.wait_link(mailbox, keywords=keywords, timeout=timeout, poll=poll, after=after)
        except Exception:
            self._release(ok=False)
            raise
        self._release(ok=True)
        return link

    def requeue(self) -> None:
        """把租约中立地还回去（不算失败）。"""
        if self._account is None:
            return
        try:
            self.pool.requeue(self._account.id)
        except MailPoolError:
            pass
        finally:
            self._account = None
            self._inner = None

    def close(self) -> None:
        # 先把内层对象抓住：_release() 会把 _inner 置空，后面就关不到了
        inner = self._inner
        # 还攥着租约就按失败释放：宁可让它回池重试，也不要把号锁死
        if self.release_on_close:
            self._release(ok=False)
        if inner is not None and hasattr(inner, "close"):
            try:
                inner.close()
            except Exception:
                pass

    @property
    def leased_address(self) -> str:
        return self._account.address if self._account else ""
