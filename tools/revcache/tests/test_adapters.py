"""离线测试：revcache 的两个适配器（端点合并 / 选择器链）。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from revcache import adapters, selectors  # noqa: E402

OVERLAY = {
    "line": "gabai",
    "candidates": [
        "/api/keys",
        "/api/keys/create",
        "/api/user/token",
        "/assets/app.js",
        "/api/other",
        "/api/v2/${id}/keys",
    ],
    "selectors": [
        "[data-testid='email-input']",
        "[data-testid='password-input']",
        "[data-testid='submit-button']",
        "#legacy-email",
    ],
    "fields": ["email", "password"],
    "missing": {"selectors": [], "fields": []},
    "updatedAt": "2026-11-29T00:00:00Z",
}


def seed(tmp_path: Path, line: str = "gabai", payload: dict | None = None) -> Path:
    target = tmp_path / "introspect" / f"{line}-overlay.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload or OVERLAY, ensure_ascii=False), encoding="utf-8")
    return target


# ---------------------------------------------------------------- 端点适配


def test_is_key_endpoint_filters_noise():
    assert adapters.is_key_endpoint("/api/keys") is True
    assert adapters.is_key_endpoint("/api/user/token") is True
    assert adapters.is_key_endpoint("/api/other") is False
    assert adapters.is_key_endpoint("/assets/app.js") is False
    assert adapters.is_key_endpoint("/api/v2/${id}/keys") is False
    assert adapters.is_key_endpoint("relative/path") is False


def test_guess_method_prefers_get_for_listings():
    assert adapters.guess_method("/api/keys") == "GET"
    assert adapters.guess_method("/api/keys/create") == "POST"
    assert adapters.guess_method("/api/tokens") == "GET"


def test_endpoints_reads_overlay(tmp_path):
    seed(tmp_path)
    rows = adapters.endpoints("gabai", data_dir=tmp_path)
    assert ("/api/keys", "GET") in rows
    assert ("/api/keys/create", "POST") in rows
    assert all("${" not in path for path, _ in rows)


def test_merge_puts_overlay_first_and_dedupes(tmp_path):
    seed(tmp_path)
    base = (("/api/keys", "GET"), ("/api/legacy-key", "POST"))
    merged = adapters.merge_key_candidates("gabai", base, data_dir=tmp_path)
    assert merged[0][0].startswith("/api/"), "overlay 候选要在最前"
    # 去重：/api/keys GET 只出现一次
    assert sum(1 for path, method in merged if path == "/api/keys" and method == "GET") == 1
    # 原有候选保留
    assert ("/api/legacy-key", "POST") in merged


def test_merge_without_overlay_returns_base(tmp_path):
    base = (("/api/keys", "GET"),)
    assert adapters.merge_key_candidates("nope", base, data_dir=tmp_path) == base


def test_summary_reports_overlay_state(tmp_path):
    seed(tmp_path)
    info = adapters.summary("gabai", data_dir=tmp_path)
    assert info["loaded"] is True
    assert info["candidates"] == len(OVERLAY["candidates"])
    assert any("/api/keys" in row for row in info["keyCandidates"])


# ---------------------------------------------------------------- 选择器适配


def test_selectors_chain_prefers_overlay(tmp_path):
    seed(tmp_path)
    chain = selectors.chain("gabai", ("email",), ("input[type='email']",), data_dir=tmp_path)
    assert chain[0] == "[data-testid='email-input']"
    assert "input[type='email']" in chain
    assert len(chain) == len(set(chain))


def test_selectors_chain_requires_all_needles(tmp_path):
    seed(tmp_path)
    # "email" + "submit" 没有同时命中的锚点 → 退回默认
    chain = selectors.chain("gabai", ("email", "submit"), ("#fallback",), data_dir=tmp_path)
    assert chain == ("#fallback",)


def test_selectors_matches_detects_stale(tmp_path):
    seed(tmp_path)
    assert selectors.matches("gabai", "[data-testid='email-input']", data_dir=tmp_path) is True
    assert selectors.matches("gabai", "#removed-long-ago", data_dir=tmp_path) is False


def test_selectors_summary_lists_useful(tmp_path):
    seed(tmp_path)
    info = selectors.summary("gabai", data_dir=tmp_path)
    assert info["loaded"] is True
    assert any("email" in item for item in info["useful"])


def test_chain_survives_missing_overlay(tmp_path):
    assert selectors.chain("ghost", ("email",), ("#x",), data_dir=tmp_path) == ("#x",)

# ---------------------------------------------------------------- merge_paths


def test_merge_paths_filters_by_pattern(tmp_path):
    seed(tmp_path, "deepai", {
        "line": "deepai",
        "candidates": ["/deepai_code/desktop_auth/exchange/", "/deepai_code/desktop_auth/exchange", "/api/other"],
        "selectors": [],
        "fields": [],
        "updatedAt": "2026-11-29T00:00:00Z",
    })
    rows = adapters.merge_paths("deepai", ("/legacy/exchange/",), r"exchange", data_dir=tmp_path)
    assert rows[0].startswith("/deepai_code/desktop_auth/exchange")
    assert "/legacy/exchange/" in rows
    assert "/api/other" not in rows


def test_merge_paths_without_overlay_returns_base(tmp_path):
    base = ("/v2/sign-up",)
    assert adapters.merge_paths("ghost", base, r"sign-?up", data_dir=tmp_path) == base
