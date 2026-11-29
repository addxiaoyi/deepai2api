"""邮件解析：把"任何形状的信"还原成可用的验证码/链接。

这是三个上游仓库踩过的坑的合集（outlook-auto-register、grok-register、turb-gpt）：

1. **软换行会把码劈成两半** —— quoted-printable 的 `=\\r\\n`、base64 的 76 字符折行，
   以及 HTML 里 `<span>` 把 `I6R` `-` `B2W` 拆开。所以必须先**解码**再**拼接**再匹配。
2. **CSS 类名会误命中** —— `sm-w-per-100` 里的 `per`、`w-per` 这类片段。
   所以码的正则要足够"窄"，并且对字母数字混合码要求全大写/带分隔符。
3. **主题可能是 RFC2047 编码** —— `=?UTF-8?B?…?=`，不解码就看不到关键词。

对外只暴露三个函数：`decode_message(raw)` / `extract_code(text, kind)` / `strip_html(html)`。
"""

from __future__ import annotations

import base64
import email
import quopri
import re
from dataclasses import dataclass, field
from email.header import decode_header, make_header
from typing import Iterable

# 常见验证码形态
PATTERNS: dict[str, tuple[str, ...]] = {
    # AWS：6 位数字
    "aws": (r"\b(\d{6})\b",),
    # Apple：6 位数字（有时 4 位）
    "apple": (r"\b(\d{6})\b", r"\b(\d{4})\b"),
    # Grok/xAI：ABC-DEF（必须大写，否则 CSS 类名 `sm-w-per-100` 会误命中）
    "xai": (r"\b([A-Z0-9]{3}-[A-Z0-9]{3})\b",),
    # ChatGPT / OpenAI：6 位数字
    "openai": (r"\b(\d{6})\b",),
    # Outlook / Microsoft：7 位数字
    "microsoft": (r"\b(\d{7})\b", r"\b(\d{6})\b"),
    # 通用：6 位数字优先，其次 4-8 位
    "generic": (r"\b(\d{6})\b", r"\b(\d{4,8})\b"),
}

# 排除明显不是码的数字（年份、金额、发票号）
NOISE = re.compile(r"^(?:19|20)\d{2}$")

LINK_RE = re.compile(r"https?://[^\s\"'<>)\]]{10,300}")

TAG_RE = re.compile(r"<[^>]+>")
STYLE_RE = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.I | re.S)
WS_RE = re.compile(r"[ \t\u00a0]+")


@dataclass(slots=True)
class Message:
    subject: str = ""
    sender: str = ""
    date: str = ""
    text: str = ""
    html: str = ""
    raw_len: int = 0
    parts: int = 0
    extra: dict[str, str] = field(default_factory=dict)

    @property
    def body(self) -> str:
        """纯文本优先，没有就用 HTML 去掉标签。"""
        return self.text or strip_html(self.html)

    def summary(self) -> dict[str, str]:
        return {
            "subject": self.subject[:120],
            "sender": self.sender[:80],
            "date": self.date[:40],
            "len": str(self.raw_len),
        }


def _decode_header(value: str) -> str:
    try:
        return str(make_header(decode_header(value or "")))
    except Exception:  # noqa: BLE001
        return value or ""


def _decode_part(part: email.message.Message) -> str:
    """按 charset 解码，并处理 quoted-printable / base64 的折行。"""
    payload = part.get_payload(decode=True)
    if payload is None:
        raw = part.get_payload()
        return raw if isinstance(raw, str) else ""
    charset = part.get_content_charset() or "utf-8"
    try:
        text = payload.decode(charset, "replace")
    except LookupError:
        text = payload.decode("utf-8", "replace")
    # 有些邮件头声明 8bit 但内容是 QP，再兜一次
    if part.get("Content-Transfer-Encoding", "").lower() == "quoted-printable":
        try:
            text = quopri.decodestring(text.encode()).decode(charset, "replace")
        except Exception:  # noqa: BLE001
            pass
    return text


def decode_message(raw: bytes | str, *, max_bytes: int = 2_000_000) -> Message:
    """把原始邮件（bytes 或 str）解成 Message。"""
    if isinstance(raw, str):
        data = raw.encode("utf-8", "replace")
    else:
        data = raw or b""
    data = data[:max_bytes]
    message = email.message_from_bytes(data)
    out = Message(
        subject=_decode_header(message.get("Subject", "")),
        sender=_decode_header(message.get("From", "")),
        date=str(message.get("Date", "")),
        raw_len=len(data),
    )

    texts: list[str] = []
    htmls: list[str] = []
    for part in message.walk():
        ctype = part.get_content_type()
        if ctype == "text/plain":
            texts.append(_decode_part(part))
        elif ctype == "text/html":
            htmls.append(_decode_part(part))
        elif ctype.startswith("multipart/"):
            continue
    out.text = "\n".join(chunk for chunk in texts if chunk)
    out.html = "\n".join(chunk for chunk in htmls if chunk)
    out.parts = len(texts) + len(htmls)
    if not out.text and not out.html:
        # 单段非 multipart
        out.text = _decode_part(message)
        out.parts = 1
    return out


def strip_html(html: str) -> str:
    """去脚本/样式/标签，并把被标签拆开的片段拼回去（`I6R</span>-<span>B2W`）。"""
    cleaned = STYLE_RE.sub(" ", html or "")
    cleaned = TAG_RE.sub("", cleaned)
    cleaned = cleaned.replace("&nbsp;", " ").replace("&amp;", "&")
    cleaned = cleaned.replace("&#39;", "'").replace("&quot;", '"')
    # 去掉换行后把断开的码粘回去：`I6R\n-\nB2W` -> `I6R-B2W`
    joined = re.sub(r"\s*-\s*", "-", cleaned)
    joined = re.sub(r"([A-Z0-9]{2,4})\s*\n\s*([A-Z0-9]{2,4})", r"\1\2", joined)
    return WS_RE.sub(" ", joined)


def extract_code(text: str, kind: str = "generic") -> str:
    """从正文里抽验证码。`kind` 决定正则族（见 PATTERNS）。"""
    blob = text or ""
    for pattern in PATTERNS.get(kind, PATTERNS["generic"]):
        for match in re.finditer(pattern, blob):
            candidate = match.group(1)
            if candidate.isdigit() and NOISE.match(candidate):
                continue
            # 字母数字混合码要求至少含一个字母或带分隔符，避免误命中
            if candidate.isalpha() and len(candidate) < 4:
                continue
            return candidate
    return ""


def extract_link(text: str, *, prefer: Iterable[str] = ()) -> str:
    """抽第一个像验证链接的 URL（可给 prefer 关键词提高准确率）。"""
    rows = LINK_RE.findall(text or "")
    if not rows:
        return ""
    for keyword in prefer:
        for url in rows:
            if keyword in url:
                return url
    return rows[0]


def looks_like(text: str, keywords: Iterable[str]) -> bool:
    haystack = (text or "").lower()
    return any(str(word).lower() in haystack for word in keywords)


def best_code(message: Message, *, kind: str = "generic", keywords: Iterable[str] = ()) -> str:
    """先看主题命中关键词的邮件，再退回正文；两者都试纯文本与 HTML。"""
    candidates = [message.subject, message.body, strip_html(message.html)]
    if keywords and looks_like(message.subject, keywords):
        candidates = [message.subject, message.body]
    for blob in candidates:
        code = extract_code(blob, kind)
        if code:
            return code
    return ""


def mask(value: str, keep: int = 3) -> str:
    text = str(value or "")
    if len(text) <= keep:
        return "***"
    return f"{text[:keep]}***"


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()