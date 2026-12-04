"""复现 sitecustomize 钩子的各条分支。

用 httpx.MockTransport 绕开真实网络。注意：`httpx.Client(proxy=..., transport=...)`
里 proxy 会**覆盖** transport，所以测试改用「子类带 proxy 类属性」的写法 ——
钩子读的就是 `client.proxy`，这样既能打桩又能让它有值可读。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

HOOK_DIR = Path(__file__).resolve().parents[1]

# 子类化客户端：proxy 走类属性，transport 仍是打的桩
PROXIED = '''
class Proxied(httpx.Client):
    proxy = "%s"
'''


def run_child(script: str, report_path: Path, *, with_report: bool = True) -> list[dict]:
    env = {
        **os.environ,
        "PYTHONPATH": str(HOOK_DIR),
        "PYTHONIOENCODING": "utf-8",
    }
    if with_report:
        env["PROXY_REPORT_FILE"] = str(report_path)
    else:
        env.pop("PROXY_REPORT_FILE", None)

    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, env=env, timeout=120)
    assert result.returncode == 0, result.stderr
    if not report_path.exists():
        return []
    return [json.loads(line) for line in report_path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_success_is_reported(tmp_path):
    report = tmp_path / "r.jsonl"
    script = (
        "import httpx\n"
        + (PROXIED % "http://127.0.0.1:8080")
        + "transport = httpx.MockTransport(lambda request: httpx.Response(200, json={}))\n"
        "client = Proxied(transport=transport)\n"
        'client.get("https://example.com/x")\n'
    )
    rows = run_child(script, report)
    assert len(rows) == 1
    assert rows[0]["ok"] is True
    assert rows[0]["proxy"] == "http://127.0.0.1:8080"


def test_403_marks_failure(tmp_path):
    report = tmp_path / "r.jsonl"
    script = (
        "import httpx\n"
        + (PROXIED % "http://1.2.3.4:9")
        + "transport = httpx.MockTransport(lambda request: httpx.Response(403))\n"
        "client = Proxied(transport=transport)\n"
        'client.get("https://example.com/x")\n'
    )
    rows = run_child(script, report)
    assert rows[0]["ok"] is False
    assert "403" in rows[0]["error"]


def test_429_counts_as_ok(tmp_path):
    report = tmp_path / "r.jsonl"
    script = (
        "import httpx\n"
        + (PROXIED % "http://1.2.3.4:9")
        + "transport = httpx.MockTransport(lambda request: httpx.Response(429))\n"
        "client = Proxied(transport=transport)\n"
        'client.get("https://example.com/x")\n'
    )
    rows = run_child(script, report)
    assert rows[0]["ok"] is True, "限流是线路问题，不该算代理坏"


def test_500_counts_as_ok(tmp_path):
    report = tmp_path / "r.jsonl"
    script = (
        "import httpx\n"
        + (PROXIED % "http://1.2.3.4:9")
        + "transport = httpx.MockTransport(lambda request: httpx.Response(500))\n"
        "client = Proxied(transport=transport)\n"
        'client.get("https://example.com/x")\n'
    )
    rows = run_child(script, report)
    assert rows[0]["ok"] is True, "5xx 是目标站的问题，不该赖代理"


def test_transport_error_reported_and_reraised(tmp_path):
    report = tmp_path / "r.jsonl"
    script = (
        "import httpx\n"
        + (PROXIED % "http://1.2.3.4:9")
        + "def boom(request):\n"
        "    raise httpx.ConnectError('refused')\n"
        "client = Proxied(transport=httpx.MockTransport(boom))\n"
        "try:\n"
        '    client.get("https://example.com/x")\n'
        "except httpx.ConnectError:\n"
        '    print("caught")\n'
    )
    rows = run_child(script, report)
    assert len(rows) == 1
    assert rows[0]["ok"] is False
    assert "ConnectError" in rows[0]["error"]


def test_no_proxy_means_no_report(tmp_path):
    report = tmp_path / "r.jsonl"
    script = (
        "import httpx\n"
        "transport = httpx.MockTransport(lambda request: httpx.Response(200, json={}))\n"
        "client = httpx.Client(transport=transport)\n"
        'client.get("https://example.com/x")\n'
    )
    assert run_child(script, report) == []


def test_no_report_file_means_no_write(tmp_path):
    report = tmp_path / "unused.jsonl"
    script = (
        "import httpx\n"
        + (PROXIED % "http://1.2.3.4:9")
        + "transport = httpx.MockTransport(lambda request: httpx.Response(200, json={}))\n"
        "client = Proxied(transport=transport)\n"
        'client.get("https://example.com/x")\n'
    )
    assert run_child(script, report, with_report=False) == []
    assert not report.exists()


def test_hook_does_not_break_plain_imports(tmp_path):
    """sitecustomize 抛异常会让 Python 启动失败，这里确认它什么都不干时也安全。"""
    report = tmp_path / "r.jsonl"
    assert run_child("print('ok')", report) == []