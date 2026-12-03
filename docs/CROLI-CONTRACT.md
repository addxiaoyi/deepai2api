# Croli 接入契约（注册机 / 号池 / 反代）

> 适用：`deepaiapi` 网关侧实现。
> 核对基线：`qaz139688/magpie-croli` v0.1.12（2026-12-03，`package.json` / `src/*.mjs`）。
> 结论先行：**Croli 是「已有账号接入」线，不是可批量注册的线**；详见 §9。

## 0. 速览

| 项 | 值 |
| --- | --- |
| 网关 Base | `https://ds.croli.net/v1` |
| 聊天鉴权 | `Authorization: Bearer csk_...` |
| 额度 | `GET https://ds.croli.net/credits/v1/account/balance` |
| 中转资源 | `GET https://api.croli.net/relay/api/relay/search` |
| 设备签名 | 4 个头，ECDSA P-256 / SHA-256，DER，base64url |
| 核心模型（判活） | `DeepSeek-V4.1-Flash`、`claude-opus-5.5` |
| 账号来源 | Clerk 网页 + 邮箱验证；无公开注册 API |
| 号池 schema（建议） | `dcg.pool/croli@1` |
| 反代路径（建议） | `/croli/v1/*` |
| 下游 Key 前缀（建议） | `sk-dcg-` |

## 1. 契约核对（与 magpie-croli v0.1.12）

### 1.1 与任务契约一致、源码可确认

| 契约项 | 源码位置 | 结论 |
| --- | --- | --- |
| Base `https://ds.croli.net/v1` | `src/croli.mjs` `BASE` | 一致 |
| 额度 `GET https://ds.croli.net/credits/v1/account/balance` | `src/croli.mjs` `CREDITS_BALANCE` | 路径一致 |
| 中转 `GET https://api.croli.net/relay/api/relay/search` | `src/croli.mjs` `RELAY_SEARCH` | 一致 |
| `Authorization: Bearer csk_...` | `src/croli.mjs` `authHeaders()` | 一致 |
| 四个设备头 | `src/device-sign.mjs` `deviceSignHeaders()` | 一致 |
| 六行签名串、末尾无换行 | `src/device-sign.mjs` | 一致，测试锁定 |
| `device_id = sha256(0x04‖X‖Y).hex` | `src/device-sign.mjs` `deviceIdOf()` | 一致 |
| 三平台设备私钥来源 | `src/device-sign.mjs` | 一致，另有回退项 |
| 核心模型两个 | `src/croli.mjs` `CORE_MODEL_IDS` | 一致 |
| 额度响应字段 | `src/croli.mjs` `fetchCredits()` | 一致 |

### 1.2 任务契约与 v0.1.12 源码的差异（落地必须知道）

| 项 | 任务契约 | v0.1.12 源码 | 本契约采用 |
| --- | --- | --- | --- |
| 额度接口鉴权 | `Bearer csk_` | `fetchCredits()` 用的是 `auth.metadata.croliAccessToken`，即 **Clerk access token（JWT）**；纯 `csk_` 模式直接拒绝查询 | **未验证**。实现先按源码走 Clerk JWT；`csk_` 是否也能查，标未验证，不做唯一依赖 |
| User-Agent | 必须完整 Chrome UA | `src/http.mjs` `OFFICIAL_UA` 是完整 **Firefox 140** 串：`Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:140.0) Gecko/20100101 Firefox/140.0`；0.1.10 CHANGELOG 明确「换成官方客户端的 Firefox 140 串」 | 硬要求是**完整浏览器 UA**，禁止 `product/version` 形态。Chrome 按契约保留（现有 Python 实现用 Chrome 142 完整串）；若 403 `TM.00000001` 则回退 Firefox 140（未做 A/B，标未验证） |
| `gpt-6-luna` / `grok-4.6` | 在模型表内 | `MODEL_SPECS` 保留，但 README（2026-11-30）标「已下架，不在目录」；CHANGELOG 0.1.7 记录 `grok-4.6` 直连 `503 No available channel` | 静态表保留，运行时以 `GET /v1/models` 过滤；**不作为判活模型** |
| 设备凭据条目名 | Windows `secret:free-device-key.croli`；macOS/Linux `secret:free-device-key`（macOS 回退 `free-device-key`） | `src/device-sign.mjs` 的 `CREDENTIAL_TARGET` / `KEYCHAIN_ACCOUNTS` 与契约逐字一致；`tools/croli/croli/signing.py` 的 `WINDOWS_TARGET` / `KEYRING_ACCOUNT` 也一致 | 一致，直接采用 |

### 1.3 未验证清单

| 项 | 状态 | 影响 |
| --- | --- | --- |
| 额度接口是否接受 `csk_` | **未验证** | 决定纯 Key 模式能否显示额度 |
| Chrome UA 与 Firefox 140 UA 是否等效 | **未验证** | 只影响 UA 选择，不影响签名 |
| `x-croli-timestamp` 的服务端容差窗口 | **未验证** | 本机时钟必须 NTP 对齐；建议偏差 < 60s |
| `/v1/messages`、`/v1/responses` 是否在插件转发路径稳定可用 | 源码/probe 可见，**未实测** | 只做扩展端点，不列入首版 |
| 429 是否带 `Retry-After` | **未验证** | 无该头时按 5s → 20s → 20s 退避 |
| 上游每账号并发上限 | **未验证** | 建议每账号 2–4，先小后大 |
| `nextResetAt` / `endsAt` 时间格式 | **未验证** | 原样透传，不解析为唯一真源 |
| 设备私钥与账号/机器的绑定粒度 | 源码行为推断，**未验证** | 号池必须按「账号 + 设备私钥」成对保存 |
| 403 `User has been banned` 的精确阈值 | README 仅记「约 30 次请求」 | 判活必须低频 |

## 2. 端点表

### 2.1 网关与接入端点

