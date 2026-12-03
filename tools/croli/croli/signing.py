"""Croli 设备身份读取与请求签名。

网关（ds.croli.net 免费池）从 2026-11-26 起要求每条请求带官方客户端的设备身份，
四个头：``x-croli-device-id`` / ``x-croli-timestamp`` / ``x-croli-nonce`` /
``x-croli-signature``。设备私钥由官方客户端在登录时注册进系统凭据存储，服务端拿
已登记的公钥验签，所以这里只能「读本机凭据 + 逐请求重签」，不能自造密钥。

为什么单独一个模块：
    client.py 只关心「怎么发请求」，签名属于纯函数式的密码学步骤，和 HTTP 传输
    解耦后可以离线单测（用自己生成的 P-256 密钥验签），不必碰真实凭据存储。

签名串是六行（``\\n`` 连接，末尾不加换行）：

    <METHOD 大写>
    <pathname，不含 query>
    <timestamp，Unix 秒>
    <nonce，16 字节随机数 hex>
    <sha256(请求体原始字节) hex；无 body 时是 sha256(b"") 的 hex>
    <sha256(csk_ 字符串 utf-8) hex>

    签名 = base64url(DER 编码的 ECDSA P-256 / SHA-256)，去掉 ``=`` padding。
    device_id = sha256(0x04 || X(32) || Y(32)) 的 hex。

关于第 6 行（api key）：
    ``sign_headers`` 的签名由外部约定固定为 ``(method, url, body)``，拿不到网关 Key，
    所以 Key 通过三条路注入，优先级：调用参数 > 实例属性 > 环境变量
    （``CROLI_API_KEY`` / ``CROLI_GATEWAY_KEY``）。三条都空时退化成
    ``sha256(b"")``，仍能本地离线验签，但服务端会当成无 Key 请求。

不引入第三方 HTTP / 凭据库：
    Windows 走 ``ctypes`` + ``advapi32``（不拼 PowerShell 字符串，避免引号转义和
    shell 注入面）；macOS/Linux 走系统自带的 ``security`` / ``secret-tool``。
    唯一的第三方依赖是 ``cryptography``（P-256 签名标准库做不了），缺失时抛
    ``DeviceKeyMissing`` 并提示安装命令，让上层能给出可操作的报错。
"""

from __future__ import annotations

import base64
import binascii
import ctypes
import hashlib
import json
import os
import secrets
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

# cryptography 是可选导入：整个模块在纯环境里也要能被 import（比如只跑 CLI 的
# --help），真正需要签名时再报缺依赖，这样错误信息能落到具体动作上。
try:  # pragma: no cover - 取决于运行环境
    from cryptography.exceptions import UnsupportedAlgorithm
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    _CRYPTO_ERROR: Exception | None = None
except Exception as exc:  # pragma: no cover - 取决于运行环境
    _CRYPTO_ERROR = exc

__all__ = [
    "DeviceIdentity",
    "DeviceKeyMissing",
    "build_signing_string",
    "load_device_identity",
    "read_linux_credential",
    "read_macos_credential",
    "read_windows_credential",
]

# 官方客户端在系统凭据存储里用的条目名。Windows 上 target 名带 ``.croli`` 后缀，
# macOS/Linux 上 service=croli + account/username=secret:free-device-key。
WINDOWS_TARGET = "secret:free-device-key.croli"
KEYRING_SERVICE = "croli"
KEYRING_ACCOUNT = "secret:free-device-key"
KEYRING_ACCOUNT_FALLBACK = "free-device-key"

# 缓存路径固定为 ~/.cache/dcg/...（跨平台一致，方便文档和排障时说同一句话）。
CACHE_RELPATH = (".cache", "dcg", "croli-device-key.json")

