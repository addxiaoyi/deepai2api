"""浏览器驱动：把 BuilderIdRegistrar 需要的最小接口接到 Playwright。

为什么要有这一层：
    registrar.py 只认 `goto / fill / click / text` 四个方法 —— 这是刻意的。
    选哪个浏览器、走什么反检测策略、代理怎么给，都是**环境**的事，
    不应该污染**流程**逻辑。驱动就是这两个世界的边界。

为什么用 Playwright 而不是上游的 Selenium：
    上游用 Selenium + Chrome，能跑；但 Playwright 原生支持浏览器侧代理
    注入、UA 覆盖、时区/语言/视口模拟，正好对应 AWS 的**多地区环境**需求。
    要换回 Selenium，只要新写一个驱动类，registrar 一行都不用改。
"""

from __future__ import annotations

import abc
from typing import Any, Callable

from .registrar import REGIONS


class DriverError(RuntimeError):
    def __init__(self, message: str, *, action: str = "", code: str = "DRIVER_ERROR") -> None:
        super().__init__(message)
        self.action = action
        self.code = code


class BaseDriver(abc.ABC):
    """最小接口。实现必须保证四个方法都不抛实现细节异常，统一抛 DriverError。"""

    @abc.abstractmethod
    def goto(self, url: str) -> None: ...

    @abc.abstractmethod
    def fill(self, selector: str, value: str) -> None: ...

    @abc.abstractmethod
    def click(self, selector: str) -> None: ...

    @abc.abstractmethod
    def text(self, selector: str) -> str: ...

    def close(self) -> None:  # 默认什么都不做
        return None


