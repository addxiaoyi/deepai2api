// 出口 IP 纯净度打分（移植自 RegisterHub 的 core/ip_scorer.py）。
//
// 为什么需要这个模块：
//   注册机批量跑的时候，真正决定成败的不是代理数量，而是出口 IP 的「干净程度」。
//   同一个机房段换 100 个端口，风控看到的还是同一张脸；反过来一个住宅 IP 哪怕
//   慢一点，通过率也高得多。代理面板需要给每条出口一个可解释的等级，而不是只显示
//   「存活 / 死亡」。
//
// 为什么分数和等级都要：
//   分数（0-100）用来排序和卡阈值，等级（S/A/B/C/D）用来给人看。两者必须自洽 ——
//   一旦等级被「机房最高 B」这类硬规则压下去，分数也要一起压，否则面板会出现
//   「B 级 92 分」这种自相矛盾的卡片。所以先按扣分算原始分，再套等级上限，
//   最后把分数夹进该等级的区间。
//
// 为什么探测是串行而不是并发：
//   轮换代理（尤其按请求轮换的住宅代理）在并发请求下可能落到不同出口，把 A 的 IP
//   和 B 的 ASN 拼在一起，信号就串号了。串行 + 首个成功即返回，既避免串号，
//   也少打一个公开接口。
//
// 为什么代理传输是自己写的：
//   全局 fetch 不支持「按请求」指定代理（只能靠进程级环境变量，批量场景会互相
//   干扰）。本模块只依赖 node: 内置，所以用 net/tls/http 手写 CONNECT 隧道
//   （顺带支持 SOCKS5），避免把 undici 的 ProxyAgent 引进来。

import http from "node:http";
import https from "node:https";
import net from "node:net";
import tls from "node:tls";

/** 等级从好到坏排列，索引越大越差。 */
export const IP_GRADES = Object.freeze(["S", "A", "B", "C", "D"]);

/** 每个等级的分数下限。 */
const GRADE_MIN = Object.freeze({ S: 85, A: 65, B: 45, C: 25, D: 0 });
/** 每个等级的分数上限；等级被硬规则压下来时，分数也要压到对应区间。 */
const GRADE_MAX = Object.freeze({ S: 100, A: 84, B: 64, C: 44, D: 24 });

const DEFAULT_TIMEOUT_MS = 8000;
const MAX_BODY_BYTES = 256 * 1024;
const IP_API_FIELDS = "status,message,country,countryCode,isp,org,as,asname,mobile,proxy,hosting,query";

const PROBE_HEADERS = Object.freeze({
  "User-Agent": "deepaiapi-ip-scorer/1.0",
  Accept: "application/json",
});

/** 全局 fetch 的引用：只有调用方没换 fetch 实现时，才走自带的代理传输。 */
const DEFAULT_FETCH = globalThis.fetch;

/** 默认探测目标：至少两个，任一成功即可。ipify 只给 IP，放最后兜底。 */
export const DEFAULT_PROBE_URLS = Object.freeze([
  "https://api.ipapi.is/",
  `http://ip-api.com/json/?fields=${IP_API_FIELDS}`,
  "https://api.ipify.org?format=json",
]);

// 风控标签到扣分 / 等级上限的映射。key 用来去重：isProxy=true 与标签 "proxy"
// 同时出现时只扣一次，否则面板上会看到两条一模一样的「代理指纹」。
const TAG_RULES = Object.freeze({
  tor: { key: "tor", points: 55, reason: "Tor 出口", cap: "D" },
  datacenter: { key: "datacenter", points: 35, reason: "机房 IP", cap: "B" },
  hosting: { key: "datacenter", points: 35, reason: "机房 IP", cap: "B" },
  cloud: { key: "cloud", points: 22, reason: "公有云 ASN", cap: "B" },
  proxy: { key: "proxy", points: 25, reason: "代理/VPN 指纹", cap: "C" },
  vpn: { key: "proxy", points: 25, reason: "代理/VPN 指纹", cap: "C" },
  abuser: { key: "abuser", points: 25, reason: "命中滥用黑名单", cap: null },
  crawler: { key: "crawler", points: 15, reason: "爬虫指纹", cap: null },
  bogon: { key: "bogon", points: 30, reason: "保留地址段", cap: "D" },
  mobile: { key: "mobile", points: 0, reason: "", cap: null },
  residential: { key: "residential", points: 0, reason: "", cap: null },
});

// 国家名和代码混着比较的场景（ipapi.is 给名字，ip-api.com 给代码）。
const COUNTRY_ALIASES = Object.freeze({
  US: ["UNITED STATES", "UNITED STATES OF AMERICA", "USA", "AMERICA"],
  GB: ["UNITED KINGDOM", "UK", "GREAT BRITAIN", "ENGLAND"],
  CN: ["CHINA", "PEOPLES REPUBLIC OF CHINA", "MAINLAND CHINA"],
  JP: ["JAPAN"],
  KR: ["SOUTH KOREA", "KOREA"],
  DE: ["GERMANY"],
  FR: ["FRANCE"],
  NL: ["NETHERLANDS", "HOLLAND"],
  SG: ["SINGAPORE"],
  HK: ["HONG KONG"],
  TW: ["TAIWAN"],
  CA: ["CANADA"],
  AU: ["AUSTRALIA"],
  IN: ["INDIA"],
  RU: ["RUSSIA", "RUSSIAN FEDERATION"],
  BR: ["BRAZIL"],
});