# 头名集中定义，避免 client.py 里再抄一遍字符串。
HEADER_DEVICE_ID = "x-croli-device-id"
HEADER_TIMESTAMP = "x-croli-timestamp"
HEADER_NONCE = "x-croli-nonce"
HEADER_SIGNATURE = "x-croli-signature"

_EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()


class DeviceKeyMissing(RuntimeError):
    """本机没有可用的 Croli 设备私钥（或私钥不可解析）。

    统一成一个异常类型，是为了让 client.py 只用 ``except DeviceKeyMissing`` 就能把
    「没装客户端 / 没登录 / 钥匙串锁着 / 缺 cryptography」这些情况收敛成一句用户可
    读的提示，而不是散落的 FileNotFoundError / OSError / ValueError。
    """


# ---------------------------------------------------------------------------
# 签名串构造
# ---------------------------------------------------------------------------


def _body_digest(body: bytes | bytearray | memoryview | str | None) -> str:
    """请求体的 sha256 hex；无 body 用空串的 sha256。

    必须是「原始字节」：先序列化成什么就签什么，JSON 重新 dump（键序、空格不同）
    会得到不同摘要，服务端按收到的字节重算就会拒签。
    """
    if body is None:
        return _EMPTY_SHA256
    if isinstance(body, str):  # 宽容一点，调用方传字符串时不至于崩
        body = body.encode("utf-8")
    elif isinstance(body, (bytearray, memoryview)):
        body = bytes(body)
    return hashlib.sha256(body).hexdigest()


def _api_key_digest(api_key: str) -> str:
    """网关 Key（``csk_...``）的 sha256 hex。

    把 Key 摘要进签名串，等价于「这条签名绑定这把 Key」：签名泄露也换不出别的 Key
    的请求，服务端也不用把明文 Key 写进日志比对。
    """
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


def build_signing_string(
    method: str,
    url: str,
    body: bytes | bytearray | memoryview | str | None,
    *,
    timestamp: int,
    nonce: str,
    api_key: str = "",
) -> str:
    """按网关规范拼六行签名串（**末尾不加换行**）。

    单独抽出来是为了可测：给定 timestamp/nonce 就能和参考实现逐字节比对，
    不用去解 base64 猜内容。
    """
    # pathname 必须排除 query：网关按「路径」重建签名串，带上 ?a=b 会直接验签失败。
    # 空 path（``https://host`` 这种）按 HTTP 语义归一成 ``/``。
    path = urlsplit(url).path or "/"
    return "\n".join(
        [
            (method or "GET").upper(),
            path,
            str(int(timestamp)),
            nonce,
            _body_digest(body),
            _api_key_digest(api_key),
        ]
    )


# ---------------------------------------------------------------------------
# 私钥解析
# ---------------------------------------------------------------------------


def _require_crypto() -> None:
    """缺 cryptography 时给出带安装命令的明确异常。"""
    if _CRYPTO_ERROR is None:
        return
    raise DeviceKeyMissing(
        "需要 cryptography 才能做 Croli 设备签名（ECDSA P-256）；"
        "请先安装：pip install cryptography"
        f"（当前导入失败原因：{_CRYPTO_ERROR}）"
    )


def _b64_to_bytes(text: str) -> bytes:
    """把凭据里的 base64 文本还原成字节。

    官方客户端写的是标准 base64，但历史版本/手工导入的条目偶尔是 urlsafe 或丢了
    padding，这里三种都试一遍，省得上层因为一个 ``=`` 报「设备凭据损坏」。
    """
    cleaned = "".join(text.split())
    if not cleaned:
        raise DeviceKeyMissing("设备凭据为空")
    padded = cleaned + "=" * (-len(cleaned) % 4)
    for decoder in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            return decoder(padded)
        except (binascii.Error, ValueError):
            continue
    raise DeviceKeyMissing("设备凭据不是合法的 base64")


def _looks_like_pem(data: bytes) -> bool:
    return b"-----BEGIN" in data[:64]


