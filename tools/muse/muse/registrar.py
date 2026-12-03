"""Muse 注册机（muse2api `app/signup/` 的简化移植）。

流程：open → email → code → age → password → done

和别的线不一样的地方是 **age**：Muse 要求填出生年份做年龄验证，
缺这一步会卡在「注册成功但不能用」。所以它单独是一步。
"""

from __future__ import annotations

import secrets
import string
from typing import Any

from .pool import MusePool


class MuseSignupError(RuntimeError):
    def __init__(self, message: str, *, step: str = "", code: str = "MUSE_SIGNUP_ERROR") -> None:
        super().__init__(message)
        self.step = step
        self.code = code


STEPS = ["open", "email", "code", "age", "password", "done"]


def build_steps() -> list[str]:
    return list(STEPS)


def generate_password(length: int = 16) -> str:
    """大小写 + 数字 + 符号各至少一个，避免被站点的弱密码策略拒掉。"""
    if length < 8:
        raise ValueError("password length must be >= 8")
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
        if any(c.islower() for c in value) and any(c.isupper() for c in value) and any(c.isdigit() for c in value):
            return value


class MuseRegistrar:
    """client 需要提供 `post(path, json=...)` / `get(path)`，返回 dict。"""

    def __init__(self, client, mail, *, password_factory=None, timeout: float = 300.0) -> None:
        self.client = client
        self.mail = mail
        self.password_factory = password_factory or generate_password
        self.timeout = float(timeout)

    def _post(self, path: str, payload: dict, *, step: str) -> dict:
        try:
            result = self.client.post(path, json=payload)
        except Exception as exc:  # noqa: BLE001 - client 的异常类型由调用方决定
            raise MuseSignupError(f"{step} 失败：{exc}", step=step) from exc
        if not isinstance(result, dict):
            raise MuseSignupError(f"{step} 返回非对象", step=step, code="BAD_RESPONSE")
        return result

    def register(self, *, email: str = "", birth_year: int = 1995) -> dict:
        steps: list[str] = []
        email = str(email or "").strip()
        if not email:
            raise MuseSignupError("email 不能为空", step="email", code="BAD_EMAIL")
        if not (1900 <= int(birth_year) <= 2012):
            raise MuseSignupError(f"birth_year 超出可接受范围：{birth_year}", step="age", code="BAD_AGE")

        # 1) open：拿注册会话（有的站会给 csrf）
        steps.append("open")
        opened = self._post("/v1/signup/open", {"email": email}, step="open")
        session = str(opened.get("session") or opened.get("signupToken") or "")

        # 2) email：触发验证码
        steps.append("email")
        self._post("/v1/signup/email", {"email": email, "session": session}, step="email")

        # 3) code：从 mailhub 取
        steps.append("code")
        try:
            code = self.mail.wait_code(email, timeout=self.timeout)
        except Exception as exc:  # noqa: BLE001
            raise MuseSignupError(f"验证码超时：{exc}", step="code", code="CODE_TIMEOUT") from exc
        if not code:
            raise MuseSignupError("验证码为空", step="code", code="CODE_TIMEOUT")
        verified = self._post("/v1/signup/verify", {"email": email, "session": session, "code": code}, step="code")

        # 4) age：Muse 特有
        steps.append("age")
        self._post("/v1/signup/age", {"birthYear": int(birth_year), "session": session}, step="age")

        # 5) password：设密，返回 token
        steps.append("password")
        password = self.password_factory()
        done = self._post("/v1/signup/password", {"password": password, "session": session}, step="password")
        token = str(done.get("token") or done.get("accessToken") or verified.get("token") or "")
        if not token:
            raise MuseSignupError("注册成功但没拿到 token", step="password", code="NO_TOKEN")

        steps.append("done")
        return {
            "ok": True,
            "email": email,
            "password": password,
            "token": token,
            "accountId": str(done.get("accountId") or done.get("id") or ""),
            "steps": steps,
        }


def register_into_pool(registrar: MuseRegistrar, pool: MusePool, *, email: str, birth_year: int = 1995) -> dict:
    """注册 + 入池一条龙。入池后先停在 registered，等 lease_workspace。"""
    result = registrar.register(email=email, birth_year=birth_year)
    account = pool.add(email=result["email"], token=result["token"], status="registered")
    return {**result, "accountId": account.id, "status": account.status}
