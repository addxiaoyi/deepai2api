// Croli 免费模型线的反向代理：把 `/v1/*`（OpenAI Chat Completions / Responses、
// Anthropic Messages）透传到 `https://ds.croli.net/v1/*`，用号池里的 `csk_` key
// 轮询 + 账号级故障转移，并逐请求注入官方客户端要求的 4 个设备签名头。
//
// 为什么要单独一个文件、不塞进 openai-lines.mjs：
//   · Croli 的鉴权比其它线多一层「设备身份」（ECDSA P-256 签名），签名与传输解耦，
//     放在这里可以离线单测（用自己生成的 P-256 密钥验签），不必碰真实凭据存储；
//   · `CroliRelay` 刻意做成和 `LineRelay` 接口一致（status / acquire / forward），
//     这样它可以被塞进 server.mjs 的 `lineRelays` Map，由统一的调度逻辑调用，
//     不需要为 Croli 写一套专属的转发调度。
import {
  createHash,
  createPrivateKey,
  createPublicKey,
  randomBytes,
  sign as cryptoSign,
} from "node:crypto";
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { homedir } from "node:os";

/** 上游 OpenAI 兼容基址（含 /v1，转发时直接拼 path，不再补 /v1）。 */
export const CROLI_BASE = "https://ds.croli.net/v1";

/** 完整 Chrome UA：契约硬要求「完整浏览器 UA」，禁止 `product/version` 形态。 */
const CROLI_UA =
  "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36";

/** 可触发「换下一个账号」的上游状态码：鉴权失败 + 限流 + 上游服务端错误。 */
const RETRYABLE = new Set([401, 403, 408, 425, 429, 500, 502, 503, 504]);

/** 鉴权类失败的冷却时长：key 被吊销/过期，冷却长一些避免反复撞墙。 */
const COOLDOWN_AUTH_MS = 10 * 60 * 1000;
/** 限流/瞬时错误的冷却时长：短一点，给限流窗口一个快速恢复的机会。 */
const COOLDOWN_RATE_MS = 60 * 1000;

/** Windows 凭据管理器 target 名（官方客户端注册设备时写进去的条目名）。 */
const WINDOWS_TARGET = "secret:free-device-key.croli";
/** macOS / Linux 钥匙串条目名。 */
const KEYCHAIN_ACCOUNT = "secret:free-device-key";
/** macOS 的历史回退 account 名。 */
const KEYCHAIN_ACCOUNT_FALLBACK = "free-device-key";
/** 设备私钥缓存的相对路径（跨平台一致，方便文档与排障说同一句话）。 */
const CACHE_RELPATH = [".cache", "dcg", "croli-device-key.json"];

/**
 * 设备凭据缺失 / 私钥不可用时抛出。
 *
 * 统一成一个异常类型，是为了让调用方只用 `catch (e) { e.code === "croli_device_credential_missing" }`
 * 就能把「没装客户端 / 没登录 / 钥匙串锁着 / 私钥损坏」这些情况收敛成一句用户可读的提示，
 * 而不是散落 FileNotFoundError / OSError / ValueError。
 */
export class CroliDeviceError extends Error {
  constructor(message, code) {
    super(message);
    this.name = "CroliDeviceError";
    this.code = code;
  }
}

/** 设备凭据缺失的统一错误码。 */
const DEVICE_ERROR_CODE = "croli_device_credential_missing";

// ---------------------------------------------------------------------------
// 私钥解析
// ---------------------------------------------------------------------------

/**
 * 把 PEM / base64(PKCS#8) / DER 二进制统一解析成 Node 的私钥 KeyObject。
 *
 * 三种形态都要兼容：`CROLI_DEVICE_KEY_FILE` 指向的可能是 PEM 文本或 DER 二进制；
 * Windows 凭据、macOS/Linux 钥匙串、缓存文件里存的是 base64(PKCS#8) 文本。
 * 在这里吃掉差异，上层只面对一个私钥对象。
 *
 * @param {string|Buffer|Uint8Array} material 私钥材料
 * @returns {import("node:crypto").KeyObject}
 */
