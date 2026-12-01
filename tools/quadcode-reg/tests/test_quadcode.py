"""离线测试：quadcode_reg（应用本地 API / 实例解析 / 端口发现 / 池记录）。"""

from __future__ import annotations

import sys
from pathlib import Path

import httpx
import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from quadcode_reg import app as A  # noqa: E402


def tr(handler):
    return httpx.MockTransport(handler)


# ---------------------------------------------------------------- ping


def test_ping_ok():
    got = A.ping("http://127.0.0.1:47823", transport=tr(lambda r: httpx.Response(200, json={"status": "ok"})))
    assert got["status"] == "ok"


def test_ping_reports_unhealthy_status():
    with pytest.raises(A.AppError) as captured:
        A.ping("http://x", transport=tr(lambda r: httpx.Response(200, json={"status": "degraded"})))
    assert captured.value.kind == "quadcode_app_unhealthy"


def test_ping_connection_refused_means_app_down():
    def handler(request):
        raise httpx.ConnectError("refused")

    with pytest.raises(A.AppError) as captured:
        A.ping("http://x", transport=tr(handler))
    assert captured.value.kind == "quadcode_app_down"


# ---------------------------------------------------------------- instances


def test_instances_parses_rows_and_ws_token():
    payload = {
        "data": [
            {"name": "proj-a", "host": "127.0.0.1", "port": 47823, "token": "tok-1"},
            {"name": "proj-b", "ws_url": "ws://127.0.0.1:47824/?token=tok-2"},
        ]
    }
    rows = A.instances("http://x", transport=tr(lambda r: httpx.Response(200, json=payload)))
    assert [row.name for row in rows] == ["proj-a", "proj-b"]
    assert rows[0].ws_url == "ws://127.0.0.1:47823/?token=tok-1"
    assert rows[1].port == 47824 and rows[1].token == "tok-2"


def test_instances_requires_auth():
    with pytest.raises(A.AppError) as captured:
        A.instances("http://x", transport=tr(lambda r: httpx.Response(401)))
    assert captured.value.kind == "quadcode_app_unauthorized"


# ---------------------------------------------------------------- 解析/发现


def test_parse_instance_defaults():
    row = A.parse_instance({})
    assert row.host == "127.0.0.1" and row.port == A.DEFAULT_PORT
    assert row.sse_url == f"http://127.0.0.1:{A.DEFAULT_PORT}/sse"


def test_discover_skips_dead_ports():
    def probe(base):
        if base.endswith("47824"):
            return {"status": "ok"}
        raise A.AppError("down", kind="quadcode_app_down")

    found = A.discover([47823, 47824], probe=probe)
    assert [row["base"] for row in found] == ["http://127.0.0.1:47824"]


def test_ws_url_uses_wss_for_remote_host():
    row = A.Instance(name="remote", host="10.0.0.5", port=47823, token="t")
    assert row.ws_url.startswith("wss://10.0.0.5:47823/")


# ---------------------------------------------------------------- 池记录


def test_account_record_shape():
    record = A.account_record("a@b.c", "pw", app_base="http://127.0.0.1:47823", session="sess-1")
    assert record["site"] == "quadcode"
    assert record["apiBase"] == "http://127.0.0.1:47823"
    assert record["apiKey"] == "sess-1"
    assert record["label"] == "quadcode:a@b.c"