def _load_private_key(material: str | bytes):
    """把 PEM / DER / base64(PKCS#8) 统一解析成 P-256 私钥对象。

    三种形态都要兼容：macOS/Linux 的 secret 是 PKCS#8 的 base64 文本，Windows 读出来的
    也是 base64（UTF-16LE 解出来之后），而 ``CROLI_DEVICE_KEY_FILE`` 测试用的多半是
    PEM 文本。统一在这里吃掉差异，上层只面对一个私钥对象。
    """
    _require_crypto()

    if isinstance(material, str):
        raw = material.encode("utf-8")
    else:
        raw = bytes(material)
    raw = raw.strip()
    if not raw:
        raise DeviceKeyMissing("设备私钥为空")

    if _looks_like_pem(raw):
        der_or_pem: bytes = raw
        is_pem = True
    else:
        # 非 PEM：可能是 DER，也可能是凭据里那种 base64 文本，两种都试。
        try:
            der_or_pem = _b64_to_bytes(raw.decode("ascii", "strict"))
            is_pem = _looks_like_pem(der_or_pem)
        except (UnicodeDecodeError, DeviceKeyMissing):
            der_or_pem = raw
            is_pem = False

    last_error: Exception | None = None
    for pem_flag, blob in ((is_pem, der_or_pem), (not is_pem, der_or_pem)):
        try:
            if pem_flag:
                return serialization.load_pem_private_key(blob, password=None)
            return serialization.load_der_private_key(blob, password=None)
        except (ValueError, TypeError, UnsupportedAlgorithm) as exc:
            last_error = exc

    raise DeviceKeyMissing(f"无法解析设备私钥（PEM/DER 均失败）：{last_error}")


def _device_id_from_key(private_key) -> str:
    """device_id = sha256(未压缩点 0x04||X||Y) 的 hex。

    用未压缩点而不是 DER/SPKI，是因为服务端登记设备时按这个 65 字节的固定布局算；
    换编码（压缩点、带参数的 SPKI）都会得到不同摘要，直接被判成未注册设备。
    """
    numbers = private_key.public_key().public_numbers()
    point = b"\x04" + numbers.x.to_bytes(32, "big") + numbers.y.to_bytes(32, "big")
    return hashlib.sha256(point).hexdigest()


def _assert_p256(private_key) -> None:
    """曲线必须是 P-256，否则签名长度/格式都对不上网关预期。"""
    if not isinstance(private_key, ec.EllipticCurvePrivateKey):
        raise DeviceKeyMissing("设备私钥不是 EC 私钥")
    if not isinstance(private_key.curve, ec.SECP256R1):
        raise DeviceKeyMissing(f"设备私钥曲线不是 P-256（实际 {private_key.curve.name}）")


# ---------------------------------------------------------------------------
# 设备身份
# ---------------------------------------------------------------------------