function parseDeviceKey(material) {
  let pemText = "";
  let derBuf = null;

  if (typeof material === "string") {
    const trimmed = material.trim();
    if (trimmed.includes("-----BEGIN")) {
      // PEM 文本：直接按 PEM 解析，Node 会自动识别 SEC1 / PKCS#8。
      pemText = trimmed;
    } else {
      // 非 PEM：凭据里存的是 base64(PKCS#8) 文本，先解码成 DER 二进制。
      derBuf = Buffer.from(trimmed.replace(/\s+/g, ""), "base64");
    }
  } else if (Buffer.isBuffer(material) || material instanceof Uint8Array) {
    const buf = Buffer.from(material);
    // 文件可能是 PEM 文本（Buffer 里装的是 ASCII），也可能是裸 DER。先按文本嗅探 PEM。
    const text = buf.toString("utf8");
    if (text.includes("-----BEGIN")) {
      pemText = text.trim();
    } else {
      derBuf = buf;
    }
  } else {
    throw new CroliDeviceError("设备私钥格式无法识别（既不是 PEM 也不是 base64/DER）", DEVICE_ERROR_CODE);
  }

  try {
    if (pemText) {
      // PEM 自带类型标记，Node 会自动识别 PKCS#8 / SEC1。
      return createPrivateKey({ key: pemText, format: "pem" });
    }
    // DER：官方客户端与缓存都写 PKCS#8；顺手兼容 openssl 导出的 SEC1（BEGIN EC PRIVATE KEY）。
    for (const type of ["pkcs8", "sec1"]) {
      try {
        return createPrivateKey({ key: derBuf, format: "der", type });
      } catch {
        // 换下一个类型继续试
      }
    }
    // 有些部署把凭据里的 base64 文本直接存成文件；DER 解析失败时再按 base64 解一次。
    const asText = derBuf.toString("utf8").replace(/\s+/g, "");
    if (/^[A-Za-z0-9+/=_\-]+$/.test(asText)) {
      const decoded = Buffer.from(asText, "base64");
      for (const type of ["pkcs8", "sec1"]) {
        try {
          return createPrivateKey({ key: decoded, format: "der", type });
        } catch {
          // 换下一个类型继续试
        }
      }
    }
    throw new Error("PEM/DER/base64 均无法解析成 EC 私钥");
  } catch (err) {
    throw new CroliDeviceError(`设备私钥解析失败：${err.message}`, DEVICE_ERROR_CODE);
  }
}

/**
 * 从私钥算 device_id = sha256(未压缩点 0x04‖X‖Y).hex。
 *
 * 用未压缩点（65 字节固定布局）而不是 DER/SPKI，是因为服务端登记设备时按这个布局算；
 * 换编码（压缩点、带参数的 SPKI）会得到不同摘要，直接被判成未注册设备。
 */
function deviceIdOfKey(privateKey) {
  // 用 JWK 导出拿 x / y（base64url 的 32 字节大端坐标），避免手写 DER 解析。
  const jwk = createPublicKey(privateKey).export({ format: "jwk" });
  const x = Buffer.from(jwk.x, "base64url");
  const y = Buffer.from(jwk.y, "base64url");
  const point = Buffer.concat([Buffer.from([0x04]), x, y]);
  return createHash("sha256").update(point).digest("hex");
}

/**
 * 把私钥材料封装成设备身份对象：`{ privateKey, deviceId, privateKeyPkcs8B64 }`。
 *
 * `privateKeyPkcs8B64` 是写缓存时用的存储格式（与缓存文件字段一一对应）。
 *
 * @param {string|Buffer|Uint8Array} material
 */
function buildIdentity(material) {
  const privateKey = parseDeviceKey(material);

  // 曲线必须是 P-256，否则签名长度/格式对不上网关预期。
  if (privateKey.asymmetricKeyType !== "ec") {
    throw new CroliDeviceError("设备私钥不是 EC 私钥", DEVICE_ERROR_CODE);
  }
  const curve = privateKey.asymmetricKeyDetails?.namedCurve ?? "";
  if (!/prime256v1|P-256/i.test(String(curve))) {
    throw new CroliDeviceError(`设备私钥曲线不是 P-256（实际 ${curve}）`, DEVICE_ERROR_CODE);
  }

  // PKCS#8 DER 的 base64，正好是缓存文件的存储格式。
  const der = privateKey.export({ format: "der", type: "pkcs8" });
  return {
    privateKey,
    deviceId: deviceIdOfKey(privateKey),
    privateKeyPkcs8B64: der.toString("base64"),
  };
}