| # | 方法 | URL | 鉴权 | 设备签名 | 用途 | 验证状态 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | `GET` | `https://ds.croli.net/v1/models` | `Bearer csk_` | **必需** | 活模型目录，返回 `{data:[{id,...}]}` | 源码 + 0.1.10 实测 |
| 2 | `POST` | `https://ds.croli.net/v1/chat/completions` | `Bearer csk_` | **必需** | OpenAI Chat Completions，流式/非流式 | 源码 + 实测 |
| 3 | `POST` | `https://ds.croli.net/v1/messages` | `Bearer csk_`（probe 另带 `x-api-key`、`anthropic-version`） | **必需** | Anthropic Messages 形状 | 源码可见，**未实测** |
| 4 | `POST` | `https://ds.croli.net/v1/responses` | `Bearer csk_` | **必需** | OpenAI Responses 形状 | 源码可见，**未实测** |
| 5 | `GET` | `https://ds.croli.net/credits/v1/account/balance` | 契约写 `Bearer csk_`；源码用 Clerk JWT | 源码未带 | 额度 / 试用额度 | 路径一致，鉴权**未验证** |
| 6 | `GET` | `https://api.croli.net/relay/api/relay/search` | `Bearer <Clerk JWT>` | 源码未带 | 换 `csk_` 资源列表 | 源码确认 |

### 2.2 账户侧接口（magpie 插件在用，网关非必需）

| 方法 | URL | 鉴权 | 用途 | 验证状态 |
| --- | --- | --- | --- | --- |
| `GET` | `https://ds.croli.net/credits/v1/ops/home` | Clerk JWT | 签到 / 每日任务状态 | 源码可见，未实测 |
| `POST` | `https://ds.croli.net/credits/v1/ops/checkin` | Clerk JWT | 每日签到 | 源码可见，未实测 |
| `POST` | `https://ds.croli.net/credits/v1/ops/events` | Clerk JWT | 每日首聊事件上报 | 源码可见，未实测 |
| `POST` | `https://ds.croli.net/credits/v1/invite/code` | Clerk JWT | 邀请码，body `{"rotate":false}` | 源码可见，未实测 |
| `GET` | `https://ds.croli.net/credits/v1/invite/list?limit=1` | Clerk JWT | 邀请统计 | 源码可见，未实测 |
| `POST` | `https://clerk.croli.net/oauth/token` | 表单：`grant_type`、`client_id`、`refresh_token` | Clerk 会话续期 | 源码可见，未实测 |

> 账户侧接口只用于「额度 / 签到 / 邀请」；**不参与反代链路**。没有 Clerk JWT 时，`csk_` 聊天不受影响。

### 2.3 通用请求头

| 头 | 值 | 适用 |
| --- | --- | --- |
| `authorization` | `Bearer csk_...` | 所有网关请求 |
| `user-agent` | 完整浏览器 UA，见 §1.2 | 所有请求（含 relay / 额度） |
| `accept` | `application/json` | 所有请求 |
| `content-type` | `application/json` | 有 JSON body 时 |
| `x-api-key` | `csk_...` | 仅 `/v1/messages` 的 probe 路径；不是主鉴权 |
| `anthropic-version` | `2023-06-01` | 仅 `/v1/messages`，probe 用 |
| `x-croli-device-id` / `x-croli-timestamp` / `x-croli-nonce` / `x-croli-signature` | 见 §4 | 所有 `ds.croli.net/v1/*` 请求 |

## 3. 鉴权模型

### 3.1 两种凭据不能混用

| 凭据 | 形状 | 用在哪 | 生命周期 |
| --- | --- | --- | --- |
| 网关 Key `csk_` | 以 `csk_` 开头 | `/v1/models`、`/v1/chat/completions` 等模型请求 | 源码未返回 TTL；被吊销/轮换后重新导入 |
| Clerk access token | `eyJ...` 三段 JWT | `relay/search`、额度、签到、邀请 | 有 `exp`；用 `refresh_token` 续期 |

关键行为（源码 `src/croli.mjs`）：

- `assertKey()` 遇到 JWT 形态（`/^eyJ[A-Za-z0-9_-]+\./`）会抛 **401 `sign_in_required`**，文案是「这里需要 csk_ 网关 Key，不是 Croli 登录 JWT」。
- `cleanSecret()` 会 trim、拒绝长度 > 4096 或含控制字符的值。
- 纯 API Key 模式没有 Clerk JWT，因此**不读额度、不签到、不生成邀请**；聊天不受影响。
- 额度 JWT 过期只报 **401 `session_expired`**（文案「保存的 API Key 仍可继续调用」），**不能**据此把网关 Key 标死。
- magpie 的 `credential.mjs` 只是宿主抽象：`rawCredentialOf()` 按 `auth.access → auth.key → auth.token` 取原始凭据，`uidOf()` 优先用 `refresh` 的 12 位 SHA-256 指纹做账号标识。网关导入插件导出数据时，要取 `access` 字段才是 `csk_`，不要把 `refresh` 当聊天 Key。

### 3.2 本机登录态 `auth.json`

| 平台 | 候选路径（按序） |
| --- | --- |
| Windows | `%APPDATA%\Croli\auth.json` → `%APPDATA%\croli\auth.json` |
| macOS | `~/Library/Application Support/Croli/auth.json` → `.../croli/auth.json` |
| Linux | `$XDG_CONFIG_HOME/Croli/auth.json`（默认 `~/.config/Croli/auth.json`）→ 小写目录回退 |
| 通用覆盖 | 环境变量 `CROLI_AUTH_FILE` 指定单文件 |

字段：`access_token`（Clerk JWT）、`refresh_token`、`expires_at`（Unix 秒）。`access_token` 的 JWT `sub` 即账号 `uid`。文件只读，绝不回写官方客户端目录。

### 3.3 relay search 选 Key 算法（按源码逐条）

```
resources = response.resources ?? []
for each resource:
    sk       = trim(resource.sk ?? resource.apiKey)
    endpoint = trimTrailingSlash(resource.url ?? resource.endpoint ?? "")
    models   = Array.isArray(resource.models) ? resource.models : []
    coreHits = count(CORE_MODEL_IDS ∩ models)          # DeepSeek-V4.1-Flash / claude-opus-5.5
    allHits  = count(MODEL_SPECS ∩ models)
filter: sk 非空 && endpoint === "https://ds.croli.net/v1" && coreHits === 2
sort:   allHits 降序
select: 第一条
无候选 → 404 model_not_found「免费资源中没有可用的 Croli 网关 Key（缺核心模型）」
```

要点：