class StaticDriver(BaseDriver):
    """纯内存驱动：不碰浏览器，用来验证流程顺序。单测和试跑都用它。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    def goto(self, url: str) -> None:
        self.calls.append(("goto", url, ""))

    def fill(self, selector: str, value: str) -> None:
        self.calls.append(("fill", selector, value))

    def click(self, selector: str) -> None:
        self.calls.append(("click", selector, ""))

    def text(self, selector: str) -> str:
        self.calls.append(("text", selector, ""))
        return ""


class PlaywrightDriver(BaseDriver):
    """真实驱动。

    `connect_page` 可以注入（返回一个 Playwright Page），测试时不用真开浏览器。
    """

    def __init__(
        self,
        *,
        browser: str = "chromium",
        headless: bool = True,
        region: str = "us",
        proxy: str = "",
        user_agent: str = "",
        viewport: tuple[int, int] = (1440, 900),
        slow_mo: float = 0.0,
        connect_page: Callable[..., Any] | None = None,
    ) -> None:
        if region not in REGIONS:
            raise DriverError(f"不支持的地区：{region}", action="open", code="BAD_REGION")

        self.region = region
        self.region_cfg = REGIONS[region]
        self.browser = browser
        self.headless = headless
        self.proxy = proxy
        self.user_agent = user_agent or _default_ua(region)
        self.viewport = viewport
        self.slow_mo = slow_mo
        self.connect_page = connect_page

        self._page: Any = None
        self._context: Any = None
        self._pw: Any = None
        self._launcher: Any = None

    def _default_ua(self) -> str:
        return _default_ua(self.region)

    # ---------------------------------------------------------------- 生命周期

    def __enter__(self) -> "PlaywrightDriver":
        if self._page is not None:
            return self

        context_kwargs: dict[str, Any] = {
            "viewport": {"width": self.viewport[0], "height": self.viewport[1]},
            "locale": self.region_cfg["lang"],
            "timezone_id": self.region_cfg["tz"],
        }
        if self.proxy:
            context_kwargs["proxy"] = {"server": self.proxy}

        if self.connect_page is not None:
            # 注入路径也要拿到完整上下文参数，否则测试没法验证地区/代理是否真的传进去
            self._page = self.connect_page(self.user_agent, self.region_cfg, **context_kwargs)
            return self

        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise DriverError("没装 playwright，先跑 `pip install playwright && playwright install chromium`", code="NO_PLAYWRIGHT") from exc

        self._pw = sync_playwright().start()
        try:
            # headless 有两种实现：新的 "chromium" 通道（用完整 Chromium）
            # 和老的 headless shell。很多机器只装了前者，只装后者时反过来。
            # 先试 chromium 通道，失败再退回默认 —— 否则一处缺失就整条线不可用。
            launched = None
            errors = []
            candidates = [{"channel": "chromium"}] if self.headless else [{}]
            candidates.append({})
            for extra in candidates:
                try:
                    launched = getattr(self._pw, self.browser).launch(
                        headless=self.headless,
                        args=["--disable-blink-features=AutomationControlled"],
                        **extra,
                    )
                    break
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{extra or 'default'}: {exc}")
            if launched is None:
                raise DriverError(
                    "启动浏览器失败：" + "；".join(errors)[:400],
                    action="open",
                    code="LAUNCH_FAILED",
                )
            self._launcher = launched
            self._context = self._launcher.new_context(
                user_agent=self.user_agent,
                **context_kwargs,
            )
            self._page = self._context.new_page()
        except DriverError:
            raise
        except Exception as exc:  # noqa: BLE001 - Playwright 的异常类型太多，统一成 DriverError
            raise DriverError(f"启动浏览器失败：{exc}", action="open", code="LAUNCH_FAILED") from exc

        if self.slow_mo:
            self._page.set_default_timeout(15_000)
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()

    def close(self) -> None:
        for obj, attr in ((self._context, "close"), (self._launcher, "close"), (self._pw, "stop")):
            if obj is None:
                continue
            try:
                getattr(obj, attr)()
            except Exception:  # noqa: BLE001 - 关闭失败不该掩盖主流程的异常
                pass
        self._page = None
        self._context = None
        self._launcher = None
        self._pw = None

    # ---------------------------------------------------------------- 接口

    def _require_page(self) -> Any:
        if self._page is None:
            raise DriverError("驱动没启动（先 with 或调用 __enter__）", action="open", code="NOT_STARTED")
        return self._page

    def goto(self, url: str) -> None:
        try:
            self._require_page().goto(url, wait_until="domcontentloaded")
        except Exception as exc:  # noqa: BLE001
            # DriverError 已经带了业务 code（比如 NOT_STARTED），不要被外层覆盖掉
            code = exc.code if isinstance(exc, DriverError) else "OPEN_FAILED"
            raise DriverError(f"打开页面失败：{exc}", action="open", code=code) from exc

    def fill(self, selector: str, value: str) -> None:
        page = self._require_page()
        try:
            page.fill(selector, value)
        except Exception as exc:  # noqa: BLE001
            # 内层 DriverError（比如 NOT_STARTED）的 code 优先，别被覆盖
            inner = exc.code if isinstance(exc, DriverError) else "FILL_FAILED"
            raise DriverError(f"填 {selector} 失败：{exc}", action="fill", code=inner) from exc

    def click(self, selector: str) -> None:
        page = self._require_page()
        try:
            page.click(selector, timeout=15_000)
        except Exception as exc:  # noqa: BLE001
            # 内层 DriverError（比如 NOT_STARTED）的 code 优先，别被覆盖
            inner = exc.code if isinstance(exc, DriverError) else "CLICK_FAILED"
            raise DriverError(f"点 {selector} 失败：{exc}", action="click", code=inner) from exc

    def text(self, selector: str) -> str:
        page = self._require_page()
        try:
            return page.locator(selector).first.inner_text()
        except Exception:  # noqa: BLE001 - 没有这个节点是常态（完成标志不一定渲染）
            return ""


UA_TEMPLATE = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36"
)


def _default_ua(region: str = "us") -> str:
    """按地区给一个桌面 UA。AWS 会按 UA/语言/时区判断地区，统一用 Windows UA 最容易过。"""
    return UA_TEMPLATE


def build_driver(kind: str = "static", **kwargs: Any) -> BaseDriver:
    """按名字造驱动。`static` 不需要浏览器，适合离线试跑。"""
    kind = (kind or "static").strip().lower()
    if kind in ("static", "fake", "dry"):
        return StaticDriver()
    if kind in ("playwright", "pw", "real"):
        return PlaywrightDriver(**kwargs)
    raise DriverError(f"未知驱动类型：{kind}", action="open", code="BAD_DRIVER")