// ---------------------------------------------------------------------------
// 签名串构造
// ---------------------------------------------------------------------------

/**
 * 请求体摘要：必须是「实际发送的原始字节」。
 *
 * 服务端按收到的字节重算 sha256，JSON 重新 stringify（键序/空格不同）会得到不同摘要，
 * 直接判 bad_signature。所以这里绝不能做二次序列化。
 */
function bodyDigestBytes(body) {
  if (body == null) return Buffer.alloc(0);
  if (typeof body === "string") return Buffer.from(body, "utf8");
  if (Buffer.isBuffer(body) || body instanceof Uint8Array) return Buffer.from(body);
  return Buffer.alloc(0);
}

/**
 * 大小写不敏感地取一个请求头。
 *
 * Node 的 `req.headers` 是小写，但调用方（测试、其它 relay）传进来的对象可能是
 * `Content-Type` 这种形态；统一按小写比对，避免因为一个大小写把 content-type 丢掉。
 */
function pickHeader(headers, name) {
  if (!headers || typeof headers !== "object") return undefined;
  const lower = name.toLowerCase();
  for (const [key, value] of Object.entries(headers)) {
    if (String(key).toLowerCase() === lower) return value;
  }
  return undefined;
}

/**
 * 把子进程输出规整成文本。
 *
 * PowerShell 5.1 在部分宿主下把 stdout 写成 UTF-16LE；按 UTF-8 读会得到 `c\0` 交错。
 * 凭据文本（base64 / PEM）不含 NUL，直接剥掉 NUL 就能还原；顺手去掉 BOM 与首尾空白。
 */
function normalizeText(out) {
  return String(out ?? "")
    .replace(/\u0000/g, "")
    .replace(/^\uFEFF/, "")
    .trim();
}

/**
 * 生成 4 个设备签名头，直接 merge 进本次请求的 headers。
 *
 * 六行签名串（`\n` 连接，**末尾不加换行**）：
 *   1. METHOD（大写）
 *   2. pathname（不含 query，例如 /v1/chat/completions）
 *   3. timestamp（Unix 秒）
 *   4. nonce（16 字节随机 hex，32 字符，每次请求重新生成）
 *   5. sha256(请求体原始字节).hex（无 body 时是 sha256(空)）
 *   6. sha256(csk_ 字符串 utf-8).hex
 *
 * 签名 = base64url(DER ECDSA P-256 / SHA-256)，去掉 `=` padding。
 *
 * @param {{sk: string, method: string, url: string, body: Buffer|string|null, identity: {privateKey: import("node:crypto").KeyObject, deviceId: string}}} input
 * @returns {Record<string, string>}
 */
export function deviceSignHeaders({ sk, method, url, body, identity }) {
  // 兼容两种 identity 形态：loadDeviceIdentity 的 `{privateKey, deviceId}`，
  // 以及直接传进来的一把私钥 KeyObject（测试/调试时更省事）。
  const privateKey = identity?.privateKey ?? identity;
  const timestamp = Math.floor(Date.now() / 1000);
  // nonce 每次重新生成：服务端靠它做防重放，复用会让第二个请求被判重放。
  const nonce = randomBytes(16).toString("hex");

  const bodyDigest = createHash("sha256").update(bodyDigestBytes(body)).digest("hex");
  // 把 Key 摘要进签名串，等价于「这条签名绑定这把 Key」：签名泄露也换不出别的 Key 的请求。
  const skDigest = createHash("sha256").update(Buffer.from(String(sk ?? ""), "utf8")).digest("hex");

  // pathname 必须排除 query：网关按「路径」重建签名串，带上 ?a=b 会直接验签失败。
  // 第二个参数只是兜底：正常调用传的是完整 URL，传相对路径时也能取出 pathname。
  const pathname = new URL(String(url), "https://croli.invalid").pathname;

  const canonical = [
    String(method ?? "GET").toUpperCase(),
    pathname,
    String(timestamp),
    nonce,
    bodyDigest,
    skDigest,
  ].join("\n");

  // crypto.sign("sha256", data, ecKey) 返回的就是 DER 编码的 ECDSA-SHA256 签名。
  const signature = cryptoSign("sha256", Buffer.from(canonical, "utf8"), privateKey);
  // base64url 且无 padding：网关按无 padding 解析，多一个 '=' 就是 400。
  const encoded = signature.toString("base64url");

  return {
    // identity 正常由 loadDeviceIdentity 产出（自带 deviceId）；外部只给私钥时现算。
    "x-croli-device-id": identity?.deviceId || deviceIdOfKey(privateKey),
    "x-croli-timestamp": String(timestamp),
    "x-croli-nonce": nonce,
    "x-croli-signature": encoded,
  };
}

