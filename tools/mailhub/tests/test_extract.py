"""验证码提取引擎回归。

全部离线：不碰网络、不读真实邮箱，输入都是手写的邮件片段。
重点是"不误报" —— 真实注册失败大多不是没抽到码，而是抽到了订单号/邮编/年份。
"""

from __future__ import annotations

import base64
import dataclasses
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mailhub.extract import Candidate, best_code, extract_candidates, extract_link  # noqa: E402


# ---------------------------------------------------------------------------
# 基础形态
# ---------------------------------------------------------------------------


def test_numeric_code_with_keyword():
    """最常见的形态：一句话 + 6 位数字。"""
    out = extract_candidates(
        subject="Verify your email",
        text="Your verification code is 481920. It expires in 10 minutes.",
    )
    assert out, "应该抽到候选"
    assert out[0].code == "481920"
    assert out[0].kind == "numeric"
    assert out[0].confidence >= 0.9
    assert out[0].reason


def test_six_digit_with_keyword_is_top_ranked():
    """6 位数字 + 关键词 = 最高档；4 位年份即便被语境带上也不该反超。"""
    text = "Order 2024 has shipped.\nYour login code: 306914\nThanks."
    out = extract_candidates(text=text)
    assert out[0].code == "306914"
    assert out[0].confidence >= 0.95
    assert best_code(text=text, min_confidence=0.9) == "306914"


def test_alnum_mixed_code():
    """字母数字混合码：必须同时含数字和字母，长度 6-10。"""
    out = extract_candidates(text="Your verification code: A1B2C3D4")
    assert out[0].code == "A1B2C3D4"
    assert out[0].kind == "alnum"
    assert out[0].confidence >= 0.9


def test_hyphenated_alnum_code_in_subject():
    """Apple 风格 XXX-XXX：连字符是码的一部分，不能被拆掉。"""
    code = best_code(subject="I6R-B2W is your verification code", text="Enter it to continue.")
    assert code == "I6R-B2W"


def test_hex_style_code():
    """8 位 hex 是常见的一次性码形态（eb29380e），应能识别且不切出内部数字。"""
    out = extract_candidates(text="Your confirmation code is eb29380e, do not share it.")
    codes = [c.code for c in out]
    assert codes[0] == "eb29380e"
    assert "29380" not in codes, "不该从 hex 码内部切出数字片段"


# ---------------------------------------------------------------------------
# 噪声排除
# ---------------------------------------------------------------------------


def test_footer_fake_code_is_dropped():
    """退订行/地址行之后的内容不参与抽码。"""
    text = (
        "Hi,\n"
        "Your verification code is 481920.\n"
        "Thanks,\n"
        "Example Inc., 2261 Market Street #5245, San Francisco, CA 94114\n"
        "You are receiving this email because you signed up.\n"
        "Unsubscribe · Reference 777888\n"
    )
    codes = [c.code for c in extract_candidates(text=text)]
    assert codes == ["481920"], f"页脚假码漏进来了: {codes}"


def test_copyright_line_code_is_dropped():
    """版权行也是页脚：里面塞的数字一律不收。"""
    text = "Your code is 334455.\n\n© 2024 Example Inc. All rights reserved. 998877\n"
    assert [c.code for c in extract_candidates(text=text)] == ["334455"]


def test_year_is_not_a_code():
    """正文里的年份：没有验证码语境时不能当码。"""
    out = extract_candidates(text="Example Inc. was founded in 2018 and now serves 40 countries.")
    assert out == []


def test_zip_and_phone_are_not_codes():
    """州+邮编、Zip code 标签、电话号码全部排除。"""
    text = (
        "Our office: 2261 Market Street, San Francisco, CA 94114.\n"
        "Zip code: 94107\n"
        "Tel: 5550132\n"
        "Your verification code is 552211.\n"
    )
    codes = [c.code for c in extract_candidates(text=text)]
    for noise in ("94114", "94107", "5550132", "2261"):
        assert noise not in codes, f"{noise} 是地址/邮编/电话，不该进候选"
    assert best_code(text=text) == "552211"


def test_money_is_not_a_code():
    """金额带货币符号，不能当验证码。"""
    text = "Invoice total: $1250 due today.\nYour verification code is 908172.\n"
    codes = [c.code for c in extract_candidates(text=text)]
    assert "1250" not in codes
    assert best_code(text=text) == "908172"


def test_next_line_money_and_phone_do_not_kill_the_code():
    """金额/电话只看同一行：下一行的 $1250、Call us 不能把上一行的真码误杀。"""
    text = "Your verification code is 552211\nInvoice total: $1250\nCall us: 5550132\n"
    out = extract_candidates(text=text)
    assert out and out[0].code == "552211"
    assert "1250" not in [c.code for c in out]
    assert "5550132" not in [c.code for c in out]


def test_css_and_script_numbers_are_ignored():
    """style/script 里的数字（宽度、版本号）不是正文。"""
    html = "<html><head><style>.c{width:123456px}</style><script>var v=778899;</script></head><body>Hello.</body></html>"
    assert extract_candidates(html=html) == []


# ---------------------------------------------------------------------------
# HTML / MIME 清洗
# ---------------------------------------------------------------------------