class DeviceIdentity:
    """一台已注册设备的身份：私钥 + device_id，负责逐请求出签名头。

    实例是「只读 + 可绑定 Key」的：私钥解析一次复用，``sign_headers`` 只做摘要和
    一次 ECDSA 签名，开销很小，可以挂在长连接客户端上长期持有。
    """

    __slots__ = ("_private_key", "_device_id", "_api_key")

    def __init__(
        self,
        private_key_pem: str | bytes,
        device_id: str = "",
        *,
        api_key: str = "",
    ) -> None:
        self._private_key = _load_private_key(private_key_pem)
        _assert_p256(self._private_key)

        computed = _device_id_from_key(self._private_key)
        # 传进来的 device_id 只是省一次 sha256；和私钥算出来的不一致时以私钥为准，
        # 防止缓存文件串号（换了设备私钥但 device_id 还是旧的）导致签名被拒。
        provided = (device_id or "").strip().lower()
        self._device_id = provided if provided == computed else computed
        self._api_key = api_key or ""

    # -- 基本属性 ---------------------------------------------------------

    @property
    def device_id(self) -> str:
        """64 位 hex，直接作为 ``x-croli-device-id`` 的值。"""
        return self._device_id

    @property
    def api_key(self) -> str:
        return self._api_key

    @api_key.setter
    def api_key(self, value: str) -> None:
        # 允许 client.py 先构造身份、拿到 Key 后再绑定，避免构造函数层层透传。
        self._api_key = value or ""

    @property
    def private_key_pkcs8_b64(self) -> str:
        """PKCS#8 DER 的 base64，正好是缓存文件的存储格式。"""
        der = self._private_key.private_bytes(
            serialization.Encoding.DER,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        return base64.b64encode(der).decode("ascii")

    def with_api_key(self, api_key: str) -> "DeviceIdentity":
        """绑定 Key 的副本，方便在多 Key 并发场景下共享同一把设备私钥。"""
        clone = object.__new__(type(self))
        clone._private_key = self._private_key
        clone._device_id = self._device_id
        clone._api_key = api_key or ""
        return clone

    def __repr__(self) -> str:  # 私钥永不进日志/异常回溯
        return f"DeviceIdentity(device_id={self._device_id[:12]}…, api_key={'set' if self._api_key else 'unset'})"

    # -- 签名 -------------------------------------------------------------

    def _resolve_api_key(self, explicit: str | None) -> str:
        """Key 的取值顺序：显式参数 > 实例绑定 > 环境变量 > 空串。"""
        for candidate in (
            explicit,
            self._api_key,
            os.environ.get("CROLI_API_KEY", ""),
            os.environ.get("CROLI_GATEWAY_KEY", ""),
        ):
            if candidate:
                return candidate
        return ""

    def sign_headers(
        self,
        method: str,
        url: str,
        body: bytes | bytearray | memoryview | str | None,
        api_key: str | None = None,
    ) -> dict[str, str]:
        """返回四个 ``x-croli-*`` 头，直接 merge 进本次请求的 headers。

        ``api_key`` 是可选的第 4 个位置参数：接口约定是 ``(method, url, body)``，
        但第 6 行要签 Key 的摘要，所以既支持调用时传，也支持事先绑在实例上。
        """
        _require_crypto()

        timestamp = int(time.time())
        # nonce 每次重新生成：服务端靠它做防重放，复用会让第二个请求被判重放。
        nonce = secrets.token_bytes(16).hex()
        key = self._resolve_api_key(api_key)

        signing_string = build_signing_string(
            method,
            url,
            body,
            timestamp=timestamp,
            nonce=nonce,
            api_key=key,
        )
        signature = self._private_key.sign(
            signing_string.encode("utf-8"),
            ec.ECDSA(hashes.SHA256()),
        )
        # base64url 且去掉 padding：网关按无 padding 解析，多一个 '=' 就是 400。
        encoded = base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")

        return {
            HEADER_DEVICE_ID: self._device_id,
            HEADER_TIMESTAMP: str(timestamp),
            HEADER_NONCE: nonce,
            HEADER_SIGNATURE: encoded,
        }


# ---------------------------------------------------------------------------
# 平台凭据读取
# ---------------------------------------------------------------------------

# 结构体用 c_uint32 / c_wchar_p 手写，而不是 ctypes.wintypes：这样模块在非 Windows
# 上也能安全 import（wintypes 在某些平台上部分类型不可用）。
class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]


class _CREDENTIAL_ATTRIBUTEW(ctypes.Structure):
    _fields_ = [
        ("Keyword", ctypes.c_wchar_p),
        ("Flags", ctypes.c_uint32),
        ("ValueSize", ctypes.c_uint32),
        ("Value", ctypes.POINTER(ctypes.c_byte)),
    ]


