// 统一代理池：静态代理导入、动态住宅粘性网关、短效 API 提取源。
//
// 为什么把三种形态放在一个文件里：
//   · 注册机真正需要的是“一个可以轮换、可测活、可持久化的出口”，而不是三种
//     互不相干的数据结构；静态代理负责兜底，住宅网关负责高质量出口，API 源
//     负责短效补货，它们共享同一套解析、脱敏和健康度规则；
//   · 只依赖 node: 内置模块，避免为了一个代理池把 undici / proxy-agent 之类
//     的依赖塞进网关进程；测活时仍可通过 fetchImpl 注入测试桩，不需要真连外网。
//
// 安全约定：
//   1. 任何日志统一走 safeLog/redactText，代理密码与提取链接 token 不落日志；
//   2. 落盘使用同目录临时文件 + rename，避免进程被杀时留下半个 JSON；
//   3. list/pick 返回副本，调用方改坏返回值不会影响池内状态。

import { randomBytes, randomUUID } from "node:crypto";
import {
  closeSync,
  existsSync,
  fsyncSync,
  mkdirSync,
  openSync,
  readFileSync,
  renameSync,
  unlinkSync,
  writeSync,
} from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import http from "node:http";
import https from "node:https";
import net from "node:net";
import tls from "node:tls";

const ALLOWED_PROTOCOLS = new Set(["http", "https", "socks5", "socks5h"]);
const FAILURE_LIMIT = 3;
const DEFAULT_HEALTH_URL = "https://api.ipify.org?format=json";
const DEFAULT_POOL_PATH = fileURLToPath(new URL("../data/proxy-pool.json", import.meta.url));
const POOL_SCHEMA = "dcg.proxy-pool@1";
const USER_AGENT = "deepaiapi-proxy-pool/1.0";

/* ------------------------------------------------------------------ 基础工具 */

