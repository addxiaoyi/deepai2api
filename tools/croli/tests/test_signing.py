"""Croli 设备签名（``croli.signing``）的离线测试。

为什么能离线测：
    网关的四个 ``x-croli-*`` 头本质是「对一段规范字符串做 ECDSA P-256/SHA-256 签名」。
    本机凭据存储（Windows Credential Manager / macOS 钥匙串 / secret-tool）只是
    「私钥从哪来」的问题。测试用 ``cryptography`` 现场生成一把 P-256 私钥塞进
    ``DeviceIdentity``，就能把「签名串怎么拼、签名怎么编」这一半完全验证掉，
    不需要装官方客户端，也不需要网络。

为什么不复用 ``build_signing_string`` 做断言：
    被测模块自己拼串、自己验签等于自证。这里的 ``_canonical`` 是按网关规范
    独立重写的一份（六行、``\\n`` 连接、末尾不加换行、pathname 不含 query），
    验签通过才说明「服务端拿同样的规则能验过」。
"""

from __future__ import annotations

import base64
import hashlib
import sys
import time
from pathlib import Path

import pytest

# 允许直接 `python -m pytest tools/croli/tests`（不设 PYTHONPATH 也能跑）。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from croli.signing import DeviceIdentity, DeviceKeyMissing, load_device_identity

# 网关地址带 query，用来同时覆盖「正常签名」和「pathname 不含 query」两件事。
GATEWAY_URL = "https://ds.croli.net/v1/chat/completions?x=1&trace=abc"
GATEWAY_PATH = "/v1/chat/completions"
BODY = b'{"a":1}'
HEADER_NAMES = (
    "x-croli-device-id",
    "x-croli-timestamp",
    "x-croli-nonce",
    "x-croli-signature",
)


# --------------------------------------------------------------------------- 夹具


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch):
    """清掉可能从宿主环境漏进来的网关 Key。

    签名串第 6 行是 ``sha256(csk_ 字符串)``。如果跑测试的机器上恰好导出了
    ``CROLI_API_KEY``，被测代码会把它摘要进去，而本文件的重建用的是空 Key，
    验签就会假失败。测试必须对环境变量无感。
    """
    monkeypatch.delenv("CROLI_API_KEY", raising=False)
    monkeypatch.delenv("CROLI_GATEWAY_KEY", raising=False)


@pytest.fixture()
def private_key():
    """每个用例一把全新的 P-256 私钥：不共享状态，也不会碰到真实设备密钥。"""
    return ec.generate_private_key(ec.SECP256R1())


@pytest.fixture()
def identity(private_key) -> DeviceIdentity:
    pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return DeviceIdentity(pem.decode("ascii"))


# --------------------------------------------------------------------- 验签工具


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical(
    method: str,
    path: str,
    timestamp: str,
    nonce: str,
    body: bytes | None,
    api_key: str = "",
) -> str:
    """按网关规范独立重建六行签名串（末尾不加换行）。"""
    return "\n".join(
        [
            method.upper(),
            path,
            str(timestamp),
            nonce,
            _sha256_hex(b"" if body is None else body),
            _sha256_hex(api_key.encode("utf-8")),
        ]
    )


def _b64url_decode(text: str) -> bytes:
    """签名头是无 padding 的 base64url，解码前要自己补回 ``=``。"""
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _verify(public_key, signature_b64: str, canonical: str) -> None:
    """验签失败会抛 InvalidSignature —— 由 pytest 直接报成用例失败。"""
    public_key.verify(
        _b64url_decode(signature_b64),
        canonical.encode("utf-8"),
        ec.ECDSA(hashes.SHA256()),
    )


# ------------------------------------------------------------------------ 用例


