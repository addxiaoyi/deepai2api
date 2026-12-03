"""验证码提取引擎：从一封邮件里抽「验证码」和「验证链接」。

移植自 RegisterHub 的 ``core/mail_builtin.py``（``extract_verification_candidates``
及其配套的清洗 / 分类 / 噪声判定函数），按本项目需要做了收窄，但保留关键判据。

为什么不能像 ``parse.py`` 那样"正则抓到第一个 4-8 位数字就返回"：
真实注册邮件的正文里同时躺着**订单号、门牌号、邮编、年份、电话号码、金额**，
页脚还有版权行和退订链接里的追踪数字。裸正则必然抓错。所以这里沿用上游的
四层结构：

1. **先清洗**：去零宽字符（营销邮件常用 \\u200c 把码"藏"起来防爬）、剥 HTML 标签
   但保留块级换行（否则 ``<div>481</div><div>920</div>`` 会粘成一个假码）、
   解 RFC2047 主题、必要时把整封 RFC822 原文拆开；
2. **切页脚**：退订行 / 版权行 / 邮寄地址行之后的内容一律不参与抽码 —— 页脚是
   假码最大的来源（邮编、备案号、追踪 ID 全在那儿）；
3. **分语境打分**：主题前置码 > 显式语境码（"验证码是 X"）> 独立成行码 > 裸数字，
   并且对年份 / 邮编 / 电话 / 金额 / 计量单位做定点排除；
4. **排序去重**：同码去重、子串压制（防止从 ``eb29380e`` 里切出 ``29380``）、
   高分胜者压制低分噪音。

对外只有三个函数：``extract_candidates`` / ``best_code`` / ``extract_link``。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from email import message_from_string as _message_from_string
from email.header import decode_header as _decode_header
from html import unescape as _unescape
from urllib.parse import urlsplit as _urlsplit

__all__ = ["Candidate", "extract_candidates", "best_code", "extract_link"]


# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Candidate:
    """一个候选：验证码或验证链接。"""

    code: str
    confidence: float  # 0..1
    kind: str  # "numeric" | "alnum" | "link"
    reason: str  # 命中的规则名，排障用


@dataclass(frozen=True)
class _Hit:
    """内部命中记录：比 Candidate 多一个 order，用于同分时保持正文顺序。"""

    code: str
    confidence: float
    kind: str
    reason: str
    order: int


# ---------------------------------------------------------------------------
# 正则常量
# ---------------------------------------------------------------------------

# 零宽 / 双向控制字符。营销邮件会往码中间塞这些字符对抗爬虫，
# 不先清掉，"481​920" 就会变成两个 3 位数，谁也匹配不到。
_INVISIBLE_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\u034f\u00ad\ufeff]+")

# 块级标签：转纯文本时要换成换行，否则相邻 div 里的数字会被粘成一个假码。
_BLOCK_TAG_RE = re.compile(
    r"</?(?:br|p|div|tr|td|th|li|ul|ol|h[1-6]|section|article|header|footer|hr|blockquote|pre|table)\b[^>]*>",
    re.I,
)

# 正文里出现这些头部，说明用户把整封 RFC822 原文贴进来了（复制粘贴场景）。
_RAW_MIME_DETECT_RE = re.compile(
    r"(?:^|\r?\n)(?:MIME-Version:\s*1\.0|Content-Transfer-Encoding:\s*(?:quoted-printable|base64)|Received:\s+from\s+)",
    re.I,
)

# 中文验证码说法
_CN_OTP = (
    r"验证码|驗證碼|校验码|校驗碼|动态码|動態碼|安全码|安全碼|确认码|確認碼"
    r"|一次性(?:密码|密碼|码|碼)"
)
# 英文验证码说法。`(?<![a-z])code(?![a-z])` 是为了让 "code" 单独成立，
# 又不误吃 "barcode" / "codec"。
_EN_OTP = (
    r"verification|verify|passcode|one[- ]?time"
    r"|(?<![a-z])otp(?![a-z])|(?<![a-z])pin(?![a-z])"
    r"|security\s+code|login\s+code|sign[- ]?in\s+code|auth(?:entication)?\s+code"
    r"|(?<![a-z])code(?![a-z])"
)
_OTP_KEYWORDS_RE = re.compile(_CN_OTP + r"|" + _EN_OTP, re.I)

# 主题里出现这些词，才认为"这是一封验证邮件"，从而启用"独立成行码"这一层。
_OTP_STRONG_SUBJECT_RE = re.compile(
    _CN_OTP + r"|verification|verify|passcode|one[- ]?time"
    r"|(?<![a-z])otp(?![a-z])|(?<![a-z])pin(?![a-z])|(?<![a-z])code(?![a-z])"
    r"|login|sign[- ]?in|confirm",
    re.I,
)

# 链接里出现这些词才可能是 magic link。
_LINK_KEYWORDS_RE = re.compile(
    r"verify|verification|confirm|activate|token|click|validate|magic|login|auth|reset|onboard|invite",
    re.I,
)
# 这些链接永远不是验证链接：退订、隐私政策、社交图标、静态资源。
# 尤其是退订链接里常带 uid/token 参数，不加黑名单会被当成 magic link。
_LINK_BLOCKLIST_RE = re.compile(
    r"unsubscribe|privacy|terms|policy|help|support|preferences|manage[-_]subscription"
    r"|twitter\.com|x\.com/|facebook\.com|linkedin\.com|instagram\.com|youtube\.com|tiktok\.com"
    r"|fonts\.googleapis|gstatic\.com|\.(?:png|jpe?g|gif|svg|webp|ico|css|js|woff2?)(?:\?|$)",
    re.I,
)

# 年份：只认 1990-2099。4 位纯数字是验证码的高频形态，
# 但"© 2024""founded in 2018"同样高频，靠年份区间先兜一层。
_OTP_YEAR_RE = re.compile(r"^(?:199\d|20\d\d)$")

_PHONE_CTX_RE = re.compile(r"phone|电话|電話|手机|手機|(?<![a-z])tel(?![a-z])|fax|mobile|call\s+us", re.I)
_MONEY_CTX_RE = re.compile(
    r"[$¥€£]|价格|價格|金额|金額|amount|price|total|fee|余额|餘額|usd|eur|cny|invoice", re.I
)

# 页脚特征行：出现即"从这里往下不是正文"。
_OTP_FOOTER_LINE_RE = re.compile(
    r"unsubscribe|manage\s+(?:your\s+)?(?:email\s+)?preferences|all\s+rights\s+reserved"
    r"|©\s*(?:19|20)\d\d|copyright\s+(?:©\s*)?(?:19|20)\d\d"
    r"|you\s+(?:are\s+receiving|received)\s+this\s+email|this\s+email\s+was\s+sent\s+to"
    r"|privacy\s+policy\s*[|·•/]\s*terms|mailing\s+address"
    r"|退订|退訂|取消订阅|取消訂閱|版权所有|版權所有",
    re.I,
)

_US_STATES_RE_STR = (
    r"(?:AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT"
    r"|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC)"
)

# 数字后面紧跟街道名 → 门牌号（"2261 Market Street"）。
_STREET_AFTER_RE = re.compile(
    r"^\s+(?:[A-Za-z0-9'.-]+\s+){0,3}"
    r"(?:street|st\.?|avenue|ave\.?|road|rd\.?|boulevard|blvd\.?|drive|dr\.?|lane|ln\.?|way"
    r"|court|ct\.?|place|pl\.?|square|sq\.?|parkway|pkwy\.?|broadway|highway|hwy\.?|terrace|ter\.?"
    r"|circle|cir\.?)\b",
    re.I,
)
# 数字前面是 #/suite/apt → 单元号（"#5245"）。
_UNIT_BEFORE_RE = re.compile(
    r"(?:#|suite|ste\.?|apt\.?|apartment|unit|floor|fl\.?|room|rm\.?|p\.?\s*o\.?\s*box|box|bldg\.?|building)\s*$",
    re.I,
)
# "CA 94114" 这种 州+邮编 组合。
_STATE_ZIP_BEFORE_RE = re.compile(
    rf"(?:\b{_US_STATES_RE_STR}[,\s]+|(?:[Zz][Ii][Pp]|[Pp]ostal|[Pp]ostcode|邮编|郵編)\s*[:：#]?\s*)$"
)
# "Zip code: 94107" / "邮编：200000" —— 显式邮编标签。
_ZIP_LABEL_BEFORE_RE = re.compile(r"(?:zip|postal|postcode|邮编|郵編)\s*(?:code|码|碼)?\s*[:：]?\s*$", re.I)
# 数字后面是计量单位 → 不是验证码（"10 minutes""512 MB""30 天"）。
_UNIT_AFTER_RE = re.compile(
    r"^\s*(?:px|pt|em|rem|vh|vw|ms|sec|secs|second|seconds|min|mins|minute|minutes|hr|hrs|hour|hours"
    r"|day|days|week|weeks|month|months|year|years|kb|mb|gb|tb|%|美元|元|小时|小時|分钟|分鐘|秒|天)\b",
    re.I,
)
# 技术词：长得像"字母+数字混合码"但其实是版本号/编码名。
_NON_CODE_ALNUM_RE = re.compile(
    r"^(?:"
    r"\d+(?:px|pt|em|rem|vh|vw|ms|hr|hrs|min|mins|sec|secs|h|m|s|d|w|k|kb|mb|gb|tb|bit|th|st|nd|rd)"
    r"|v\d+[a-z0-9]*|h[1-6]|utf8|utf16|sha\d+|md5|crc\d+|base64|base32|oauth\d?|http\d?|https\d?"
    r"|tls\d+|ssl\d+|ipv[46]|win\d+|x64|x86|arm\d+|html5|css3|es\d+|mp[34]|pdf\d*|rfc\d+|iso\d+"
    r"|rgb\d*|rgba\d*|2fa|3fa|mfa\d*|w3c|b2b|b2c|i18n|l10n|k8s|a11y"
    r")$",
    re.I,
)

# 主题前置码："d84f5f86 is your URnetwork verification code"。
_SUBJ_LEADING_CODE_RE = re.compile(
    r"^\s*(?:\[[^\]]{1,30}\]\s*)?([A-Za-z0-9]{4,10}|\d{3}[-\s]\d{3}|[A-Za-z0-9]{3,5}-[A-Za-z0-9]{3,5})"
    r"\s+(?:is\s+your|is\s+the|是您的|为您的|為您的)\b",
    re.I,
)
# 前向语境："verification code is 481920" / "验证码：481920"。
_FORWARD_CUE_CODE_RE = re.compile(
    r"(?:verification\s+code|security\s+code|login\s+code|sign[- ]?in\s+code|confirm(?:ation)?\s+code"
    r"|auth(?:entication)?\s+code|one[- ]?time\s+(?:code|passcode|pin)|passcode"
    r"|(?<![a-z])otp(?![a-z])|pin\s+code|(?<![a-z])code"
    r"|验证码|驗證碼|校验码|校驗碼|动态码|動態碼|安全码|安全碼|确认码|確認碼|一次性(?:密码|密碼|码|碼))"
    r"\s*(?:is|为|為|是)?\s*[:：]?\s*(?:[【\[\(「『]\s*)?"
    r"(\d{3}[-\s]\d{3}|[A-Za-z0-9]{3,5}-[A-Za-z0-9]{3,5}|[A-Za-z0-9]{4,10})(?![0-9A-Za-z_/:])(?!\.\d)(?!-[0-9A-Za-z])",
    re.I,
)
# 反向语境："481920 is your verification code"。
_REVERSE_CUE_CODE_RE = re.compile(
    r"(?<![0-9A-Za-z_#/-])(?<!\d:)(?<!\d\.)(\d{3}[-\s]\d{3}|[A-Za-z0-9]{3,5}-[A-Za-z0-9]{3,5}|[A-Za-z0-9]{4,10})"
    r"\s+(?:is\s+your|is\s+the|是您的|为您的|為您的)\s+[^\n]{0,36}?"
    r"(?:verification|verify|code|otp|pin|passcode|验证码|驗證碼|校验码|安全码|动态码)",
    re.I,
)
# 独立成行的码：大号居中展示块，前后都没有别的字符。
_STANDALONE_LINE_CODE_RE = re.compile(
    r"^(?:\d{4,8}|\d{3}[-\s]\d{3}|[0-9a-f]{6,8}|[A-Z0-9]{4,8}|[A-Za-z0-9]{3,5}-[A-Za-z0-9]{3,5})$"
)

# 通用扫描用的"窄"边界：
#   (?<![0-9A-Za-z_#/-]) 防止从十六进制串 / 路径 / 单元号里切片
#   (?![0-9A-Za-z_/:])   防止从长数字 / URL 端口里切片
#   (?!\.\d)             防止切出小数
_NUMERIC_RUN_RE = re.compile(
    r"(?<![0-9A-Za-z_#/-])(?<!\d:)(?<!\d\.)(\d{4,8})(?![0-9A-Za-z_/:])(?!\.\d)(?!-[0-9A-Za-z])"
)
_ALNUM_RUN_RE = re.compile(
    r"(?<![0-9A-Za-z_#/-])(?<!\d:)(?<!\d\.)([A-Za-z0-9]{4,10})(?![0-9A-Za-z_/:])(?!\.\d)(?!-[0-9A-Za-z])"
)

# 被标签 / 软换行劈开的码："I6R - B2W" 还原成 "I6R-B2W"。
# 只在两侧都是 3-5 位字母数字时才粘，避免把正文里的破折号连词搞乱。
_SPLIT_CODE_RE = re.compile(
    r"(?<![A-Za-z0-9])([A-Za-z0-9]{3,5})\s*-\s*([A-Za-z0-9]{3,5})(?![A-Za-z0-9])"
)

# 电话整串：国际号（带 +）与美式 10 位（带分隔符）。
# 用来判断某个 4-8 位数字是不是从一个电话号码里切出来的。
_PHONE_PLUS_RE = re.compile(r"\+\d[\d\s().-]{6,}\d")
_PHONE_LOCAL_RE = re.compile(r"\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}")

_URL_RE = re.compile(r"""https?://[^\s<>"'）】]+""", re.I)
_HREF_RE = re.compile(r"""href\s*=\s*["']([^"']+)["']""", re.I)