def test_html_is_converted_to_text():
    """HTML 转纯文本，块级标签保留换行，码不被粘到相邻文字上。"""
    html = """
    <html><head><style>.c{color:red}</style><script>var x=1;</script></head>
    <body>
      <p>Your verification code is</p>
      <div><b>306914</b></div>
      <p>Thanks</p>
    </body></html>
    """
    assert best_code(html=html) == "306914"


def test_code_split_by_inline_tags_is_joined():
    """`<span>I6R</span>-<span>B2W</span>` 转文本后中间会多空格，要能粘回去。"""
    html = "<p>Your verification code:</p><p><span>I6R</span>-<span>B2W</span></p>"
    assert best_code(html=html) == "I6R-B2W"


def test_zero_width_chars_are_stripped():
    """营销邮件会用零宽字符把码"藏"起来，不清掉就匹配不到。"""
    text = "Your verification code is 48\u200b19\u200c20."
    assert best_code(text=text) == "481920"


def test_raw_mime_is_unwrapped():
    """整封原文（RFC822 + base64 + RFC2047 主题）被贴进正文时要先拆包。"""
    body = base64.b64encode("Your verification code is 778899".encode()).decode()
    raw = (
        "MIME-Version: 1.0\n"
        "Subject: =?UTF-8?B?6aqM6K+B56CB?=\n"
        "Content-Type: text/plain; charset=utf-8\n"
        "Content-Transfer-Encoding: base64\n"
        "\n"
        f"{body}\n"
    )
    assert best_code(text=raw) == "778899"


# ---------------------------------------------------------------------------
# 链接
# ---------------------------------------------------------------------------


def test_magic_link_from_html():
    """href 里带 verify + token 的链接。"""
    html = (
        '<p>Click to confirm</p>'
        '<a href="https://app.example.com/auth/verify?token=abc123&amp;uid=42">Confirm</a>'
    )
    assert extract_link(html=html) == "https://app.example.com/auth/verify?token=abc123&uid=42"


def test_magic_link_from_plain_text():
    text = "Confirm your account: https://example.com/confirm?token=zzz999"
    assert extract_link(text=text) == "https://example.com/confirm?token=zzz999"


def test_unsubscribe_link_is_not_magic_link():
    """退订链接也带 uid/token，但不能被当成验证链接。"""
    html = '<a href="https://example.com/unsubscribe?uid=42&amp;token=abc">Unsubscribe</a>'
    assert extract_link(html=html) is None


def test_link_ranks_below_code_in_candidates():
    """候选列表里链接也能出现（kind="link"），但 best_code 只返回码。"""
    html = (
        "<p>Your verification code is 902114</p>"
        '<a href="https://example.com/verify?token=abc123">Verify</a>'
    )
    out = extract_candidates(html=html)
    kinds = {c.kind for c in out}
    assert "numeric" in kinds and "link" in kinds
    assert best_code(html=html) == "902114"


# ---------------------------------------------------------------------------
# 排序 / 去重 / 阈值 / 边界
# ---------------------------------------------------------------------------


def test_subject_code_outranks_body_code():
    """主题前置码(0.99) 高于正文语境码(0.95)。"""
    out = extract_candidates(
        subject="I6R-B2W is your verification code",
        text="Your backup code is 552211.",
    )
    assert len(out) >= 2
    assert out[0].code == "I6R-B2W"
    assert out[0].confidence > out[1].confidence


def test_duplicate_codes_are_deduped():
    text = "Your code is 481920.\nReminder: your code is 481920.\n"
    codes = [c.code for c in extract_candidates(text=text)]
    assert codes.count("481920") == 1


def test_max_candidates_limit():
    text = "code: 111111\ncode: 222222\ncode: 333333\ncode: 444444\n"
    assert len(extract_candidates(text=text, max_candidates=2)) == 2
    assert extract_candidates(text=text, max_candidates=0) == []


def test_confidence_threshold():
    """裸数字只有 0.3x 置信度：默认阈值下不返回，放宽阈值才返回。"""
    text = "Order 552211 shipped."
    assert best_code(text=text) is None
    assert best_code(text=text, min_confidence=0.3) == "552211"


def test_empty_input():
    assert extract_candidates() == []
    assert extract_candidates(subject="", text="", html="") == []
    assert best_code() is None
    assert extract_link() is None


def test_large_single_line_body_is_not_quadratic():
    """回归：噪声判定曾经拿"整行"当窗口，单行大正文会退化成 O(n²)（147KB 跑 77 秒）。

    这里给 10 秒的宽松上限，只为挡住数量级回退，不做精确性能断言。
    """
    import time

    big = "Lorem ipsum dolor sit amet 12345678 consectetur. " * 3000  # 147KB，单行
    start = time.perf_counter()
    extract_candidates(text=big)
    assert time.perf_counter() - start < 10.0


def test_candidate_is_frozen_and_valid():
    cand = Candidate(code="123456", confidence=0.9, kind="numeric", reason="test")
    with pytest.raises(dataclasses.FrozenInstanceError):
        cand.code = "000000"  # type: ignore[misc]

    out = extract_candidates(text="Your verification code is 481920.")
    for item in out:
        assert isinstance(item, Candidate)
        assert 0.0 <= item.confidence <= 1.0
        assert item.kind in {"numeric", "alnum", "link"}
