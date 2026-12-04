"""真浏览器验证：PlaywrightDriver 能不能真的驱动一个页面。

这条测试是**本地闭环**：起一个本地 HTTP 服务提供假注册页，
用真 Chromium 走完 goto → fill → click → text。

它证明的是「驱动这一层是通的」；**不证明** AWS 真实页面能过
（那需要真网络 + 真账号，属于人工验证）。两者别混为一谈。
"""

from __future__ import annotations

import functools
import http.server
import socket
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from builderid_reg.driver import DriverError, PlaywrightDriver
from builderid_reg.registrar import BuilderIdError, BuilderIdRegistrar, REGIONS

HERE = Path(__file__).resolve().parent


def _browsers_available() -> bool:
    try:
        from playwright.sync_api import sync_playwright
    except Exception:  # noqa: BLE001
        return False
    try:
        pw = sync_playwright().start()
        try:
            Path(pw.chromium.executable_path).exists()
        finally:
            pw.stop()
    except Exception:  # noqa: BLE001
        return False
    return True


pytestmark = pytest.mark.skipif(not _browsers_available(), reason="没装 playwright 浏览器")


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):  # noqa: D401 - 静默，避免污染测试输出
        return


@pytest.fixture()
def local_site():
    """在本机随机端口提供 tests/ 目录（含 local_signup.html）。"""
    handler = functools.partial(_Quiet, directory=str(HERE))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        yield f"http://127.0.0.1:{port}/local_signup.html"
    finally:
        server.shutdown()
        server.server_close()


class FakeMail:
    def wait_code(self, address: str, timeout: float = 300.0) -> str:
        return "424242"


def test_driver_opens_real_browser_and_fills_form(local_site):
    """最小验证：驱动四个方法在真浏览器上都工作。"""
    with PlaywrightDriver(region="us", headless=True) as driver:
        driver.goto(local_site)
        driver.fill('input[name="email"]', "a@b.com")
        driver.fill('input[name="code"]', "123456")
        driver.click('button[type="submit"]')
        assert driver.text('[data-testid="signup-complete"]') == "done"


def test_registrar_runs_full_flow_in_real_browser(local_site):
    """注册流程跑通：流程逻辑 + 真浏览器 + 假邮箱。"""
    with PlaywrightDriver(region="de", headless=True) as driver:
        registrar = BuilderIdRegistrar(driver, mail=FakeMail(), region="de")
        # 真实站点会根据地区跳转；这里用本地页面替换 goto 的目标
        original_goto = driver.goto
        driver.goto = lambda url: original_goto(local_site)  # noqa: ARG005
        result = registrar.register(email="alice@example.com")
    assert result["ok"] is True
    assert result["region"] == "de"
    assert result["steps"][-1] == "done"


def test_missing_selector_raises_driver_error(local_site):
    """页面上没有这个节点时，fill 要抛 DriverError 而不是静默。"""
    with PlaywrightDriver(region="us", headless=True) as driver:
        driver.goto(local_site)
        with pytest.raises(DriverError) as info:
            driver.fill('input[name="nope"]', "x")
    assert info.value.action == "fill"


def test_registrar_translates_driver_error_to_step(local_site):
    """驱动错误必须被翻译成带 step 的 BuilderIdError。"""
    with PlaywrightDriver(region="us", headless=True) as driver:
        driver.goto(local_site)
        with pytest.raises(BuilderIdError) as info:
            BuilderIdRegistrar(driver, mail=FakeMail(), region="us").register(email="")
    assert info.value.code == "BAD_EMAIL"


def test_region_settings_reach_the_browser(local_site):
    """地区语言/时区真的传给了浏览器上下文（用 JS 读回来验证）。"""
    with PlaywrightDriver(region="jp", headless=True) as driver:
        driver._require_page().goto(local_site)
        tz = driver._require_page().evaluate("Intl.DateTimeFormat().resolvedOptions().timeZone")
        lang = driver._require_page().evaluate("navigator.language")
    assert tz == REGIONS["jp"]["tz"]
    assert lang.startswith("ja")