function isPlainObject(value) {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function asText(value) {
  return value === undefined || value === null ? "" : String(value);
}

function clampInt(value, min, max, fallback) {
  const number = Number(value);
  if (!Number.isFinite(number)) return fallback;
  return Math.min(max, Math.max(min, Math.trunc(number)));
}

/** URL 里被百分号编码的账密要还原；坏掉的 % 不应当让整条代理作废。 */
function safeDecode(value) {
  try {
    return decodeURIComponent(value);
  } catch {
    return value;
  }
}

function normalizeProtocol(value) {
  const raw = asText(value).trim().toLowerCase();
  if (raw === "socks") return "socks5";
  if (raw === "socks5-hostname") return "socks5h";
  return ALLOWED_PROTOCOLS.has(raw) ? raw : "";
}

function stripBrackets(host) {
  return asText(host).trim().replace(/^\[|\]$/g, "");
}

function formatHostPort(host, port) {
  const clean = stripBrackets(host);
  // IPv6 作为 URL authority 必须带方括号，否则 :port 会和地址里的冒号混淆。
  return net.isIP(clean) === 6 ? `[${clean}]:${port}` : `${clean}:${port}`;
}

function validPort(value) {
  const port = Number(value);
  return Number.isInteger(port) && port >= 1 && port <= 65535 ? port : 0;
}

/** 解析 `host:port` / `[::1]:port`，其他带冒号的形态一律交给上层判断。 */
function parseHostPortText(text) {
  const raw = asText(text).trim();
  if (!raw) return null;
  let host = "";
  let portText = "";
  if (raw.startsWith("[")) {
    const end = raw.indexOf("]");
    if (end < 0 || raw[end + 1] !== ":") return null;
    host = raw.slice(1, end);
    portText = raw.slice(end + 2);
  } else {
    const colon = raw.lastIndexOf(":");
    if (colon <= 0) return null;
    host = raw.slice(0, colon);
    portText = raw.slice(colon + 1);
    // 未加方括号的 IPv6 无法判断哪个冒号是端口分隔符，直接拒绝。
    if (host.includes(":")) return null;
  }
  const port = validPort(portText);
  if (!host || !/^\d+$/.test(portText) || !port || /\s/.test(host)) return null;
  return { host: stripBrackets(host), port };
}

/** 从原始 URL 文本中取显式端口；URL 会把 :80/:443 归一化掉，不能只看 url.port。 */
function explicitPortFromUrl(raw, url) {
  const schemeAt = raw.indexOf("://");
  if (schemeAt < 0) return 0;
  let authority = raw.slice(schemeAt + 3);
  const stop = authority.search(/[/?#]/);
  if (stop >= 0) authority = authority.slice(0, stop);
  const at = authority.lastIndexOf("@");
  if (at >= 0) authority = authority.slice(at + 1);
  const parsed = parseHostPortText(authority);
  if (parsed) return parsed.port;
  return validPort(url.port);
}

/**
 * 解析单行代理字符串。
 *
 * 支持四种主格式（与 RegisterHub 的导入器一致）：
 *   http://user:pass@host:port / socks5h://...
 *   user:pass@host:port
 *   host:port:user:pass
 *   host:port
 *
 * 解析失败返回 null 而不是抛异常，导入器才能把坏行计入 skipped 后继续处理。
 */
export function parseProxyLine(line, defaultProtocol = "http") {
  const raw = asText(line).trim();
  if (!raw || raw.startsWith("#") || /[\r\n\0]/.test(raw)) return null;
  const fallbackProtocol = normalizeProtocol(defaultProtocol) || "http";

  // 1) 完整 URL 形态。userinfo 中的特殊字符按 URL 规则解码。
  if (raw.includes("://")) {
    let url;
    try {
      url = new URL(raw);
    } catch {
      return null;
    }
    const protocol = normalizeProtocol(url.protocol.replace(/:$/, ""));
    if (!protocol) return null;
    const host = stripBrackets(url.hostname);
    const port = explicitPortFromUrl(raw, url);
    if (!host || !port || /\s/.test(host)) return null;
    return {
      protocol,
      host,
      port,
      username: safeDecode(url.username),
      password: safeDecode(url.password),
    };
  }

  // 2) host:port:user:pass —— 必须优先于 user:pass@host:port，因为密码里
  //    可能包含 @、:、/，从右侧找 @ 会误伤；这里用第一个冒号切 host/port。
  const colonForm = /^(\[[^\]]+\]|[^:\s]+):(\d{1,5}):([^:\s]+):(.*)$/.exec(raw);
  if (colonForm) {
    const host = stripBrackets(colonForm[1]);
    const port = validPort(colonForm[2]);
    if (!host || !port || /\s/.test(host)) return null;
    return {
      protocol: fallbackProtocol,
      host,
      port,
      username: safeDecode(colonForm[3]),
      password: safeDecode(colonForm[4]),
    };
  }

  // 3) user:pass@host:port。用最后一个 @ 分界，密码里的 @ 不会被截断。
  if (raw.includes("@")) {
    const at = raw.lastIndexOf("@");
    const credentials = raw.slice(0, at);
    const hp = parseHostPortText(raw.slice(at + 1));
    if (!hp) return null;
    const colon = credentials.indexOf(":");
    const username = colon >= 0 ? credentials.slice(0, colon) : credentials;
    const password = colon >= 0 ? credentials.slice(colon + 1) : "";
    return { protocol: fallbackProtocol, host: hp.host, port: hp.port, username: safeDecode(username), password: safeDecode(password) };
  }

  // 4) host:port。
  const hp = parseHostPortText(raw);
  if (!hp) return null;
  return { protocol: fallbackProtocol, host: hp.host, port: hp.port, username: "", password: "" };
}

/** JSON 对象 -> 结构化代理；兼容代理商 API 常见的字段别名。 */
function proxyFromObject(item, defaultProtocol = "http") {
  if (!isPlainObject(item)) return null;

  // 有些接口把完整 URL 放在 url/proxy/proxy_url/addr/address 中。
  for (const key of ["url", "proxy", "proxy_url", "addr", "address", "endpoint"]) {
    const value = item[key];
    if (typeof value === "string" && value.trim()) {
      const parsed = parseProxyLine(value);
      if (parsed) return parsed;
    }
  }

  const hostRaw = item.ip ?? item.host ?? item.server ?? item.hostname;
  const portRaw = item.port ?? item.server_port ?? item.serverPort;
  if (hostRaw === undefined || portRaw === undefined) return null;
  const host = stripBrackets(hostRaw);
  const port = validPort(portRaw);
  if (!host || !port) return null;

  const protocol =
    normalizeProtocol(item.protocol ?? item.scheme ?? item.type) ||
    normalizeProtocol(defaultProtocol) ||
    "http";
  const username = asText(item.username ?? item.user ?? "");
  const password = asText(item.password ?? item.pass ?? item.pwd ?? item.passwd ?? "");

  // 先拼成标准 URL 再复用 parseProxyLine，保证所有入口的校验规则完全一致。
  const auth = username || password ? `${encodeURIComponent(username)}:${encodeURIComponent(password)}@` : "";
  return parseProxyLine(`${protocol}://${auth}${formatHostPort(host, port)}`);
}

const JSON_CONTAINER_KEYS = [
  "data",
  "list",
  "proxies",
  "proxy",
  "proxy_list",
  "items",
  "result",
  "rows",
  "ips",
  "records",
];

function collectProxyCandidates(value, out, depth = 0) {
  if (depth > 8 || value === null || value === undefined) return;
  if (Array.isArray(value)) {
    for (const item of value) collectProxyCandidates(item, out, depth + 1);
    return;
  }
  if (typeof value === "string") {
    const text = value.trim();
    if (!text) return;
    const direct = parseProxyLine(text);
    if (direct) {
      out.push(direct);
      return;
    }
    // JSON 里偶尔把多行代理塞进一个字符串字段。
    for (const token of text.split(/[\r\n,;]+/)) {
      const parsed = parseProxyLine(token.trim());
      if (parsed) out.push(parsed);
    }
    return;
  }
  if (!isPlainObject(value)) return;

  const direct = proxyFromObject(value);
  if (direct) {
    out.push(direct);
    return;
  }
  for (const key of JSON_CONTAINER_KEYS) {
    if (Object.prototype.hasOwnProperty.call(value, key)) {
      collectProxyCandidates(value[key], out, depth + 1);
    }
  }
}

/**
 * 解析整段代理文本：纯文本一行一条、逗号/分号分隔，以及常见 JSON 结构。
 * 遇到坏行直接跳过，导入逻辑不用为每一行写 try/catch。
 */
export function parseProxyText(text) {
  const raw = asText(text).replace(/^\uFEFF/, "").trim();
  if (!raw) return [];

  if (raw.startsWith("{") || raw.startsWith("[")) {
    try {
      const data = JSON.parse(raw);
      const fromJson = [];
      collectProxyCandidates(data, fromJson);
      if (fromJson.length) return fromJson;
    } catch {
      // 不是合法 JSON：继续按纯文本处理，兼容前面带状态码的杂文本。
    }
  }

  const out = [];
  for (const line of raw.split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed || trimmed.startsWith("#")) continue;
    const direct = parseProxyLine(trimmed);
    if (direct) {
      out.push(direct);
      continue;
    }
    // 一行里用逗号/分号串了多条代理时逐段再试一次。
    if (/[,;]/.test(trimmed)) {
      for (const token of trimmed.split(/[,;]+/)) {
        const parsed = parseProxyLine(token.trim());
        if (parsed) out.push(parsed);
      }
    }
  }
  return out;
}

/* --------------------------------------------------------------- 脱敏与格式化 */

function proxyToUrl(proxy) {
  const protocol = normalizeProtocol(proxy?.protocol) || "http";
  const host = stripBrackets(proxy?.host);
  const port = validPort(proxy?.port);
  if (!host || !port) return "";
  const username = asText(proxy?.username);
  const password = asText(proxy?.password);
  const auth = username || password ? `${encodeURIComponent(username)}:${encodeURIComponent(password)}@` : "";
  return `${protocol}://${auth}${formatHostPort(host, port)}`;
}

/** 只保留协议和 host:port，任何账密都替换成 ***。 */
export function maskProxy(proxy) {
  const protocol = normalizeProtocol(proxy?.protocol) || "http";
  const host = stripBrackets(proxy?.host);
  const port = validPort(proxy?.port);
  if (!host || !port) return "***";
  const hasAuth = Boolean(asText(proxy?.username) || asText(proxy?.password));
  return `${protocol}://${hasAuth ? "***@" : ""}${formatHostPort(host, port)}`;
}

/** 脱敏含 token / key 的提取链接：抹掉账密、长路径段和整个 query。 */
export function maskSecretUrl(value) {
  const raw = asText(value).trim();
  if (!raw) return "";
  try {
    const url = new URL(raw);
    const segments = (url.pathname || "").split("/").filter(Boolean);
    const masked = segments.slice(0, 4).map((segment) => {
      if (segment.length <= 8) return segment;
      return `${segment.slice(0, 2)}***${segment.slice(-2)}`;
    });
    if (segments.length > 4) masked.push("***");
    const path = masked.length ? `/${masked.join("/")}` : "";
    const query = url.search ? "?***" : "";
    const host = url.hostname ? `${url.protocol}//${url.hostname}${url.port ? `:${url.port}` : ""}` : "***";
    return `${host}${path}${query}`;
  } catch {
    return "***";
  }
}

/**
 * 日志脱敏的最后一道闸门。
 *
 * 除了通用 URL / key=value 规则，还会把池里已知的每个密码整串替换掉 ——
 * 这样即使某个第三方错误文本用非标准格式夹带了密码，也不会漏进日志。
 */
export function redactText(value, secrets = []) {
  let text = asText(value);
  if (!text) return "";
  for (const secret of secrets) {
    const needle = asText(secret);
    if (needle.length >= 3) text = text.split(needle).join("***");
  }
  text = text
    .replace(/(\b[a-z][a-z0-9+.-]*:\/\/)([^/\s:@]+):([^/\s@]+)@/gi, "$1***@")
    .replace(/(\b[^\s:@/]+):([^\s@/]+)@(?=[^\s@]+:\d{1,5}\b)/g, "$1:***@")
    .replace(/(\b(?:[a-z0-9.-]+|\[[0-9a-f:]+\]):\d{1,5}):([^:\s]+):([^\s]+)/gi, "$1:$2:***")
    .replace(/("?(?:password|password|passwd|pwd|pass|token|api_key|apikey|key|secret)"?\s*[:=]\s*)"?[^"\s,&;]+"?/gi, "$1***")
    .replace(/([?&](?:token|key|api_key|password|password|pass|secret)=)[^&\s]+/gi, "$1***")
    .replace(/(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}/gi, "$1***");
  return text.slice(0, 500);
}

/* ------------------------------------------------------------------- 原子写 */

const RENAME_RETRYABLE = new Set(["EPERM", "EBUSY", "EACCES", "ENOENT"]);

function sleepSync(ms) {
  // 同步路径里不要 busy loop；Atomics.wait 不会占满 CPU。
  const shared = new Int32Array(new SharedArrayBuffer(4));
  Atomics.wait(shared, 0, 0, ms);
}

function writeAtomicSync(path, data) {
  mkdirSync(dirname(path), { recursive: true });
  const tmp = `${path}.${process.pid}.${randomUUID()}.tmp`;
  const fd = openSync(tmp, "w", 0o600);
  try {
    writeSync(fd, data);
    fsyncSync(fd);
  } finally {
    closeSync(fd);
  }

  let lastError = null;
  for (let attempt = 0; attempt < 8; attempt++) {
    try {
      renameSync(tmp, path);
      return;
    } catch (error) {
      lastError = error;
      if (!RENAME_RETRYABLE.has(String(error?.code ?? ""))) break;
      sleepSync(Math.min(80, 5 * 2 ** attempt));
    }
  }
  try {
    unlinkSync(tmp);
  } catch {
    // 临时文件清不掉也不能掩盖真正的写盘错误。
  }
  throw lastError ?? new Error(`写入代理池文件失败: ${path}`);
}

/* ------------------------------------------------------------------- 数据规整 */

function normalizeRow(row) {
  if (typeof row === "string") return parseProxyLine(row);
  return proxyFromObject(row);
}

function dedupeKey(proxy) {
  // 需求明确按 host:port:user 去重；host 大小写不敏感，用户名保持原样。
  return `${asText(proxy.host).trim().toLowerCase()}:${Number(proxy.port)}:${asText(proxy.username)}`;
}

function statusFromFailures(failures) {
  if (failures >= FAILURE_LIMIT) return "unhealthy";
  if (failures > 0) return "cooling";
  return "healthy";
}

function publicEntry(entry) {
  return {
    id: entry.id,
    protocol: entry.protocol,
    scheme: entry.protocol,
    host: entry.host,
    port: entry.port,
    username: entry.username,
    password: entry.password,
    status: entry.status,
    healthy: entry.status === "healthy",
    failures: entry.failures,
    latencyMs: entry.latencyMs,
    lastError: entry.lastError,
    error: entry.lastError,
    lastCheckedAt: entry.lastCheckedAt,
    createdAt: entry.createdAt,
    updatedAt: entry.updatedAt,
    url: proxyToUrl(entry),
    maskedUrl: maskProxy(entry),
  };
}

/* --------------------------------------------------------------------- ProxyPool */

export class ProxyPool {
  /**
   * @param {{path?: string, log?: Function, fetchImpl?: Function, healthCheckUrl?: string}} options
   */
  constructor({ path = "", log = () => {}, fetchImpl = globalThis.fetch, healthCheckUrl = DEFAULT_HEALTH_URL } = {}) {
    this.path = path ? resolve(String(path)) : DEFAULT_POOL_PATH;
    this.log = typeof log === "function" ? log : () => {};
    this.fetchImpl = typeof fetchImpl === "function" ? fetchImpl : globalThis.fetch;
    this.healthCheckUrl = asText(healthCheckUrl) || DEFAULT_HEALTH_URL;
    this.entries = [];
    this.cursor = 0;
    this.nextId = 1;
    // stickyKey -> { id, since }：静态池也允许上层用“账号/任务”粘住同一个出口。
    this.stickyAssignments = new Map();
    this.load();
  }

  /** 日志入口：所有参数先脱敏，log 回调自身抛错也不能影响业务。 */
  safeLog(level, message) {
    try {
      const secrets = this.entries.map((entry) => entry.password).filter(Boolean);
      this.log(level, redactText(message, secrets));
    } catch {
      // 日志坏了不影响代理池工作。
    }
  }

  /** 从 `data/proxy-pool.json` 载入；文件损坏时保留空池并告警，不让网关起不来。 */
  load() {
    this.entries = [];
    this.nextId = 1;
    this.stickyAssignments.clear();
    if (!existsSync(this.path)) return this;

    try {
      const parsed = JSON.parse(readFileSync(this.path, "utf8"));
      const rows = Array.isArray(parsed) ? parsed : Array.isArray(parsed?.proxies) ? parsed.proxies : [];
      const seen = new Set();
      const usedIds = new Set();

      for (const row of rows) {
        const proxy = normalizeRow(row);
        if (!proxy) continue;
        const key = dedupeKey(proxy);
        if (seen.has(key)) continue;
        seen.add(key);

        const failures = clampInt(row?.failures, 0, 100000, 0);
        let status = asText(row?.status).toLowerCase();
        if (!["healthy", "cooling", "unhealthy"].includes(status)) status = statusFromFailures(failures);
        if (status === "healthy" && failures > 0) status = statusFromFailures(failures);

        let id = Number(row?.id);
        if (!Number.isInteger(id) || id <= 0 || usedIds.has(id)) id = this.nextId;
        usedIds.add(id);
        this.nextId = Math.max(this.nextId, id + 1);

        this.entries.push({
          id,
          protocol: proxy.protocol,
          host: proxy.host,
          port: proxy.port,
          username: proxy.username,
          password: proxy.password,
          status,
          failures,
          latencyMs: Math.max(0, Number(row?.latencyMs) || 0),
          lastError: asText(row?.lastError ?? row?.error),
          lastCheckedAt: Number(row?.lastCheckedAt) || 0,
          createdAt: Number(row?.createdAt) || Date.now(),
          updatedAt: Number(row?.updatedAt) || Date.now(),
          cooldownUntil: Number(row?.cooldownUntil) || 0,
        });
      }
      return this;
    } catch (error) {
      this.safeLog("warn", `proxy-pool: 代理池文件不可读，按空池启动 (${error?.message ?? error})`);
      return this;
    }
  }

  /** 原子落盘；含密码，文件权限固定 0600。 */
  save() {
    const payload = {
      schema: POOL_SCHEMA,
      version: 1,
      updatedAt: new Date().toISOString(),
      proxies: this.entries.map((entry) => ({ ...entry })),
    };
    try {
      writeAtomicSync(this.path, `${JSON.stringify(payload, null, 2)}\n`);
      return true;
    } catch (error) {
      this.safeLog("error", `proxy-pool: 保存失败 (${error?.message ?? error})`);
      throw error;
    }
  }

  /**
   * 批量导入。rows 可以是 parseProxyText 的结果，也可以是原始字符串/对象。
   * 返回只包含 added / skipped，调用方不用关心内部 id。
   */
  addMany(rows) {
    const list = Array.isArray(rows) ? rows : rows === undefined || rows === null ? [] : [rows];
    const existing = new Set(this.entries.map((entry) => dedupeKey(entry)));
    let added = 0;
    let skipped = 0;

    for (const row of list) {
      const candidates = typeof row === "string" && /[\r\n]/.test(row) ? parseProxyText(row) : [normalizeRow(row)];
      for (const proxy of candidates) {
        if (!proxy) {
          skipped += 1;
          continue;
        }
        const key = dedupeKey(proxy);
        if (existing.has(key)) {
          skipped += 1;
          continue;
        }
        existing.add(key);
        const now = Date.now();
        this.entries.push({
          id: this.nextId++,
          protocol: proxy.protocol,
          host: proxy.host,
          port: proxy.port,
          username: proxy.username,
          password: proxy.password,
          status: "healthy",
          failures: 0,
          latencyMs: 0,
          lastError: "",
          lastCheckedAt: 0,
          createdAt: now,
          updatedAt: now,
          cooldownUntil: 0,
        });
        added += 1;
      }
    }

    if (added > 0) this.save();
    this.safeLog("info", `proxy-pool: 导入 ${added} 条，跳过/重复 ${skipped} 条`);
    return { added, skipped };
  }

  /** 列表返回副本；默认最多 200 条，避免管理接口一次吐几万条。 */
  list({ protocol = "", healthyOnly = false, limit = 200 } = {}) {
    const wanted = normalizeProtocol(protocol);
    const max = limit === undefined ? 200 : clampInt(limit, 0, 100000, 200);
    const rows = this.entries.filter((entry) => {
      if (wanted && entry.protocol !== wanted) return false;
      if (healthyOnly && entry.status !== "healthy") return false;
      return true;
    });
    return rows.slice(0, max).map(publicEntry);
  }

  /** 统计只暴露计数，不返回任何代理内容。 */
  stats() {
    const out = { total: 0, healthy: 0, unhealthy: 0, cooling: 0, byProtocol: {} };
    for (const entry of this.entries) {
      out.total += 1;
      if (entry.status === "healthy") out.healthy += 1;
      else if (entry.status === "unhealthy") out.unhealthy += 1;
      else out.cooling += 1;
      out.byProtocol[entry.protocol] = (out.byProtocol[entry.protocol] ?? 0) + 1;
    }
    return out;
  }

  /**
   * 记录一次使用/测活结果。
   *
   * 连续失败达到 3 次才判 unhealthy；前两次先进入 cooling，让调度器有机会
   * 把流量切到别的出口，但不必把还能恢复的节点直接判死。成功一次即清零。
   */
  recordResult(id, { ok, error = "", latencyMs = 0 } = {}) {
    const entry = this.entries.find((row) => String(row.id) === String(id));
    if (!entry) return null;

    const now = Date.now();
    const latency = Number.isFinite(Number(latencyMs)) ? Math.max(0, Number(latencyMs)) : entry.latencyMs;
    if (ok) {
      entry.failures = 0;
      entry.status = "healthy";
      entry.lastError = "";
      entry.cooldownUntil = 0;
    } else {
      entry.failures += 1;
      entry.status = statusFromFailures(entry.failures);
      // 冷却时长只作为状态提示，pick 只挑 healthy；真正的恢复由 probe/recordResult 推进。
      entry.cooldownUntil = entry.status === "cooling" ? now + Math.min(60_000, 5000 * 2 ** (entry.failures - 1)) : 0;
      const secrets = this.entries.map((row) => row.password).filter(Boolean);
      entry.lastError = redactText(error || "unknown", secrets).slice(0, 240);
    }
    entry.latencyMs = latency;
    entry.lastCheckedAt = now;
    entry.updatedAt = now;

    if (!ok) {
      this.safeLog("warn", `proxy-pool: ${maskProxy(entry)} 失败 ${entry.failures}/${FAILURE_LIMIT} (${entry.lastError})`);
    }
    this.save();
    return publicEntry(entry);
  }

  /**
   * 取一个可用出口。
   *
   * exclude 支持 id、host:port、host:port:user 或代理对象；stickyKey 用于让
   * 同一个账号/任务在池内尽量固定到同一条出口（静态池没有网关 session 时）。
   */
  pick({ exclude = [], stickyKey = "", protocol = "" } = {}) {
    const excluded = new Set();
    for (const item of Array.isArray(exclude) ? exclude : []) {
      if (item && typeof item === "object") {
        if (item.id !== undefined) excluded.add(String(item.id));
        if (item.host && item.port) {
          excluded.add(`${item.host}:${item.port}`);
          excluded.add(`${item.protocol ?? item.scheme ?? "http"}://${item.host}:${item.port}`);
        }
      } else {
        excluded.add(String(item));
      }
    }

    const wanted = normalizeProtocol(protocol);
    const eligible = this.entries.filter((entry) => {
      if (entry.status !== "healthy") return false;
      if (wanted && entry.protocol !== wanted) return false;
      if (excluded.has(String(entry.id))) return false;
      if (excluded.has(`${entry.host}:${entry.port}`)) return false;
      if (excluded.has(`${entry.protocol}://${entry.host}:${entry.port}`)) return false;
      if (excluded.has(`${entry.host}:${entry.port}:${entry.username}`)) return false;
      return true;
    });
    if (!eligible.length) return null;

    const key = asText(stickyKey);
    if (key) {
      const assignedId = this.stickyAssignments.get(key);
      if (assignedId !== undefined) {
        const assigned = eligible.find((entry) => String(entry.id) === String(assignedId));
        if (assigned) return publicEntry(assigned);
        // 出口已失效或被 exclude：删掉旧绑定，下面重新分配。
        this.stickyAssignments.delete(key);
      }
    }

    const index = this.cursor % eligible.length;
    const chosen = eligible[index];
    this.cursor = (index + 1) % Math.max(1, eligible.length);
    if (key) this.stickyAssignments.set(key, chosen.id);
    return publicEntry(chosen);
  }

  /**
   * 显式测活（不会在构造/导入时自动联网）。
   *
   * fetchImpl 注入时按标准 fetch(url, {proxy}) 调用；默认走本文件的 HTTP/SOCKS5
   * 原生探针，真实网络只在调用 probe/probeAll 时发生。
   */
  async probe(target, { url = this.healthCheckUrl, timeoutMs = 8000, fetchImpl = this.fetchImpl } = {}) {
    const entry =
      target && typeof target === "object"
        ? this.entries.find((row) => String(row.id) === String(target.id))
        : this.entries.find((row) => String(row.id) === String(target));
    if (!entry) return { id: target?.id ?? target, ok: false, error: "代理条目不存在" };

    const start = Date.now();
    const timeout = clampInt(timeoutMs, 100, 120000, 8000);
    try {
      let statusCode = 200;
      const injected = typeof fetchImpl === "function" && fetchImpl !== globalThis.fetch;
      if (injected) {
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), timeout);
        try {
          const response = await fetchImpl(url, {
            method: "GET",
            headers: { Accept: "*/*", "User-Agent": USER_AGENT },
            proxy: proxyToUrl(entry),
            signal: controller.signal,
          });
          if (!response) throw new Error("测活 fetch 返回空响应");
          if (response.ok === false) throw new Error(`HTTP ${response.status ?? "error"}`);
          statusCode = Number(response.status) || 200;
        } finally {
          clearTimeout(timer);
        }
      } else {
        const result = await probeViaNetwork(entry, url, timeout);
        statusCode = result.statusCode;
      }
      if (!(statusCode >= 200 && statusCode < 400)) throw new Error(`HTTP ${statusCode}`);
      const latencyMs = Date.now() - start;
      this.recordResult(entry.id, { ok: true, latencyMs });
      return { id: entry.id, ok: true, statusCode, latencyMs, error: "" };
    } catch (error) {
      const latencyMs = Date.now() - start;
      const message = redactText(error?.message ?? error, this.entries.map((row) => row.password)).slice(0, 240);
      this.recordResult(entry.id, { ok: false, error: message, latencyMs });
      return { id: entry.id, ok: false, statusCode: 0, latencyMs, error: message };
    }
  }

  /** 批量测活：默认只测前 limit 条，用少量并发避免把本机连接数打满。 */
  async probeAll({ ids = [], limit = 50, concurrency = 5, ...options } = {}) {
    const wantedIds = new Set((Array.isArray(ids) ? ids : []).map(String));
    const targets = this.entries
      .filter((entry) => !wantedIds.size || wantedIds.has(String(entry.id)))
      .slice(0, clampInt(limit, 1, 1000, 50));
    const queue = [...targets];
    const results = [];
    const workers = Array.from({ length: Math.max(1, Math.min(clampInt(concurrency, 1, 32, 5), queue.length || 1)) }, async () => {
      for (;;) {
        const entry = queue.shift();
        if (!entry) return;
        results.push(await this.probe(entry.id, options));
      }
    });
    await Promise.all(workers);
    return { checked: results.length, ok: results.filter((row) => row.ok).length, results };
  }

  // 兼容常见命名：有的调度器把“测活”叫 check，而不是 probe。
  async check(target, options = {}) {
    return this.probe(target, options);
  }

  async checkAll(options = {}) {
    return this.probeAll(options);
  }
}

