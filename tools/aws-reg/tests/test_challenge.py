"""离线测试：AWS 安全验证（WAF 挑战）状态机 + 冷却。"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from aws_reg import challenge as ch  # noqa: E402


class FakePage:
    """可编程的假页面：控制 detect/click 的返回。"""

    def __init__(self, *, has_entry=True, cookie_after=1, frames_after=1):
        self.has_entry = has_entry
        self.cookie_after = cookie_after  # 第几次 detect 后出现 waf cookie
        self.frames_after = frames_after
        self.detects = 0
        self.clicks = 0
        self.waits: list[float] = []

    def evaluate(self, script, arg=None):
        text = str(script)
        # DETECT_JS 里有 document.cookie；CLICK_JS 是函数，用 arg 传文案
        if "document.cookie" not in text:
            if not self.has_entry:
                return {"clicked": False}
            self.clicks += 1
            return {"clicked": True, "text": "Please click verify", "x": 10, "y": 20}
        self.detects += 1
        return {
            "hasEntry": self.has_entry,
            "challengeFrames": ([{"src": "https://x.token.awswaf.com/challenge"}] if self.detects >= self.frames_after else []),
            "hasWafCookie": self.detects >= self.cookie_after,
        }

    def wait_for_timeout(self, ms):
        self.waits.append(ms)
        time.sleep(ms / 1000.0)  # 真等：否则 detect 计数会瞬间跑到 cookie_after


def test_classify_states():
    assert ch.classify({"hasWafCookie": True}) == ch.STATE_PASSED
    assert ch.classify({"challengeFrames": [{"src": "x"}]}) == ch.STATE_PENDING
    assert ch.classify({"hasEntry": True}) == ch.STATE_NONE
    assert ch.classify({}) == ch.STATE_NONE


def test_no_challenge_returns_none_without_clicking():
    page = FakePage(has_entry=False, cookie_after=99, frames_after=99)
    result = ch.solve(page, timeout=1, poll=0.01)
    assert result.state == ch.STATE_NONE
    assert result.clicked is False
    assert result.ok is True


def test_challenge_passes_after_click():
    page = FakePage(has_entry=True, cookie_after=2, frames_after=1)
    result = ch.solve(page, timeout=5, poll=0.01)
    assert result.clicked is True
    assert result.state == ch.STATE_PASSED
    assert result.token is True
    assert result.ok is True
    assert page.clicks == 1


def test_challenge_times_out_as_blocked():
    page = FakePage(has_entry=True, cookie_after=999, frames_after=1)
    result = ch.solve(page, timeout=0.05, poll=0.01)
    assert result.state == ch.STATE_BLOCKED
    assert result.ok is False
    assert result.token is False


def test_require_raises_with_kind():
    blocked = ch.ChallengeResult(state=ch.STATE_BLOCKED)
    try:
        ch.require(blocked)
    except ch.ChallengeError as exc:
        assert exc.kind == "aws_challenge_blocked"
        assert "换出口" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("应抛 ChallengeError")

    ch.require(ch.ChallengeResult(state=ch.STATE_PASSED))  # 不抛


def test_cooldown_roundtrip(tmp_path):
    assert ch.cooldown_remaining(tmp_path) == 0.0

    ch.record_block(tmp_path, seconds=60)
    left = ch.cooldown_remaining(tmp_path)
    assert 0 < left <= 60

    # 过期后归零
    ch.record_block(tmp_path, seconds=0.01)
    time.sleep(0.05)
    assert ch.cooldown_remaining(tmp_path) == 0.0

    ch.clear_cooldown(tmp_path)
    assert ch.cooldown_remaining(tmp_path) == 0.0


def test_result_dict_shape():
    result = ch.ChallengeResult(state=ch.STATE_PASSED, clicked=True, seconds=1.234, token=True)
    payload = result.as_dict()
    assert payload["state"] == ch.STATE_PASSED
    assert payload["clicked"] is True
    assert payload["token"] is True
    assert isinstance(payload["seconds"], float)
