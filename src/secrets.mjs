/**
 * src/secrets.mjs
 *
 * 一个极简、零依赖的“秘密保险库”实现：
 *  - Windows 上用 DPAPI(CurrentUser) 加密落盘，密钥由当前 Windows 用户绑定，
 *    即使文件被拷走，没有该用户凭据也无法解密。
 *  - 非 Windows 上退化为明文（base64 存储），并用 `store.degraded` 显式标记，
 *    避免调用方误以为自己拿到的是加密存储。
 *
 * 设计取舍（为什么这样写）：
 *  - 所有落盘写入都走 “tmp + rename”，保证原子性：中途崩溃不会留下半个 JSON。
 *  - Windows 上用 `icacls` 收紧文件权限（继承关闭 + 仅当前用户可读），防止同机
 *    其他低权限账户直接读走明文或密文。icacls 失败不影响主流程，因此忽略错误。
 *  - 明文绝不拼进命令行：通过环境变量 DCG_SECRET_IN 传入 base64，避免明文出现在
 *    PowerShell 命令行（会泄露到进程列表 / 事件日志）。
 *  - 坏 JSON 不静默丢弃：先备份成 `<path>.corrupt.<ts>` 再当空 vault，保留取证痕迹。
 *  - 所有对外抛出的错误统一包装成 SecretStoreError，并携带 code，方便上层做
 *    分支判断，而不是靠字符串匹配错误信息。
 */

import { execFileSync } from "node:child_process";
import {
  promises as fs,
  constants as fsConstants,
} from "node:fs";
import path from "node:path";

/** 错误码常量，集中定义避免散落的魔法字符串。 */
export const ERROR_CODES = {
  BAD_KEY: "BAD_KEY",
  IO_ERROR: "IO_ERROR",
  PARSE_ERROR: "PARSE_ERROR",
  ENCRYPT_ERROR: "ENCRYPT_ERROR",
  DECRYPT_ERROR: "DECRYPT_ERROR",
};

/**
 * 带 code 的错误类型。
 * code 用于程序化判断（如 BAD_KEY / IO_ERROR），不依赖 message 文案。
 */
export class SecretStoreError extends Error {
  constructor(message, code) {
    super(message);
    this.name = "SecretStoreError";
    this.code = code;
  }
}

/** key 命名白名单：字母/数字/点/下划线/冒号/连字符，长度 1~64。 */
const KEY_RE = /^[A-Za-z0-9._:-]{1,64}$/;

/** vault 文件结构版本，便于将来升级格式时做兼容判断。 */
const VAULT_VERSION = 1;

/** 默认保险库落盘路径（相对项目根，由调用方按需覆盖）。 */
const DEFAULT_VAULT_PATH = path.join("data", "secrets.vault");

/**
 * 执行一段 PowerShell 脚本，输入通过环境变量 DCG_SECRET_IN(base64) 传入，
 * 输出取脚本最后一段 stdout（同样是 base64）。
 *
 * 为什么不把明文/密文直接写进 -Command 参数：
 * 命令行参数会进入进程列表、审计日志，等于把秘密暴露给同机其他用户。
 *
 * @param {string} script PowerShell 脚本主体
 * @param {Buffer|string} payload 传给脚本的原始字节（自动 base64）
 * @returns {Buffer} 脚本输出的原始字节
 */
function runPowerShell(script, payload) {
  const b64Input = Buffer.from(payload).toString("base64");
  const stdout = execFileSync(
    "powershell.exe",
    ["-NoProfile", "-NonInteractive", "-Command", script],
    {
      // 注入输入变量，同时保留原有环境，避免破坏 PowerShell 的运行环境。
      env: { ...process.env, DCG_SECRET_IN: b64Input },
      encoding: "utf8",
      // 加密数据可能较大（RSA/长密钥），给足缓冲，避免 ENOBUFS。
      maxBuffer: 64 * 1024 * 1024,
      windowsHide: true,
    },
  );
  return Buffer.from(stdout.trim(), "base64");
}

/**
 * 先显式加载 System.Security 程序集。
 * 部分环境（精简镜像、受限令牌、未加载默认程序集的 PowerShell）不会自动
 * 载入 ProtectedData，不显式 Add-Type 会直接报“找不到类型”，导致 DPAPI 形同虚设。
 */