// ---------------------------------------------------------------------------
// 平台凭据读取
// ---------------------------------------------------------------------------

/**
 * Windows：用 PowerShell 调 advapi32 的 CredRead 读设备私钥。
 *
 * 为什么用 PowerShell 而不是 ctypes：网关是纯 Node 进程，Windows 上没有 ctypes；
 * 用 `execFileSync` 跑一段「Add-Type + CredRead」的脚本最直接。
 *
 * 关键点：所有原生封送都封在 C# 里做（`CredReadW(out IntPtr)` → `PtrToStructure`
 * → `Marshal.Copy` → `CredFree`），PowerShell 只调用一个返回字符串的方法。
 * 不能让 PowerShell 直接 `[ref]` 一个 `out CREDENTIAL` 结构体——PowerShell 7 会把
 * 指针传错，读出来全是垃圾字段（实测 type=516、target 为空），而在 C# 内部处理
 * `IntPtr` 是确定性的。
 *
 * @returns {string|null} base64 文本，读不到返回 null
 */
function readWindowsSecret() {
  // C# 定义 + 读取脚本，整体作为一段 -Command 文本传给 powershell.exe。
  const ps = `
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -Language CSharp -TypeDefinition @'
using System;
using System.Runtime.InteropServices;

public static class CroliCred {
    [DllImport("advapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern bool CredReadW(string targetName, uint type, uint flags, out IntPtr credential);

    [DllImport("advapi32.dll")]
    private static extern void CredFree(IntPtr credential);

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct CREDENTIALW {
        public uint Flags;
        public uint Type;
        public string TargetName;
        public string Comment;
        public long LastWritten;
        public uint CredentialBlobSize;
        public IntPtr CredentialBlob;
        public uint Persist;
        public uint AttributeCount;
        public IntPtr Attributes;
        public string TargetAlias;
        public string UserName;
    }

    public static string ReadSecret(string targetName) {
        IntPtr ptr;
        if (!CredReadW(targetName, 1, 0, out ptr)) return null;
        try {
            CREDENTIALW cred = (CREDENTIALW)Marshal.PtrToStructure(ptr, typeof(CREDENTIALW));
            if (cred.CredentialBlobSize == 0 || cred.CredentialBlob == IntPtr.Zero) return null;
            byte[] bytes = new byte[cred.CredentialBlobSize];
            Marshal.Copy(cred.CredentialBlob, bytes, 0, bytes.Length);
            // 原样返回 blob 字节的 base64，UTF-16LE 解码交给 Node 侧做。
            return Convert.ToBase64String(bytes);
        } finally {
            CredFree(ptr);
        }
    }
}
'@
[CroliCred]::ReadSecret('${WINDOWS_TARGET}')
`;
  try {
    const out = execFileSync(
      "powershell.exe",
      ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", ps],
      { timeout: 20_000, encoding: "utf8", stdio: ["pipe", "pipe", "pipe"] },
    );
    const rawB64 = normalizeText(out);
    if (!rawB64) return null;
    const buf = Buffer.from(rawB64, "base64");
    return decodeWindowsBlob(buf) || null;
  } catch {
    // 没装客户端 / 没登录过 / 脚本报错，都当成「读不到」，交给上层决定要不要提示。
    return null;
  }
}