/**
 * 把各种形态的滥用分归一化到 0..1。
 *
 * 为什么要吃三种输入：ipapi.is 的 abuser_score 有时是 "42%"、有时是 0.42，
 * 有的镜像站直接给 42。任何「大于 1」的值都只能是百分数，否则 42 会被当成
 * 4200% 的滥用率，把干净 IP 误杀成 D。
 *
 * @param {unknown} raw
 * @returns {number} 0..1
 */
export function parseAbuseScore(raw) {
  if (raw === null || raw === undefined) return 0;
  if (typeof raw === "number") {
    if (!Number.isFinite(raw)) return 0;
    return normalizeAbuse(raw > 1 ? raw / 100 : raw);
  }
  if (typeof raw === "bigint") return normalizeAbuse(Number(raw) > 1 ? Number(raw) / 100 : Number(raw));
  const text = String(raw).trim();
  if (!text) return 0;
  const match = /-?\d+(?:\.\d+)?/.exec(text);
  if (!match) return 0;
  let value = Number(match[0]);
  if (!Number.isFinite(value)) return 0;
  // 带 % 或数值 >1 都按百分数处理："42%" / "42" / "0.42" 都能落到 0..1。
  if (text.includes("%") || value > 1) value /= 100;
  return normalizeAbuse(value);
}

function normalizeAbuse(value) {
  if (!Number.isFinite(value)) return 0;
  return Math.min(1, Math.max(0, value));
}

/**
 * 按信号打等级。
 *
 * 规则（照 RegisterHub 的思路，但把「最高等级」显式化成 cap）：
 *   - 滥用分权重最高：>0.8 → D；>0.5 → C；>0.25 → B；
 *   - 机房 IP 最高只能 B；公共代理 / VPN 最高 C；Tor 最高 D；
 *   - 住宅 + 低滥用 + 出口国匹配目标国 → S/A。
 *
 * @param {{
 *   abuseScore?: number|string,
 *   isDatacenter?: boolean,
 *   isProxy?: boolean,
 *   isTor?: boolean,
 *   country?: string,
 *   riskTags?: string[]|string,
 *   targetCountry?: string,
 * }} signals
 * @returns {{grade: string, score: number, reasons: string[]}}
 */
export function gradeFromSignals({
  abuseScore = 0,
  isDatacenter = false,
  isProxy = false,
  isTor = false,
  country = "",
  riskTags = [],
  targetCountry = "",
} = {}) {
  const abuse = parseAbuseScore(abuseScore);
  let score = 100;
  const reasons = [];
  const caps = [];
  const applied = new Set();

  const apply = (rule) => {
    if (!rule || applied.has(rule.key)) return;
    applied.add(rule.key);
    score -= rule.points;
    if (rule.reason && !reasons.includes(rule.reason)) reasons.push(rule.reason);
    if (rule.cap) caps.push(rule.cap);
  };

  if (isTor) apply(TAG_RULES.tor);
  if (isDatacenter) apply(TAG_RULES.datacenter);
  if (isProxy) apply(TAG_RULES.proxy);

  const abuseRule = abuseRuleFor(abuse);
  if (abuseRule) apply({ ...abuseRule, key: "abuse", reason: `滥用分 ${formatPercent(abuse)}%` });

  const currentCountry = String(country ?? "").trim();
  const wantedCountry = String(targetCountry ?? "").trim();
  if (wantedCountry && !currentCountry) {
    apply({ key: "country", points: 15, reason: `出口国家未知（目标 ${wantedCountry}）`, cap: "B" });
  } else if (wantedCountry && currentCountry && !sameCountry(currentCountry, wantedCountry)) {
    apply({
      key: "country",
      points: 20,
      reason: `出口国家 ${currentCountry} 与目标国 ${wantedCountry} 不一致`,
      cap: "B",
    });
  }

  // 未知标签每个 -5，最多累计 -15：防止上游塞一堆没见过的标签把分数打成 0。
  let unknownPenalty = 0;
  for (const tag of normalizeTags(riskTags)) {
    // hasOwn：防止上游塞 "__proto__"/"toString" 之类的标签命中原型链，
    // 拿到一个没有 points 的对象把分数算成 NaN。
    if (Object.hasOwn(TAG_RULES, tag)) {
      apply(TAG_RULES[tag]);
    } else if (unknownPenalty < 15) {
      const points = Math.min(5, 15 - unknownPenalty);
      unknownPenalty += points;
      apply({ key: `tag:${tag}`, points, reason: `风控标签 ${tag}` });
    }
  }

  const raw = Math.max(0, Math.min(100, Math.round(score)));
  let grade = gradeFromScore(raw);
  for (const cap of caps) grade = worseGrade(grade, cap);

  // 分数必须落在等级区间内：B 级不能显示 92 分。
  return { grade, score: Math.min(raw, GRADE_MAX[grade]), reasons };
}

function abuseRuleFor(score) {
  // 扣分只负责「同档内排序」，真正的等级天花板由 cap 决定：
  // 这样机房 + 62% 滥用会落在 C（滥用档位），而不是被扣成 D。
  if (score > 0.8) return { points: 45, cap: "D" };
  if (score > 0.5) return { points: 35, cap: "C" };
  if (score > 0.25) return { points: 25, cap: "B" };
  if (score >= 0.1) return { points: 18, cap: null };
  if (score >= 0.02) return { points: 6, cap: null };
  if (score > 0) return { points: 2, cap: null };
  return null;
}

