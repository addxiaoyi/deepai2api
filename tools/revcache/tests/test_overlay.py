"""离线测试：revcache 读 overlay（worker 侧"自动逆向"消费端）。"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from revcache import Overlay, guess_selector_keys, load_overlay, resolve_endpoint, resolve_selector  # noqa: E402

AWS_OVERLAY = {
    "schema": "dcg.introspect-overlay@1",
    "line": "aws",
    "candidates": ["/signup-confirm/create", "/signup", "/signup-confirm/sign-in"],
    "selectors": [
        "#emailAddress",
        "#accountName",
        "#otp",
        "[data-testid='collect-email-submit-button']",
        "[data-testid='verify-email-submit-button']",
        "[data-testid='create-password-submit-button']",
    ],
    "fields": ["emailAddress", "accountName", "password", "otp", "metadata1", "captchaStatusToken"],
    "missing": {"selectors": [], "fields": []},
    "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
}


def write_overlay(tmp_path: Path, payload: dict, line: str = "aws") -> Path:
    target = tmp_path / "introspect" / f"{line}-overlay.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return target


def test_missing_overlay_falls_back_to_defaults(tmp_path):
    overlay = Overlay(tmp_path, "aws")
    assert overlay.loaded is False
    assert overlay.selector("email", "submit", default="DEFAULT") == "DEFAULT"
    assert overlay.candidates == []
    assert overlay.stale() is True


def test_loads_and_resolves_selectors(tmp_path):
    write_overlay(tmp_path, AWS_OVERLAY)
    overlay = Overlay(tmp_path, "aws")
    assert overlay.loaded is True
    assert overlay.selector("email", "submit") == "[data-testid='collect-email-submit-button']"
    assert overlay.selector("verify", "email", "submit") == "[data-testid='verify-email-submit-button']"
    # 自动逆袭抓到的锚点（我们写代码时还不知道的那个）
    assert overlay.selector("create", "password", "submit") == "[data-testid='create-password-submit-button']"
    assert overlay.selector("otp") == "#otp"
    assert overlay.selector("nope", default="#fallback") == "#fallback"


def test_selector_chain_prefers_overlay_then_defaults(tmp_path):
    write_overlay(tmp_path, AWS_OVERLAY)
    overlay = Overlay(tmp_path, "aws")
    chain = overlay.selector_chain("email submit", defaults=["#old", "[data-testid='collect-email-submit-button']"])
    assert chain[0] == "[data-testid='collect-email-submit-button']"
    assert len(chain) == len(set(chain)), "去重"
    assert "#old" in chain


def test_endpoint_resolution(tmp_path):
    write_overlay(tmp_path, AWS_OVERLAY)
    overlay = Overlay(tmp_path, "aws")
    assert overlay.endpoint("signup-confirm", "create") == "/signup-confirm/create"
    assert overlay.endpoint("login", default="/fallback") == "/fallback"
    assert "/signup" in overlay.endpoints()


def test_field_presence_and_missing(tmp_path):
    payload = dict(AWS_OVERLAY)
    payload["missing"] = {"selectors": ["[data-testid='gone']"], "fields": ["metadata1"]}
    write_overlay(tmp_path, payload)
    overlay = Overlay(tmp_path, "aws")
    assert overlay.has_field("emailAddress") is True
    assert overlay.has_field("nope") is False
    assert overlay.field_missing("metadata1") is True, "上游删了 metadata1 必须能看出来"
    assert overlay.field_missing("password") is False


def test_stale_detection(tmp_path):
    payload = dict(AWS_OVERLAY)
    payload["updatedAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 9 * 86400))
    write_overlay(tmp_path, payload)
    overlay = Overlay(tmp_path, "aws")
    assert overlay.stale(7 * 86400) is True
    assert overlay.stale(30 * 86400) is False


def test_corrupt_overlay_degrades_gracefully(tmp_path):
    target = tmp_path / "introspect" / "aws-overlay.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("{not json", encoding="utf-8")
    overlay = Overlay(tmp_path, "aws")
    assert overlay.loaded is False
    assert overlay.error
    assert overlay.selector("email", default="D") == "D"


def test_as_dict_and_helpers(tmp_path):
    write_overlay(tmp_path, AWS_OVERLAY)
    overlay = load_overlay(tmp_path, "aws")
    info = overlay.as_dict()
    assert info["loaded"] is True
    assert info["selectors"] == 6
    assert info["fields"] == 6
    assert info["stale"] is False

    assert resolve_selector(tmp_path, "aws", "create", "password") == "[data-testid='create-password-submit-button']"
    assert resolve_endpoint(tmp_path, "aws", "signup-confirm", "create") == "/signup-confirm/create"
    assert guess_selector_keys("[data-testid='collect-email-submit-button']") == [
        "collect",
        "email",
        "submit",
        "button",
    ]