/* ------------------------------------------------------------ 原生代理测活实现 */

function basicProxyAuth(proxy) {
  if (!proxy.username && !proxy.password) return "";
  return `Basic ${Buffer.from(`${proxy.username}:${proxy.password}`, "utf8").toString("base64")}`;
}

function requestViaHttpProxy(proxy, target, timeoutMs) {
  return new Promise((resolve, reject) => {
    const transport = proxy.protocol === "https" ? https : http;
    const headers = { Host: target.host, Connection: "close", "User-Agent": USER_AGENT, Accept: "*/*" };
    const auth = basicProxyAuth(proxy);
    if (auth) headers["Proxy-Authorization"] = auth;
    const req = transport.request(
      {
        host: proxy.host,
        port: proxy.port,
        method: "GET",
        path: target.href,
        headers,
        agent: false,
        timeout: timeoutMs,
      },
      (res) => {
        res.resume();
        resolve({ statusCode: Number(res.statusCode) || 0 });
      },
    );
    req.once("timeout", () => req.destroy(new Error("代理探测超时")));
    req.once("error", reject);
    req.end();
  });
}

function connectViaHttpProxy(proxy, target, timeoutMs) {
  return new Promise((resolve, reject) => {
    const transport = proxy.protocol === "https" ? https : http;
    const authority = `${target.hostname}:${target.port || 443}`;
    const headers = { Host: authority, Connection: "keep-alive" };
    const auth = basicProxyAuth(proxy);
    if (auth) headers["Proxy-Authorization"] = auth;
    const req = transport.request(
      {
        host: proxy.host,
        port: proxy.port,
        method: "CONNECT",
        path: authority,
        headers,
        agent: false,
        timeout: timeoutMs,
      },
    );
    req.once("connect", (res, socket) => {
      if (Number(res.statusCode) !== 200) {
        try {
          socket.destroy();
        } catch {
          // ignore
        }
        reject(new Error(`代理 CONNECT 失败 HTTP ${res.statusCode ?? 0}`));
        return;
      }
      resolve(socket);
    });
    req.once("timeout", () => req.destroy(new Error("代理 CONNECT 超时")));
    req.once("error", reject);
    req.end();
  });
}