function formatPercent(value) {
  const pct = Math.round(value * 1000) / 10;
  return Number.isInteger(pct) ? String(pct) : pct.toFixed(1);
}

function gradeFromScore(score) {
  if (score >= GRADE_MIN.S) return "S";
  if (score >= GRADE_MIN.A) return "A";
  if (score >= GRADE_MIN.B) return "B";
  if (score >= GRADE_MIN.C) return "C";
  return "D";
}

function gradeIndexOf(grade) {
  const index = IP_GRADES.indexOf(grade);
  return index === -1 ? IP_GRADES.length - 1 : index;
}

/** 取两个等级里更差的那个。 */
function worseGrade(a, b) {
  return gradeIndexOf(a) >= gradeIndexOf(b) ? a : b;
}

function normalizeTags(riskTags) {
  const list = Array.isArray(riskTags) ? riskTags : String(riskTags ?? "").split(/[,，\s]+/);
  return [...new Set(list.map((tag) => String(tag ?? "").trim().toLowerCase()).filter(Boolean))];
}

function normalizeCountry(value) {
  return String(value ?? "")
    .trim()
    .toUpperCase()
    .replace(/[._-]+/g, " ")
    .replace(/\s+/g, " ");
}

function countryCodeOf(value) {
  const text = normalizeCountry(value);
  if (/^[A-Z]{2}$/.test(text)) return text;
  for (const [code, names] of Object.entries(COUNTRY_ALIASES)) {
    if (names.includes(text)) return code;
  }
  return text;
}

function sameCountry(a, b) {
  const left = countryCodeOf(a);
  const right = countryCodeOf(b);
  return Boolean(left) && left === right;
}

/**
 * 代理地址脱敏：`http://user:pass@host:port` → `http://user:***@host:port`。
 *
 * 返回值会进面板、日志和批量结果，密码绝不能跟着回去。用户名保留，
 * 因为排障时要知道是哪个账号的代理；密码一律替换成 ***。
 *
 * @param {string} proxyUrl
 * @returns {string} 空代理返回 "direct"
 */