class _CREDENTIALW(ctypes.Structure):
    _fields_ = [
        ("Flags", ctypes.c_uint32),
        ("Type", ctypes.c_uint32),
        ("TargetName", ctypes.c_wchar_p),
        ("Comment", ctypes.c_wchar_p),
        ("LastWritten", _FILETIME),
        ("CredentialBlobSize", ctypes.c_uint32),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_byte)),
        ("Persist", ctypes.c_uint32),
        ("AttributeCount", ctypes.c_uint32),
        ("Attributes", ctypes.POINTER(_CREDENTIAL_ATTRIBUTEW)),
        ("TargetAlias", ctypes.c_wchar_p),
        ("UserName", ctypes.c_wchar_p),
    ]


_CRED_TYPE_GENERIC = 1
_ERROR_NOT_FOUND = 1168


def _decode_windows_blob(blob: bytes) -> str:
    """把 CredentialBlob 解成文本。

    官方客户端按 UTF-16LE 写入，但历史上也有按 UTF-8 写的条目；直接硬解
    UTF-16LE 遇到 UTF-8 内容会得到一堆 ``\\x00`` 夹着的乱码。所以先按 UTF-16LE 解，
    结果「像 base64 或 PEM」才采用，否则退回 UTF-8。
    """
    if not blob:
        return ""
    text = ""
    if len(blob) % 2 == 0:
        try:
            candidate = blob.decode("utf-16-le")
        except UnicodeDecodeError:
            candidate = ""
        stripped = candidate.strip().lstrip("\ufeff")
        if stripped and ("-----BEGIN" in stripped or _is_base64ish(stripped)):
            text = stripped
    if not text:
        try:
            text = blob.decode("utf-8")
        except UnicodeDecodeError:
            text = blob.decode("utf-16-le", "ignore")
    return text.strip().lstrip("\ufeff").strip()


def _is_base64ish(text: str) -> bool:
    allowed = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=_-")
    return bool(text) and all(ch in allowed for ch in text if not ch.isspace())


def read_windows_credential(target: str = WINDOWS_TARGET) -> str | None:
    """用 advapi32 的 CredRead 读设备私钥（返回 base64/PEM 文本，未找到返回 None）。

    为什么不用 ``cmdkey`` / PowerShell：前者不回显 secret，后者要把目标名拼进命令
    字符串，既有引号转义问题，也会在进程列表里留下明文命令。ctypes 直调 API 最干净，
    也不引入第三方库。
    """
    if os.name != "nt":
        return None

    try:
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    except OSError:
        return None

    advapi32.CredReadW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.POINTER(_CREDENTIALW)),
    ]
    advapi32.CredReadW.restype = ctypes.c_int
    advapi32.CredFree.argtypes = [ctypes.c_void_p]
    advapi32.CredFree.restype = None

    cred_ptr = ctypes.POINTER(_CREDENTIALW)()
    ok = advapi32.CredReadW(target, _CRED_TYPE_GENERIC, 0, ctypes.byref(cred_ptr))
    if not ok:
        # 1168 = ERROR_NOT_FOUND：没装客户端/没登录过，属于正常分支，不抛异常。
        return None

    try:
        cred = cred_ptr.contents
        size = int(cred.CredentialBlobSize)
        if size <= 0 or not cred.CredentialBlob:
            return None
        # string_at 按长度拷一份，CredFree 之后指针就失效了。
        blob = ctypes.string_at(cred.CredentialBlob, size)
    finally:
        advapi32.CredFree(cred_ptr)

    text = _decode_windows_blob(blob)
    return text or None


def _run_quiet(argv: list[str], timeout: float = 5.0) -> str | None:
    """跑一个只读查询命令并返回 stdout 文本；任何失败都当成「没找到」。

    凭据存储不可用（钥匙串锁着、没装 secret-tool、DBUS 没连上）是常见的运行时
    状态，不该让整个调用栈炸掉，交给上层决定要不要提示用户。
    """
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    text = proc.stdout.decode("utf-8", "replace").strip()
    return text or None