function tlsOverSocket(socket, hostname, timeoutMs) {
  return new Promise((resolve, reject) => {
    const secure = tls.connect({ socket, servername: hostname, rejectUnauthorized: true });
    const timer = setTimeout(() => {
      secure.destroy();
      reject(new Error("目标 TLS 握手超时"));
    }, timeoutMs);
    secure.once("secureConnect", () => {
      clearTimeout(timer);
      resolve(secure);
    });
    secure.once("error", (error) => {
      clearTimeout(timer);
      reject(error);
    });
  });
}

/** 直接往已建立的 socket 写一个 HTTP/1.1 GET，只解析状态行。 */
function rawHttpGetStatus(socket, target, timeoutMs) {
  return new Promise((resolve, reject) => {
    let buffer = Buffer.alloc(0);
    let settled = false;
    const finish = (error, statusCode) => {
      if (settled) return;
      settled = true;
      socket.off("data", onData);
      socket.off("error", onError);
      socket.off("timeout", onTimeout);
      try {
        socket.destroy();
      } catch {
        // ignore
      }
      if (error) reject(error);
      else resolve({ statusCode });
    };
    const onData = (chunk) => {
      buffer = Buffer.concat([buffer, chunk]);
      const lineEnd = buffer.indexOf("\r\n");
      if (lineEnd < 0) {
        if (buffer.length > 16 * 1024) finish(new Error("代理响应头过大"));
        return;
      }
      const line = buffer.subarray(0, lineEnd).toString("latin1");
      const match = /^HTTP\/\d(?:\.\d)?\s+(\d{3})/.exec(line);
      if (!match) finish(new Error("代理返回非 HTTP 响应"));
      else finish(null, Number(match[1]));
    };
    const onError = (error) => finish(error);
    const onTimeout = () => finish(new Error("代理探测超时"));
    socket.setTimeout(timeoutMs);
    socket.on("data", onData);
    socket.once("error", onError);
    socket.once("timeout", onTimeout);
    const headers = [
      `GET ${target.pathname || "/"}${target.search || ""} HTTP/1.1`,
      `Host: ${target.host}`,
      `User-Agent: ${USER_AGENT}`,
      "Accept: */*",
      "Connection: close",
      "",
      "",
    ].join("\r\n");
    socket.write(headers);
  });
}