- 只接受 `url`/`endpoint` 恰好是 `https://ds.croli.net/v1` 的资源；别的网关地址直接跳过。
- `models` 必须同时覆盖两个核心模型；其余模型只参与排序，不参与判活。
- `sk` 可能是 `resource.sk` 或 `resource.apiKey`；响应字段名以实际返回为准。

### 3.4 额度响应

```json
{
  "balance": 12345,
  "trial": {
    "active": true,
    "dailyLimitCredits": 1000,
    "usedCredits": 200,
    "remainingCredits": 800,
    "nextResetAt": "2026-12-04T00:00:00.000Z",
    "endsAt": "2026-12-31T00:00:00.000Z"
  }
}
```

| 字段 | 处理 |
| --- | --- |
| `balance` | `Number()` 后可计算即有效；无效 → 502 `upstream_error` |
| `trial.active !== true` | 视为无试用，返回 `null` |
| `trial.*` | 数值字段转 Number；时间字段原样透传（格式未验证） |

## 4. 设备签名

### 4.1 四个头

| 头 | 值 |
| --- | --- |
| `x-croli-device-id` | `sha256(0x04‖X‖Y).hex`，64 位小写 hex |
| `x-croli-timestamp` | Unix 秒，字符串；`Math.floor(Date.now()/1000)` |
| `x-croli-nonce` | 16 字节随机数的 hex，32 字符，每次请求重新生成 |
| `x-croli-signature` | `base64url(DER(ECDSA-P256-SHA256(canonical)))`，无 padding |

缺头 → `403` + 响应头 `x-croli-device-auth: missing_signature`；签名串不对 → `bad_signature`。

### 4.2 六行签名串

`\n` 连接，**末尾不加换行**：

```text
METHOD（大写）
pathname（不含 query）
timestamp（Unix 秒）
nonce（16 字节随机 hex，32 字符）
sha256(请求体原始字节).hex
sha256(csk_ 字符串).hex
```

示例（固定向量，来自 `tests/device-sign.test.mjs`）：

```text
POST
/v1/chat/completions
1700000000
0123456789abcdef0123456789abcdef
<sha256(body bytes)>
<sha256("csk_test")>
```

### 4.3 算法步骤

1. 读取 PKCS#8 base64（见 §4.4），`base64.b64decode` → `load_der_private_key`。
2. 取公钥未压缩点 `0x04‖X‖Y`，`sha256(...).hexdigest()` = `device_id`。
3. `timestamp = int(time.time())`；`nonce = secrets.token_hex(16)`。
4. `body_bytes`：GET 用空字节；POST 用**实际发送的原始字节**（不是 Python `str` 长度）。
5. 按 §4.2 拼 `canonical`，UTF-8 编码。
6. `signature = private_key.sign(canonical, ec.ECDSA(hashes.SHA256()))`，Python 返回的就是 DER。
7. `base64.urlsafe_b64encode(signature).rstrip(b"=")`。
8. 四个头一起发；不要只发其中一部分。

### 4.4 设备私钥来源

| 平台 | 位置 | 读取方式 |
| --- | --- | --- |
| Windows | 凭据管理器 target `secret:free-device-key.croli` | `CredReadW(target, 1, 0)`；`CredentialBlob` 是 **UTF-16LE 文本**，内容为 PKCS#8 base64 |
| macOS | 登录钥匙串 `service=croli` | `security find-generic-password -s croli -a secret:free-device-key -w`；回退 account `free-device-key` |
| Linux | Secret Service（gnome-keyring / KWallet） | `secret-tool lookup service croli username secret:free-device-key`；源码另试 `target=default`、`application=rust-keyring`、`account=...` 等组合 |

补充：

- base64 内容通常以 `M` 开头（PKCS#8 DER 的 Base64 前缀 `MII...`）；magpie 源码用 `startsWith("M")` 做初步过滤。本地实现更宽松：PEM / DER / base64(PKCS#8) 三种都试，并兼容 urlsafe 与丢 padding。
- 读取优先级（本地 `tools/croli/croli/signing.py` 已实现）：`CROLI_DEVICE_KEY_FILE` 显式文件 → 系统凭据存储 → 本地缓存。显式文件覆盖时**不写缓存**，避免测试密钥污染真实设备。
- 缓存路径两套：magpie 插件写 `~/.cache/magpie/croli-device-key.json`，本地 Python 实现写 `~/.cache/dcg/croli-device-key.json`，字段分别是 `{pkcs8, deviceId}` 与 `{private_key_pkcs8_b64, device_id}`。**都是明文私钥**，必须按 secret 处理。
- **条目名已三方核对一致**：契约、magpie `src/device-sign.mjs`、本地 `tools/croli/croli/signing.py` 的 `WINDOWS_TARGET` / `KEYRING_ACCOUNT` 是同一组字面量（Windows 带 `.croli` 后缀，macOS/Linux 不带）。若某台机器读不到，先用 `CredReadW` 枚举或 `secret-tool search service croli` 看实际条目，不要凭猜测改名。
- `CROLI_DEVICE_KEY_DISABLE=1` 是 magpie 插件的测试开关，仅用于 CI；不要在生产打开。
- 无法自己生成 P-256 私钥冒充设备：服务端会校验设备公钥是否由官方客户端注册过（README 明确说明）。

### 4.5 可运行 Python 示例（仅文档示例，不落文件）