const DPAPI_ASSEMBLY = "Add-Type -AssemblyName System.Security";

/** DPAPI 加密脚本：Base64 进，Base64 出。 */
const DPAPI_PROTECT_SCRIPT = `
${DPAPI_ASSEMBLY}
$in = [Convert]::FromBase64String($env:DCG_SECRET_IN)
$out = [System.Security.Cryptography.ProtectedData]::Protect($in, $null, 'CurrentUser')
[Convert]::ToBase64String($out)
`;

/** DPAPI 解密脚本：Base64 进，Base64 出。 */
const DPAPI_UNPROTECT_SCRIPT = `
${DPAPI_ASSEMBLY}
$in = [Convert]::FromBase64String($env:DCG_SECRET_IN)
$out = [System.Security.Cryptography.ProtectedData]::Unprotect($in, $null, 'CurrentUser')
[Convert]::ToBase64String($out)
`;

/**
 * 探测当前环境是否可用 DPAPI。
 *
 * 通过一次真实的 Protect/Unprotect 往返来判断，而不是仅看 platform：
 * 有些 Windows 环境（如受限令牌、无用户凭据的沙箱）即使平台是 win32，
 * DPAPI 也可能失败，只有实测才能确认。非 Windows 平台直接返回 false。
 *
 * @returns {boolean}
 */
export function isDpapiAvailable() {
  if (process.platform !== "win32") return false;
  try {
    const probe = Buffer.from("dcg-probe", "utf8");
    const enc = protectWithDpapi(probe);
    if (!enc) return false;
    const dec = unprotectWithDpapi(enc);
    return !!dec && dec.toString("utf8") === "dcg-probe";
  } catch {
    return false;
  }
}

/**
 * 用 DPAPI 加密明文。
 * 不可用或失败时返回 null，不抛异常——调用方可据此降级到明文。
 *
 * @param {Buffer|string} plaintext
 * @returns {Buffer|null}
 */
export function protectWithDpapi(plaintext) {
  if (process.platform !== "win32") return null;
  try {
    return runPowerShell(DPAPI_PROTECT_SCRIPT, plaintext);
  } catch {
    return null;
  }
}

/**
 * 用 DPAPI 解密密文。
 * 不可用或失败（例如换了用户/机器导致无法解密）时返回 null，不抛异常。
 *
 * @param {Buffer|string} ciphertext
 * @returns {Buffer|null}
 */
export function unprotectWithDpapi(ciphertext) {
  if (process.platform !== "win32") return null;
  try {
    return runPowerShell(DPAPI_UNPROTECT_SCRIPT, ciphertext);
  } catch {
    return null;
  }
}

export class SecretStore {
  /**
   * @param {object} [options]
   * @param {string} [options.path] vault 文件路径，默认 data/secrets.vault
   * @param {(msg: string) => void} [options.log] 日志回调，默认静默
   * @param {string} [options.platform] 平台标识，默认 process.platform，测试可注入
   */
  constructor({ path: vaultPath = DEFAULT_VAULT_PATH, log = () => {}, platform = process.platform } = {}) {
    this.path = vaultPath;
    this.log = log;
    this.platform = platform;

    // 缓存在内存里的条目表：{ key: { v: "dpapi"|"plain", data: base64 } }
    // 每次读写都从内存同步落盘，避免频繁解析 JSON。
    this.entries = {};

    // degraded 标记：非 Windows 或 DPAPI 不可用时为 true，提示“并非加密存储”。
    // 在构造时一次性探测，后续保持一致，调用方可随时读取。
    this.degraded = false;
    if (platform !== "win32") {
      this.degraded = true;
    } else {
      this.degraded = !isDpapiAvailable();
    }

    // 简单的异步互斥锁：并发 set 时串行化“读-改-写”，避免竞态丢数据。
    // 实现为 promise 链，前一个操作完成后才执行下一个。
    this._lock = Promise.resolve();
  }

