"""Croli 账号导入（``croli.importer``）的离线测试。

为什么用 ``httpx.MockTransport``：
    importer 的全部网络面只有两个：relay/search（用登录 JWT 换网关 Key）和
    读本机 auth.json。前者用 MockTransport 就能在不起服务、不碰真实账号的情况下
    把「怎么挑资源、怎么分类失败」验完；后者用 tmp_path 造文件。

为什么资源选择要单独测：
    relay/search 会回一堆免费资源，选错的后果不是报错而是「拿了个缺核心模型的
    资源」—— 请求能发出去，但每个模型都 404。这种错在线上表现为「号是好的但
    什么都调不动」，极难定位，所以排序规则必须在离线测试里钉死。
"""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

import httpx
import pytest

# 允许直接 `python -m pytest tools/croli/tests`（不设 PYTHONPATH 也能跑）。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from croli.importer import (
    CroliImportError,
    default_auth_files,
    exchange_relay_key,
    import_desktop_account,
    jwt_payload,
)

GATEWAY = "https://ds.croli.net/v1"


# --------------------------------------------------------------------------- 工具


def _b64url(raw: bytes) -> str:
    """无 padding 的 base64url：JWT 的三段都是这个形状。"""
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def make_jwt(payload: dict) -> str:
    """造一个结构合法的 JWT（不签名，importer 只解 payload 不看签名）。"""
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode("utf-8"))
    body = _b64url(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    return f"{header}.{body}.{_b64url(b'fake-signature')}"


def _core_models() -> list[str]:
    """核心模型清单：优先取被测模块自己导出的常量。

    核心清单属于上游事实，不该在测试里抄死。模块没导出时退回参考实现里的
    两个 id（DeepSeek-V4.1-Flash / claude-opus-5.5），保证用例仍能表达意图。
    """
    import croli.importer as importer

    for name in ("CORE_MODEL_IDS", "CORE_MODELS", "CORE_MODEL"):
        value = getattr(importer, name, None)
        if value:
            return list(value)
    return ["DeepSeek-V4.1-Flash", "claude-opus-5.5"]


def _extra_models() -> list[str]:
    """「非核心」模型 id：从模块的 MODEL_SPECS 里去掉核心项，用来拉开匹配数差距。"""
    import croli.importer as importer

    core = set(_core_models())
    specs = getattr(importer, "MODEL_SPECS", None) or []
    ids = [str(item.get("id")) for item in specs if isinstance(item, dict) and item.get("id")]
    extra = [model for model in ids if model not in core]
    return extra or ["gpt-6-luna", "gpt-6.1-sol", "grok-4.6"]


def relay_transport(resources: list[dict], *, status: int = 200, body: dict | None = None):
    """造一个只回 relay/search 的 MockTransport，并记录收到的请求。"""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if body is not None:
            return httpx.Response(status, json=body)
        return httpx.Response(status, json={"resources": resources})

    transport = httpx.MockTransport(handler)
    transport.seen = seen  # type: ignore[attr-defined]
    return transport


def resource(models: list[str], sk: str = "csk_test_key", url: str = GATEWAY) -> dict:
    return {"sk": sk, "url": url, "models": models}


# --------------------------------------------------------------- jwt_payload


def test_jwt_payload_解出_sub_与_exp():
    """uid 来自 JWT 的 ``sub``，过期时间来自 ``exp`` —— 两个都靠这个函数解。"""
    token = make_jwt({"sub": "user_abc", "exp": 1_800_000_000})

    payload = jwt_payload(token)

    assert payload["sub"] == "user_abc"
    assert payload["exp"] == 1_800_000_000


def test_jwt_payload_处理无_padding_的_base64url():
    """真实 JWT 的 payload 段常常没有 ``=`` padding，补不回来就会解出乱码/报错。"""
    # 长度刻意选成 3 的倍数之外，确保测试真的覆盖到缺 padding 的分支。
    token = make_jwt({"sub": "u1", "email": "a@b.co"})

    assert jwt_payload(token)["email"] == "a@b.co"


def test_jwt_payload_解中文声明():
    """payload 里有非 ASCII 时必须是 UTF-8 解码，否则姓名/昵称会变成乱码。"""
    token = make_jwt({"sub": "user_1", "name": "克洛莉"})

    assert jwt_payload(token)["name"] == "克洛莉"


# ----------------------------------------------------------- exchange_relay_key


def test_正常换到网关_key():
    """标准路径：relay/search 回一个覆盖核心模型的资源 → 拿到 sk + endpoint。"""
    token = make_jwt({"sub": "user_1"})
    transport = relay_transport([resource(_core_models(), sk="csk_live_abc")])

    result = exchange_relay_key(token, transport=transport)

    assert result["key"] == "csk_live_abc"
    assert result["endpoint"].rstrip("/") == GATEWAY
    # matched_models 是「这条资源覆盖到的模型列表」，不是数量：
    # 号池要把它原样存下来，面板据此显示「这个号能用哪些模型」。
    assert isinstance(result["matched_models"], list)
    assert set(_core_models()) <= set(result["matched_models"])
    # uid 直接来自 JWT 的 sub，用来和 auth.json 对账是哪个账号。
    assert result["uid"] == "user_1"


def test_换_key_时用_bearer_带上_jwt():
    """relay/search 认的是 Authorization: Bearer <JWT>，漏了这个头就 401。"""
    token = make_jwt({"sub": "user_1"})
    transport = relay_transport([resource(_core_models())])

    exchange_relay_key(token, transport=transport)

    assert transport.seen, "没有发出任何请求"
    request = transport.seen[0]
    assert request.headers.get("authorization") == f"Bearer {token}"


def test_401_映射成_SESSION_EXPIRED():
    """登录态过期是运维最常见的故障：必须给出稳定 code，面板才能提示「重新导入」。"""
    token = make_jwt({"sub": "user_1"})
    transport = relay_transport([], status=401, body={"error": {"message": "token expired"}})

    with pytest.raises(CroliImportError) as excinfo:
        exchange_relay_key(token, transport=transport)

    assert excinfo.value.code == "SESSION_EXPIRED"


def test_只有缺核心模型的资源时返回_NO_RESOURCE():
    """资源列表非空但都不覆盖核心模型 = 没有可用资源。

    这种情况最容易被误判成「导入成功」：Key 拿到了、endpoint 也对，
    但每个请求都会 404 model not found。所以必须是明确的 NO_RESOURCE。
    """
    token = make_jwt({"sub": "user_1"})
    # models 为空：无论核心清单怎么定义，都不可能覆盖。
    transport = relay_transport([resource([], sk="csk_no_models")])

    with pytest.raises(CroliImportError) as excinfo:
        exchange_relay_key(token, transport=transport)

    assert excinfo.value.code == "NO_RESOURCE"


def test_多资源时选匹配数最多的():
    """relay 会给同一用户多个资源，排序错了就会拿最差的那个。

    这里构造「只有核心模型」和「核心模型 + 额外模型」两条资源：
    覆盖越多说明该资源支持的模型越全，应该优先选它。
    """
    token = make_jwt({"sub": "user_1"})
    core = _core_models()
    extras = _extra_models()
    poor = resource(core, sk="csk_poor")
    rich = resource(core + extras, sk="csk_rich")

    # 顺序上把差资源放前面：如果实现只是「取第一个」，这个用例就会失败。
    result = exchange_relay_key(token, transport=relay_transport([poor, rich]))

    assert result["key"] == "csk_rich"
    assert len(result["matched_models"]) > len(core)


def test_匹配数相同时取原始顺序靠前的():
    """模型数打平时必须按响应里的先后取，不能随机挑。

    导入结果要能复现：同一个账号每次导入应该绑到同一条资源上，
    否则排障时「昨天好好的今天换了端点」这种问题根本对不上。
    """
    token = make_jwt({"sub": "user_1"})
    core = _core_models()
    first = resource(core, sk="csk_first")
    second = resource(core, sk="csk_second")

    result = exchange_relay_key(token, transport=relay_transport([first, second]))

    assert result["key"] == "csk_first"


def test_端点不是网关的资源被跳过():
    """非 ds.croli.net 的 url 说明是别家中转，Key 不能拿去当 Croli 用。"""
    token = make_jwt({"sub": "user_1"})
    core = _core_models()
    foreign = resource(core, sk="csk_foreign", url="https://api.example.com/v1")
    good = resource(core, sk="csk_good")

    result = exchange_relay_key(token, transport=relay_transport([foreign, good]))

    assert result["key"] == "csk_good"


# ------------------------------------------------------- import_desktop_account


def test_导入本机_auth_json(tmp_path):
    """端到端：读 auth.json → 换 Key → 返回带 uid 的导入结果。"""
    token = make_jwt({"sub": "user_42", "exp": 1_800_000_000})
    auth_file = tmp_path / "auth.json"
    auth_file.write_text(
        json.dumps({"access_token": token, "refresh_token": "rt_1"}), encoding="utf-8"
    )

    result = import_desktop_account(
        auth_file=str(auth_file),
        transport=relay_transport([resource(_core_models(), sk="csk_imported")]),
    )

    assert (result.get("key") or result.get("apiKey")) == "csk_imported"
    assert result["uid"] == "user_42"


def test_auth_json_缺_access_token_必须报错(tmp_path):
    """文件在但内容不对（没登录 / 结构变了）也必须失败，不能静默返回空 Key。

    错误码落在「登录态不可用」这一桶里：``BAD_TOKEN``（内容缺 token）和
    ``SESSION_EXPIRED``（会话过期）对调用方的处理动作完全一样 —— 让用户去
    客户端重新登录。区分它们只是为了报错信息更准，所以两个都算合格。
    """
    auth_file = tmp_path / "auth.json"
    auth_file.write_text(json.dumps({"refresh_token": "rt_only"}), encoding="utf-8")

    with pytest.raises(CroliImportError) as excinfo:
        import_desktop_account(
            auth_file=str(auth_file),
            transport=relay_transport([resource(_core_models())]),
        )

    assert excinfo.value.code in {"BAD_TOKEN", "SESSION_EXPIRED"}


def test_auth_json_不存在时报错(tmp_path):
    """找不到文件必须是明确异常，而不是返回一个空 dict 让上层以为导入成功。

    CLI 对 FileNotFoundError 单独分类成 AUTH_FILE_MISSING，所以两种异常都算合格。
    """
    with pytest.raises((CroliImportError, FileNotFoundError)):
        import_desktop_account(
            auth_file=str(tmp_path / "missing.json"),
            transport=relay_transport([resource(_core_models())]),
        )


# ------------------------------------------------------------- default_auth_files


def _normalized(paths: list[str]) -> list[str]:
    """统一分隔符并小写，避免 Windows 反斜杠/大小写让断言变脆。"""
    return [str(path).replace("\\", "/").lower() for path in paths]


def test_windows_路径在_appdata_下():
    """官方客户端在 Windows 把 auth.json 写在 ``%APPDATA%\\Croli\\`` 下。"""
    paths = default_auth_files(
        env={"APPDATA": r"C:\Users\tester\AppData\Roaming"},
        platform="win32",
        home=r"C:\Users\tester",
    )

    assert paths, "Windows 下不应返回空列表"
    assert all(str(path).lower().endswith("auth.json") for path in paths)
    assert any(
        path.endswith("appdata/roaming/croli/auth.json") for path in _normalized(paths)
    ), f"没有 APPDATA 下的候选路径：{paths}"


def test_macos_路径在_application_support_下():
    """macOS 走 ``~/Library/Application Support/Croli/auth.json``。"""
    paths = default_auth_files(env={}, platform="darwin", home="/Users/tester")

    assert any(
        path.endswith("library/application support/croli/auth.json")
        for path in _normalized(paths)
    ), f"没有 Application Support 下的候选路径：{paths}"


def test_linux_路径在_xdg_config_下():
    """Linux 默认 ``~/.config/Croli/auth.json``（XDG Base Directory 规范）。"""
    paths = default_auth_files(env={}, platform="linux", home="/home/tester")

    assert any(path.endswith(".config/croli/auth.json") for path in _normalized(paths)), (
        f"没有 XDG 默认目录下的候选路径：{paths}"
    )


def test_xdg_config_home_覆盖默认目录():
    """设了 ``XDG_CONFIG_HOME`` 就必须听它的，否则自定义配置目录的机器永远导不进来。

    这条和 Node 侧 ``defaultCroliAuthFiles`` 的行为对齐：那边 configRoots 里
    明确用 ``XDG_CONFIG_HOME || ~/.config``。Python 侧漏了就会让同一台机器上
    「Node 能导入、Python 导不进」，是最典型的跨语言漂移。
    """
    paths = default_auth_files(
        env={"XDG_CONFIG_HOME": "/custom/cfg"},
        platform="linux",
        home="/home/tester",
    )

    assert any(path.startswith("/custom/cfg/croli/") for path in _normalized(paths)), (
        f"XDG_CONFIG_HOME 没有生效：{paths}"
    )


def test_候选路径无重复且都是字符串():
    """重复路径会让「逐个尝试读文件」白跑一遍，还会让报错里的 tried 列表变噪音。"""
    paths = default_auth_files(env={}, platform="darwin", home="/Users/tester")

    assert all(isinstance(path, str) for path in paths)
    assert len(paths) == len(set(paths))