def test_四个设备头齐全(identity):
    """网关缺任何一个头就回 403 missing_signature，所以四个必须同时在。"""
    headers = identity.sign_headers("POST", GATEWAY_URL, BODY)

    missing = [name for name in HEADER_NAMES if name not in headers]
    assert not missing, f"缺少设备头：{missing}（实际：{sorted(headers)}）"
    # 头名必须是小写：HTTP 头名大小写不敏感，但客户端合并字典时会按字符串比较，
    # 大小写不一致会同时出现两个同名头，上游按第一个取就可能取到空值。
    for name in HEADER_NAMES:
        assert headers[name], f"{name} 为空"


def test_device_id_是_64_位_hex(identity, private_key):
    """device_id 必须是 sha256(0x04||X||Y) 的 hex：服务端按这个值登记设备。

    用未压缩点而不是 DER/SPKI，是因为换编码会得到完全不同的摘要，
    结果就是「明明同一把密钥，却被判成未注册设备」。
    """
    numbers = private_key.public_key().public_numbers()
    point = b"\x04" + numbers.x.to_bytes(32, "big") + numbers.y.to_bytes(32, "big")
    expected = _sha256_hex(point)

    assert identity.device_id == expected
    assert len(identity.device_id) == 64
    assert all(ch in "0123456789abcdef" for ch in identity.device_id)


def test_nonce_两次不同(identity):
    """nonce 是防重放的一次性值：复用会让第二个请求被服务端判成 replay。"""
    first = identity.sign_headers("POST", GATEWAY_URL, BODY)
    second = identity.sign_headers("POST", GATEWAY_URL, BODY)

    assert first["x-croli-nonce"] != second["x-croli-nonce"]
    # 16 字节随机数的 hex = 32 字符；短了说明熵不够。
    assert len(first["x-croli-nonce"]) == 32
    # nonce 变了，签名必然跟着变（否则说明签名没覆盖 nonce）。
    assert first["x-croli-signature"] != second["x-croli-signature"]


def test_timestamp_是_10_位数字(identity):
    """timestamp 是 Unix 秒（10 位），不是毫秒；差 1000 倍会被直接拒签。"""
    before = int(time.time())
    headers = identity.sign_headers("POST", GATEWAY_URL, BODY)
    after = int(time.time())

    stamp = headers["x-croli-timestamp"]
    assert stamp.isdigit()
    assert len(stamp) == 10
    assert before - 5 <= int(stamp) <= after + 5


def test_签名可用公钥验签(identity, private_key):
    """核心断言：按六行规范重建签名串后，用公钥能验过这条 DER ECDSA 签名。"""
    headers = identity.sign_headers("POST", GATEWAY_URL, BODY)

    canonical = _canonical(
        "POST",
        GATEWAY_PATH,
        headers["x-croli-timestamp"],
        headers["x-croli-nonce"],
        BODY,
    )
    _verify(private_key.public_key(), headers["x-croli-signature"], canonical)


def test_签名头是_base64url_且不带_padding(identity):
    """网关按无 padding 的 base64url 解析，多一个 ``=`` 就是 400。"""
    signature = identity.sign_headers("POST", GATEWAY_URL, BODY)["x-croli-signature"]

    assert "=" not in signature
    assert "+" not in signature and "/" not in signature
    # 解出来必须是 DER 的 SEQUENCE（0x30），不是 raw r||s 拼串。
    assert _b64url_decode(signature)[:1] == b"\x30"


def test_pathname_不含_query(identity, private_key):
    """带 query 的 URL 签名时只能签 pathname。

    正面：按「无 query」重建能验过；反面：按「带 query」重建必须验不过。
    只做正面断言的话，一个把 query 也拼进去的实现只要自洽也能过，测不出问题。
    """
    headers = identity.sign_headers("GET", GATEWAY_URL, None)

    ok_canonical = _canonical(
        "GET", GATEWAY_PATH, headers["x-croli-timestamp"], headers["x-croli-nonce"], None
    )
    _verify(private_key.public_key(), headers["x-croli-signature"], ok_canonical)

    with_query = _canonical(
        "GET",
        GATEWAY_PATH + "?x=1&trace=abc",
        headers["x-croli-timestamp"],
        headers["x-croli-nonce"],
        None,
    )
    with pytest.raises(InvalidSignature):
        _verify(private_key.public_key(), headers["x-croli-signature"], with_query)