/**
 * 把 Windows CredentialBlob 解成文本。
 *
 * 官方客户端按 UTF-16LE 写入，但历史上也有按 UTF-8 写的条目；硬解 UTF-16LE 遇到
 * UTF-8 内容会得到一堆 `\x00` 夹着的乱码。所以先按 UTF-16LE 解，结果「像 base64
 * 或 PEM」才采用，否则退回 UTF-8。
 */
function decodeWindowsBlob(buf) {
  if (!buf || buf.length === 0) return "";
  if (buf.length % 2 === 0) {
    const candidate = buf.toString("utf16le").replace(/^\uFEFF/, "").trim();
    if (candidate && (candidate.includes("-----BEGIN") || /^[A-Za-z0-9+/=_\-]+$/.test(candidate))) {
      return candidate;
    }
  }
  try {
    return buf.toString("utf8").trim();
  } catch {
    return buf.toString("utf16le").trim();
  }
}

/**
 * 跑一个只读查询命令并返回 stdout 文本；任何失败都当成「没找到」。
 *
 * 凭据存储不可用（钥匙串锁着、没装 secret-tool、DBUS 没连上）是常见运行时状态，
 * 不该让整个调用栈炸掉，交给上层兜底。
 */
function runQuiet(argv, timeout) {
  try {
    const out = execFileSync(argv[0], argv.slice(1), {
      timeout,
      encoding: "utf8",
      stdio: ["pipe", "pipe", "pipe"],
    });
    const text = normalizeText(out);
    return text || null;
  } catch {
    return null;
  }
}

/** macOS：从登录钥匙串读设备私钥；account 名有历史变体，读不到时回退。 */
function readMacosSecret() {
  for (const account of [KEYCHAIN_ACCOUNT, KEYCHAIN_ACCOUNT_FALLBACK]) {
    const text = runQuiet(
      ["security", "find-generic-password", "-s", "croli", "-a", account, "-w"],
      20_000,
    );
    if (text) return text;
  }
  return null;
}

/** Linux：从 Secret Service（gnome-keyring / KWallet）读设备私钥。 */
function readLinuxSecret() {
  const text = runQuiet(
    ["secret-tool", "lookup", "service", "croli", "username", KEYCHAIN_ACCOUNT],
    20_000,
  );
  return text || null;
}

/** 按平台选凭据读取器；非三大平台返回 null。 */
function readPlatformSecret(platform) {
  const plat = String(platform || "").toLowerCase();
  if (plat.startsWith("win") || plat === "nt") return readWindowsSecret();
  if (plat.startsWith("darwin") || plat.startsWith("mac")) return readMacosSecret();
  if (plat.startsWith("linux")) return readLinuxSecret();
  return null;
}

// ---------------------------------------------------------------------------
// 缓存
// ---------------------------------------------------------------------------

/** `~/.cache/dcg/croli-device-key.json`（路径固定，跨平台一致）。 */
function defaultCachePath() {
  return join(homedir(), ...CACHE_RELPATH);
}

/** 把 `~/xxx` 这类路径展开成绝对路径（Windows 上 `~\xxx` 也支持）。 */
function expandHome(p) {
  return String(p).replace(/^~(?=$|[\\/])/, homedir());
}

/**
 * 读缓存。
 *
 * 文件坏了就当没有（不能因为一个残缺 JSON 让整条链路不可用）；读出来再包一层
 * try/catch，私钥解析失败同样当没有，交给凭据存储兜底。
 */
function readCache(cachePath) {
  try {
    if (!existsSync(cachePath)) return null;
    const payload = JSON.parse(readFileSync(cachePath, "utf8"));
    const b64 = payload?.private_key_pkcs8_b64;
    if (!b64) return null;
    return buildIdentity(b64);
  } catch {
    return null;
  }
}

/**
 * 原子写缓存并收紧权限。
 *
 * 先写临时文件再 rename：并发调用（多进程同时启动）不会读到写了一半的 JSON。
 * 缓存只是加速/兜底手段，写不进去（只读家目录、容器里无 home）不该中断请求。
 */
