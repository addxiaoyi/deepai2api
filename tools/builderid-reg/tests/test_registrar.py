"""AWS Builder ID 注册流程：假驱动 + 假邮箱。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from builderid_reg.registrar import (
    BuilderIdError,
    BuilderIdRegistrar,
    build_steps,
    generate_password,
)


class FakeDriver:
    def __init__(self, *, fail_on: str = "") -> None:
        self.calls: list[tuple[str, str, str]] = []
        self.fail_on = fail_on
        self.visited: list[str] = []

    def goto(self, url: str) -> None:
        if self.fail_on == "open":
            raise RuntimeError("nav failed")
        self.visited.append(url)

    def fill(self, selector: str, value: str) -> None:
        step = "password" if "password" in selector.lower() else selector
        if self.fail_on and self.fail_on in selector:
            raise RuntimeError(f"fill {selector} failed")
        self.calls.append(("fill", selector, value))

    def click(self, selector: str) -> None:
        self.calls.append(("click", selector, ""))

    def text(self, selector: str) -> str:
        return "done"


class FakeMail:
    def __init__(self, *, code: str = "654321", fail: bool = False) -> None:
        self.code = code
        self.fail = fail
        self.calls = 0

    def wait_code(self, address: str, timeout: float = 300.0) -> str:
        self.calls += 1
        if self.fail:
            raise RuntimeError("no mail")
        return self.code


def test_full_flow_succeeds():
    driver = FakeDriver()
    reg = BuilderIdRegistrar(driver, mail=FakeMail(), region="us")
    result = reg.register(email="a@b.com")
    assert result["ok"] is True
    assert result["email"] == "a@b.com"
    assert result["steps"] == ["open", "email", "code", "password", "profile", "done"]
    assert result["password"]


def test_goto_uses_region_url():
    driver = FakeDriver()
    BuilderIdRegistrar(driver, mail=FakeMail(), region="jp").register(email="a@b.com")
    assert driver.visited and driver.visited[0].startswith("https://builderid.aws.amazon.com")


def test_bad_region_rejected_at_construction():
    with pytest.raises(BuilderIdError) as info:
        BuilderIdRegistrar(FakeDriver(), mail=FakeMail(), region="cn")
    assert info.value.code == "BAD_REGION"


def test_build_steps_bad_region():
    with pytest.raises(BuilderIdError):
        build_steps("mars")


def test_build_steps_order():
    assert build_steps("us") == ["open", "email", "code", "password", "profile", "done"]


def test_empty_email_rejected():
    reg = BuilderIdRegistrar(FakeDriver(), mail=FakeMail())
    with pytest.raises(BuilderIdError) as info:
        reg.register(email="")
    assert info.value.code == "BAD_EMAIL"


def test_code_timeout_has_step_code():
    reg = BuilderIdRegistrar(FakeDriver(), mail=FakeMail(fail=True), timeout=0.2, sleep=lambda _: None)
    with pytest.raises(BuilderIdError) as info:
        reg.register(email="a@b.com")
    assert info.value.step == "code"
    assert info.value.code == "CODE_TIMEOUT"


def test_driver_failure_reports_step_name():
    driver = FakeDriver(fail_on="email")
    reg = BuilderIdRegistrar(driver, mail=FakeMail())
    with pytest.raises(BuilderIdError) as info:
        reg.register(email="a@b.com")
    assert info.value.step == "email"


def test_password_is_strong():
    for _ in range(5):
        value = generate_password()
        assert len(value) == 16
        assert any(c.islower() for c in value)
        assert any(c.isupper() for c in value)
        assert sum(c.isdigit() for c in value) >= 2


def test_password_rejects_short():
    with pytest.raises(ValueError):
        generate_password(8)


def test_profile_uses_email_prefix_as_name():
    driver = FakeDriver()
    result = BuilderIdRegistrar(driver, mail=FakeMail()).register(email="alice@b.com")
    assert result["name"] == "alice"
