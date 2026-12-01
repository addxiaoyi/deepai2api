"""离线测试：oneai worker（常量与委派参数）。"""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from oneai_reg import cli  # noqa: E402


def test_base_and_console_constants():
    assert cli.BASE == "https://api.oneaiapikey.com/v1"
    assert "/console/keys" in cli.CONSOLE


def test_parser_exposes_probe_and_signup():
    parser = cli.build_parser()
    args = parser.parse_args(["probe"])
    assert args.func is cli.cmd_probe
    args = parser.parse_args(["signup", "--mail", "{}"])
    assert args.func is cli.cmd_signup