function writeCache(cachePath, identity) {
  try {
    mkdirSync(dirname(cachePath), { recursive: true });
    const payload = JSON.stringify({
      private_key_pkcs8_b64: identity.privateKeyPkcs8B64,
      device_id: identity.deviceId,
    });
    // 先写临时文件再 rename：并发进程同时启动时，不会读到写了一半的 JSON。
    const tmp = `${cachePath}.${process.pid}.tmp`;
    writeFileSync(tmp, payload, { mode: 0o600 });
    renameSync(tmp, cachePath);
  } catch {
    // 写不进去不影响主流程
  }
}

// ---------------------------------------------------------------------------
// 设备身份统一入口
// ---------------------------------------------------------------------------

/**
 * 按「环境变量文件 → 本地缓存 → 系统凭据存储」的顺序拿到设备身份。
 *
 * 为什么是这个顺序：
 *   1. `CROLI_DEVICE_KEY_FILE` 是显式覆盖，测试 / 多设备调试必须最高优先；
 *   2. 缓存是上次读到凭据后的落盘快照，启动时先命中可省一次系统 API 调用；
 *   3. 系统凭据存储是权威来源（客户端可能刚重新注册过设备），最后兜底。
 *
 * `env` / `platform` / `cacheFile` 可注入，是为了离线单测能模拟三种平台而不真跑在
 * 对应系统上。
 *
 * @param {{env?: object, platform?: string, cacheFile?: string|null}} [opts]
 * @returns {{privateKey: import("node:crypto").KeyObject, deviceId: string, privateKeyPkcs8B64: string}}
 */
export function loadDeviceIdentity({ env = process.env, platform = process.platform, cacheFile = null } = {}) {
  const envMap = env || {};
  const cachePath = expandHome(cacheFile || defaultCachePath());

  // 1) 显式文件覆盖：PEM 或 DER 都行，读不到就报「路径不对」而不是静默回落。
  const keyFile = expandHome(String(envMap.CROLI_DEVICE_KEY_FILE ?? "").trim());
  if (keyFile) {
    try {
      const material = readFileSync(keyFile);
      // 故意不写缓存：环境变量覆盖通常是测试/临时密钥，写进 ~/.cache 会污染真实设备。
      return buildIdentity(material);
    } catch (err) {
      throw new CroliDeviceError(`CROLI_DEVICE_KEY_FILE 指向的文件读不到：${keyFile}（${err.message}）`, DEVICE_ERROR_CODE);
    }
  }

  // 2) 缓存兜底（先于系统 API：命中即省一次外部调用）。
  const cached = readCache(cachePath);
  if (cached) return cached;

  // 3) 系统凭据存储。
  const secret = readPlatformSecret(platform);
  if (secret) {
    try {
      const identity = buildIdentity(secret);
      writeCache(cachePath, identity);
      return identity;
    } catch {
      // 凭据存储里的内容坏掉了，继续往下走（没有更多来源就直接报错）。
    }
  }

  throw new CroliDeviceError(
    `未找到 Croli 设备凭据：请安装并登录一次 Croli 官方客户端（Windows 凭据管理器 target=${WINDOWS_TARGET}；` +
      `macOS 钥匙串 service=croli / ${KEYCHAIN_ACCOUNT}；Linux Secret Service service=croli username=${KEYCHAIN_ACCOUNT}），` +
      `或设置 CROLI_DEVICE_KEY_FILE 指向一个 P-256 私钥文件；缓存路径 ${cachePath}`,
    DEVICE_ERROR_CODE,
  );
}

// ---------------------------------------------------------------------------
// 反代
// ---------------------------------------------------------------------------

/**
 * Croli 线反代：与 `LineRelay` 接口兼容，塞进 `lineRelays` Map 后由 server.mjs 统一调度。
 *
 * 与 LineRelay 的唯一实质差异：每次转发前注入 4 个设备签名头（签名绑定本次请求的
 * method / path / body / key / 时间 / nonce），且对上游响应不做任何形状转换，原样返回，
 * 由 server.mjs 负责透传（含 SSE 流）。
 */
