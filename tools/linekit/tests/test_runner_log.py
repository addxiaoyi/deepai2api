"""Runner.log 的调用兼容性。

背景：签名从 `(level, message)` 改成 `(message, *, level=)` 之后，
50 多处调用没跟着改，第一次写日志就 TypeError —— 而它正好在
"未捕获异常" 的处理器里，于是真正的异常被这个 TypeError 盖掉了，
现场只看到 `Runner.log() takes 2 positional arguments but 3 were given`。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from linekit.runner import Runner


class _Recorder:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def __call__(self, payload: dict) -> None:
        self.events.append(payload)


@pytest.fixture()
def runner(tmp_path):
    r = Runner.__new__(Runner)
    r.quiet = True
    r.log_path = tmp_path / "run.log"
    recorder = _Recorder()
    r.emit = recorder
    return r, recorder


def test_two_positional_args_map_to_level_and_message(runner):
    r, rec = runner
    r.log("warn", "出口连续失败")
    assert rec.events[-1] == {"type": "log", "level": "warn", "message": "出口连续失败"}


def test_single_arg_defaults_to_info(runner):
    r, rec = runner
    r.log("单参数")
    assert rec.events[-1]["level"] == "info"
    assert rec.events[-1]["message"] == "单参数"


def test_explicit_level_keyword(runner):
    r, rec = runner
    r.log("显式", level="error")
    assert rec.events[-1] == {"type": "log", "level": "error", "message": "显式"}


def test_writes_to_log_file(runner):
    r, _ = runner
    r.log("info", "落盘")
    assert "落盘" in r.log_path.read_text(encoding="utf-8")


def test_all_runner_files_use_compatible_signature():
    """所有 runner.py 都要有兼容层，否则某条线的第一次日志就会炸。"""
    root = Path(__file__).resolve().parents[2]
    files = list(root.rglob("runner.py"))
    assert files, "没找到 runner.py"
    for path in files:
        text = path.read_text(encoding="utf-8")
        if "def log(self" not in text:
            continue
        assert "*args" in text.split("def log(self", 1)[1].split(")", 1)[0], f"{path} 缺少兼容参数"

def test_key_candidates_empty_does_not_mean_anonymous():
    """agnes 走 create_key 接口，key_candidates 天然为空。

    以前用 `not key_candidates` 判断匿名，结果 agnes 根本不去注册，
    直接写出一个 anon@agnes / apiKey="" 的假账号，还记成功。
    现在匿名必须显式声明。
    """
    from linekit.site import Site

    site = Site(id="x", name="X", base_url="https://x", api_base="https://x/v1", register_path="/api/user/register")
    assert site.key_candidates == ()
    assert site.anonymous is False


def test_pollinations_is_explicitly_anonymous():
    import importlib.util
    from pathlib import Path as _P

    root = _P(__file__).resolve().parents[2]
    path = root / "pollinations-reg" / "pollinations_reg" / "site.py"
    spec = importlib.util.spec_from_file_location("poll_site", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.SITE.anonymous is True

def test_temp_mail_providers_reject_custom_domain():
    """mail.tm 只有自家域名，把站点要求的域名传过去会被 422 拒掉。"""
    from linekit.mailbox import FixedAddress, ImapCatchAll, MailTm, TempmailLol

    assert MailTm.supports_custom_domain is False
    assert TempmailLol.supports_custom_domain is False
    assert ImapCatchAll.supports_custom_domain is True
    assert FixedAddress.supports_custom_domain is True
