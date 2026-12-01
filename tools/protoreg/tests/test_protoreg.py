"""离线测试：protoreg（spec 校验 / 变量渲染 / 步骤执行 / 导出 / 池）。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from protoreg import engine as E  # noqa: E402
from protoreg import exporters as X  # noqa: E402
from protoreg import spec as S  # noqa: E402
from protoreg.store import Pool  # noqa: E402

SIMPLE = {
    "id": "demo",
    "name": "Demo",
    "base": "https://demo.test",
    "apiBase": "https://api.demo.test/v1",
    "steps": [
        {
            "name": "signup",
            "method": "POST",
            "url": "{base}/register",
            "json": {"email": "{email}", "password": "{password}", "code": "{code}"},
            "save": {"session": "token"},
        },
        {
            "name": "mint",
            "method": "POST",
            "url": "{base}/keys",
            "headers": {"Authorization": "Bearer {session}"},
            "json": {"name": "dcg"},
            "key": "data.key",
        },
    ],
}


def spec_of(payload=None) -> S.SiteSpec:
    return S.SiteSpec.from_dict(payload or SIMPLE)


# ---------------------------------------------------------------- spec


def test_spec_requires_id_and_steps():
    with pytest.raises(S.SpecError):
        S.SiteSpec.from_dict({"name": "x", "steps": []})
    with pytest.raises(S.SpecError):
        S.SiteSpec.from_dict({"id": "x", "steps": []})


def test_spec_requires_a_step_that_produces_key():
    payload = json.loads(json.dumps(SIMPLE))
    payload["steps"][1].pop("key")
    with pytest.raises(S.SpecError) as captured:
        S.SiteSpec.from_dict(payload)
    assert "Key" in str(captured.value)


def test_spec_validate_reports_bad_api_base():
    payload = json.loads(json.dumps(SIMPLE))
    payload["apiBase"] = "ftp://x"
    issues = S.SiteSpec.from_dict(payload).validate()
    assert any("apiBase" in issue for issue in issues)


def test_load_dir_skips_broken_specs(tmp_path):
    (tmp_path / "good.json").write_text(json.dumps(SIMPLE), encoding="utf-8")
    (tmp_path / "bad.json").write_text("{not json", encoding="utf-8")
    specs = S.load_dir(tmp_path)
    assert list(specs) == ["demo"]


# ---------------------------------------------------------------- 渲染/取值


def test_render_replaces_known_and_keeps_unknown():
    out = E.render({"a": "{email}", "b": "{missing}", "c": ["{email}"]}, {"email": "x@y.z"})
    assert out["a"] == "x@y.z"
    assert out["b"] == "{missing}", "未知变量原样保留，便于发现 spec 写错"
    assert out["c"] == ["x@y.z"]


def test_dig_paths():
    payload = {"data": {"key": "k1"}, "items": [{"id": 7}]}
    assert E.dig(payload, "data.key") == "k1"
    assert E.dig(payload, "items[0].id") == 7
    assert E.dig(payload, "nope") is None


def test_missing_vars_lists_code_and_captcha():
    spec = spec_of()
    pending = E.missing_vars(spec, {"email": "a@b.c", "password": "pw", "base": "https://demo.test"})
    assert "code" in pending
    assert "session" not in pending, "session 由 signup 产出，不该算缺失"


def test_dry_run_outputs_urls():
    report = E.dry_run(spec_of())
    assert report["issues"] == []
    assert report["steps"][0]["url"].startswith("https://demo.test/register")
    assert report["steps"][1]["producesKey"] is True


# ---------------------------------------------------------------- 执行


def handler_ok(request: httpx.Request) -> httpx.Response:
    if request.url.path.endswith("/register"):
        body = json.loads(request.content)
        assert body["code"] == "123456", "验证码要被填进去"
        return httpx.Response(200, json={"token": "sess-1"})
    if request.url.path.endswith("/keys"):
        assert request.headers.get("authorization") == "Bearer sess-1", "上一步的变量要串起来"
        return httpx.Response(201, json={"data": {"key": "sk-demo-0000000000"}})
    return httpx.Response(404)


def test_run_happy_path():
    result = E.run(spec_of(), email="a@b.c", password="pw", code_provider=lambda: "123456", transport=httpx.MockTransport(handler_ok))
    assert result.ok is True
    assert result.key == "sk-demo-0000000000"
    assert result.api_base == "https://api.demo.test/v1"
    assert [step["step"] for step in result.steps] == ["signup", "mint"]


def test_run_requires_code_provider():
    with pytest.raises(E.RunError) as captured:
        E.run(spec_of(), email="a@b.c", password="pw", transport=httpx.MockTransport(handler_ok))
    assert captured.value.kind == "protoreg_code_required"


def test_run_reports_step_failure_with_body():
    def handler(request):
        return httpx.Response(409, json={"message": "email already registered"})

    with pytest.raises(E.RunError) as captured:
        E.run(spec_of(), email="a@b.c", password="pw", code_provider=lambda: "1", transport=httpx.MockTransport(handler))
    assert captured.value.kind == "protoreg_step_failed"
    assert captured.value.detail["status"] == 409


def test_run_no_key_in_response():
    def handler(request):
        if request.url.path.endswith("/register"):
            return httpx.Response(200, json={"token": "s"})
        return httpx.Response(200, json={"data": {}})

    with pytest.raises(E.RunError) as captured:
        E.run(spec_of(), email="a@b.c", password="pw", code_provider=lambda: "1", transport=httpx.MockTransport(handler))
    assert captured.value.kind == "protoreg_no_key"


def test_optional_step_failure_is_tolerated():
    payload = json.loads(json.dumps(SIMPLE))
    payload["steps"].insert(
        1,
        {"name": "verify", "method": "POST", "url": "{base}/verify", "json": {"x": 1}, "optional": True},
    )
    spec = S.SiteSpec.from_dict(payload)

    def handler(request):
        if request.url.path.endswith("/verify"):
            return httpx.Response(500)
        return handler_ok(request)

    result = E.run(spec, email="a@b.c", password="pw", code_provider=lambda: "123456", transport=httpx.MockTransport(handler))
    assert result.ok is True
    skipped = [step for step in result.steps if step["step"] == "verify"][0]
    assert skipped["ok"] is False and skipped.get("optional") is True


# ---------------------------------------------------------------- 导出


def exporters_dir() -> Path:
    return HERE.parent / "exporters"


def test_exporters_load_and_render_newapi():
    exporters = X.load_exporters(exporters_dir())
    assert {"new-api", "sub2api", "plain"} <= set(exporters)
    record = {
        "site": "demo",
        "email": "a@b.c",
        "password": "pw",
        "apiKey": "sk-1",
        "apiBase": "https://api.demo.test/v1",
        "models": "m1,m2",
        "group": "default",
        "label": "demo:a@b.c",
    }
    text = exporters["new-api"].render_many([record])
    payload = json.loads(text)
    assert payload["key"] == "sk-1"
    assert payload["base_url"] == "https://api.demo.test/v1"
    assert payload["models"] == "m1,m2"


def test_exporters_render_sub2api_jsonl_and_plain_lines():
    exporters = X.load_exporters(exporters_dir())
    record = {"site": "demo", "email": "a@b.c", "password": "pw", "apiKey": "sk-1", "apiBase": "u", "models": "", "group": "default", "label": "l"}
    line = json.loads(exporters["sub2api"].render_many([record]).strip())
    assert line["access_token"] == "sk-1"
    assert exporters["plain"].render_many([record]).strip() == "sk-1"


def test_export_writes_file(tmp_path):
    exporters = X.load_exporters(exporters_dir())
    target = tmp_path / "out" / "newapi.json"
    written = X.export(exporters["new-api"], [{"site": "d", "email": "e", "apiKey": "k", "apiBase": "u", "models": "", "group": "g", "label": "l"}], target)
    assert Path(written).exists()
    assert json.loads(Path(written).read_text(encoding="utf-8"))["key"] == "k"


# ---------------------------------------------------------------- 池


def test_pool_upsert_and_records(tmp_path):
    pool = Pool(tmp_path / "p.sqlite3")
    try:
        assert pool.add({"site": "demo", "email": "a@b.c", "password": "pw", "apiKey": "sk-1", "apiBase": "u"}) is True
        assert pool.add({"site": "demo", "email": "a@b.c", "apiKey": "sk-2"}) is False, "同 site+email 是更新"
        assert pool.counts()["withKey"] == 1
        records = pool.records()
        assert records[0]["apiKey"] == "sk-2"
        assert records[0]["label"] == "demo:a@b.c"

        pool.fail("demo", "b@b.c", "protoreg_step_failed", "409")
        assert pool.counts()["error"] == 0, "失败的账号还没入池，不计入 error"
        pool.add({"site": "demo", "email": "b@b.c", "password": "pw"})
        pool.fail("demo", "b@b.c", "protoreg_step_failed", "409")
        assert pool.counts()["error"] == 1
    finally:
        pool.close()
