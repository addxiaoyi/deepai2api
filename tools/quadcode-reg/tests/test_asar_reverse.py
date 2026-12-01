"""离线测试：asar 容器读写 + 逆向扫描器。"""

from __future__ import annotations

import json
import struct
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from quadcode_reg import asar as A  # noqa: E402
from quadcode_reg import reverse as R  # noqa: E402


def build_asar(path: Path, files: dict[str, bytes]) -> None:
    """按 asar 规范拼一个最小包（用于测试读取器）。"""
    header = {"files": {}}
    offset = 0
    chunks: list[bytes] = []
    for name, payload in files.items():
        header["files"][name] = {"size": len(payload), "offset": str(offset)}
        chunks.append(payload)
        offset += len(payload)
    raw = json.dumps(header).encode()
    json_size = len(raw)
    # 头部 JSON 需要 4 字节对齐；header_size 从 offset 8 起算（含 4 字节 jsonSize 字段）
    pad = (-json_size) % 4
    header_size = 8 + json_size + pad
    blob = struct.pack("<4I", 4, header_size, header_size - 4, json_size) + raw + b"\x00" * pad
    path.write_bytes(blob + b"".join(chunks))


# ---------------------------------------------------------------- asar


def test_asar_roundtrip(tmp_path):
    target = tmp_path / "app.asar"
    build_asar(target, {"a.js": b"console.log(1)", "dir/b.json": b'{"k":2}'})

    header, data_base = A.read_header(target)
    assert "files" in header and data_base > 16

    rows = {row.path: row for row in A.entries(target)}
    assert set(rows) == {"a.js", "dir/b.json"}
    assert A.read_file(target, rows["dir/b.json"]) == b'{"k":2}'


def test_asar_extract_and_summary(tmp_path):
    target = tmp_path / "app.asar"
    build_asar(target, {"a.js": b"x" * 10, "b.css": b"y" * 5})

    out = tmp_path / "out"
    written = A.extract(target, out)
    assert sorted(written) == ["a.js", "b.css"]
    assert (out / "a.js").read_bytes() == b"x" * 10

    only_js = A.extract(target, tmp_path / "out2", suffixes=(".js",))
    assert only_js == ["a.js"]

    info = A.summary(target)
    assert info["files"] == 2
    assert info["bySuffix"][".js"] == 1


def test_asar_rejects_non_asar(tmp_path):
    bad = tmp_path / "bad.asar"
    bad.write_bytes(b"\x00" * 64)
    try:
        A.read_header(bad)
    except A.AsarError as exc:
        assert "不是 asar" in str(exc)
    else:
        raise AssertionError("应该抛 AsarError")


# ---------------------------------------------------------------- 扫描器


def test_reverse_finds_hosts_paths_loopback(tmp_path):
    (tmp_path / "main.js").write_text(
        """
        const api = "https://api.neteragen.ai/engine/v1";
        fetch("https://api.neteragen.ai/engine/v1/health");
        app.listen(47823, () => {});
        const sse = "http://127.0.0.1:47823/sse";
        const ws = "ws://127.0.0.1:47824/?token=abc";
        headers: { Authorization: `Bearer ${token}` }
        const k = "sk-abcdef0123456789";
        """,
        encoding="utf-8",
    )
    result = R.scan(tmp_path)
    data = result.as_dict()
    hosts = dict(data["hosts"])
    assert "api.neteragen.ai" in hosts
    assert hosts["api.neteragen.ai"] >= 2
    assert any("/engine/v1" in path for path, _ in data["paths"])
    assert any("127.0.0.1:47823" in row for row, _ in data["loopback"])
    assert any("127.0.0.1:47824" in row for row, _ in data["loopback"])
    assert any("Bearer" in row for row, _ in data["auth"])
    assert any(secret.startswith("sk-abcdef") for secret, _ in data["secrets"])


def test_reverse_render_and_report(tmp_path):
    (tmp_path / "a.js").write_text('fetch("https://api.example.com/v1/models")', encoding="utf-8")
    result = R.scan(tmp_path)
    text = R.render(result)
    assert "后端主机" in text and "api.example.com" in text

    out = R.write_report(result, tmp_path / "report.json")
    payload = json.loads(Path(out).read_text(encoding="utf-8"))
    assert payload["files"] == 1


def test_reverse_skips_large_files(tmp_path):
    big = tmp_path / "big.js"
    big.write_bytes(b"a" * 200)
    result = R.scan(tmp_path, max_bytes=50)
    assert result.files == 0