```python
# -*- coding: utf-8 -*-
# pip install cryptography  （Python 3.10+）
import base64
import ctypes
import hashlib
import json
import secrets
import subprocess
import sys
import time
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

BASE = "https://ds.croli.net/v1"
# 契约要求完整 Chrome UA；v0.1.12 实测常量是 Firefox/140.0，见 §1.2
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36")


def _read_windows_credential(target="secret:free-device-key.croli"):
    from ctypes import wintypes

    class _FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD),
                    ("dwHighDateTime", wintypes.DWORD)]

    class _CREDENTIAL(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", _FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi32.CredReadW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        ctypes.POINTER(ctypes.POINTER(_CREDENTIAL)),
    ]
    advapi32.CredReadW.restype = wintypes.BOOL
    advapi32.CredFree.argtypes = [ctypes.c_void_p]
    ptr = ctypes.POINTER(_CREDENTIAL)()
    if not advapi32.CredReadW(target, 1, 0, ctypes.byref(ptr)):
        raise OSError(ctypes.get_last_error(), "CredReadW failed")
    try:
        cred = ptr.contents
        blob = ctypes.string_at(cred.CredentialBlob, cred.CredentialBlobSize)
        return blob.decode("utf-16-le").strip()
    finally:
        advapi32.CredFree(ctypes.cast(ptr, ctypes.c_void_p))


def load_pkcs8_b64():
    if sys.platform == "win32":
        return _read_windows_credential()
    if sys.platform == "darwin":
        for account in ("secret:free-device-key", "free-device-key"):
            try:
                return subprocess.check_output(
                    ["security", "find-generic-password", "-s", "croli",
                     "-a", account, "-w"],
                    text=True, stderr=subprocess.DEVNULL,
                ).strip()
            except subprocess.CalledProcessError:
                continue
        raise RuntimeError("macOS 钥匙串没有 croli 设备私钥")
    return subprocess.check_output(
        ["secret-tool", "lookup", "service", "croli",
         "username", "secret:free-device-key"],
        text=True,
    ).strip()


def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def device_identity():
    pkcs8 = base64.b64decode(load_pkcs8_b64())
    private_key = serialization.load_der_private_key(pkcs8, password=None)
    public_key = private_key.public_key()
    raw_point = public_key.public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    return private_key, hashlib.sha256(raw_point).hexdigest()


def signed_headers(private_key, device_id, sk, method, url, body):
    timestamp = str(int(time.time()))
    nonce = secrets.token_hex(16)  # 16 字节 -> 32 hex
    canonical = "\n".join([
        method.upper(),
        urlsplit(url).path,          # pathname，不含 query
        timestamp,
        nonce,
        hashlib.sha256(body).hexdigest(),
        hashlib.sha256(sk.encode("utf-8")).hexdigest(),
    ])
    der = private_key.sign(canonical.encode("utf-8"), ec.ECDSA(hashes.SHA256()))
    return {
        "x-croli-device-id": device_id,
        "x-croli-timestamp": timestamp,
        "x-croli-nonce": nonce,
        "x-croli-signature": b64url(der),
    }


def call(method, url, sk, payload=None):
    body = b"" if payload is None else json.dumps(
        payload, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    private_key, device_id = device_identity()
    headers = {
        "authorization": f"Bearer {sk}",
        "user-agent": UA,
        "accept": "application/json",
        **signed_headers(private_key, device_id, sk, method, url, body),
    }
    if payload is not None:
        headers["content-type"] = "application/json"
    req = Request(
        url,
        data=body if payload is not None else None,
        headers=headers,
        method=method,
    )
    with urlopen(req, timeout=300) as response:
        return response.status, response.read()


if __name__ == "__main__":
    status, raw = call("POST", f"{BASE}/chat/completions", "csk_REPLACE_ME", {
        "model": "DeepSeek-V4.1-Flash",
        "messages": [{"role": "user", "content": "只回复：OK"}],
        "max_tokens": 16,
    })
    print(status)
    print(raw.decode("utf-8", "replace")[:500])
```

### 4.6 签名实现要点

- **先改写、后签名**：任何 JSON pretty-print、字段增删、`stream_options` 注入都会改变 body 字节；必须对最终发送的字节签名。
- `pathname` 只取路径，query 不参与签名；但 query 仍要原样发送。
- 签名是 **DER**，不是 `r‖s` 64 字节裸签名；Python `private_key.sign()` 直接返回 DER，不要转裸。
- base64url 不带 `=`；Node `toString("base64url")` 与 Python `.rstrip(b"=")` 等价。
- `nonce` 每次请求必须新生成；不要复用时间戳 + nonce。
- 时钟偏差未验证服务端窗口；部署机必须开 NTP/时间同步。
- 私钥是账号可用性的一部分：**换机器/容器而没有对应私钥，聊天必 403**；跨机导入/导出时必须把 `apiKey` 和 `privateKeyPkcs8B64` 成对带走，同机部署则可只依赖本机系统凭据。
- 设备私钥只用于签名，不参与 `csk` 生成；`device_id` 由公钥推导，不能手填。

## 5. 请求改写规则

### 5.1 允许的改写（与 magpie `forwardRequest` 对齐）

| 步骤 | 规则 | 说明 |
| --- | --- | --- |
| 1 | 替换 `authorization: Bearer <csk_>` | 丢弃客户端传来的 `authorization`、`x-api-key`、`x-goog-api-key`、`host`、`content-length`、`content-encoding`、`user-agent` |
| 2 | 设置完整浏览器 UA | 见 §1.2 |
| 3 | 丢弃所有旧设备头后重签 | `x-croli-device-*`、`x-croli-timestamp`、`x-croli-nonce`、`x-croli-signature` 一律不透传 |
| 4 | 剥模型前缀 `croli/` | `croli/DeepSeek-V4.1-Flash` → `DeepSeek-V4.1-Flash`；只剥一层 |
| 5 | `stream:true` 时补 `stream_options.include_usage:true` | 已有 `include_usage:true` 不重复改；`stream:false` 不动 |
| 6 | 缺失 `content-type` 时补 `application/json` | 只补缺失，不覆盖已有值 |
| 7 | 改过 body 后去掉 `content-length` / `content-encoding` | 由运行时重新计算 |

### 5.2 明确不改写

- 不增加、不删除、不改写 `system` / `developer` / `messages` / `tools` / `tool_choice` / `response_format`。
- 不注入 Croli 客户端提示词，也不“清理”调用方提示词。
- 不压缩上下文、不改 `max_tokens`（`request-rewrite.mjs` 的 `clampMaxTokens` 存在但 `forwardRequest` 未调用）。
- 坏 JSON 原样发上游，让上游报自己的参数错误（插件行为）；网关如要提前校验，必须另建 400 层，不能悄悄修 JSON。
- 不跟随重定向：`fetch(..., {redirect:"error"})`；3xx 视为网络错误。

### 5.3 URL 白名单与超时

| 项 | 规则 |
| --- | --- |
| 允许的 origin | 必须精确等于 `https://ds.croli.net` |
| 允许的路径 | 必须以 `/v1/` 开头；`/v1` 本身不允许 |
| 非白名单 | `400 invalid_request`「拒绝向非 Croli 网关地址转发 API Key」 |
| 控制面超时 | `/models`、relay、额度默认 30s |
| 聊天超时 | 默认 300s（插件 `AbortSignal.timeout(300_000)`） |
| 重定向 | 禁止；`redirect: "error"` |