/** 带缓冲区的小读取器：SOCKS5 的握手响应可能拆成多个 TCP 包。 */
function createSocketReader(socket) {
  let buffer = Buffer.alloc(0);
  let ended = false;
  let failure = null;
  const waiters = [];

  const flush = () => {
    while (waiters.length) {
      const waiter = waiters[0];
      if (buffer.length >= waiter.size) {
        waiters.shift();
        const out = Buffer.from(buffer.subarray(0, waiter.size));
        buffer = buffer.subarray(waiter.size);
        waiter.resolve(out);
        continue;
      }
      if (failure) {
        waiters.shift();
        waiter.reject(failure);
        continue;
      }
      if (ended) {
        waiters.shift();
        waiter.reject(new Error("SOCKS5 连接提前关闭"));
        continue;
      }
      break;
    }
  };

  const onData = (chunk) => {
    buffer = Buffer.concat([buffer, chunk]);
    flush();
  };
  const onError = (error) => {
    failure = error;
    flush();
  };
  const onClose = () => {
    ended = true;
    flush();
  };
  socket.on("data", onData);
  socket.once("error", onError);
  socket.once("close", onClose);

  return {
    read(size) {
      if (buffer.length >= size) {
        const out = Buffer.from(buffer.subarray(0, size));
        buffer = buffer.subarray(size);
        return Promise.resolve(out);
      }
      if (failure) return Promise.reject(failure);
      if (ended) return Promise.reject(new Error("SOCKS5 连接提前关闭"));
      return new Promise((resolveRead, rejectRead) => waiters.push({ size, resolve: resolveRead, reject: rejectRead }));
    },
    close() {
      socket.off("data", onData);
      socket.off("error", onError);
      socket.off("close", onClose);
      const rest = buffer;
      buffer = Buffer.alloc(0);
      return rest;
    },
  };
}

