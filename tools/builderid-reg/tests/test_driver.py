"""Builder ID 驱动：接口、生命周期、异常收敛。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from builderid_reg.driver import (
    BaseDriver,
    DriverError,
    PlaywrightDriver,
    StaticDriver,
    build_driver,
)


class FakePage:
    """假 Playwright Page：只记录调用，可指定某次抛错。"""

    def __init__(self, fail_on: str = "") -> None:
        self.calls: list[tuple[str, tuple]] = []
        self.fail_on = fail_on

    def _should_fail(self, action: str, selector: str = "") -> bool:
        # goto 的 fail_on 匹配动作名；fill/click/text 匹配选择器名
        target = action if not selector else selector
        return bool(self.fail_on) and self.fail_on in target

    def goto(self, url: str, **kwargs):
        self.calls.append(("goto", (url,)))
        if self._should_fail("goto"):
            raise RuntimeError("nav failed")

    def fill(self, selector: str, value: str):
        self.calls.append(("fill", (selector, value)))
        if self._should_fail("fill", selector):
            raise RuntimeError("fill failed")

    def click(self, selector: str, **kwargs):
        self.calls.append(("click", (selector,)))
        if self._should_fail("click", selector):
            raise RuntimeError("click failed")

    def locator(self, selector: str):
        return FakeLocator(self, selector)

    def set_default_timeout(self, ms: int) -> None:
        self.calls.append(("set_default_timeout", (ms,)))


class FakeLocator:
    def __init__(self, page: FakePage, selector: str) -> None:
        self.page = page
        self.selector = selector

    @property
    def first(self):
        return self

    def inner_text(self) -> str:
        self.page.calls.append(("text", (self.selector,)))
        if self.page._should_fail("text", self.selector):
            raise RuntimeError("no node")
        return "done"


def make_driver(page: FakePage) -> PlaywrightDriver:
    driver = PlaywrightDriver(region="us")
    driver._page = page
    return driver


def test_static_driver_records_calls():
    driver = StaticDriver()
    driver.goto("https://x")
    driver.fill("input", "v")
    driver.click("button")
    driver.text("div")
    assert [row[0] for row in driver.calls] == ["goto", "fill", "click", "text"]


def test_static_driver_implements_base():
    assert isinstance(StaticDriver(), BaseDriver)


def test_build_driver_by_name():
    assert isinstance(build_driver("static"), StaticDriver)
    assert isinstance(build_driver("playwright", region="us"), PlaywrightDriver)


def test_build_driver_unknown_name():
    with pytest.raises(DriverError) as info:
        build_driver("webkit-selenium")
    assert info.value.code == "BAD_DRIVER"


def test_playwright_bad_region_rejected_at_construction():
    with pytest.raises(DriverError) as info:
        PlaywrightDriver(region="cn")
    assert info.value.code == "BAD_REGION"


def test_playwright_goto_failure_wraps_as_driver_error():
    driver = make_driver(FakePage(fail_on="goto"))
    with pytest.raises(DriverError) as info:
        driver.goto("https://x")
    assert info.value.action == "open"


def test_playwright_fill_failure_wraps_as_driver_error():
    driver = make_driver(FakePage(fail_on="name=email"))
    with pytest.raises(DriverError) as info:
        driver.fill("input[name=email]", "a@b.c")
    assert info.value.action == "fill"
    assert info.value.code == "FILL_FAILED"


def test_playwright_click_failure_wraps_as_driver_error():
    driver = make_driver(FakePage(fail_on="type=submit"))
    with pytest.raises(DriverError) as info:
        driver.click("button[type=submit]")
    assert info.value.code == "CLICK_FAILED"


def test_playwright_text_missing_node_returns_empty():
    # 完成标志不一定渲染，缺节点不该炸
    driver = make_driver(FakePage(fail_on="signup-complete"))
    assert driver.text("[data-testid=signup-complete]") == ""


def test_playwright_text_success_returns_value():
    driver = make_driver(FakePage())
    assert driver.text("[data-testid=signup-complete]") == "done"


def test_playwright_requires_start():
    driver = PlaywrightDriver(region="us")
    with pytest.raises(DriverError) as info:
        driver.goto("https://x")
    assert info.value.code == "NOT_STARTED"


def test_playwright_closed_without_errors():
    driver = PlaywrightDriver(region="us")
    driver.close()
    driver.close()  # 幂等


def test_playwright_region_settings():
    driver = PlaywrightDriver(region="jp")
    assert driver.region_cfg["lang"] == "ja-JP"
    assert driver.region_cfg["tz"] == "Asia/Tokyo"
    assert "Chrome/142" in driver.user_agent


def test_playwright_context_kwargs_cover_region_and_proxy():
    captured = {}

    def fake_connect(ua, cfg, **kwargs):
        captured.update(kwargs)
        return FakePage()

    driver = PlaywrightDriver(region="de", proxy="http://127.0.0.1:8080")
    driver.connect_page = fake_connect
    with driver:
        assert driver._page is not None
    assert captured["locale"] == "de-DE"
    assert captured["proxy"] == {"server": "http://127.0.0.1:8080"}


def test_full_registration_through_playwright_driver():
    """用假 page 跑完整流程：驱动异常要被 registrar 翻译成 step。"""
    from builderid_reg.registrar import BuilderIdRegistrar, BuilderIdError

    page = FakePage()
    driver = make_driver(page)

    class FakeMail:
        def wait_code(self, address, timeout=300.0):
            return "123456"

    result = BuilderIdRegistrar(driver, mail=FakeMail(), region="us").register(email="a@x.com")
    assert result["ok"] is True
    actions = [row[0] for row in page.calls]
    assert actions[0] == "goto"
    assert "fill" in actions and "click" in actions


def test_registrar_reports_step_when_driver_fails():
    from builderid_reg.registrar import BuilderIdRegistrar, BuilderIdError

    driver = make_driver(FakePage(fail_on="name=\"email\""))

    class FakeMail:
        def wait_code(self, address, timeout=300.0):
            return "123456"

    with pytest.raises(BuilderIdError) as info:
        BuilderIdRegistrar(driver, mail=FakeMail()).register(email="a@x.com")
    assert info.value.step == "email"
