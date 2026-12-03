"""代理使用上报：追加写、脱敏、失败不抛。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from linekit.proxy_report import mask, report


def read_rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_report_appends_one_line(tmp_path):
    target = tmp_path / "report.jsonl"
    assert report("http://u:p@h:1", ok=True, status=200, line="kilo", path=target) is True
    rows = read_rows(target)
    assert len(rows) == 1
    assert rows[0]["ok"] is True
    assert rows[0]["line"] == "kilo"


def test_report_appends_multiple(tmp_path):
    target = tmp_path / "report.jsonl"
    report("http://h:1", ok=True, path=target)
    report("http://h:2", ok=False, error="ECONNRESET", path=target)
    assert len(read_rows(target)) == 2


def test_report_creates_parent_dir(tmp_path):
    target = tmp_path / "nested" / "dir" / "report.jsonl"
    assert report("http://h:1", ok=True, path=target) is True
    assert target.exists()


def test_empty_proxy_is_noop(tmp_path):
    target = tmp_path / "report.jsonl"
    assert report("", ok=True, path=target) is False
    assert not target.exists()


def test_report_does_not_raise_on_bad_path(tmp_path):
    # 传一个目录当文件路径：OSError 被吞掉，返回 False
    assert report("http://h:1", ok=True, path=tmp_path) is False


def test_error_truncated_to_200(tmp_path):
    target = tmp_path / "report.jsonl"
    report("http://h:1", ok=False, error="x" * 500, path=target)
    assert len(read_rows(target)[0]["error"]) == 200


def test_mask_hides_password():
    assert mask("http://user:secret@host:8080") == "http://user:***@host:8080"


def test_mask_without_auth_unchanged():
    assert mask("http://host:8080") == "http://host:8080"


def test_mask_handles_garbage():
    assert mask("") == ""
    assert mask("nonsense") == "nonsense"