function socks5Address(host) {
  if (net.isIP(host) === 4) {
    return Buffer.from([0x01, ...host.split(".").map((part) => Number(part) & 0xff)]);
  }
  // 对域名与 IPv6 都走域名地址类型；大多数住宅代理网关都支持远程解析，
  // 也避免在本地把 IPv6 文本手写成 16 字节二进制。
  const bytes = Buffer.from(host, "utf8");
  if (bytes.length > 255) throw new Error("SOCKS5 目标主机名过长");
  return Buffer.concat([Buffer.from([0x03, bytes.length]), bytes]);
}

async function socks5Connect(proxy, target, timeoutMs) {
  const socket = await new Promise((resolveConnect, rejectConnect) => {
    const client = net.connect({ host: proxy.host, port: proxy.port });
    const timer = setTimeout(() => {
      client.destroy();
      rejectConnect(new Error("SOCKS5 连接超时"));
    }, timeoutMs);
    client.once("connect", () => {
      clearTimeout(timer);
      client.setTimeout(timeoutMs);
      resolveConnect(client);
    });
    client.once("error", (error) => {
      clearTimeout(timer);
      rejectConnect(error);
    });
  });

  const reader = createSocketReader(socket);
  try {
    const methods = proxy.username || proxy.password ? [0x00, 0x02] : [0x00];
    socket.write(Buffer.from([0x05, methods.length, ...methods]));
    const greeting = await reader.read(2);
    if (greeting[0] !== 0x05 || greeting[1] === 0xff) throw new Error("SOCKS5 握手被拒绝");
    if (greeting[1] === 0x02) {
      const user = Buffer.from(proxy.username, "utf8").subarray(0, 255);
      const pass = Buffer.from(proxy.password, "utf8").subarray(0, 255);
      socket.write(Buffer.concat([Buffer.from([0x01, user.length]), user, Buffer.from([pass.length]), pass]));
      const auth = await reader.read(2);
      if (auth[0] !== 0x01 || auth[1] !== 0x00) throw new Error("SOCKS5 用户名/密码认证失败");
    } else if (greeting[1] !== 0x00) {
      throw new Error(`不支持的 SOCKS5 认证方式: ${greeting[1]}`);
    }

    const port = Number(target.port || (target.protocol === "https:" ? 443 : 80));
    const portBuf = Buffer.from([(port >> 8) & 0xff, port & 0xff]);
    socket.write(Buffer.concat([Buffer.from([0x05, 0x01, 0x00]), socks5Address(stripBrackets(target.hostname)), portBuf]));
    const reply = await reader.read(4);
    if (reply[0] !== 0x05 || reply[1] !== 0x00) throw new Error(`SOCKS5 CONNECT 失败 (code=${reply[1]})`);
    let addressLength = 0;
    if (reply[3] === 0x01) addressLength = 4;
    else if (reply[3] === 0x04) addressLength = 16;
    else if (reply[3] === 0x03) addressLength = (await reader.read(1))[0];
    else throw new Error(`SOCKS5 未知地址类型: ${reply[3]}`);
    await reader.read(addressLength + 2);
    const rest = reader.close();
    if (rest.length) socket.unshift(rest);
    return socket;
  } catch (error) {
    reader.close();
    socket.destroy();
    throw error;
  }
}