def read_macos_credential() -> str | None:
    """从登录钥匙串读设备私钥；account 名有个历史变体，读不到时回退。"""
    if not sys.platform.startswith("darwin"):
        return None
    for account in (KEYRING_ACCOUNT, KEYRING_ACCOUNT_FALLBACK):
        text = _run_quiet(
            ["security", "find-generic-password", "-s", KEYRING_SERVICE, "-a", account, "-w"]
        )
        if text:
            return text
    return None


def read_linux_credential() -> str | None:
    """从 Secret Service（gnome-keyring / KWallet）读设备私钥。

    需要已解锁的钥匙串和 ``DBUS_SESSION_BUS_ADDRESS``；``secret-tool`` 来自
    libsecret-tools，缺了就是 None，由上层提示安装。

    条目属性组合不止一种：官方客户端（rust-keyring 那类实现）写 entry 时属性名可能
    是 ``service``/``username``、``application``/``account``，甚至只留 ``target=default``。
    官方写法是 ``service=croli`` + ``username=secret:free-device-key``，所以它排第一；
    其余组合按「越具体越先试」排在后面，全部命中不到才返回 None。
    """
    if not sys.platform.startswith("linux"):
        return None
    lookups = (
        {"service": KEYRING_SERVICE, "username": KEYRING_ACCOUNT},
        {"service": KEYRING_SERVICE, "username": KEYRING_ACCOUNT_FALLBACK},
        {"service": KEYRING_SERVICE, "account": KEYRING_ACCOUNT},
        {"application": KEYRING_SERVICE, "account": KEYRING_ACCOUNT},
        {"application": "rust-keyring", "service": KEYRING_SERVICE, "username": KEYRING_ACCOUNT},
        {"target": "default", "service": KEYRING_SERVICE},
    )
    for attrs in lookups:
        argv = ["secret-tool", "lookup"]
        for key, value in attrs.items():
            argv.extend([key, value])
        text = _run_quiet(argv)
        if text:
            return text
    return None


# ---------------------------------------------------------------------------
# 缓存
# ---------------------------------------------------------------------------


def _default_cache_path() -> Path:
    """``~/.cache/dcg/croli-device-key.json``（路径固定，跨平台一致）。"""
    return Path.home().joinpath(*CACHE_RELPATH)


def _read_cache(path: Path) -> DeviceIdentity | None:
    """读缓存；文件坏了就当没有（不能因为一个残缺 JSON 让整条链路不可用）。"""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    b64 = payload.get("private_key_pkcs8_b64")
    if not isinstance(b64, str) or not b64:
        return None
    try:
        return DeviceIdentity(b64, str(payload.get("device_id") or ""))
    except DeviceKeyMissing:
        return None


def _restrict_mode(path: Path) -> None:
    """把缓存文件收紧成「只有当前用户能读写」（等价 0600）。

    POSIX 上 ``os.chmod(0o600)`` 就是 0600。Windows 的 ``os.chmod`` 只能切只读位，
    0o600 会原样显示成 0o666——真正的访问控制是 ACL，所以那里用 ``icacls`` 去掉继承
    并只授予当前用户。两边都 best-effort：缓存写失败不该中断签名流程。
    """
    try:
        if os.name == "nt":
            user = os.environ.get("USERNAME") or ""
            if user:
                subprocess.run(
                    ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:F"],
                    capture_output=True,
                    timeout=5,
                    check=False,
                )
            return
        os.chmod(path, 0o600)
    except (OSError, subprocess.SubprocessError):
        return