### 5.4 SSE

- `text/event-stream` 原样透传，不缓冲整段、不改 chunk。
- 下游只在收到 `[DONE]` / `finish_reason` / `stop_reason` / `message_stop` 时认为完成（magpie 的 `trackConversation` 语义）。
- 已向客户端发出正文后，**不允许自动换号重试**；只能发错误帧并 `close()`，错误帧必须带 `status` 与 `code`。

## 6. 错误语义

### 6.1 上游信号 → 内部判定

| 上游 HTTP / 信号 | 含义 | 级别 | 处理 |
| --- | --- | --- | --- |
| `401`，文本含 `token/key/session/login/登录` | `csk_` 失效 / 未登录 | 账号级 | 标记账号 dead，移出池，要求重新导入 |
| `401`，文本是模型类（`no such model` / `模型不存在` / `无权使用`） | 模型级错误，不是 Key 失效 | 模型级 | **降级为 404 `model_not_found`**，不动账号 |
| `403` + `x-croli-device-auth: missing_signature` | 没带设备头 | 设备级 | 检查签名中间件；重签一次；仍失败标 `device_broken`，**不标 Key 失效** |
| `403` + `x-croli-device-auth: bad_signature` | 签名串/密钥不对 | 设备级 | 重新读取私钥并重签一次；仍失败标 `device_broken` |
| `403` + `access_denied` + 「请将 Croli 升级到 0.0.18 及以上」 | 官方客户端门槛 | 模型级 | 映射 404 `model_not_found`，`type: croli_device_gate` |
| `403` + `User has been banned` | 账号被上游封禁 | 账号级 | 隔离账号（建议 ≥24h + 人工复核），不重试 |
| `403` + `TM.00000001` / 「网络繁忙，请稍后重试」 | UA 被识别为第三方客户端 | 请求级 | 修 UA；换完整浏览器串后重试一次，不惩罚账号 |
| `404` + 模型文本 | 模型不存在 | 模型级 | 只搁置该模型；账号继续服务其他模型 |
| `400/422` + 模型不可用文本 | 模型未开通/不支持 | 模型级 | 映射 404 `model_not_found` |
| `400/422` + 余额/积分不足文本 | 额度耗尽 | 账号级（额度） | 402 `insufficient_quota`；暂停该账号或降权 |
| `400/422` + 频率/请求数文本 | 限流 | 账号级（短期） | 429 `rate_limited`，按 §6.2 冷却 |
| `429` | 上游限流 | 账号级（短期） | 优先读 `Retry-After`；无则 5s → 20s → 20s |
| `500/502/503/504` | 上游 5xx / 超时 | 上游级 | 退避后换号；不标账号死 |
| `530` / Cloudflare `error 1033` | Croli 网关隧道不可达 | 上游级 | 全局退避，不惩罚账号（README 明确） |
| 网络错误 / `TimeoutError` / `AbortError` | 连接失败或超时 | 上游级 | 503/504；首字节前允许一次重试 |

### 6.2 重试与冷却

| 情况 | 同账号重试 | 换号 | 冷却 |
| --- | --- | --- | --- |
| `401` 真失效 | 否 | 是 | 移出池，直到重新导入 |
| `403` 设备签名 | 重载私钥后 1 次 | 可换同设备其他账号 | `device_broken`，不自动恢复 |
| `403` 被封 | 否 | 是 | ≥24h + 人工 |
| `403` UA | 换 UA 后 1 次 | 否 | 无 |
| `404` 模型 | 否 | 同账号换模型 | 该模型标记不可用 |
| `429` | 按 `Retry-After` | 是（若有其他账号） | 1–60s |
| `5xx` | 首字节前最多 1 次 | 是 | 30–60s |
| 超时 | 首字节前最多 1 次 | 是 | 60s |
| `400` 参数 | 否 | 否 | 原样透出 |
| `402` 额度 | 否 | 是 | 额度恢复前不调度 |

`Retry-After` 解析规则（源码 `src/http.mjs` `retryAfter()`）：

- 支持秒数或 HTTP-date；
- 缺省退避 5s → 20s → 20s；
- 所有结果钳制在 **1–60 秒**，避免立即重试或无限等待。

### 6.3 为什么 401 不能用于模型级错误

`magpie` 宿主对 401 的定义是「这个账号的登录失效」：收到 401 会**标记整个账号并从路由里摘掉**（`ERROR-CODES.md` §2）。如果网关把「某个模型不存在 / 没权限 / 已下架」翻译成 401，后果是：

1. 一个模型的错误会让该账号的**全部模型**停服；
2. 号池会误杀健康账号，反复要求用户重新导入；
3. 真正的 Key 失效信号被稀释，排障时无法区分；
4. 批量判活会因单个模型改名触发账号级雪崩。

正确映射：

| 错误 | 错误映射 | 正确做法 |
| --- | --- | --- |
| 模型不存在 / 无权限 / 已下架 | `401` ❌ | `404 model_not_found` ✅（只搁置该模型） |
| 设备签名 / 客户端版本门槛 | `401` ❌ | `404 model_not_found` + `type: croli_device_gate` ✅ |
| 上游 5xx / 超时 | `401` ❌ | `503 upstream_unavailable` / `504 upstream_timeout` ✅ |
| 真的 Key 失效 | `404` ❌ | `401 session_expired` / `sign_in_required` ✅ |

补充两条硬规则：

- 上游 401 的文本里如果带模型类关键词，按 `http.mjs` 的 `isLoginBroken()` 语义**不算登录失效**；不要因为状态码是 401 就杀账号。
- 对下游客户端**不要透传上游 401**：下游用的是网关签发的 `sk-dcg-...`，上游账号失效应转成 503（无可用账号）或 429，否则客户端会以为自己的网关 Key 坏了。

### 6.4 下游错误体

统一 OpenAI 形状：

```json
{"error":{"message":"上游原文或中文说明","type":"upstream_error","code":"upstream_timeout","status":504}}
```