async function probeViaNetwork(proxy, targetUrl, timeoutMs) {
  let target;
  try {
    target = new URL(targetUrl);
  } catch {
    throw new Error("测活目标 URL 无效");
  }
  if (target.protocol !== "http:" && target.protocol !== "https:") throw new Error("测活目标只支持 http/https");

  if (proxy.protocol === "socks5" || proxy.protocol === "socks5h") {
    const socket = await socks5Connect(proxy, target, timeoutMs);
    if (target.protocol === "https:") {
      const secure = await tlsOverSocket(socket, stripBrackets(target.hostname), timeoutMs);
      return rawHttpGetStatus(secure, target, timeoutMs);
    }
    return rawHttpGetStatus(socket, target, timeoutMs);
  }

  if (target.protocol === "http:") return requestViaHttpProxy(proxy, target, timeoutMs);
  const tunnel = await connectViaHttpProxy(proxy, target, timeoutMs);
  const secure = await tlsOverSocket(tunnel, stripBrackets(target.hostname), timeoutMs);
  return rawHttpGetStatus(secure, target, timeoutMs);
}

/* --------------------------------------------------------------- StickyGateway */

export class StickyGateway {
  /**
   * @param {{template: string, ttlMs?: number, now?: Function}} options
   */
  constructor({ template = "", ttlMs = 600000, now = () => Date.now() } = {}) {
    this.template = asText(template);
    this.ttlMs = Math.max(0, Number(ttlMs) || 0);
    this.now = typeof now === "function" ? now : () => Date.now();
    // stickyKey -> { session, expiresAt }；只保存在内存，进程重启换新出口是可接受的。
    this.sessions = new Map();
  }