export class CroliRelay {
  /**
   * @param {{line: object, pool: object, log?: Function, timeoutMs?: number, fetchImpl?: Function, identity?: object|null}} options
   */
  constructor({ line, pool, log = () => {}, timeoutMs = 300_000, fetchImpl = fetch, identity = null } = {}) {
    this.line = line;
    this.pool = pool;
    this.log = log;
    this.timeoutMs = timeoutMs;
    this.fetchImpl = fetchImpl;
    // 设备身份懒加载：构造时不一定需要，真正转发时再读，避免启动阶段因为缺凭据
    // 直接炸掉整条线。构造时传入 identity 则直接复用（离线测试 / 已缓存身份）。
    this._identity = identity;
    this._identityPromise = null;
  }

  status() {
    return {
      ok: true,
      line: this.line.id,
      upstream: this.line.apiBase ?? CROLI_BASE,
      keyPrefix: this.line.keyPrefix ?? "csk_",
      pool: this.pool?.stats?.() ?? null,
    };
  }

  acquire({ exclude = [] } = {}) {
    const account = this.pool.pick({ exclude });
    if (account) return account;

    // Croli 不是匿名线（anonymous: false），免费模型也要 csk_ key + 设备签名，
    // 池子空就是真的没有可用账号，报 no_account。
    const error = new Error(`号池里没有可用账号（${this.line.id}）：先注册一批，或清掉冷却。`);
    error.status = 503;
    error.code = "no_account";
    throw error;
  }