def _write_cache(path: Path, identity: DeviceIdentity) -> None:
    """原子写缓存并收紧权限。

    先写临时文件再 replace：并发调用（多进程同时启动）不会读到写了一半的 JSON。
    ``os.open(..., 0o600)`` 让文件从创建那一刻就是 0600，避免「先 0644 再 chmod」
    之间有个可被其他用户读到的窗口。
    """
    payload = json.dumps(
        {
            "private_key_pkcs8_b64": identity.private_key_pkcs8_b64,
            "device_id": identity.device_id,
        },
        ensure_ascii=False,
    )
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            try:
                os.chmod(path.parent, 0o700)
            except OSError:
                pass  # 目录权限收紧失败不影响可用性
        tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
        finally:
            _restrict_mode(tmp)
        os.replace(tmp, path)
        _restrict_mode(path)
    except OSError:
        # 缓存只是加速/兜底手段，写不进去（只读家目录、容器里无 home）不该中断请求。
        return


# ---------------------------------------------------------------------------
# 统一入口
# ---------------------------------------------------------------------------


def _platform_reader(plat: str) -> Callable[[], str | None] | None:
    if plat.startswith(("win", "nt")):
        return read_windows_credential
    if plat.startswith(("darwin", "mac")):
        return read_macos_credential
    if plat.startswith("linux"):
        return read_linux_credential
    return None


def load_device_identity(
    *,
    cache_file: str = "",
    env: dict | None = None,
    platform: str = "",
) -> DeviceIdentity:
    """按「环境变量文件 → 系统凭据存储 → 本地缓存」的顺序拿到设备身份。

    为什么是这个顺序：
      1. ``CROLI_DEVICE_KEY_FILE`` 是显式覆盖，测试/多设备调试必须最高优先；
      2. 系统凭据存储是唯一权威来源（客户端可能刚重新注册过设备），所以优先于缓存；
      3. 缓存只在凭据存储读不到时兜底——钥匙串没解锁、headless 环境没有
         ``security``/``secret-tool``、容器里没有 DBUS 时，缓存能让签名继续工作。

    ``env`` / ``platform`` 可注入，是为了离线单测能模拟三种平台而不真的跑在对应系统上。
    """
    environ = dict(os.environ) if env is None else dict(env)
    plat = (platform or sys.platform or "").lower()
    cache_path = Path(cache_file).expanduser() if cache_file else _default_cache_path()

    # 1) 显式文件覆盖：PEM 或 DER 都行，读不到就报「路径不对」而不是静默回落。
    key_file = (environ.get("CROLI_DEVICE_KEY_FILE") or "").strip()
    if key_file:
        path = Path(key_file).expanduser()
        try:
            material = path.read_bytes()
        except OSError as exc:
            raise DeviceKeyMissing(f"CROLI_DEVICE_KEY_FILE 指向的文件读不到：{path}（{exc}）") from exc
        # 故意不写缓存：环境变量覆盖通常是测试/临时密钥，写进 ~/.cache 会污染真实设备。
        return DeviceIdentity(material)

    # 2) 系统凭据存储。
    reader = _platform_reader(plat)
    if reader is not None:
        try:
            secret = reader()
        except Exception:
            # 平台 API 的各种运行时异常（ctypes 调用失败、子进程被杀）都当「读不到」，
            # 后面还有缓存兜底，不该在这里中断。
            secret = None
        if secret:
            try:
                identity = DeviceIdentity(secret)
            except DeviceKeyMissing:
                identity = None
            if identity is not None:
                _write_cache(cache_path, identity)
                return identity

    # 3) 缓存兜底。
    cached = _read_cache(cache_path)
    if cached is not None:
        return cached

    raise DeviceKeyMissing(
        "未找到 Croli 设备凭据：请安装并登录一次 Croli 官方客户端"
        f"（Windows 凭据管理器 target={WINDOWS_TARGET}；"
        f"macOS 钥匙串 service={KEYRING_SERVICE}/{KEYRING_ACCOUNT}；"
        f"Linux Secret Service service={KEYRING_SERVICE} username={KEYRING_ACCOUNT}），"
        f"或设置 CROLI_DEVICE_KEY_FILE 指向一个 P-256 私钥文件；缓存路径 {cache_path}"
    )
