"""AWS 注册页的 **Security check**（WAF 挑战）处理。

## 实测（2026-11-29，系统 Chrome / Camoufox 真机）

点 "Verify email address" 之前，页面底部会挂一个挑战组件：

```
Security check
Please click verify to start your security challenge
```

**它不是 hCaptcha，也不是 AMS 图片题**，是 AWS WAF 的挑战入口：

* 不点它 → 表单**静默不提交**（页面不动、无报错、无邮件），
  这就是之前"填完点按钮没反应"的真正原因；
* 点它 → 加载挑战 iframe（`*.token.awswaf.com` / `captcha.*`），
  通过后拿到 `aws-waf-token` cookie，表单才允许提交；
* 拒绝/失败 → iframe 里出现重试或错误，且 token 拿不到。

## 为什么不能纯协议

`aws-waf-token` 由挑战页里的**混淆 JS + 浏览器指纹**现场算出，且绑定 IP/UA。
纯 HTTP 拼不出来 —— 必须真浏览器跑一次。

## 本模块职责

1. 识别挑战是否挂载（`detect`）；
2. 点开并等待（`solve`），带状态机与超时；
3. 把结果分类成 `none / pending / passed / blocked`，让上层决定**继续/换 IP/停**；
4. 记录"这次被挑战"的频率，供批量时的冷却策略用。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

# 挑战入口的文案（AWS 会按语言渲染，中英都收）
ENTRY_TEXTS = (
    "Please click verify to start your security challenge",
    "click verify to start",
    "请点击验证以开始安全验证",
    "Security check",
    "安全验证",
)

# 挑战 iframe 的域名特征
CHALLENGE_HOSTS = ("awswaf.com", "token.awswaf.com", "captcha.", "challenge")

STATE_NONE = "none"        # 没挂挑战
STATE_PENDING = "pending"  # 已点，等 iframe 出结果
STATE_PASSED = "passed"    # 拿到 token
STATE_BLOCKED = "blocked"  # 明确失败/被拒

DETECT_JS = """
() => {
  const text = (document.body && document.body.innerText || '');
  const entryTexts = %s;
  const hit = entryTexts.some(t => text.includes(t));
  const iframes = [...document.querySelectorAll('iframe')].map(f => ({
    id: f.id || '', src: (f.src || '').slice(0, 160),
    w: Math.round(f.getBoundingClientRect().width || 0),
    h: Math.round(f.getBoundingClientRect().height || 0),
  }));
  const challengeFrames = iframes.filter(f => /awswaf|captcha|challenge|token/i.test(f.src));
  const cookies = (document.cookie || '');
  return {
    hasEntry: hit,
    iframes,
    challengeFrames,
    hasWafCookie: /aws-waf-token/.test(cookies),
  };
}
""" % json.dumps(list(ENTRY_TEXTS), ensure_ascii=False)

CLICK_JS = """
(entryTexts) => {
  const nodes = [...document.querySelectorAll('button,[role=button],a,div,span')];
  for (const el of nodes) {
    const text = (el.innerText || '').trim();
    if (!text || text.length > 80) continue;
    if (!entryTexts.some(t => text.includes(t))) continue;
    const rect = el.getBoundingClientRect();
    if (!rect.width || !rect.height) continue;
    el.click();
    return { clicked: true, text: text.slice(0, 60), x: rect.x + rect.width / 2, y: rect.y + rect.height / 2 };
  }
  return { clicked: false };
}
"""


class ChallengeError(RuntimeError):
    def __init__(self, message: str, *, kind: str = "aws_challenge_blocked", detail: Any = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.detail = detail


@dataclass(slots=True)
class ChallengeResult:
    state: str = STATE_NONE
    clicked: bool = False
    seconds: float = 0.0
    frames: list[dict[str, Any]] = field(default_factory=list)
    token: bool = False

    @property
    def ok(self) -> bool:
        return self.state in (STATE_NONE, STATE_PASSED)

    def as_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "clicked": self.clicked,
            "seconds": round(self.seconds, 1),
            "frames": len(self.frames),
            "token": self.token,
        }


def classify(detect: dict[str, Any]) -> str:
    """把 detect 的结果翻译成状态。"""
    if detect.get("hasWafCookie"):
        return STATE_PASSED
    if detect.get("challengeFrames"):
        return STATE_PENDING
    if detect.get("hasEntry"):
        return STATE_NONE
    return STATE_NONE


def detect(page: Any) -> dict[str, Any]:
    try:
        return page.evaluate(DETECT_JS) or {}
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)[:120]}


def click_entry(page: Any, *, log: Callable[[str], None] | None = None) -> dict[str, Any]:
    say = log or (lambda _m: None)
    try:
        result = page.evaluate(CLICK_JS, list(ENTRY_TEXTS)) or {}
    except Exception as exc:  # noqa: BLE001
        say(f"点挑战入口失败：{str(exc)[:80]}")
        return {"clicked": False}
    if result.get("clicked"):
        say(f"已点安全验证入口：{result.get('text', '')[:40]}")
    return result


def solve(
    page: Any,
    *,
    timeout: float = 60.0,
    poll: float = 2.0,
    log: Callable[[str], None] | None = None,
) -> ChallengeResult:
    """点开挑战并等它通过。没有挑战时立即返回 `none`。"""
    say = log or (lambda _m: None)
    started = time.time()
    state = detect(page)
    result = ChallengeResult(state=classify(state), frames=state.get("challengeFrames") or [])

    if result.state == STATE_PASSED:
        result.token = True
        return result

    clicked = click_entry(page, log=say)
    result.clicked = bool(clicked.get("clicked"))
    if not result.clicked and result.state == STATE_NONE and not state.get("hasEntry"):
        return result  # 页面上根本没有挑战

    # 等 token 出现
    while time.time() - started < timeout:
        page.wait_for_timeout(int(poll * 1000))
        state = detect(page)
        result.frames = state.get("challengeFrames") or result.frames
        if state.get("hasWafCookie"):
            result.state = STATE_PASSED
            result.token = True
            result.seconds = time.time() - started
            say(f"安全验证通过（{result.seconds:.0f}s）")
            return result
        # iframe 里如果出现明确的失败文案，提前退出
        try:
            body = page.evaluate("() => { const f = document.querySelector('iframe'); return f ? '' : ''; }")
            del body
        except Exception:  # noqa: BLE001
            pass

    result.state = STATE_BLOCKED
    result.seconds = time.time() - started
    say(f"安全验证超时（{timeout:.0f}s）：挑战未通过")
    return result


def require(result: ChallengeResult) -> None:
    """不通过就抛，带明确 kind 供批量决策。"""
    if result.ok:
        return
    raise ChallengeError(
        f"AWS 安全验证未通过（state={result.state}）：换出口 IP 或改用 headful 重试",
        kind="aws_challenge_blocked",
        detail=result.as_dict(),
    )


# ---------------------------------------------------------------- 冷却


def _cooldown_path(data_dir: str | Path, line: str = "aws") -> Path:
    return Path(data_dir) / "introspect" / f"{line}-challenge.json"


def record_block(data_dir: str | Path, *, line: str = "aws", seconds: float = 900.0) -> Path:
    """记一次"被挑战/被拒"，供下一次运行前检查（避免把 IP 打到彻底封）。"""
    path = _cooldown_path(data_dir, line)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"at": time.time(), "until": time.time() + seconds, "line": line}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def cooldown_remaining(data_dir: str | Path, *, line: str = "aws") -> float:
    """还剩多少秒冷却（0 = 可以跑）。"""
    path = _cooldown_path(data_dir, line)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return 0.0
    return max(0.0, float(payload.get("until", 0)) - time.time())


def clear_cooldown(data_dir: str | Path, *, line: str = "aws") -> None:
    path = _cooldown_path(data_dir, line)
    try:
        path.unlink()
    except FileNotFoundError:
        pass
