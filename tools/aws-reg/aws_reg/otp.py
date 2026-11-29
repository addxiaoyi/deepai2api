"""邮件 OTP 通道：AWS 注册第一步要邮箱验证码（真机确认：`#otp` + `Verify`）。

三种来源：

| 来源 | 用法 | 适合 |
| --- | --- | --- |
| `manual` | `--otp 123456` | 一次性、你自己收信 |
| `imap` | `--imap-host/--imap-user/--imap-pass` | 自有域 catch-all（最稳，可批量） |
| `poll` | 回调注入 | 接现成的 `tools/linekit` mailbox |

AWS 的发信人是 `no-reply@signin.aws` / `no-reply@login.awsapps.com`，
正文里有 6 位数字（有效 5 分钟，页面有 4:53 倒计时）。
"""

from __future__ import annotations

import email
import imaplib
import re
import time
from dataclasses import dataclass
from email.header import decode_header
from typing import Callable

CODE_RE = re.compile(r"\b(\d{6})\b")
AWS_SENDERS = ("aws", "amazon", "signin.aws", "login.awsapps")


class OtpError(RuntimeError):
    def __init__(self, message: str, *, kind: str = "aws_otp_error", detail: object = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.detail = detail


def extract_code(text: str) -> str:
    """从邮件正文里抠 6 位验证码（排除明显的年份/金额）。"""
    if not text:
        return ""
    for match in CODE_RE.finditer(text):
        code = match.group(1)
        if code.startswith(("19", "20")) and len(code) == 6:
            continue  # 年份样式
        return code
    return ""


def looks_like_aws(subject: str, sender: str) -> bool:
    haystack = f"{subject} {sender}".lower()
    return any(token in haystack for token in AWS_SENDERS)


@dataclass(slots=True)
class ManualProvider:
    code: str

    def __call__(self) -> str:
        text = str(self.code or "").strip()
        if len(text) != 6 or not text.isdigit():
            raise OtpError(f"--otp 应为 6 位数字，收到 {text[:3]}…", kind="aws_otp_invalid")
        return text


class ImapProvider:
    """轮询邮箱拿 AWS 验证码。catch-all 域 + IMAP 是最适合批量的形态。"""

    def __init__(
        self,
        *,
        host: str,
        user: str,
        password: str,
        port: int = 993,
        mailbox: str = "INBOX",
        timeout: float = 300.0,
        poll: float = 5.0,
        since_seconds: float = 600.0,
    ) -> None:
        self.host = host
        self.user = user
        self.password = password
        self.port = port
        self.mailbox = mailbox
        self.timeout = timeout
        self.poll = poll
        self.since_seconds = since_seconds

    def _connect(self) -> imaplib.IMAP4_SSL:
        client = imaplib.IMAP4_SSL(self.host, self.port, timeout=30)
        client.login(self.user, self.password)
        client.select(self.mailbox)
        return client

    @staticmethod
    def _text(raw: bytes) -> str:
        message = email.message_from_bytes(raw)
        chunks: list[str] = []
        for header in ("Subject", "From"):
            value = message.get(header, "")
            try:
                decoded = decode_header(value)
                chunks.append(" ".join(str(part[0], part[1] or "utf-8", "replace") if isinstance(part[0], bytes) else str(part[0]) for part in decoded))
            except Exception:  # noqa: BLE001
                chunks.append(str(value))
        if message.is_multipart():
            for part in message.walk():
                if part.get_content_type() in ("text/plain", "text/html"):
                    try:
                        payload = part.get_payload(decode=True) or b""
                        chunks.append(payload.decode(part.get_content_charset() or "utf-8", "replace"))
                    except Exception:  # noqa: BLE001
                        continue
        else:
            payload = message.get_payload(decode=True) or b""
            chunks.append(payload.decode(message.get_content_charset() or "utf-8", "replace"))
        return "\n".join(chunks)

    def __call__(self) -> str:
        started = time.time()
        last_error = ""
        while time.time() - started < self.timeout:
            client = None
            try:
                client = self._connect()
                since = time.strftime("%d-%b-%Y", time.localtime(time.time() - self.since_seconds))
                status, data = client.search(None, f'(SINCE "{since}")')
                if status != "OK":
                    last_error = f"search {status}"
                    time.sleep(self.poll)
                    continue
                ids = (data[0] or b"").split()
                for message_id in reversed(ids[-12:]):
                    status, payload = client.fetch(message_id, "(RFC822)")
                    if status != "OK" or not payload:
                        continue
                    raw = payload[0][1] if isinstance(payload[0], tuple) else b""
                    text = self._text(raw)
                    if not looks_like_aws(text[:400], text[:400]):
                        continue
                    code = extract_code(text)
                    if code:
                        return code
            except Exception as exc:  # noqa: BLE001
                last_error = str(exc)[:120]
            finally:
                if client is not None:
                    try:
                        client.close()
                    except Exception:  # noqa: BLE001
                        pass
                    try:
                        client.logout()
                    except Exception:  # noqa: BLE001
                        pass
            time.sleep(self.poll)
        raise OtpError(f"等验证码超时（{int(self.timeout)}s）：{last_error[:120]}", kind="aws_otp_timeout")


# ---------------------------------------------------------------- mailhub 桥


def _mailhub():
    """把仓库里的 tools/mailhub 挂上 sys.path 并导入（可选依赖）。"""
    try:
        import sys
        from pathlib import Path as _Path

        root = _Path(__file__).resolve().parents[2] / "mailhub"
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        import mailhub  # type: ignore import-not-found

        return mailhub
    except Exception:  # noqa: BLE001
        return None


def from_mailhub(config: dict, *, kind: str = "aws", keywords: tuple[str, ...] = ("aws", "amazon")) -> Callable[[], str] | None:
    """用统一邮箱层（IMAP / Outlook / Cloudflare / DuckMail）收码。

    AWS 的验证码是 6 位数字，发件人 `no-reply@signin.aws`；`keywords` 用来避免
    被同邮箱里别的邮件干扰。
    """
    if not config:
        return None
    hub = _mailhub()
    if hub is None:
        raise OtpError("mailhub 不可用（tools/mailhub 缺失）", kind="mail_missing")
    provider = hub.build(config)
    # 固定前缀会撞名（同一个临时邮箱域上 "aws" 很快就被占掉），用随机 local part
    try:
        box = provider.acquire()
    except Exception:
        box = provider.acquire()

    def wait() -> str:
        return provider.wait_code(box, kind=kind, keywords=keywords, timeout=300.0)

    return wait


def build_provider(
    *,
    code: str = "",
    imap_host: str = "",
    imap_user: str = "",
    imap_pass: str = "",
    mail_config: dict | None = None,
    timeout: float = 300.0,
) -> Callable[[], str] | None:
    """按参数造 provider；都没给就返回 None（调用方应报"需要 OTP"）。

    优先级：手工 code → mailhub（IMAP/Outlook/Cloudflare/DuckMail）→ 内置 IMAP。
    """
    if code:
        return ManualProvider(code=code)
    if mail_config:
        bridged = from_mailhub(mail_config)
        if bridged is not None:
            return bridged
    if imap_host and imap_user and imap_pass:
        return ImapProvider(host=imap_host, user=imap_user, password=imap_pass, timeout=timeout)
    return None