def test_无_body_与空_body_摘要一致(identity, private_key):
    """``None`` 与 ``b""`` 都必须落到 sha256(b"")。

    客户端对 GET（无 body）和空 POST 会传不同的值，如果两种算出不同摘要，
    同一套验签逻辑就得分两个分支，很容易在某一侧漏掉。
    """
    headers_none = identity.sign_headers("GET", GATEWAY_URL, None)
    headers_empty = identity.sign_headers("GET", GATEWAY_URL, b"")

    for headers in (headers_none, headers_empty):
        _verify(
            private_key.public_key(),
            headers["x-croli-signature"],
            _canonical(
                "GET", GATEWAY_PATH, headers["x-croli-timestamp"], headers["x-croli-nonce"], b""
            ),
        )


def test_签名绑定_body_原始字节(identity, private_key):
    """body 一变签名就变：服务端按收到的字节重算摘要，序列化方式不同就会拒签。"""
    headers = identity.sign_headers("POST", GATEWAY_URL, BODY)

    with pytest.raises(InvalidSignature):
        _verify(
            private_key.public_key(),
            headers["x-croli-signature"],
            _canonical(
                "POST",
                GATEWAY_PATH,
                headers["x-croli-timestamp"],
                headers["x-croli-nonce"],
                b'{"a": 1}',  # 只多了一个空格，摘要就不同
            ),
        )


def test_method_大小写归一(identity, private_key):
    """``post`` 与 ``POST`` 必须签出同一条串，否则调用方传小写就全挂。"""
    headers = identity.sign_headers("post", GATEWAY_URL, BODY)

    _verify(
        private_key.public_key(),
        headers["x-croli-signature"],
        _canonical(
            "POST", GATEWAY_PATH, headers["x-croli-timestamp"], headers["x-croli-nonce"], BODY
        ),
    )


def test_坏私钥抛_DeviceKeyMissing():
    """私钥不可解析时必须是 DeviceKeyMissing，上层才好收敛成一句用户可读提示。"""
    with pytest.raises(DeviceKeyMissing):
        DeviceIdentity("-----BEGIN PRIVATE KEY-----\nnot-a-key\n-----END PRIVATE KEY-----")


def test_load_device_identity_读不到时抛_DeviceKeyMissing(tmp_path):
    """没有任何凭据来源时要抛 DeviceKeyMissing，而不是返回 None 让下游 403。

    这里显式给一个不存在的缓存文件，避免测试去读开发机真实家目录里的缓存。
    """
    with pytest.raises(DeviceKeyMissing):
        load_device_identity(
            cache_file=str(tmp_path / "no-such-cache.json"),
            env={},
            platform="linux",
        )


def test_load_device_identity_支持_key_file_覆盖(tmp_path, private_key):
    """``CROLI_DEVICE_KEY_FILE`` 是测试/多设备调试的显式覆盖入口，必须最高优先。

    有它才能在 CI 里跑签名链路而不依赖系统凭据存储。
    """
    key_path = tmp_path / "device-key.pem"
    key_path.write_bytes(
        private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )

    loaded = load_device_identity(
        cache_file=str(tmp_path / "cache.json"),
        env={"CROLI_DEVICE_KEY_FILE": str(key_path)},
        platform="linux",
    )

    numbers = private_key.public_key().public_numbers()
    point = b"\x04" + numbers.x.to_bytes(32, "big") + numbers.y.to_bytes(32, "big")
    assert loaded.device_id == _sha256_hex(point)
    # 覆盖来的密钥不应写进缓存（否则会污染真实设备身份）。
    assert not (tmp_path / "cache.json").exists()