export function maskProxyUrl(proxyUrl) {
  const raw = String(proxyUrl ?? "").trim();
  if (!raw) return "direct";
  try {
    const url = new URL(/^[a-z0-9+.-]+:\/\//i.test(raw) ? raw : `http://${raw}`);
    const hasPassword = Boolean(url.password);
    const auth = url.username ? `${url.username}${hasPassword ? ":***" : ""}@` : hasPassword ? "***@" : "";
    return `${url.protocol}//${auth}${url.host}`;
  } catch {
    // URL 解析不了时用正则兜底，至少把 user:pass@ 里的密码抹掉。
    return raw.replace(/\/\/[^/\s@]+@/, "//***@").replace(/([^/\s@:]+):[^/\s@]+@/, "$1:***@");
  }
}

function safeDecode(value) {
  try {
    return decodeURIComponent(value);
  } catch {
    return value;
  }
}

function parseProxyUrl(proxyUrl) {
  const raw = String(proxyUrl ?? "").trim();
  if (!raw) throw new Error("代理地址为空");
  let url;
  try {
    url = new URL(/^[a-z0-9+.-]+:\/\//i.test(raw) ? raw : `http://${raw}`);
  } catch {
    throw new Error("代理地址格式非法");
  }
  const scheme = url.protocol.replace(/:$/, "").toLowerCase();
  if (!["http", "https", "socks5", "socks5h"].includes(scheme)) {
    throw new Error(`不支持的代理协议 ${scheme}`);
  }
  if (!url.hostname) throw new Error("代理地址缺少主机名");
  const defaultPort = scheme === "https" ? 443 : scheme.startsWith("socks5") ? 1080 : 80;
  const port = Number(url.port || defaultPort);
  if (!Number.isInteger(port) || port <= 0 || port > 65535) throw new Error("代理端口非法");
  return {
    scheme,
    host: url.hostname.replace(/^\[|\]$/g, ""),
    port,
    username: safeDecode(url.username || ""),
    password: safeDecode(url.password || ""),
  };
}

// ---------------------------------------------------------------------------
// 探测：把公开接口的响应压成同一组信号
// ---------------------------------------------------------------------------

function isRecord(value) {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function parseIpapiIs(data) {
  if (!isRecord(data) || data.error) return null;
  const ip = String(data.ip ?? "").trim();
  if (!ip) return null;
  const location = isRecord(data.location) ? data.location : {};
  const asn = isRecord(data.asn) ? data.asn : {};
  const company = isRecord(data.company) ? data.company : {};
  const companyType = String(company.type ?? "").toLowerCase();
  return {
    ip,
    country: String(location.country_code || location.country || data.country || "").trim(),
    asn: asn.asn ? `AS${asn.asn}` : String(asn.org ?? "").trim(),
    org: String(company.name || asn.org || "").trim(),
    isDatacenter: Boolean(data.is_datacenter || companyType === "hosting"),
    // VPN 和公共代理在风控眼里是同一类信号，接口只暴露一个 isProxy 就合并。
    isProxy: Boolean(data.is_proxy || data.is_vpn),
    isTor: Boolean(data.is_tor),
    abuseScore: Math.max(
      parseAbuseScore(company.abuser_score),
      parseAbuseScore(asn.abuser_score),
      parseAbuseScore(data.abuser_score),
    ),
    partial: false,
  };
}

function parseIpApiCom(data) {
  if (!isRecord(data) || data.status !== "success") return null;
  const ip = String(data.query ?? "").trim();
  if (!ip) return null;
  return {
    ip,
    country: String(data.countryCode || data.country || "").trim(),
    asn: String(data.as ?? "").trim().split(/\s+/)[0] || "",
    org: String(data.isp || data.org || "").trim(),
    isDatacenter: Boolean(data.hosting),
    isProxy: Boolean(data.proxy),
    isTor: false,
    abuseScore: 0,
    partial: false,
  };
}

function parseIpify(data) {
  const ip = String(data?.ip ?? "").trim();
  if (!ip) return null;
  // 只拿到出口 IP，没有任何 ASN / 滥用情报，标记 partial 交给上层补查。
  return {
    ip,
    country: "",
    asn: "",
    org: "",
    isDatacenter: false,
    isProxy: false,
    isTor: false,
    abuseScore: 0,
    partial: true,
  };
}

function parseGenericIntel(data) {
  if (!isRecord(data)) return null;
  const ip = String(data.ip ?? data.query ?? data.ipAddress ?? "").trim();
  if (!ip) return null;
  const asnRaw = data.asn;
  const asn = isRecord(asnRaw)
    ? asnRaw.asn
      ? `AS${asnRaw.asn}`
      : String(asnRaw.org ?? "").trim()
    : String(asnRaw ?? "").trim().split(/\s+/)[0] || "";
  return {
    ip,
    country: String(data.country_code ?? data.countryCode ?? data.country ?? "").trim(),
    asn,
    org: String(data.org ?? data.isp ?? "").trim(),
    isDatacenter: Boolean(data.is_datacenter || data.datacenter || data.hosting),
    isProxy: Boolean(data.is_proxy || data.proxy || data.is_vpn || data.vpn),
    isTor: Boolean(data.is_tor || data.tor),
    abuseScore: parseAbuseScore(data.abuser_score ?? data.abuse_score ?? data.abuseScore),
    partial: false,
  };
}

function parserForHost(host) {
  const name = String(host ?? "").toLowerCase();
  if (name === "api.ipapi.is" || name.endsWith(".ipapi.is")) return parseIpapiIs;
  if (name === "ip-api.com" || name.endsWith(".ip-api.com")) return parseIpApiCom;
  if (name === "ipify.org" || name.endsWith(".ipify.org")) return parseIpify;
  return parseGenericIntel;
}

function resolveProbes(input) {
  // 传空数组也回落到默认目标：调用方多半是「没配置」，不是「故意一个都不查」。
  const raw = Array.isArray(input) && input.length
    ? input
    : typeof input === "string" && input.trim()
      ? [input]
      : DEFAULT_PROBE_URLS;
  return raw.map((item, index) => {
    if (typeof item === "string") return makeProbe(item, "", index);
    if (isRecord(item) && typeof item.url === "string" && item.url.trim()) {
      return makeProbe(item.url, item.name, index, item.parse);
    }
    throw new Error(`第 ${index + 1} 个探测目标缺少 url`);
  });
}

function makeProbe(url, name, index, parse) {
  const parsed = new URL(String(url).trim());
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new Error(`不支持的探测协议 ${parsed.protocol}`);
  }
  return {
    url: parsed.toString(),
    name: String(name || parsed.hostname || `probe-${index + 1}`),
    parse: typeof parse === "function" ? parse : parserForHost(parsed.hostname),
  };
}

// ---------------------------------------------------------------------------
// 单条代理打分
// ---------------------------------------------------------------------------

/**
 * 通过代理探测出口 IP，给出 S/A/B/C/D 等级。
 *
 * @param {{
 *   proxyUrl?: string,
 *   fetchImpl?: typeof fetch,
 *   timeoutMs?: number,
 *   probes?: Array<string|{url:string, name?:string, parse?:Function}>,
 *   targetCountry?: string,
 * }} options
 * @returns {Promise<{
 *   ok: boolean, ip: string, country: string, asn: string,
 *   isDatacenter: boolean, isProxy: boolean, isTor: boolean,
 *   abuseScore: number, grade: string, score: number, reasons: string[],
 *   proxyUrl: string, targetCountry: string, source: string, elapsedMs: number, error?: string,
 * }>}
 */
export async function scoreIp({
  proxyUrl = "",
  fetchImpl = DEFAULT_FETCH,
  timeoutMs = DEFAULT_TIMEOUT_MS,
  probes,
  targetCountry = "",
} = {}) {
  const startedAt = Date.now();
  const rawProxy = String(proxyUrl ?? "").trim();
  const masked = maskProxyUrl(rawProxy);
  const timeout = normalizeTimeout(timeoutMs);
  const base = failedResult(masked, targetCountry);

  if (typeof fetchImpl !== "function") {
    return { ...base, error: "fetchImpl 必须是函数", elapsedMs: Date.now() - startedAt };
  }

  let proxy = null;
  if (rawProxy) {
    try {
      proxy = parseProxyUrl(rawProxy);
    } catch (error) {
      return { ...base, error: `代理地址非法: ${sanitizeError(error)}`, elapsedMs: Date.now() - startedAt };
    }
  }

  let probeList;
  try {
    probeList = resolveProbes(probes);
  } catch (error) {
    return { ...base, error: `探测目标配置非法: ${sanitizeError(error)}`, elapsedMs: Date.now() - startedAt };
  }

  const failures = [];
  let partial = null;

  for (const probe of probeList) {
    try {
      const data = await requestJson(probe.url, { proxy, fetchImpl, timeoutMs: timeout });
      const parsed = probe.parse(data);
      if (!parsed || !parsed.ip) {
        failures.push(`${probe.name}: 响应里没有出口 IP`);
        continue;
      }
      if (parsed.partial) {
        // 只有 IP 的探针先记下，继续试后面的情报探针；别急着用「无信号」打 S。
        partial = { ...parsed, source: probe.name };
        continue;
      }
      return buildResult(parsed, {
        proxyUrl: masked,
        targetCountry,
        source: probe.name,
        startedAt,
      });
    } catch (error) {
      failures.push(`${probe.name}: ${sanitizeError(error, rawProxy)}`);
    }
  }

  if (partial) {
    // 只探到 IP：直连补一次 ip-api.com 的按 IP 查询。补不到就按「情报缺失」封顶 B，
    // 绝不能因为「没查到坏信号」就当干净。
    try {
      const queryIp = encodeURIComponent(partial.ip).replace(/%3A/gi, ":");
      const data = await requestJson(`http://ip-api.com/json/${queryIp}?fields=${IP_API_FIELDS}`, {
        proxy: null,
        fetchImpl,
        timeoutMs: timeout,
      });
      const enriched = parseIpApiCom(data);
      if (enriched?.ip) {
        return buildResult(enriched, {
          proxyUrl: masked,
          targetCountry,
          source: "ip-api.com(补查)",
          startedAt,
        });
      }
    } catch (error) {
      failures.push(`补查: ${sanitizeError(error, rawProxy)}`);
    }
    return buildResult(partial, {
      proxyUrl: masked,
      targetCountry,
      source: partial.source,
      degraded: true,
      startedAt,
    });
  }

  return {
    ...base,
    error: failures.join("; ").slice(0, 240) || "所有探测目标都失败了",
    elapsedMs: Date.now() - startedAt,
  };
}

/**
 * 批量打分。worker 池 + 有界并发：一次几十上百条代理时不能全部同时打出去，
 * 否则本机端口和上游接口都会被瞬间打满。
 *
 * 结果按输入顺序返回（面板要和列表一一对应），proxyUrl 一律脱敏。
 *
 * @param {Array<string|{proxyUrl?:string, proxy?:string, url?:string, label?:string}>} proxyUrls
 * @param {{concurrency?: number, fetchImpl?: typeof fetch, timeoutMs?: number, probes?: Array, targetCountry?: string}} options
 */
export async function scoreBatch(proxyUrls, { concurrency = 8, ...options } = {}) {
  const items = Array.isArray(proxyUrls) ? proxyUrls : [];
  if (!items.length) return [];

  const limit = Math.max(1, Math.min(toPositiveInt(concurrency, 8), items.length));
  const results = new Array(items.length);
  let cursor = 0;

  const workers = Array.from({ length: limit }, async () => {
    for (;;) {
      const index = cursor;
      cursor += 1;
      if (index >= items.length) return;

      const item = items[index];
      const raw = typeof item === "string"
        ? item
        : String(item?.proxyUrl ?? item?.proxy ?? item?.url ?? "");
      const label = isRecord(item) ? item.label : undefined;

      let result;
      try {
        // ...options 放前面：调用方就算误传了 proxyUrl 也不能覆盖当前这一条。
        result = await scoreIp({ ...options, proxyUrl: raw });
      } catch (error) {
        // scoreIp 自己不会抛；这里兜的是「意外」，不能让一条坏数据拖垮整批。
        result = {
          ...failedResult(maskProxyUrl(raw), options.targetCountry),
          error: sanitizeError(error, raw),
        };
      }

      const masked = maskProxyUrl(raw);
      results[index] = label === undefined
        ? { ...result, proxyUrl: masked }
        : { ...result, label, proxyUrl: masked };
    }
  });

  await Promise.all(workers);
  return results;
}

function buildResult(signals, { proxyUrl, targetCountry, source, degraded = false, startedAt }) {
  const scored = gradeFromSignals({ ...signals, targetCountry });
  let grade = scored.grade;
  let score = scored.score;
  const reasons = [...scored.reasons];

  if (degraded) {
    const capped = worseGrade(grade, "B");
    if (capped !== grade) {
      grade = capped;
      score = Math.min(score, GRADE_MAX[grade]);
    }
    reasons.push("情报缺失（仅探到出口 IP）");
  }

  return {
    ok: true,
    ip: String(signals.ip ?? ""),
    country: String(signals.country ?? ""),
    asn: String(signals.asn ?? ""),
    isDatacenter: Boolean(signals.isDatacenter),
    isProxy: Boolean(signals.isProxy),
    isTor: Boolean(signals.isTor),
    abuseScore: parseAbuseScore(signals.abuseScore),
    grade,
    score,
    reasons,
    proxyUrl,
    targetCountry: String(targetCountry ?? ""),
    source,
    elapsedMs: Date.now() - startedAt,
  };
}

function failedResult(maskedProxyUrl, targetCountry) {
  return {
    ok: false,
    ip: "",
    country: "",
    asn: "",
    isDatacenter: false,
    isProxy: false,
    isTor: false,
    abuseScore: 0,
    grade: "D",
    score: 0,
    reasons: ["出口 IP 探测失败"],
    proxyUrl: maskedProxyUrl,
    targetCountry: String(targetCountry ?? ""),
    source: "",
    elapsedMs: 0,
  };
}

function normalizeTimeout(value) {
  const ms = Number(value);
  return Number.isFinite(ms) && ms > 0 ? ms : DEFAULT_TIMEOUT_MS;
}

function toPositiveInt(value, fallback) {
  const number = Number(value);
  return Number.isFinite(number) && number >= 1 ? Math.floor(number) : fallback;
}

function sanitizeError(error, proxyUrl = "") {
  let text = error?.name === "TimeoutError" || error?.name === "AbortError"
    ? "探测请求超时"
    : String(error?.message ?? error ?? "未知错误");
  text = text.replace(/[\r\n\t]+/g, " ").trim();
  if (proxyUrl) text = text.split(String(proxyUrl)).join(maskProxyUrl(proxyUrl));
  // 兜底：任何 URL 里的 user:pass@ 都抹掉，避免异常信息把密码带出去。
  text = text.replace(/(\/\/[^/\s@:]+):[^/\s@]+@/g, "$1:***@");
  return text.slice(0, 160) || "未知错误";
}

// ---------------------------------------------------------------------------
// 探测请求：直连用 fetch，走代理时用 node:net/tls 手写隧道
// ---------------------------------------------------------------------------

async function requestJson(url, { proxy, fetchImpl, timeoutMs }) {
  // 每个请求独立超时：某个探针卡住不能把整条打分拖死。
  const signal = AbortSignal.timeout(timeoutMs);

  if (proxy && fetchImpl === DEFAULT_FETCH) {
    return await proxyFetchJson(url, proxy, { timeoutMs, signal });
  }

  // 调用方换了 fetch（测试 / 自定义传输）时，代理交给它自己处理，
  // 这里只保证超时信号和响应解析的语义一致。
  const response = await fetchImpl(url, {
    method: "GET",
    headers: PROBE_HEADERS,
    redirect: "follow",
    signal,
  });
  if (!response) throw new Error("探测接口返回空响应");
  if (response.ok === false) throw new Error(`HTTP ${response.status ?? "?"}`);
  if (typeof response.json === "function") return await response.json();
  if (typeof response.text === "function") return JSON.parse(await response.text());
  return response;
}

async function proxyFetchJson(targetUrl, proxy, { timeoutMs, signal }) {
  let current = targetUrl;
  // 公开接口偶尔会 301 到 https，跟几跳就够了，避免死循环。
  for (let hop = 0; hop <= 3; hop += 1) {
    const response = await proxyHttpGet(current, proxy, { timeoutMs, signal });
    if (response.status >= 300 && response.status < 400 && response.headers.location) {
      current = new URL(response.headers.location, current).toString();
      continue;
    }
    if (response.status < 200 || response.status >= 300) throw new Error(`HTTP ${response.status}`);
    return JSON.parse(response.text);
  }
  throw new Error("探测请求重定向次数过多");
}

async function proxyHttpGet(targetUrl, proxy, { timeoutMs, signal }) {
  const target = new URL(targetUrl);
  const secure = target.protocol === "https:";
  if (!secure && target.protocol !== "http:") throw new Error(`不支持的探测协议 ${target.protocol}`);
  const port = Number(target.port || (secure ? 443 : 80));
  // WHATWG URL 的 IPv6 hostname 带方括号，net/tls/http 的 host 参数都不带。
  const host = target.hostname.replace(/^\[|\]$/g, "");

  let socket = await openTunnel(proxy, host, port, { timeoutMs, signal });
  if (secure) socket = await startTls(socket, host, { timeoutMs, signal });

  // 隧道已经是「到目标的 socket」，交给一个只吐这一条连接的 Agent，
  // 让 node:http 负责解析状态行、chunked 和 header。
  const agent = createSingleSocketAgent(socket, secure);
  try {
    return await httpGetWithAgent(target, agent, { timeoutMs, signal });
  } finally {
    agent.destroy();
  }
}

function createSingleSocketAgent(socket, secure) {
  const AgentClass = secure ? https.Agent : http.Agent;
  const agent = new AgentClass({ keepAlive: false, maxSockets: 1 });
  agent.createConnection = () => socket;
  return agent;
}

function httpGetWithAgent(target, agent, { timeoutMs, signal }) {
  return new Promise((resolve, reject) => {
    const secure = target.protocol === "https:";
    const mod = secure ? https : http;
    const host = target.hostname.replace(/^\[|\]$/g, "");
    const request = mod.request(
      {
        protocol: target.protocol,
        hostname: host,
        port: target.port || (secure ? 443 : 80),
        path: `${target.pathname}${target.search}`,
        method: "GET",
        headers: { ...PROBE_HEADERS, "Accept-Encoding": "identity", Connection: "close" },
        agent,
      },
      (response) => {
        const chunks = [];
        let size = 0;
        response.on("data", (chunk) => {
          size += chunk.length;
          if (size > MAX_BODY_BYTES) {
            request.destroy(new Error("探测响应过大"));
            return;
          }
          chunks.push(chunk);
        });
        response.on("end", () => {
          resolve({
            status: response.statusCode || 0,
            headers: response.headers,
            text: Buffer.concat(chunks).toString("utf8"),
          });
        });
        response.on("error", reject);
        response.on("aborted", () => reject(new Error("探测响应中断")));
      },
    );
    request.on("error", reject);
    request.setTimeout(timeoutMs, () => request.destroy(new Error("探测请求超时")));
    if (signal) {
      const onAbort = () => request.destroy(new Error("探测请求超时"));
      if (signal.aborted) onAbort();
      else signal.addEventListener("abort", onAbort, { once: true });
      request.on("close", () => signal.removeEventListener("abort", onAbort));
    }
    if (request.destroyed) return;
    request.end();
  });
}

async function openTunnel(proxy, host, port, options) {
  if (proxy.scheme === "socks5" || proxy.scheme === "socks5h") {
    return await socks5Connect(proxy, host, port, options);
  }
  let socket = await connectSocket(proxy.host, proxy.port, options);
  if (proxy.scheme === "https") socket = await startTls(socket, proxy.host, options);
  return await httpConnect(socket, host, port, proxy, options);
}

function connectSocket(host, port, { timeoutMs, signal }) {
  return new Promise((resolve, reject) => {
    const socket = net.connect({ host, port });
    const fail = (error) => {
      socket.destroy();
      reject(error);
    };
    socket.setTimeout(timeoutMs, () => fail(new Error(`连接代理 ${host}:${port} 超时`)));
    socket.once("error", fail);
    socket.once("connect", () => {
      socket.setTimeout(0);
      socket.removeListener("error", fail);
      // 后续错误由请求层处理；先挂空监听，防止 destroy 后的迟到 error 变成未捕获异常。
      socket.on("error", () => {});
      resolve(socket);
    });
    if (signal) {
      const onAbort = () => fail(new Error("探测请求超时"));
      if (signal.aborted) onAbort();
      else signal.addEventListener("abort", onAbort, { once: true });
      socket.once("close", () => signal.removeEventListener("abort", onAbort));
    }
  });
}

function startTls(socket, host, { timeoutMs, signal }) {
  return new Promise((resolve, reject) => {
    const servername = net.isIP(host) ? undefined : host;
    const secure = tls.connect({ socket, servername, ALPNProtocols: ["http/1.1"] });
    const fail = (error) => {
      secure.destroy();
      reject(error);
    };
    secure.setTimeout(timeoutMs, () => fail(new Error("TLS 握手超时")));
    secure.once("error", fail);
    secure.once("secureConnect", () => {
      secure.setTimeout(0);
      secure.removeListener("error", fail);
      secure.on("error", () => {});
      resolve(secure);
    });
    if (signal) {
      const onAbort = () => fail(new Error("探测请求超时"));
      if (signal.aborted) onAbort();
      else signal.addEventListener("abort", onAbort, { once: true });
      secure.once("close", () => signal.removeEventListener("abort", onAbort));
    }
  });
}

function httpConnect(socket, host, port, proxy, { timeoutMs, signal }) {
  return new Promise((resolve, reject) => {
    const target = net.isIP(host) === 6 ? `[${host}]:${port}` : `${host}:${port}`;
    const auth = proxy.username || proxy.password
      ? `Proxy-Authorization: Basic ${Buffer.from(`${proxy.username}:${proxy.password}`, "utf8").toString("base64")}\r\n`
      : "";
    let buffer = Buffer.alloc(0);
    let settled = false;

    const finish = (error) => {
      if (settled) return;
      settled = true;
      socket.setTimeout(0);
      socket.removeListener("data", onData);
      socket.removeListener("error", onError);
      socket.removeListener("close", onClose);
      if (signal) signal.removeEventListener("abort", onAbort);
      if (error) {
        socket.destroy();
        reject(error);
        return;
      }
      // 不能 pause：显式 pause 后，http.Agent / tls.connect 再挂 data 监听也不会
      // 自动恢复流动，请求会一直等不到响应（TLS 更会直接握手失败）。
      socket.resume();
      resolve(socket);
    };

    const onData = (chunk) => {
      buffer = Buffer.concat([buffer, chunk]);
      const end = buffer.indexOf("\r\n\r\n");
      if (end === -1) {
        if (buffer.length > 16384) finish(new Error("代理 CONNECT 响应异常"));
        return;
      }
      const head = buffer.subarray(0, end).toString("latin1");
      const match = /^HTTP\/\d(?:\.\d)?\s+(\d{3})/.exec(head);
      const status = match ? Number(match[1]) : 0;
      if (status !== 200) {
        finish(new Error(`代理 CONNECT 失败 (HTTP ${status || "?"})`));
        return;
      }
      // 正常的 CONNECT 只回响应头：HTTP 客户端还没发请求，目标不可能先说话。
      // 真有额外字节说明代理行为异常，直接失败，避免把流状态搞乱后静默串包。
      if (buffer.length > end + 4) {
        finish(new Error("代理 CONNECT 响应后带有意外数据"));
        return;
      }
      finish(null);
    };
    const onError = (error) => finish(error);
    const onClose = () => finish(new Error("代理在 CONNECT 阶段断开"));
    const onAbort = () => finish(new Error("探测请求超时"));

    socket.setTimeout(timeoutMs, () => finish(new Error("代理 CONNECT 超时")));
    socket.on("data", onData);
    socket.once("error", onError);
    socket.once("close", onClose);
    if (signal) {
      if (signal.aborted) onAbort();
      else signal.addEventListener("abort", onAbort, { once: true });
    }
    if (settled) return;
    socket.write(`CONNECT ${target} HTTP/1.1\r\nHost: ${target}\r\n${auth}Proxy-Connection: keep-alive\r\n\r\n`);
  });
}

// --- SOCKS5（RFC 1928 / 1929）------------------------------------------------

async function socks5Connect(proxy, host, port, { timeoutMs, signal }) {
  const socket = await connectSocket(proxy.host, proxy.port, { timeoutMs, signal });
  const onAbort = () => socket.destroy(new Error("探测请求超时"));
  if (signal) {
    if (signal.aborted) onAbort();
    else signal.addEventListener("abort", onAbort, { once: true });
  }
  socket.setTimeout(timeoutMs, () => socket.destroy(new Error("SOCKS5 握手超时")));

  try {
    const methods = proxy.username || proxy.password ? [0x00, 0x02] : [0x00];
    socket.write(Buffer.from([0x05, methods.length, ...methods]));

    const greeting = await readExact(socket, 2);
    if (greeting[0] !== 0x05) throw new Error("SOCKS5 握手响应版本非法");
    const method = greeting[1];
    if (method === 0xff) throw new Error("SOCKS5 代理拒绝所有认证方式");
    if (method === 0x02) {
      const user = Buffer.from(proxy.username, "utf8").subarray(0, 255);
      const pass = Buffer.from(proxy.password, "utf8").subarray(0, 255);
      socket.write(Buffer.concat([Buffer.from([0x01, user.length]), user, Buffer.from([pass.length]), pass]));
      const auth = await readExact(socket, 2);
      if (auth[0] !== 0x01 || auth[1] !== 0x00) throw new Error("SOCKS5 用户名/密码认证失败");
    } else if (method !== 0x00) {
      throw new Error(`SOCKS5 认证方式不支持 (${method})`);
    }

    const portBuffer = Buffer.alloc(2);
    portBuffer.writeUInt16BE(port, 0);
    socket.write(Buffer.concat([Buffer.from([0x05, 0x01, 0x00]), encodeSocksAddress(host), portBuffer]));

    const reply = await readExact(socket, 4);
    if (reply[0] !== 0x05 || reply[1] !== 0x00) throw new Error(`SOCKS5 CONNECT 失败 (code=${reply[1]})`);
    const atyp = reply[3];
    if (atyp === 0x01) await readExact(socket, 4);
    else if (atyp === 0x04) await readExact(socket, 16);
    else if (atyp === 0x03) {
      const length = (await readExact(socket, 1))[0];
      await readExact(socket, length);
    } else {
      throw new Error(`SOCKS5 响应地址类型未知 (${atyp})`);
    }
    await readExact(socket, 2);

    socket.setTimeout(0);
    if (signal) signal.removeEventListener("abort", onAbort);
    return socket;
  } catch (error) {
    if (signal) signal.removeEventListener("abort", onAbort);
    socket.destroy();
    throw error;
  }
}

/** 从暂停的 socket 里精确读 n 字节；握手阶段目标不会先说话，不会有多余数据。 */
async function readExact(socket, size) {
  let out = Buffer.alloc(0);
  while (out.length < size) {
    const chunk = socket.read(size - out.length);
    if (chunk && chunk.length) {
      out = Buffer.concat([out, chunk]);
      continue;
    }
    if (socket.destroyed || socket.readableEnded) throw new Error("SOCKS5 代理提前关闭连接");
    await new Promise((resolve, reject) => {
      const cleanup = () => {
        socket.off("readable", onReadable);
        socket.off("error", onError);
        socket.off("close", onClose);
      };
      const onReadable = () => {
        cleanup();
        resolve();
      };
      const onError = (error) => {
        cleanup();
        reject(error);
      };
      const onClose = () => {
        cleanup();
        reject(new Error("SOCKS5 代理提前关闭连接"));
      };
      socket.once("readable", onReadable);
      socket.once("error", onError);
      socket.once("close", onClose);
    });
  }
  return out;
}

function encodeSocksAddress(host) {
  const family = net.isIP(host);
  if (family === 4) {
    return Buffer.concat([Buffer.from([0x01]), Buffer.from(host.split(".").map((part) => Number(part) & 0xff))]);
  }
  if (family === 6) return Buffer.concat([Buffer.from([0x04]), ipv6Bytes(host)]);
  const name = Buffer.from(host, "utf8");
  if (name.length > 255) throw new Error("目标主机名过长");
  return Buffer.concat([Buffer.from([0x03, name.length]), name]);
}

function ipv6Bytes(address) {
  const [head, tail] = address.split("::");
  const headParts = head ? head.split(":") : [];
  const tailParts = tail === undefined || tail === "" ? [] : tail.split(":");
  const fill = Math.max(0, 8 - headParts.length - tailParts.length);
  const parts = [...headParts, ...Array(fill).fill("0"), ...tailParts];
  const bytes = Buffer.alloc(16);
  parts.forEach((part, index) => {
    bytes.writeUInt16BE(Number.parseInt(part || "0", 16) || 0, index * 2);
  });
  return bytes;
}
