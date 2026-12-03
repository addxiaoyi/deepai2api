"""Croli 号池写入（``croli.registrar``）的离线测试。

为什么这一层值得单独测：
    registrar 是唯一会把数据写进 ``data/croli-pool.json`` 的模块。它写错的后果
    不是「一次请求失败」，而是「整个号池读不出来」或者「面板上同一个号变成两行」。
    所以断言集中在三件事上：
        1. 字段形状（provider 依赖这些键做选号/记账，缺一个就 KeyError 或误判）；
        2. 去重口径（同 apiKey 必须走更新而不是新增）；
        3. 落盘格式（schema + accounts 数组，且写入是原子的）。

为什么全程用 tmp_path：
    真实的号池在 ``data/`` 下，是运维资产。测试碰到它就是「跑一次测试掉一批号」，
    所以每个用例都拿一个临时目录里的空池文件，互不影响。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

# 允许直接 `python -m pytest tools/croli/tests`（不设 PYTHONPATH 也能跑）。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from croli import registrar
from croli.registrar import add_account, import_local_accounts, make_account, mask_key

POOL_SCHEMA = "dcg.pool/croli@1"

# provider 读取时依赖的字段集合。缺任何一个都会让选号/记账走进默认值分支，
# 表现为「号导进来了但永远不被选中」这种很难查的故障。
REQUIRED_FIELDS = (
    "id",
    "label",
    "apiKey",
    "uid",
    "endpoint",
    "models",
    "deviceId",
    "status",
    "createdAt",
)


def imported_result(**overrides) -> dict:
    """importer 的正常返回形状（契约见 importer.py 的 import_desktop_account）。"""
    payload = {
        "key": "csk_abcdefghijklmnop",
        "endpoint": "https://ds.croli.net/v1",
        "uid": "user_1234567890",
        "matched_models": 6,
        "models": ["DeepSeek-V4.1-Flash", "claude-opus-5.5"],
        "expires_at": 1_800_000_000,
        "source": "C:/Users/tester/AppData/Roaming/Croli/auth.json",
    }
    payload.update(overrides)
    return payload


@pytest.fixture(autouse=True)
def _offline_device_identity(monkeypatch):
    """把设备身份读取固定成「读不到」。

    ``import_local_accounts`` 会顺带读一次本机设备 id。真实实现会去碰 Windows
    凭据管理器 / 钥匙串，在 CI 上是「无凭据 + 可能卡住子进程」；而且本机是否装过
    Croli 客户端不该影响号池写入的正确性。这里让它稳定返回空串。
    """
    monkeypatch.setattr(registrar, "load_device_identity", lambda *a, **kw: None)


@pytest.fixture()
def pool_file(tmp_path) -> str:
    """一个还不存在的池文件路径：验证「首次写入会自动建文件 + 建目录」。"""
    return str(tmp_path / "nested" / "croli-pool.json")


def read_pool(pool_path: str) -> dict:
    return json.loads(Path(pool_path).read_text(encoding="utf-8"))


# --------------------------------------------------------------- make_account


def test_make_account_字段齐全():
    """号池条目必须是 provider 能直接吃的完整形状。

    缺字段不会当场报错 —— provider 会用默认值补，然后这个号就永远选不中。
    所以字段完整性必须在这里钉死。
    """
    account = make_account(imported_result(), label="主号", device_id="a" * 64)

    missing = [field for field in REQUIRED_FIELDS if field not in account]
    assert not missing, f"号池条目缺字段：{missing}（实际：{sorted(account)}）"


def test_make_account_保留_apiKey_原文():
    """apiKey 是唯一凭据，任何「顺手 strip 掉中间字符 / 掩码」都会让号废掉。"""
    key = "csk_abcdefghijklmnop"
    account = make_account(imported_result(key=key))

    assert account["apiKey"] == key


def test_make_account_带上_device_id():
    """deviceId 记进池子是为了排障：403 时第一个要核对的就是「这台机器的 id」。"""
    device_id = "b" * 64

    account = make_account(imported_result(), device_id=device_id)

    assert account["deviceId"] == device_id


def test_make_account_默认_label_带_uid_前缀():
    """没给 label 时用 ``croli-{uid 前 8 位}``：面板上一眼能对上是哪个账号。"""
    account = make_account(imported_result(uid="user_1234567890"))

    assert account["label"] == "croli-user_123"


def test_make_account_显式_label_优先():
    """运营在 CLI 传 ``--label`` 时必须覆盖默认名，否则改了等于没改。"""
    account = make_account(imported_result(), label="备用号")

    assert account["label"] == "备用号"


def test_make_account_没有_key_时报错():
    """importer 没换到 Key 就绝不能落池：空 apiKey 的号会让选号器反复选中它再 401。"""
    with pytest.raises(registrar.CroliRegistrarError):
        make_account(imported_result(key=""))


# ----------------------------------------------------------------- add_account


def test_add_account_首次写入_added_为真(pool_file):
    """空池子第一次导入必须是新增。"""
    result = add_account(pool_file, make_account(imported_result()))

    assert result["added"] is True
    assert result["total"] == 1
    assert Path(pool_file).is_file()


def test_add_account_同_apiKey_去重且不新增(pool_file):
    """同一个 apiKey 再导一次 = 同一个账号，必须走更新。

    这条是「面板上出现两行同名号」的唯一防线：Croli 的 csk_ Key 与账号一一对应，
    用 Key 判等就够了，不需要再去比 uid/label。
    """
    first = add_account(pool_file, make_account(imported_result(), label="第一次"))
    second = add_account(pool_file, make_account(imported_result(), label="第二次"))

    assert first["added"] is True
    assert second["added"] is False
    assert second["total"] == 1, "重复导入把号池写成了两条"
    assert len(read_pool(pool_file)["accounts"]) == 1


def test_add_account_重复导入保留原_id(pool_file):
    """重复导入不能换 id：面板历史、lastUsedAt 记账都挂在 id 上。"""
    first = add_account(pool_file, make_account(imported_result()))
    second = add_account(pool_file, make_account(imported_result(), label="改名"))

    assert second["account"]["id"] == first["account"]["id"]
    # 但描述字段要以最新一次为准。
    assert second["account"]["label"] == "改名"


def test_add_account_不同_key_各自成行(pool_file):
    """两个不同账号必须都在池子里，不能因为「已存在一个号」就吞掉第二个。"""
    add_account(pool_file, make_account(imported_result(key="csk_first_key")))
    result = add_account(pool_file, make_account(imported_result(key="csk_second_key")))

    assert result["added"] is True
    assert result["total"] == 2
    keys = {row["apiKey"] for row in read_pool(pool_file)["accounts"]}
    assert keys == {"csk_first_key", "csk_second_key"}


def test_池文件_schema_正确(pool_file):
    """provider 只认 ``dcg.pool/croli@1``；schema 写错等于号池对运行时不可见。"""
    add_account(pool_file, make_account(imported_result()))

    data = read_pool(pool_file)

    assert data["schema"] == POOL_SCHEMA
    assert isinstance(data["accounts"], list) and len(data["accounts"]) == 1


def test_池文件可被_provider_读取(pool_file):
    """写完立刻用真实读取端验证一遍：这是「schema 对不对」最硬的证据。

    只断言 JSON 里有 schema 字段还不够 —— provider 的 _normalize 会补字段、
    也会拒绝 schema 不匹配的文件，让它读一次能同时验证形状和兼容性。
    """
    from croli.provider import CroliPool

    add_account(pool_file, make_account(imported_result()))

    pool = CroliPool(pool_file, autosave=False)
    rows = pool.accounts()

    assert len(rows) == 1
    assert rows[0]["apiKey"] == "csk_abcdefghijklmnop"
    assert not pool.load_error, f"provider 读池报错：{pool.load_error}"


def test_池文件损坏时报错且不覆盖(pool_file):
    """坏 JSON 必须报 POOL_CORRUPT，绝不能「顺手重建空池」把已有号清空。"""
    Path(pool_file).parent.mkdir(parents=True, exist_ok=True)
    Path(pool_file).write_text("{ 这不是 JSON", encoding="utf-8")

    with pytest.raises(registrar.CroliRegistrarError) as excinfo:
        add_account(pool_file, make_account(imported_result()))

    assert excinfo.value.code == "POOL_CORRUPT"
    assert Path(pool_file).read_text(encoding="utf-8") == "{ 这不是 JSON"


def test_写入不留临时文件(pool_file):
    """原子写用同目录 tmp，成功路径必须把它 replace 掉，否则 data/ 里会积垃圾。"""
    add_account(pool_file, make_account(imported_result()))

    leftovers = [p.name for p in Path(pool_file).parent.iterdir() if p.name.endswith(".tmp")]
    assert not leftovers, f"残留临时文件：{leftovers}"
    # 锁文件也必须释放，否则下一次写入要白等 30 秒。
    assert not Path(f"{pool_file}.lock").exists()


# -------------------------------------------------------- import_local_accounts


def test_批量导入统计正确(tmp_path, monkeypatch):
    """``imported`` / ``total`` 是 CLI 的退出码依据（0 个成功就返回非 0）。"""
    auth_file = tmp_path / "auth.json"
    auth_file.write_text("{}", encoding="utf-8")

    monkeypatch.setattr(
        registrar, "import_desktop_account", lambda **kwargs: imported_result()
    )

    result = import_local_accounts(
        str(tmp_path / "pool.json"), auth_files=[str(auth_file)]
    )

    assert result["imported"] == 1
    assert result["total"] == 1
    assert result["failed"] == []


def test_批量导入_单文件失败不拖垮整批(tmp_path, monkeypatch):
    """本机可能同时装了稳定版/内测版：一个 auth.json 过期不该让另一个也导不进来。"""
    good = tmp_path / "good.json"
    bad = tmp_path / "bad.json"
    good.write_text("{}", encoding="utf-8")
    bad.write_text("{}", encoding="utf-8")

    from croli.importer import CroliImportError

    def fake_import(*, auth_file="", transport=None, **kwargs):
        if str(auth_file).endswith("bad.json"):
            raise CroliImportError("登录态已过期", code="SESSION_EXPIRED")
        return imported_result()

    monkeypatch.setattr(registrar, "import_desktop_account", fake_import)

    result = import_local_accounts(
        str(tmp_path / "pool.json"), auth_files=[str(bad), str(good)]
    )

    assert result["imported"] == 1
    assert len(result["failed"]) == 1
    assert result["failed"][0]["error"]


def test_批量导入_重复文件计入_skipped(tmp_path, monkeypatch):
    """同一份登录态导两次：第二次是 skipped 而不是 imported，统计要能区分。"""
    auth_file = tmp_path / "auth.json"
    auth_file.write_text("{}", encoding="utf-8")
    pool = str(tmp_path / "pool.json")

    monkeypatch.setattr(
        registrar, "import_desktop_account", lambda **kwargs: imported_result()
    )

    first = import_local_accounts(pool, auth_files=[str(auth_file)])
    second = import_local_accounts(pool, auth_files=[str(auth_file)])

    assert first["imported"] == 1
    assert second["imported"] == 0
    assert second["skipped"] == 1
    assert second["total"] == 1


# -------------------------------------------------------------------- mask_key


def test_mask_key_不暴露完整_key():
    """面板和日志里出现完整 csk_ 就等于泄了凭据：必须留头留尾、中间隐去。"""
    key = "csk_abcdefghijkl"

    masked = mask_key(key)

    assert masked != key
    assert key not in masked
    # 中间那段不能被原样带出来。
    assert "efghijkl" not in masked


def test_mask_key_保留可辨认的头尾():
    """前 8 位认渠道、后 4 位对号池文件，两头都要留着才好排障。"""
    masked = mask_key("csk_abcdefghijkl")

    assert masked.startswith("csk_abcd")
    assert masked.endswith("ijkl")


def test_mask_key_短_key_全掩():
    """短 Key 若按「前 8 后 4」切，等于原样输出，所以要整体打星。"""
    assert set(mask_key("csk_abc")) == {"*"}


def test_mask_key_空值返回空串():
    """空 Key 不能返回 "None"/"****"，否则面板上会显示出一个假号。"""
    assert mask_key("") == ""