  #cleanup() {
    const current = Number(this.now()) || 0;
    let removed = 0;
    for (const [key, value] of this.sessions) {
      if (value.expiresAt <= current) {
        this.sessions.delete(key);
        removed += 1;
      }
    }
    return removed;
  }

  #newSession() {
    // 10 位小写字母+数字，和 RegisterHub 的 _gen_session_id 长度保持一致。
    return randomBytes(8).toString("hex").slice(0, 10);
  }

  /** 同一个 key 在 TTL 内复用同一个 session；过期或首次访问时生成新的。 */
  urlFor(stickyKey) {
    const key = asText(stickyKey);
    const current = Number(this.now()) || 0;
    let session = this.sessions.get(key);
    if (!session || session.expiresAt <= current) {
      session = { session: this.#newSession(), expiresAt: current + this.ttlMs };
      this.sessions.set(key, session);
    }
    return this.template.replaceAll("{session}", session.session);
  }

  /** 清掉所有过期绑定，返回清掉的条数（方便定时任务/测试观察）。 */
  expire() {
    return this.#cleanup();
  }
}

/* ------------------------------------------------------------------ ProxySource */

export class ProxySource {
  /**
   * @param {{apiUrl: string, minIntervalMs?: number, parser?: Function, fetchImpl?: Function, timeoutMs?: number}} options
   */
  constructor({ apiUrl, minIntervalMs = 60000, parser = parseProxyText, fetchImpl = globalThis.fetch, timeoutMs = 15000 } = {}) {
    const url = asText(apiUrl).trim();
    if (!url) throw new TypeError("ProxySource 需要 apiUrl");
    this.apiUrl = url;
    this.minIntervalMs = Math.max(0, Number(minIntervalMs) || 0);
    this.parser = typeof parser === "function" ? parser : parseProxyText;
    this.fetchImpl = typeof fetchImpl === "function" ? fetchImpl : globalThis.fetch;
    this.timeoutMs = clampInt(timeoutMs, 100, 120000, 15000);
    this.cache = [];
    this.lastFetchedAt = 0;
    this.inFlight = null;
  }

  async #fetchAndParse() {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), this.timeoutMs);
    let response;
    try {
      response = await this.fetchImpl(this.apiUrl, {
        method: "GET",
        headers: { Accept: "application/json, text/plain;q=0.9, */*;q=0.8", "User-Agent": USER_AGENT },
        signal: controller.signal,
      });
    } catch (error) {
      throw new Error(`代理提取源请求失败: ${error?.message ?? error}`);
    } finally {
      clearTimeout(timer);
    }

    if (response && response.ok === false) {
      throw new Error(`代理提取源返回 HTTP ${response.status ?? "error"}`);
    }
    let text = "";
    if (typeof response === "string") {
      text = response;
    } else if (response && typeof response.text === "function") {
      text = await response.text();
    } else if (response && typeof response.json === "function") {
      text = JSON.stringify(await response.json());
    } else {
      throw new Error("代理提取源返回了无法识别的响应体");
    }

    let parsed;
    try {
      parsed = await this.parser(text);
    } catch (error) {
      throw new Error(`代理提取响应解析失败: ${error?.message ?? error}`);
    }
    const rows = Array.isArray(parsed)
      ? parsed
      : Array.isArray(parsed?.proxies)
        ? parsed.proxies
        : Array.isArray(parsed?.data)
          ? parsed.data
          : [];
    // 自定义 parser 可能直接返回字符串行；统一成对象，后续调用方不用再判断类型。
    const proxies = rows
      .map((row) => (typeof row === "string" ? parseProxyLine(row) : row))
      .filter(Boolean)
      .map((row) => ({ ...row }));
    this.cache = proxies;
    this.lastFetchedAt = Date.now();
    return proxies;
  }

  /**
   * 刷新代理列表。
   *
   * minIntervalMs 内直接命中内存缓存，避免多个调用方同时把提取额度烧光；
   * force=true 绕过缓存，但仍复用同一个 in-flight Promise，防止并发强制刷新风暴。
   */
  async refresh(force = false) {
    const now = Date.now();
    // lastFetchedAt > 0 才代表成功拉过；即使上游返回空列表也要遵守冷却窗口。
    if (!force && this.lastFetchedAt > 0 && now - this.lastFetchedAt < this.minIntervalMs) {
      return { proxies: this.cache.map((row) => ({ ...row })), fromCache: true };
    }
    if (this.inFlight) {
      const shared = await this.inFlight;
      return { proxies: shared.map((row) => ({ ...row })), fromCache: false };
    }

    const task = this.#fetchAndParse();
    this.inFlight = task;
    try {
      const proxies = await task;
      return { proxies: proxies.map((row) => ({ ...row })), fromCache: false };
    } finally {
      if (this.inFlight === task) this.inFlight = null;
    }
  }
}