`code` 沿用 `ERROR-CODES.md` v1 词表：`sign_in_required` / `session_expired` / `invalid_request` / `model_not_found` / `rate_limited` / `upstream_unavailable` / `upstream_timeout` / `upstream_error` / `internal_error` / `not_implemented` / `concurrency_conflict`。`402` 额度用 `insufficient_quota`（词表扩展，需在 `ERROR-CODES.md` 登记后再用）。

## 7. 模型表

| 模型 ID | 上下文 | 最大输出 | 核心判活 | 状态（2026-11-30 快照） |
| --- | ---: | ---: | :---: | --- |
| `DeepSeek-V4.1-Flash` | 1,048,576 | 384,000 | ✅ | 可用 |
| `gpt-6-luna` | 1,050,000 | 128,000 | — | 已下架（不在活目录） |
| `gpt-6.1-sol` | 1,050,000 | 128,000 | — | 可用 |
| `gpt-5.6-sol` | 1,000,000 | 128,000 | — | 上游 500 / 请求超时（可能恢复） |
| `gpt-5.6-luna` | 1,000,000 | 128,000 | — | 可用 |
| `claude-opus-5.5` | 1,000,000 | 128,000 | ✅ | 上游 5 小时限额（会周期性 429） |
| `claude-sonnet-5-5` | 1,000,000 | 128,000 | — | 可用 |
| `grok-4.6` | 500,000 | 450,000 | — | 已下架；直连历史记录 `503 No available channel` |

规则：

1. **活目录是唯一真源**：`GET /v1/models` 返回的 `data[].id` 才是可售模型；静态表只用于目录请求失败时兜底展示。
2. **核心判活只认两个**：`DeepSeek-V4.1-Flash`、`claude-opus-5.5`。其余模型增减不得导致账号判死（CHANGELOG 0.1.7 / 0.1.8 的教训）。
3. `gpt-6-luna`、`grok-4.6` 保留在静态表参与排序，但活目录过滤后不应出现；不要把它们作为登录/判活条件。
4. 模型名对上游透传时剥 `croli/` 前缀；下游是否暴露前缀由网关自己定，建议 `/croli/v1/` 路径 + 裸模型名。

## 8. 号池契约

### 8.1 建议 schema：`dcg.pool/croli@1`

```json
{
  "schema": "dcg.pool/croli@1",
  "accounts": [
    {
      "id": "croli-<uid>-<short>",
      "label": "croli-user@example.com",
      "uid": "<Clerk JWT sub>",
      "apiKey": "csk_...",
      "endpoint": "https://ds.croli.net/v1",
      "models": ["DeepSeek-V4.1-Flash", "claude-opus-5.5"],
      "deviceId": "<sha256 uncompressed point hex>",
      "privateKeyPkcs8B64": "<可选：跨机导入时必须>",
      "status": "active",
      "state": "healthy",
      "healthy": true,
      "strikes": 0,
      "cooldownUntil": 0,
      "requests": 0,
      "failures": 0,
      "lastUsedAt": null,
      "lastError": null,
      "createdAt": "2026-12-03T20:00:00+08:00",
      "expiresAt": null
    }
  ],
  "updatedAt": "2026-12-03T20:00:00+08:00"
}
```

| 字段 | 说明 |
| --- | --- |
| `apiKey` | 网关 Key `csk_...`，**secret**；不写日志、不进前端列表，展示用掩码 |
| `privateKeyPkcs8B64` | 设备私钥，**secret**；网关与官方客户端同机时可省略（运行时读系统凭据），跨机导入时必须随账号保存 |
| `deviceId` | 可由私钥公钥重算校验；不要信任外部传入值 |
| `uid` | Clerk JWT `sub`；用于同账号去重 |
| `label` | 展示名（邮箱 / 自定义标签） |
| `models` | 该账号 relay 资源声明的模型或活目录实测结果；支持 `*` 和 `prefix*` |
| `status` | 运营状态：`active` / `paused` / `retired` |
| `state` | 健康状态机：`healthy` / `degraded` / `probation` / `quarantined` / `retired` |
| `strikes` | 连续失败权重和；`tools/croli` 现有阈值为 5 / 10 / 20 |

> 本表字段与现有 `tools/croli` 的 `provider.py` 对齐；「账号接入机」写池时至少要写 `apiKey`、`uid`、`models`、`deviceId`、`status=active`。`csk` / `device.pkcs8` 只是语义别名，落地按 `apiKey` / `privateKeyPkcs8B64` 存。

### 8.2 不变量

1. **`apiKey` 与设备身份必须匹配**：同机模式运行时读本机系统凭据；跨机模式必须随账号保存 `privateKeyPkcs8B64`。只导 Key 不导私钥、且目标机没有注册设备，聊天必 403。
2. `deviceId` 必须由私钥公钥重算，不能手填。
3. 私钥和 `apiKey` 静态加密；导出接口默认只给掩码，完整值仅管理员可见。
4. 一个账号同一时间只保留一个活跃 `apiKey`；重新导入时原子替换。
5. 账号模型能力按活目录更新；不要把某个账号的模型列表当成全局模型表。

### 8.3 判活分层

| 层级 | 请求 | 判定 | 频率建议 |
| --- | --- | --- | --- |
| L0 形状 | 本地：`csk_` 前缀、`pkcs8` 可解析、`device_id` 可重算 | 不入池 | 导入时 |
| L1 资源 | relay search 已选出 `endpoint == BASE` 且覆盖核心模型 | 入池候选 | 导入时一次 |
| L2 目录 | `GET /v1/models` + 设备签名，200 且 `data` 含核心模型 | 账号可用 | 每账号 ≥10 分钟一次，日上限建议 ≤4 |
| L3 对话 | 小 `max_tokens` 的 chat 请求 | 真实可出话 | 仅抽样；不要全池轮询 |

> README 记录：2026-12-03 实测**短时间约 30 次请求即触发 `403 User has been banned`**。判活优先 L2，L3 只做低频抽样；插件自带 `tools/model-health.mjs` 的三条限制（单请求、600s 冷却、每天 4 次）就是为此。

### 8.4 调度与状态