  /**
   * 串行执行一个临界区：把 promise 链起来，保证同一时刻只有一个写操作在跑。
   * 这样即使调用方并发 set 10 次，也不会出现“互相覆盖丢数据”的问题。
   */
  async _withLock(fn) {
    const prev = this._lock;
    let release;
    this._lock = new Promise((resolve) => {
      release = resolve;
    });
    try {
      // 等待前一个临界区结束，再执行当前任务。
      await prev;
      return await fn();
    } finally {
      release();
    }
  }

  /** 校验 key 是否符合命名规则，非法直接抛 BAD_KEY。 */
  #assertKey(key) {
    if (typeof key !== "string" || !KEY_RE.test(key)) {
      throw new SecretStoreError(
        `非法 key: ${String(key)}，只允许 [A-Za-z0-9._:-]{1,64}`,
        ERROR_CODES.BAD_KEY,
      );
    }
  }

  /**
   * 读取并解析 vault 文件。
   * 文件不存在 → 空 vault（不报错）；坏 JSON → 备份后当空 vault。
   */
  async #load() {
    let raw;
    try {
      raw = await fs.readFile(this.path, "utf8");
    } catch (err) {
      if (err.code === "ENOENT") {
        // 首次使用，尚无文件，视为空 vault。
        this.entries = {};
        return;
      }
      throw new SecretStoreError(`读取 vault 失败: ${err.message}`, ERROR_CODES.IO_ERROR);
    }

    if (raw.trim() === "") {
      this.entries = {};
      return;
    }

    try {
      const parsed = JSON.parse(raw);
      const entries = parsed && typeof parsed === "object" && parsed.entries;
      if (!entries || typeof entries !== "object") {
        throw new Error("缺少 entries 字段");
      }
      // 只保留结构正确的条目，过滤掉残缺数据，避免后续取值出错。
      const next = {};
      for (const [k, v] of Object.entries(entries)) {
        if (v && (v.v === "dpapi" || v.v === "plain") && typeof v.data === "string") {
          next[k] = v;
        }
      }
      this.entries = next;
    } catch (err) {
      // 坏 JSON 不能静默丢弃：先备份原文件，保留现场便于排查，再当作空 vault。
      const ts = Date.now();
      const backup = `${this.path}.corrupt.${ts}`;
      try {
        await fs.rename(this.path, backup);
        this.log(`vault 文件损坏，已备份到 ${backup}`);
      } catch (backupErr) {
        this.log(`vault 文件损坏且备份失败: ${backupErr.message}`);
      }
      this.entries = {};
    }
  }

  /**
   * 把内存中的条目写回磁盘：tmp + rename 保证原子性。
   * Windows 上额外用 icacls 收紧权限，失败忽略（仅是加固，不影响功能）。
   */
  async #persist() {
    const payload = JSON.stringify(
      { version: VAULT_VERSION, entries: this.entries },
      null,
      2,
    );

    // 临时文件用随机后缀，避免并发写互相踩踏。
    const tmp = `${this.path}.${process.pid}.${Date.now()}.${Math.random()
      .toString(36)
      .slice(2)}.tmp`;

    try {
      await fs.writeFile(tmp, payload, "utf8");
      // rename 在同分区下是原子操作，写入成功即落盘成功。
      await fs.rename(tmp, this.path);
    } catch (err) {
      // 写入失败时清理临时文件，避免留下垃圾。
      try {
        await fs.unlink(tmp);
      } catch {
        /* 临时文件可能已不存在，忽略 */
      }
      throw new SecretStoreError(`写入 vault 失败: ${err.message}`, ERROR_CODES.IO_ERROR);
    }

    if (this.platform === "win32") {
      try {
        // 关闭继承 + 只授权当前用户，防止同机其他账户读取。
        execFileSync(
          "icacls",
          [this.path, "/inheritance:r", "/grant:r", `${process.env.USERNAME}:F`],
          { stdio: "ignore", windowsHide: true },
        );
      } catch {
        // 权限收紧失败不影响主流程，忽略即可。
      }
    }
  }

  /**
   * 把明文按当前环境的能力加密/编码成 { v, data } 条目。
   * Windows 可用 DPAPI 就加密；否则退化为 plain（base64 存储原始字节）。
   */
  #encode(plaintext) {
    const raw = Buffer.from(plaintext, "utf8");
    if (!this.degraded && this.platform === "win32") {
      const enc = protectWithDpapi(raw);
      if (enc) return { v: "dpapi", data: enc.toString("base64") };
      // 理论上不会走到这里（构造时已探测），但保险起见降级为明文。
    }
    return { v: "plain", data: raw.toString("base64") };
  }

  /** 把 { v, data } 条目还原成明文字符串；失败抛 DECRYPT_ERROR。 */
  #decode(entry) {
    const raw = Buffer.from(entry.data, "base64");
    if (entry.v === "dpapi") {
      const dec = unprotectWithDpapi(raw);
      if (!dec) {
        throw new SecretStoreError(
          "DPAPI 解密失败，可能是换了用户或机器",
          ERROR_CODES.DECRYPT_ERROR,
        );
      }
      return dec.toString("utf8");
    }
    // plain：直接还原原始字节。
    return raw.toString("utf8");
  }

  /**
   * 写入一个 key。
   * @param {string} key
   * @param {string} value
   * @returns {Promise<void>}
   */
  async set(key, value) {
    this.#assertKey(key);
    if (typeof value !== "string") {
      throw new SecretStoreError("value 必须是字符串", ERROR_CODES.BAD_KEY);
    }
    await this._withLock(async () => {
      await this.#load();
      this.entries[key] = this.#encode(value);
      await this.#persist();
    });
  }

  /**
   * 读取一个 key。
   * @param {string} key
   * @returns {Promise<string|null>} 不存在返回 null
   */
  async get(key) {
    this.#assertKey(key);
    // get 只读，理论上可并发；这里仍走锁，保证与写操作的内存视图一致。
    return this._withLock(async () => {
      await this.#load();
      const entry = this.entries[key];
      if (!entry) return null;
      try {
        return this.#decode(entry);
      } catch (err) {
        if (err instanceof SecretStoreError) throw err;
        throw new SecretStoreError(`解密失败: ${err.message}`, ERROR_CODES.DECRYPT_ERROR);
      }
    });
  }

  /**
   * 判断 key 是否存在。
   * @param {string} key
   * @returns {Promise<boolean>}
   */
  async has(key) {
    this.#assertKey(key);
    return this._withLock(async () => {
      await this.#load();
      return Object.prototype.hasOwnProperty.call(this.entries, key);
    });
  }

  /**
   * 删除一个 key。
   * @param {string} key
   * @returns {Promise<boolean>} 原本存在并删除成功返回 true，不存在返回 false
   */
  async delete(key) {
    this.#assertKey(key);
    return this._withLock(async () => {
      await this.#load();
      if (!Object.prototype.hasOwnProperty.call(this.entries, key)) {
        return false;
      }
      delete this.entries[key];
      await this.#persist();
      return true;
    });
  }

  /**
   * 列出所有 key 名（不含值）。
   * @returns {Promise<string[]>}
   */
  async list() {
    return this._withLock(async () => {
      await this.#load();
      return Object.keys(this.entries).sort();
    });
  }

  /**
   * 重新加密并重写所有条目（rotate）。
   * 对 dpapi 条目重新加密一次，明文条目原样重写。
   * @returns {Promise<{rotated: number}>} 重写的条目数量
   */
  async rotate() {
    return this._withLock(async () => {
      await this.#load();
      const count = Object.keys(this.entries).length;
      // 重新编码每一个条目：dpapi 的会拿到新的密文，plain 的保持明文。
      for (const [key, entry] of Object.entries(this.entries)) {
        if (entry.v === "plain") {
          const raw = Buffer.from(entry.data, "base64");
          this.entries[key] = { v: "plain", data: raw.toString("base64") };
        } else {
          const raw = Buffer.from(entry.data, "base64");
          const dec = unprotectWithDpapi(raw);
          if (!dec) {
            throw new SecretStoreError(
              "DPAPI 解密失败，无法 rotate",
              ERROR_CODES.DECRYPT_ERROR,
            );
          }
          this.entries[key] = this.#encode(dec.toString("utf8"));
        }
      }
      await this.#persist();
      return { rotated: count };
    });
  }
}

export default SecretStore;