  /** 懒加载设备身份；失败时清空 promise，允许下次重试。 */
  async #getIdentity() {
    if (this._identity) return this._identity;
    if (!this._identityPromise) {
      // 用 then 包一层：loadDeviceIdentity 同步抛错时也能进 catch 并清空缓存。
      this._identityPromise = Promise.resolve()
        .then(() => loadDeviceIdentity({ env: process.env, platform: process.platform }))
        .catch((err) => {
          this._identityPromise = null;
          throw err;
        });
    }
    return this._identityPromise;
  }

  /**
   * 透传一次请求，带账号级故障转移：最多试 3 个账号，遇到 401/403/429/5xx 换下一个，
   * 全失败抛最后一个错误（带 status / code）。
   *
   * @returns {Promise<{response: Response, account: object, path: string}>}
   */
  async forward(req, path, { body = null, headers = {}, exclude = [], signal = null } = {}) {
    // 目标 URL = CROLI_BASE + path。path 形如 /chat/completions，这里额外剥掉调用方
    // 可能多带的 /v1 前缀（与 LineRelay 一致），避免拼出 /v1/v1/...。
    const cleanPath = String(path ?? "").replace(/^\/v1/, "");
    const targetUrl = `${CROLI_BASE}${cleanPath}`;

    let lastError = null;
    let lastAccountId = null;
    const excludeList = Array.isArray(exclude) ? exclude : [];

    for (let attempt = 0; attempt < 3; attempt++) {
      let account;
      try {
        account = this.acquire({ exclude: excludeList });
      } catch (error) {
        // 池子里没有下一个账号了。这时候 lastError 才是真正的原因（比如上游 401），
        // 不能拿「没有可用账号」把它盖掉；补一个统一 code，调用方仍能按错误码分支。
        if (lastError) {
          lastError.accountId = lastAccountId;
          if (!lastError.code) lastError.code = "all_keys_failed";
          // 传输层错误没有 HTTP status，补一个 503，保证调用方拿到的错误始终带 status。
          if (!lastError.status) lastError.status = 503;
          throw lastError;
        }
        throw error;
      }
      lastAccountId = account.id;
      excludeList.push(account.id);

      // 超时 + 调用方 signal 的手动桥接：任一 abort 都会取消本次 fetch。
      // 等价于 AbortSignal.any([AbortSignal.timeout(timeoutMs), signal])，
      // 但不依赖 Node 20.3+ 才有的 AbortSignal.any，Node 20.0 也能跑。
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), this.timeoutMs);
      const onAbort = () => controller.abort();
      if (signal?.aborted) {
        // 调用方在进循环前就取消了：立刻 abort，避免还发出一次无用请求。
        controller.abort();
      } else {
        signal?.addEventListener?.("abort", onAbort, { once: true });
      }

      try {
        // GET/HEAD 按 HTTP 语义不发送 body；签名也必须用「实际发送的字节」，
        // 否则 service 端按收到的空 body 重算摘要，会和签名里的摘要对不上。
        const sendBody = req.method !== "GET" && req.method !== "HEAD" ? body : null;

        // 设备签名必须拿到身份后才能签；身份缺失会抛 CroliDeviceError，属整条线故障。
        const identity = await this.#getIdentity();
        const deviceHeaders = deviceSignHeaders({
          sk: account.apiKey,
          method: req.method,
          url: targetUrl,
          body: sendBody,
          identity,
        });

        // 头全部重建，不透传调用方的任何头：
        //   · authorization / x-api-key / cookie 是凭据，必须用号池账号的 Bearer 覆盖；
        //   · host / content-length / user-agent 由 fetch 按目标 URL 重新计算，透传会错；
        //   · 任何 x-croli-* 是上游设备签名，必须由本次签名重新生成，不能沿用调用方的。
        const requestHeaders = {
          authorization: `Bearer ${account.apiKey}`,
          "user-agent": CROLI_UA,
          "content-type": pickHeader(headers, "content-type") ?? "application/json",
        };
        // accept / anthropic-version 是无凭据的功能性头，透传不影响安全，且
        // anthropic-version 是 /v1/messages 路径所需的内容协商头。
        const accept = pickHeader(headers, "accept");
        const anthropicVersion = pickHeader(headers, "anthropic-version");
        if (accept) requestHeaders.accept = accept;
        if (anthropicVersion) requestHeaders["anthropic-version"] = anthropicVersion;
        Object.assign(requestHeaders, deviceHeaders);

        const response = await this.fetchImpl(targetUrl, {
          method: req.method,
          headers: requestHeaders,
          // body 若是 Buffer，直接当 body 传给 fetch，不再 JSON.stringify——
          // 否则签名时按原始字节算的 sha256 与实际发送的字节对不上，验签必挂。
          ...(sendBody ? { body: sendBody } : {}),
          signal: controller.signal,
        });

        if (RETRYABLE.has(response.status) && attempt < 2) {
          const text = await response.clone().text().catch(() => "");
          this.pool.recordResult?.(account.id, {
            ok: false,
            error: `HTTP ${response.status} ${text.slice(0, 120)}`,
            cooldownMs: response.status === 429 ? COOLDOWN_RATE_MS : COOLDOWN_AUTH_MS,
          });
          lastError = Object.assign(new Error(`upstream HTTP ${response.status}`), { status: response.status });
          this.log("warn", `${this.line.id}: ${account.email ?? account.id} HTTP ${response.status}，换下一个账号`);
          continue;
        }

        // 不可重试的错误，或最后一次尝试仍可重试：按「是否算账号的错」记录。
        const blamed = [401, 403, 429].includes(response.status) || response.status >= 500;
        this.pool.recordResult?.(account.id, { ok: !blamed });
        return { response, account, path: cleanPath };
      } catch (error) {
        // 设备身份是整条线共享的：缺凭据/私钥坏了不是某个账号的错，
        // 直接抛出，不换号、也不把号池里的账号标脏。
        if (error instanceof CroliDeviceError) {
          throw error;
        }
        // 调用方主动取消（客户端断开）不是账号的错：直接抛出，不冷却、不换号。
        // 超时走的是 controller.abort()，此时 signal.aborted 为 false，仍按失败记录。
        if (signal?.aborted) {
          throw error;
        }
        this.pool.recordResult?.(account.id, {
          ok: false,
          error: `transport: ${error.message}`,
          cooldownMs: COOLDOWN_RATE_MS,
        });
        lastError = error;
      } finally {
        clearTimeout(timer);
        signal?.removeEventListener?.("abort", onAbort);
      }
    }

    const error = new Error(`所有 ${this.line.id} Key 都失败了（${lastError?.message ?? "unknown"}）`);
    error.status = lastError?.status && lastError.status < 500 ? lastError.status : 503;
    error.code = "all_keys_failed";
    error.accountId = lastAccountId;
    throw error;
  }
}