| 场景 | 池字段动作 | 调度 |
| --- | --- | --- |
| 正常 | `state=healthy`、`healthy=true`、`status=active`、`strikes=0` | 参与轮询 |
| 429 / 5xx | `strikes += 1`，按 5/10/20 阶梯推 `state`；`cooldownUntil = now + 60s` | 冷却到期自动恢复 |
| 403 设备签名 | `state=quarantined`、`healthy=false`、`lastError` 记录原因 | 不自动恢复；重新导入设备私钥 |
| 401 真失效 | `strikes += 3`（AUTH_WEIGHT）；两次 401 到 6 → `degraded`，继续累计到 `quarantined` / `retired` | 降级/移出，需重新导入 |
| 额度不足（402） | `status=paused` 或 `state=quarantined`（运营选择） | 额度恢复后手动恢复 |
| 403 `User has been banned` | `status=retired` 或 `paused` + `lastError` | ≥24h 隔离 + 人工复核 |

调度建议：按 `active` 且 `healthy` 的账号加权轮询；同账号并发 2–4（未验证）；优先用剩余额度高的账号；失败账号按上表冷却，不做全局重试风暴。

### 8.5 反代

| 项 | 建议 |
| --- | --- |
| 下游路径 | `GET /croli/v1/models`、`POST /croli/v1/chat/completions`（可加 `/v1/messages`、`/v1/responses`，先标未验证） |
| 下游鉴权 | 网关自己的 `sk-dcg-...`；与上游 `csk_` 完全隔离 |
| 账号选择 | 每请求选一个 `active` 账号；带账号 ID 的日志做脱敏 |
| 请求处理 | 读 body → 剥 `croli/` → 补 `stream_options` → 选账号 → 用该账号 `csk`+私钥重签 → 发上游 |
| 响应 | 状态码/正文/SSE 原样透传；`rewriteRefusal` 的 400/422 分类与设备 403 映射在网关侧做 |
| 敏感头 | 删除 `set-cookie`、`x-croli-*` 上游头、任何可能带 `csk` 的 `location` |
| 失败切换 | 首字节前可换号重试一次；已出字节后禁止换号，只发错误帧 |

## 9. 注册机的现实边界

### 9.1 事实

| 环节 | 能否自动 | 说明 |
| --- | :---: | --- |
| 创建 Croli 账号 | ❌ | 走 Clerk 网页注册 + 邮箱验证；magpie-croli 源码没有 sign-up 端点 |
| 登录账号 | 半自动 | 官方客户端登录，或 Clerk OAuth 2.0 + PKCE 网页授权（仍需人完成浏览器登录/邮箱验证） |
| 注册设备私钥 | ❌（只能由官方客户端） | 官方客户端登录后把 ECDSA P-256 私钥写入系统凭据存储；服务端校验公钥已注册 |
| 用登录态换 `csk_` | ✅ | `GET relay/search`（Clerk JWT）→ 选资源 |
| 入池 / 判活 / 反代 | ✅ | 本契约主体 |
| 批量注册 | ❌ | 没有公开注册接口，也没有可伪造的设备注册路径 |

### 9.2 本项目的「注册机」= 账号接入机

它不创建账号，只做：

```
本机已有 Croli 登录态（auth.json / OAuth 回调）
  → 换 csk_
  → 读取同机设备私钥
  → 校验核心模型
  → 写号池
  → 判活 / 供反代调度
```

换句话说，**「注册机」在这里是 onboarding / import 工具**，不是 sign-up bot。面板上应按 `external`（手工导入）登记，而不是 `protocol` 或 `browser` 注册机。

### 9.3 接入流水线（可执行）

1. **前置**：目标机器安装并登录过 Croli 官方客户端（产生设备私钥）；或从用户机器安全导出「auth.json + 设备私钥」。
2. **读登录态**：按 §3.2 找 `auth.json`，取 `access_token`（Clerk JWT）、`refresh_token`、`expires_at`。
3. **换 Key**：`GET https://api.croli.net/relay/api/relay/search`，Bearer 上述 JWT；按 §3.3 选 `sk`。
4. **取设备身份**：按 §4.4 读取 PKCS#8；算 `device_id`。
5. **本地校验**：`csk_` 前缀 + 私钥可解析 + `device_id` 一致；不通过不入池。
6. **入池**：写 `dcg.pool/croli@1`，`apiKey` 加密存储；跨机导入时 `privateKeyPkcs8B64` 一并加密存储。
7. **判活**：`GET /v1/models` 带设备签名；返回核心模型 → `active`。
8. **交付反代**：账号进入调度；每请求用对应 `csk` + 私钥重签。

### 9.4 不能做的事（必须写进实现和 UI 文案）

- 没有 `POST /signup` / 批量注册接口；不要伪造注册成功率。
- 不能绕过邮箱验证、Clerk 风控或设备注册校验。
- 不能自己生成 P-256 私钥冒充官方设备；服务端会拒绝未注册公钥。
- 不能把「导入一个账号」宣传成「注册一个账号」；本线卖点是**接入已有账号**，不是无限注册。
- 邀请链接只能打开官方页面供人注册；邀请关系在官方页面完成，插件/网关不调用绑定接口。

### 9.5 与现有面板的对接建议

| 项 | 建议值 |
| --- | --- |
| `src/line-docs.mjs` 的 `registrar.type` | `external` |
| 注册机标签 | 手工导入（Croli 登录态） |
| 池 schema | `dcg.pool/croli@1` |
| 反代路径 | `/croli/v1/` |
| 管理面 | `/api/admin/croli/{status,pool,import,apply,export}`（建议命名，非上游） |

## 10. 与 magpie 原插件的差异

| 维度 | magpie-croli v0.1.12 | 本网关（deepaiapi） |
| --- | --- | --- |
| 运行位置 | magpie 进程内 provider 插件 | 独立 Node 网关 + Python 接入工具 |
| UI | 有认证卡片、选择项、签到/邀请开关 | **不做 UI**；只做管理 API / CLI |
| 账号录入 | `auth.methods`：一次性导入、网页 OAuth、邀请注册、手动 Key | `import` 命令 / 管理 API：登录态 → relay → csk → 入池 |
| 设备私钥 | 每次请求从本机系统凭据读取 | 同机部署时同样读本机凭据；跨机导入才在池里存 `privateKeyPkcs8B64` |
| 额度 | 导入后展示积分/试用；纯 Key 模式不显示 | 可选；需保留 Clerk JWT 才能查 |
| 签到 / 邀请 | 有自动签到、每日任务、邀请链接 | 不做（非反代必需） |
| 模型目录 | 静态表 + `/v1/models` 实时过滤 | 同规则；活目录优先 |
| 错误词表 | magpie `ERROR-CODES.md` v1 | 沿用同一词表；下游再加 OpenAI 形状 |
| 并发 | `package.json` `maxConcurrency: 4` | 自建每账号 2–4（未验证），全局限流 |
| Prompt | 零注入、system/messages/tools 原样 | 同，必须保持 |
| 会话续期 | 插件内 Clerk 刷新 + 恢复文件 | 网关可选：保存 JWT/refresh 并续期，或只用 `csk_` 不查账户能力 |

