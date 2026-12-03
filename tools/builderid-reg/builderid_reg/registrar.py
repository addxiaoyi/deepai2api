"""AWS Builder ID 注册机（aws-builder-id 的流程抽象）。

为什么把驱动做成注入的：
    上游用 Selenium，硬绑 Chrome。本项目里有的机器只有 Playwright、有的
    干脆只想跑「假驱动」验证流程顺序。把驱动收窄到 4 个方法，流程逻辑
    就能离线测，也不会被某个具体浏览器库绑死。

驱动的**最小接口**（生产实现自己包一层）：
    driver.goto(url)
    driver.fill(selector, value)
    driver.click(selector)
    driver.text(selector) -> str
"""

from __future__ import annotations

import secrets
import string
import time
from typing import Any

REGIONS = {
    "us": {"url": "https://builderid.aws.amazon.com/signup", "lang": "en-US", "tz": "America/New_York"},
    "de": {"url": "https://builderid.aws.amazon.com/signup", "lang": "de-DE", "tz": "Europe/Berlin"},
    "jp": {"url": "https://builderid.aws.amazon.com/signup", "lang": "ja-JP", "tz": "Asia/Tokyo"},
}

STEPS = ["open", "email", "code", "password", "profile", "done"]

# 选择器集中在一处：AWS 改版时只改这里
SELECTORS = {
    "email": 'input[name="email"]',
    "code": 'input[name="code"]',
    "password": 'input[name="password"]',
    "confirm": 'input[name="confirmPassword"]',
    "name": 'input[name="name"]',
    "submit": 'button[type="submit"]',
    "done": '[data-testid="signup-complete"]',
}


class BuilderIdError(RuntimeError):
    def __init__(self, message: str, *, step: str = "", code: str = "BUILDERID_ERROR") -> None:
        super().__init__(message)
        self.step = step
        self.code = code


def build_steps(region: str = "us") -> list[str]:
    if region not in REGIONS:
        raise BuilderIdError(f"不支持的地区：{region}（只允许 {', '.join(REGIONS)}）", step="open", code="BAD_REGION")
    return list(STEPS)


def generate_password(length: int = 16) -> str:
    if length < 12:
        raise ValueError("AWS 要求至少 12 位")
    alphabet = string.ascii_letters + string.digits + "!@#$%^&*"
    while True:
        rows = [
            secrets.choice(string.ascii_lowercase),
            secrets.choice(string.ascii_uppercase),
            secrets.choice(string.digits),
            secrets.choice("!@#$%^&*"),
        ] + [secrets.choice(alphabet) for _ in range(length - 4)]
        secrets.SystemRandom().shuffle(rows)
        value = "".join(rows)
        if sum(c.isdigit() for c in value) >= 2 and sum(c.isalpha() for c in value) >= 8:
            return value


class BuilderIdRegistrar:
    def __init__(self, driver, *, mail, region: str = "us", password_factory=None, timeout: float = 300.0, sleep=None) -> None:
        if region not in REGIONS:
            raise BuilderIdError(f"不支持的地区：{region}", step="open", code="BAD_REGION")
        self.driver = driver
        self.mail = mail
        self.region = region
        self.password_factory = password_factory or generate_password
        self.timeout = float(timeout)
        self._sleep = sleep or time.sleep

    def _step(self, name: str, fn):
        try:
            return fn()
        except BuilderIdError:
            raise
        except Exception as exc:  # noqa: BLE001 - 驱动的异常类型由调用方决定
            raise BuilderIdError(f"{name} 失败：{exc}", step=name) from exc

    def register(self, *, email: str = "", name: str = "") -> dict:
        email = str(email or "").strip()
        if not email:
            raise BuilderIdError("email 不能为空", step="email", code="BAD_EMAIL")

        cfg = REGIONS[self.region]
        password = self.password_factory()
        steps: list[str] = []

        self._step("open", lambda: self.driver.goto(cfg["url"]))
        steps.append("open")

        self._step("email", lambda: (self.driver.fill(SELECTORS["email"], email), self.driver.click(SELECTORS["submit"])))
        steps.append("email")

        def wait_code() -> str:
            deadline = time.time() + self.timeout
            last = ""
            while time.time() < deadline:
                try:
                    code = self.mail.wait_code(email, timeout=min(30.0, self.timeout))
                except Exception as exc:  # noqa: BLE001
                    last = str(exc)[:120]
                    code = ""
                if code:
                    return code
                self._sleep(2.0)
            raise BuilderIdError(f"验证码超时（{last or '无邮件'}）", step="code", code="CODE_TIMEOUT")

        code = self._step("code", wait_code)
        self._step("code", lambda: (self.driver.fill(SELECTORS["code"], code), self.driver.click(SELECTORS["submit"])))
        steps.append("code")

        self._step(
            "password",
            lambda: (
                self.driver.fill(SELECTORS["password"], password),
                self.driver.fill(SELECTORS["confirm"], password),
                self.driver.click(SELECTORS["submit"]),
            ),
        )
        steps.append("password")

        display_name = name or email.split("@")[0]
        self._step(
            "profile",
            lambda: (self.driver.fill(SELECTORS["name"], display_name), self.driver.click(SELECTORS["submit"])),
        )
        steps.append("profile")

        # 完成标志：有的版本不渲染 done 节点，超时不算失败，只是没有确认信号
        try:
            self.driver.text(SELECTORS["done"])
        except Exception:  # noqa: BLE001
            pass

        steps.append("done")
        return {
            "ok": True,
            "email": email,
            "password": password,
            "region": self.region,
            "name": display_name,
            "steps": steps,
        }