# ---------------------------------------------------------------------------
# 文本清洗
# ---------------------------------------------------------------------------


def _as_text(value: object) -> str:
    """把 None / bytes / 任意对象收敛成 str，提取器不该因为入参类型崩掉。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", "replace")
    return str(value)


def _clean_invisible(text: str) -> str:
    """去掉零宽字符与软连字符 —— 它们会把一个验证码切成互不相邻的几段。"""
    return _INVISIBLE_RE.sub("", text or "")


def _collapse(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _normalize_lines(text: str) -> str:
    """按行压掉行内多余空白，但保留换行 —— 换行是"独立成行码"这一层的判据。"""
    return "\n".join(re.sub(r"[ \t\r]+", " ", ln).strip() for ln in (text or "").splitlines()).strip()


def _strip_html_excerpt(html_text: str) -> str:
    """HTML → 单行纯文本。

    只用于"扫链接"这类不需要结构的场景：剥注释 / style / script / head / svg，
    反转义实体（``&amp;`` 会让 URL 参数断掉），再去零宽字符。
    """
    if not html_text:
        return ""
    s = re.sub(r"<!--[\s\S]*?-->", " ", html_text)
    s = re.sub(r"<style\b[^>]*>[\s\S]*?</style>", " ", s, flags=re.I)
    s = re.sub(r"<script\b[^>]*>[\s\S]*?</script>", " ", s, flags=re.I)
    s = re.sub(r"<head\b[^>]*>[\s\S]*?</head>", " ", s, flags=re.I)
    s = re.sub(r"<svg\b[^>]*>[\s\S]*?</svg>", " ", s, flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = _clean_invisible(_unescape(s))
    return re.sub(r"\s+", " ", s).strip()


def _html_to_structured_text(html_text: str) -> str:
    """HTML → 保留块级换行的纯文本。

    关键点：``<div>481</div><div>920</div>`` 必须变成两行，而不是 ``481 920``
    或 ``481920``。前者会漏掉大号居中展示的码，后者会造出一个不存在的码。
    """
    if not html_text:
        return ""
    s = re.sub(r"<!--[\s\S]*?-->", "\n", html_text)
    s = re.sub(r"<head\b[^>]*>[\s\S]*?</head>", "\n", s, flags=re.I)
    s = re.sub(r"<style\b[^>]*>[\s\S]*?</style>", "\n", s, flags=re.I)
    s = re.sub(r"<script\b[^>]*>[\s\S]*?</script>", "\n", s, flags=re.I)
    s = re.sub(r"<noscript\b[^>]*>[\s\S]*?</noscript>", "\n", s, flags=re.I)
    s = re.sub(r"<svg\b[^>]*>[\s\S]*?</svg>", "\n", s, flags=re.I)
    s = _BLOCK_TAG_RE.sub("\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = _clean_invisible(_unescape(s))
    lines = [re.sub(r"[ \t\r]+", " ", ln).strip() for ln in s.splitlines()]
    out: list[str] = []
    prev_empty = False
    for ln in lines:
        if not ln:
            # 连续空行压成一个，别让正文变成一屏空白
            if not prev_empty and out:
                out.append("")
                prev_empty = True
            continue
        out.append(ln)
        prev_empty = False
    return "\n".join(out).strip()


def _decode_mime_header(raw: str) -> str:
    """解 RFC2047 主题（``=?UTF-8?B?...?=``）。不解码就看不到"验证码"三个字。"""
    if not raw:
        return ""
    out: list[str] = []
    try:
        for chunk, enc in _decode_header(raw):
            if isinstance(chunk, bytes):
                out.append(chunk.decode(enc or "utf-8", errors="replace"))
            else:
                out.append(str(chunk))
    except Exception:  # noqa: BLE001 - 头部畸形时退回原串，不能因为主题脏就整封放弃
        return raw
    return "".join(out).strip()


def _unwrap_raw_mime_fields(subject: str, text: str, html: str) -> tuple[str, str, str]:
    """识别"整封原文被贴进正文"的情况并重新拆包。

    用户从网页版复制邮件时，拿到的常常是带 ``MIME-Version`` / ``base64`` 的原文；
    不拆包，正文就是一堆 base64，永远抽不到码。
    """
    raw_src = text if (text and _RAW_MIME_DETECT_RE.search(text)) else (
        html if (html and _RAW_MIME_DETECT_RE.search(html)) else ""
    )
    if not raw_src:
        return subject, text, html
    cleaned = re.sub(r"^\s*<pre[^>]*>|</pre>\s*$", "", raw_src, flags=re.I).lstrip()
    try:
        msg = _message_from_string(cleaned)
    except Exception:  # noqa: BLE001 - 拆不动就按普通正文处理
        return subject, text, html
    dec_subj = _decode_mime_header(msg.get("Subject")) or subject
    plain_parts: list[str] = []
    html_parts: list[str] = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        if "attachment" in str(part.get("Content-Disposition") or "").lower():
            continue
        ctype = (part.get_content_type() or "").lower()
        if ctype not in ("text/plain", "text/html"):
            continue
        payload = part.get_payload(decode=True)
        if not payload:
            continue
        charset = part.get_content_charset() or "utf-8"
        try:
            body_str = payload.decode(charset, errors="replace")
        except LookupError:
            body_str = payload.decode("utf-8", errors="replace")
        (plain_parts if ctype == "text/plain" else html_parts).append(body_str)
    if plain_parts or html_parts:
        return dec_subj, "\n".join(plain_parts).strip(), "\n".join(html_parts).strip()
    return dec_subj, text, html


def _glue_split_codes(text: str) -> str:
    """把被标签/软换行劈开的码粘回去：``I6R - B2W`` → ``I6R-B2W``。

    ``<span>I6R</span>-<span>B2W</span>`` 转纯文本后中间会多出空格，
    而 Apple 风格的码恰恰是 ``XXX-XXX`` 形态，不粘就整条丢掉。
    """
    return _SPLIT_CODE_RE.sub(r"\1-\2", text or "")


# ---------------------------------------------------------------------------
# 分类与噪声判定
# ---------------------------------------------------------------------------


def _classify_code_token(raw: str) -> tuple[str, str] | None:
    """判断一个 token 像不像验证码，返回 ``(kind, normalized)`` 或 ``None``。

    kind 只有两种：``numeric`` / ``alnum``（链接由另一条链路负责）。

    为什么这么严：
    * 纯英文单词（"Thanks"）绝不能过 —— 正文里到处都是；
    * 字母数字混合必须**同时**含数字和字母，且长度 6-10，
      否则 CSS 类名 ``sm-w-per-100`` 的碎片会被当成码；
    * 技术计量词（``2fa`` / ``utf8`` / ``v1``）单独拉黑。
    """
    val = re.sub(r"\s+", " ", (raw or "").strip())
    if not val:
        return None
    # 3-3 / 4-4 的数字分组是短信和邮件里常见的展示形态，去掉分隔符还原成可直接填的字符串
    grouped = re.fullmatch(r"(\d{3})[-\s](\d{3})", val) or re.fullmatch(r"(\d{4})[-\s](\d{4})", val)
    if grouped:
        return ("numeric", grouped.group(1) + grouped.group(2))
    if re.fullmatch(r"\d{4,8}", val):
        return ("numeric", val)
    # XXX-XXX / XXXXX-XXXXX：连字符是码的一部分（Apple 风格），保留原样
    if re.fullmatch(r"[A-Za-z0-9]{3,5}-[A-Za-z0-9]{3,5}", val):
        compact = val.replace("-", "")
        if any(c.isdigit() for c in compact) and any(c.isalpha() for c in compact):
            return ("alnum", val)
        return None
    if re.fullmatch(r"[A-Za-z0-9]{6,10}", val):
        has_digit = any(c.isdigit() for c in val)
        has_alpha = any(c.isalpha() for c in val)
        if has_digit and has_alpha and not _NON_CODE_ALNUM_RE.fullmatch(val):
            return ("alnum", val)
    return None


def _looks_like_phone_number(src: str, start: int, end: int) -> bool:
    """命中的数字串是不是一个电话号码的切片（"+1 415 555 0132" 里的 "555"）。"""
    lo = max(0, start - 20)
    hi = min(len(src), end + 20)
    window = src[lo:hi]
    for pattern in (_PHONE_PLUS_RE, _PHONE_LOCAL_RE):
        for m in pattern.finditer(window):
            if m.start() <= start - lo and m.end() >= end - lo and len(re.sub(r"\D", "", m.group(0))) >= 9:
                return True
    return False


def _is_address_or_noise_match(src: str, start: int, end: int, val: str, *, strict_year: bool = True) -> bool:
    """这个数字是不是地址/年份/电话/金额/计量单位之类的噪声。

    每条规则都对应一类真实误报：
    * 年份 —— "© 2024""founded in 2018"；
    * 门牌 / 单元号 —— "2261 Market Street #5245"；
    * 州+邮编 / "Zip code:" —— "San Francisco, CA 94114"；
    * 电话 / 金额 / 单位 —— "Tel: 5550132"、"$1250"、"10 minutes"。

    ``strict_year=False`` 用于"显式语境"层：那里已经确认旁边有"验证码"字样，
    再拿年份规则去否掉它没有意义（用户可能真收到 4 位年份形态的码）。
    """
    before = src[max(0, start - 28):start]
    after = src[end:min(len(src), end + 36)]
    # 电话 / 金额只看**同一行**：跨行取窗口会把下一页的 "$" 或 "Tel" 算进来，
    # 从而把上一行的真码误杀。宁可少排除，也不要漏码。
    # 同时把窗口夹在 ±60 字内 —— 一封 HTML 邮件转文本后可能整封只有一行，
    # 用整行去扫会让"每个数字都扫一遍全文"退化成 O(n²)（147KB 要 77 秒）。
    line_start = src.rfind("\n", 0, start) + 1
    line_end = src.find("\n", end)
    if line_end < 0:
        line_end = len(src)
    line_ctx = src[max(line_start, start - 60):min(line_end, end + 60)]

    if _OTP_YEAR_RE.fullmatch(val):
        if strict_year and not _OTP_KEYWORDS_RE.search(src[max(0, start - 40):min(len(src), end + 40)]):
            return True
    if _PHONE_CTX_RE.search(line_ctx) or _MONEY_CTX_RE.search(line_ctx):
        return True
    if _UNIT_BEFORE_RE.search(before):
        return True
    if _STREET_AFTER_RE.search(after):
        return True
    # 5 位数字 + 州名/邮编标签 → 邮编（6 位码不会走到这里）
    if len(val) == 5 and (_STATE_ZIP_BEFORE_RE.search(before) or _ZIP_LABEL_BEFORE_RE.search(before)):
        return True
    if _UNIT_AFTER_RE.search(after):
        return True
    if _looks_like_phone_number(src, start, end):
        return True
    return False


def _split_main_and_footer(body_text: str) -> str:
    """切掉页脚（退订行 / 版权行 / 邮寄地址行）之后的内容。

    页脚是假码的最大来源：邮编、备案号、追踪 ID、版权年份全在那儿。
    第 0 行不参与判定 —— 否则一封只有页脚的信会被切成空字符串。
    """
    if not body_text:
        return ""
    lines = body_text.splitlines()
    for idx, ln in enumerate(lines):
        if idx == 0:
            continue
        stripped = ln.strip()
        if not stripped:
            continue
        if _OTP_FOOTER_LINE_RE.search(stripped):
            return "\n".join(lines[:idx]).strip()
        # 独立地址行，例如 "2261 Market Street #5245, San Francisco, CA 94114"
        if re.search(rf"\b{_US_STATES_RE_STR}[,\s]+\d{{5}}(?:-\d{{4}})?\b", stripped) and re.search(
            r"\b(?:street|st\.?|avenue|ave\.?|road|rd\.?|blvd\.?|drive|dr\.?|suite|ste\.?|#"
            r"|san\s+francisco|new\s+york|austin|seattle|wilmington)\b",
            stripped,
            re.I,
        ):
            return "\n".join(lines[:idx]).strip()
    return body_text


# ---------------------------------------------------------------------------
# 链接
# ---------------------------------------------------------------------------


def _collect_links(html_text: str, body_text: str, subject: str) -> list[_Hit]:
    """抽 magic link：验证 / 确认 / 激活 / 登录链接。

    判据：必须带关键词、必须有 path 或 query（``https://x.com/`` 这种首页没用）、
    不能是退订/隐私/社交/静态资源。带 ``token=`` / ``code=`` / ``oobCode=`` 的加分 ——
    这类参数几乎只出现在一次性链接里。
    """
    hits: list[_Hit] = []
    seq = 0
    seen: set[str] = set()

    def _consider(raw_url: str) -> None:
        nonlocal seq
        url = _unescape((raw_url or "").strip()).rstrip(".,;)>]\"'")
        if not url.lower().startswith(("http://", "https://")):
            return
        if _LINK_BLOCKLIST_RE.search(url):
            return
        if not _LINK_KEYWORDS_RE.search(url):
            return
        try:
            parsed = _urlsplit(url)
        except ValueError:
            return
        if (not parsed.path or parsed.path == "/") and not parsed.query:
            return
        if url in seen:
            return
        conf = 0.65
        reason = "link_generic"
        if re.search(r"verif|confirm|activat", url, re.I):
            conf, reason = 0.86, "link_verify"
        elif re.search(r"magic|login|signin|sign-in|auth|reset|invite|onboard", url, re.I):
            conf, reason = 0.80, "link_magic"
        if re.search(r"(?:token|code|key|oobCode|ticket)=", url, re.I):
            conf += 0.10
            reason += "+token"
        seen.add(url)
        seq += 1
        hits.append(
            _Hit(code=url, confidence=min(round(conf, 2), 1.0), kind="link", reason=reason, order=seq)
        )

    if html_text:
        for m in _HREF_RE.finditer(html_text):
            _consider(m.group(1))
        # href 之外还可能有裸 URL（纯文本模板 / 被 <wbr> 拆过的长链接）
        for m in _URL_RE.finditer(_strip_html_excerpt(html_text)):
            _consider(m.group(0))
    if body_text:
        for m in _URL_RE.finditer(body_text):
            _consider(m.group(0))
    if subject:
        for m in _URL_RE.finditer(subject):
            _consider(m.group(0))
    hits.sort(key=lambda h: (-h.confidence, h.order))
    return hits


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


def _rank_codes(hits: list[_Hit]) -> list[_Hit]:
    """排序 + 去重 + 子串压制 + 高分胜者压制。"""
    ordered = sorted(hits, key=lambda h: (-h.confidence, h.order))

    deduped: list[_Hit] = []
    seen: set[str] = set()
    for h in ordered:
        key = h.code.lower()
        if key in seen:
            continue
        seen.add(key)
        deduped.append(h)

    # 子串压制：已经有高置信度混合码 eb29380e 时，把从它内部切出来的 29380 丢掉
    strong_alnum = [h.code.lower() for h in deduped if h.kind == "alnum" and h.confidence >= 0.80]
    if strong_alnum:
        deduped = [
            h
            for h in deduped
            if not (
                h.kind == "numeric"
                and any(h.code.lower() in s and h.code.lower() != s for s in strong_alnum)
            )
        ]

    # 高分胜者压制：一旦锁定真码(>=0.85)，裸数字噪音(<0.70)全部清掉
    if any(h.confidence >= 0.85 for h in deduped):
        deduped = [h for h in deduped if h.confidence >= 0.70]
    return deduped


def _analyze(subject: str, text: str, html: str) -> tuple[list[_Hit], list[_Hit]]:
    """核心：返回 (验证码候选, 链接候选)，均已排序去重。"""
    subject, text, html = _unwrap_raw_mime_fields(_as_text(subject), _as_text(text), _as_text(html))
    clean_subj = _collapse(_clean_invisible(subject))
    clean_text = _normalize_lines(_clean_invisible(text))
    clean_html_text = _html_to_structured_text(html) if html else ""

    # 有些接口（Graph）给的 text 只是 255 字预览：HTML 结构化正文更完整就以 HTML 为准
    if clean_html_text and (
        not clean_text or len(clean_html_text) >= len(clean_text) or clean_text.endswith(("...", "…"))
    ):
        body_text = clean_html_text
    else:
        body_text = clean_text or clean_html_text

    body_text = _glue_split_codes(body_text)
    main_body = _split_main_and_footer(body_text)
    # 只有主题或正文开头出现验证码关键词，才认为这是验证邮件，
    # 从而允许"独立成行码"这一层 —— 否则一封账单里的孤立数字也会被当码。
    is_verify_mail = bool(
        _OTP_KEYWORDS_RE.search(clean_subj) or _OTP_KEYWORDS_RE.search(main_body[:600])
    )

    hits: list[_Hit] = []
    seq = 0

    def _add(kind: str, code: str, conf: float, reason: str) -> None:
        nonlocal seq
        seq += 1
        hits.append(
            _Hit(code=code, confidence=min(round(conf, 2), 1.0), kind=kind, reason=reason, order=seq)
        )

    # --- Tier 1A: 主题前置码（"d84f5f86 is your URnetwork verification code"）---
    if clean_subj and _OTP_STRONG_SUBJECT_RE.search(clean_subj):
        m = _SUBJ_LEADING_CODE_RE.match(clean_subj)
        if m:
            cls = _classify_code_token(m.group(1))
            if cls:
                _add(cls[0], cls[1], 0.99, "subject_leading_code")

    # --- Tier 1B: 显式语境（关键词和码挨在一起，误报率最低）---
    for zone, bonus in ((clean_subj, 0.02), (main_body, 0.0)):
        if not zone:
            continue
        for m in _REVERSE_CUE_CODE_RE.finditer(zone):
            cls = _classify_code_token(m.group(1))
            if not cls:
                continue
            if _is_address_or_noise_match(zone, m.start(1), m.end(1), cls[1], strict_year=False):
                continue
            _add(cls[0], cls[1], 0.97 + bonus, "cue_reverse")
        for m in _FORWARD_CUE_CODE_RE.finditer(zone):
            cls = _classify_code_token(m.group(1))
            if not cls:
                continue
            if _is_address_or_noise_match(zone, m.start(1), m.end(1), cls[1], strict_year=False):
                continue
            _add(cls[0], cls[1], 0.95 + bonus, "cue_forward")

    # --- Tier 1C: 验证邮件里独立成行的大号码 ---
    if is_verify_mail and main_body:
        lines = main_body.splitlines()
        for idx, ln in enumerate(lines):
            tok = ln.strip().strip("【】[]()「」『』")
            if not tok or len(tok) > 12 or not _STANDALONE_LINE_CODE_RE.fullmatch(tok):
                continue
            cls = _classify_code_token(tok)
            if not cls:
                continue
            prev_ln = lines[idx - 1] if idx > 0 else ""
            # 孤零零一行 2024，除非上一行就是"验证码"，否则当成年份
            if _OTP_YEAR_RE.fullmatch(cls[1]) and not _OTP_KEYWORDS_RE.search(prev_ln):
                continue
            _add(cls[0], cls[1], 0.92, "standalone_line")

    # --- Tier 2: 通用扫描（只看主题 + 正文主体，页脚已在上面切掉）---
    full_main = f"{clean_subj}\n{main_body}".strip()
    if full_main:
        # 2A. 纯数字 4-8 位
        for m in _NUMERIC_RUN_RE.finditer(full_main):
            val = m.group(1)
            if _is_address_or_noise_match(full_main, m.start(1), m.end(1), val, strict_year=True):
                continue
            ctx = full_main[max(0, m.start(1) - 55):min(len(full_main), m.end(1) + 55)]
            has_keyword = bool(_OTP_KEYWORDS_RE.search(ctx))
            conf = 0.88 if has_keyword else 0.32
            # 6 位是绝大多数平台的码长，给一点先验
            if len(val) == 6:
                conf += 0.05
            # "验证码：481920" 冒号紧贴，是排版上的强信号
            if re.search(r"[:：]\s*\d", full_main[max(0, m.start(1) - 8):m.end(1)]):
                conf += 0.04
            _add("numeric", val, conf, "numeric_ctx" if has_keyword else "numeric_bare")

        # 2B. 字母数字混合（没有语境就不收，否则每个带数字的品牌词都会中）
        for m in _ALNUM_RUN_RE.finditer(full_main):
            raw_tok = m.group(1)
            if raw_tok.isdigit():
                # 纯数字已经在 2A 处理过，这里再走一遍分类只是白烧 CPU
                continue
            cls = _classify_code_token(raw_tok)
            if not cls or cls[0] != "alnum":
                continue
            ctx = full_main[max(0, m.start(1) - 55):min(len(full_main), m.end(1) + 55)]
            if not _OTP_KEYWORDS_RE.search(ctx):
                continue
            if _is_address_or_noise_match(full_main, m.start(1), m.end(1), cls[1], strict_year=False):
                continue
            # 6-8 位 hex 是常见的一次性码形态（如 eb29380e），比一般混合码更可信
            is_hex = bool(re.fullmatch(r"[0-9a-fA-F]{6,8}", cls[1]))
            _add("alnum", cls[1], 0.86 if is_hex else 0.78, "alnum_ctx")

    links = _collect_links(html, main_body, clean_subj)
    return _rank_codes(hits), links


def extract_candidates(
    *, subject: str = "", text: str = "", html: str = "", max_candidates: int = 5
) -> list[Candidate]:
    """从邮件内容抽验证码候选（含 magic link），按置信度降序。"""
    if max_candidates <= 0:
        return []
    codes, links = _analyze(subject, text, html)
    merged = sorted(codes + links, key=lambda h: (-h.confidence, h.order))[:max_candidates]
    return [Candidate(code=h.code, confidence=h.confidence, kind=h.kind, reason=h.reason) for h in merged]


def best_code(*, subject: str = "", text: str = "", html: str = "", min_confidence: float = 0.5) -> str | None:
    """最高置信度且过阈值的验证码；没有就 None。

    只看 ``numeric`` / ``alnum`` —— magic link 由 ``extract_link`` 负责，
    两者混在一起返回会让调用方拿到一个 URL 当验证码去填表单。
    """
    codes, _ = _analyze(subject, text, html)
    for hit in codes:
        if hit.confidence >= min_confidence:
            return hit.code
    return None


def extract_link(*, subject: str = "", text: str = "", html: str = "") -> str | None:
    """抽「点击验证 / 确认邮箱」这类链接（magic link）；没有就 None。"""
    _, links = _analyze(subject, text, html)
    return links[0].code if links else None