## 11. 本地实现映射（`tools/croli`）

仓库里已有一份 Python 实现，落地时按它对齐，不要另起一套：

| 文件 | 职责 | 对应本契约 |
| --- | --- | --- |
| `tools/croli/import_cli.py` | `import` / `add` / `status` 三个子命令；成功时 stdout 只输出一行 JSON，日志走 stderr | §9.3 接入流水线 |
| `tools/croli/croli/signing.py` | 设备身份读取、六行 canonical、逐请求签名 | §4 |
| `tools/croli/croli/client.py` | HTTP 客户端、错误分类、额度/模型/对话三个方法 | §2、§6 |
| `tools/croli/croli/provider.py` | 号池读写、选号、记账、原子落盘 | §8 |
| `tools/croli/croli/importer.py` | 读 `auth.json` → relay → `csk` | §3.2、§3.3 |
| `tools/croli/croli/registrar.py` | 写池、`make_account`、`mask_key` | §8.1 |

本地 `client.py` 的错误码（`CroliError.code`）与下游映射：

| 本地 code | 触发 | 下游 status / code |
| --- | --- | --- |
| `AUTH` | 401 | `401 session_expired` |
| `DEVICE_SIGN` | 403 且 body 含 `x-croli-device-auth` | `404 model_not_found`（`type: croli_device_gate`） |
| `FORBIDDEN` | 403 但无设备标记 | `403` 原样透出 / 账号隔离 |
| `MODEL_NOT_FOUND` | 404 | `404 model_not_found` |
| `RATE_LIMIT` | 429 | `429 rate_limited` |
| `REDIRECT` | 3xx | `502 upstream_error`（签名绑 pathname，重定向必验签失败） |
| `UPSTREAM` | 5xx | `503 upstream_unavailable` |
| `TIMEOUT` | httpx 超时 | `504 upstream_timeout` |
| `NETWORK` | 连接/DNS/TLS 失败 | `503 upstream_unavailable` |
| `PROTOCOL` | 空体、非 JSON、结构不符 | `502 upstream_error` |
| `HTTP` | 其他 4xx | `400 invalid_request` |

实现约定（源码注释里已写明，落地必须保持）：

- 客户端**不重试**：重试/换号是号池层的决定，客户端重试会把一次 429 放大成 N 次。
- body **只序列化一次**（`ensure_ascii=False, separators=(",", ":")`），签名与发送用同一份字节。
- `follow_redirects=False`；3xx 归 `REDIRECT`。
- 额度 URL 由 base 的 origin 重拼（`https://ds.croli.net` + `/credits/v1/account/balance`），不要直接 `base + path`。
- `balance()` 也带设备签名头：契约只要求 `/v1/*`，多带不会被拒，少带会在网关收紧时变成难查的 403。

## 12. 实现检查清单

- [ ] `csk_` 前缀校验；JWT 不得送入模型端点。
- [ ] relay 资源 `endpoint == https://ds.croli.net/v1` 且同时覆盖两个核心模型。
- [ ] 每账号保存 `apiKey` + 可用设备身份：同机读本机凭据，跨机保存 `privateKeyPkcs8B64`；`deviceId` 由公钥重算。
- [ ] 签名在请求体最终改写之后计算，使用实际发送的字节。
- [ ] `GET /v1/models` 也带设备签名（否则 403 旧客户端）。
- [ ] UA 是完整浏览器串，不是 `product/version`。
- [ ] `401` 只用于真实凭据失效；模型错误一律 `404 model_not_found`。
- [ ] 设备 `403` 不杀账号；`403 User has been banned` 单独隔离。
- [ ] `429` 支持 `Retry-After`，退避钳制 1–60s。
- [ ] SSE 原样透传；已出字节后不重试、不换号。
- [ ] 上游 401 不透传给下游客户端。
- [ ] 日志与导出默认脱敏 `csk` / `pkcs8`。
- [ ] UI/文案明确：本线是账号接入，不是批量注册。

## 13. 参考

| 来源 | 用途 |
| --- | --- |
| `https://raw.githubusercontent.com/qaz139688/magpie-croli/main/src/croli.mjs` | Base、端点、relay、额度、转发 |
| `https://raw.githubusercontent.com/qaz139688/magpie-croli/main/src/device-sign.mjs` | 设备签名、私钥读取 |
| `https://raw.githubusercontent.com/qaz139688/magpie-croli/main/src/http.mjs` | UA、错误码、重试、`isLoginBroken` |
| `https://raw.githubusercontent.com/qaz139688/magpie-croli/main/src/request-rewrite.mjs` | 请求改写管道 |
| `https://raw.githubusercontent.com/qaz139688/magpie-croli/main/src/status.mjs` | 上游错误分类与 403 设备门槛 |
| `https://raw.githubusercontent.com/qaz139688/magpie-croli/main/src/croli-account.mjs` | 账户侧端点、Clerk 刷新 |
| `https://raw.githubusercontent.com/qaz139688/magpie-croli/main/README.md` | 模型状态、设备私钥、风控记录 |
| `https://raw.githubusercontent.com/qaz139688/magpie-croli/main/docs/internals.md` | 架构与行为说明 |
| `https://raw.githubusercontent.com/qaz139688/magpie-croli/main/CHANGELOG.md` | 版本变更（UA / 核心模型 / 设备签名） |
| `https://raw.githubusercontent.com/qaz139688/magpie-croli/main/ERROR-CODES.md` | 状态码与错误码词表 |
| `tools/croli/croli/{signing,client,provider}.py` | 本地已有实现（签名 / 客户端 / 号池） |

> 本文件只描述契约，不包含实现代码；所有「未验证」项在落地前用真实账号做一次只读探测并记录证据。
