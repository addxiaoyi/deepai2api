// 出站网络守卫：把 RegisterHub 的 core/net_guard.py 语义搬到 Node（网关所有外部 URL 的第一道闸）。
//
// 为什么需要这一层：
//   网关会拿用户/线路配置里的 URL 去做注册、探测、回调。只要其中一个 URL 指到
//   127.0.0.1 / 169.254.169.254 / 内网网段，调用方就等于获得了一个「以网关本机身份
//   访问内网」的代理；在云主机上还能直接读到实例元数据里的临时凭据。
//
// 判定顺序（和 Python 版一致，任何一步失败即拒绝，fail-closed）：
//   1. URL 形态：只允许 http/https，不允许内嵌凭据、控制字符、authority 里的反斜杠；
//   2. 主机名：本机/内网保留名（localhost、*.internal、metadata.* 等）、单标签主机名；
//   3. IP 字面量：整数/十六进制/八进制/简写先还原再判私网，避免不同解析器对同一串
//      字符得出不同主机；
//   4. DNS：解析结果里只要有一个落在私网段就拒绝（防 DNS rebinding，见 guardedFetch）；
//   5. 30x：每一跳都重新走 1~4，跨源跳转还要剥掉鉴权头。
//
// 已知边界：DNS 校验和真正建连之间仍存在 TOCTOU 窗口（第二次解析可能被换答案）。
// 要彻底消除得在连接层把解析结果钉死（例如 undici Agent 的 connect 选项），那超出
// 本模块职责；这里先在应用层把「静态 URL + 解析结果 + 每一跳重定向」全部收口。

import { lookup as dnsLookup } from "node:dns";

// ---------------------------------------------------------------------------
// 地址段清单
// ---------------------------------------------------------------------------

// IPv4：这些段按 RFC 6890 / 特殊用途地址表都不该作为公网目标出现。
// 0/8、127/8、169.254/16 覆盖「本机」与云元数据；100.64/10 是 CGNAT；
// 224/4 组播、240/4 保留（含 255.255.255.255 广播）。
export const PRIVATE_V4 = Object.freeze([
  "0.0.0.0/8",
  "10.0.0.0/8",
  "100.64.0.0/10",
  "127.0.0.0/8",
  "169.254.0.0/16",
  "172.16.0.0/12",
  "192.0.0.0/24",
  "192.0.2.0/24",
  "192.168.0.0/16",
  "198.18.0.0/15",
  "198.51.100.0/24",
  "203.0.113.0/24",
  "224.0.0.0/4",
  "240.0.0.0/4",
]);

// IPv6：::1 回环、:: 未指定、fc00::/7 唯一本地、fe80::/10 链路本地、ff00::/8 组播。
// ::ffff:0:0/96 是 IPv4 映射段：真正判定前会先把低 32 位拆出来按 IPv4 规则判，
// 清单里留着它是为了 inCidr() 做纯前缀运算时也有据可查。
// 末尾三条（fec0::/10 站点本地、2001:db8::/32 文档、100::/64 丢弃）不在必选清单，
// 但同样永远不该出现在公网目标里，顺手一并封掉。
export const PRIVATE_V6 = Object.freeze([
  "::1/128",
  "::/128",
  "fc00::/7",
  "fe80::/10",
  "ff00::/8",
  "::ffff:0:0/96",
  "fec0::/10",
  "2001:db8::/32",
  "100::/64",
]);

// 这几个正则在模块初始化解析 CIDR 时就会用到，必须先于下面的 NETS 初始化声明
const UNICODE_DOTS = /[\u3002\uff0e\uff61]/g; // 。．｡ 与 ASCII 点在 DNS 里等价
const CONTROL_CHARS = /[\u0000-\u001f\u007f]/;
const HEX_INT_RE = /^0x[0-9a-f]+$/i;

const CIDR_CACHE = new Map();

const V4_BITS = 32;
const V6_BITS = 128;
const MAPPED_PREFIX = 0xffffn; // ::ffff:0:0/96 的前 96 位
// 64:ff9b::/96 的 96 位前缀（NAT64 把 IPv4 嵌在低 32 位）
const NAT64_PREFIX = 0x0064ff9bn << 64n;
const SIX_TO_FOUR_PREFIX = 0x2002n; // 2002::/16

// 这些主机名要么直接指向本机，要么是各云厂商的元数据入口，一律不解析直接拒。
const BLOCKED_EXACT_HOSTS = new Set([
  "localhost",
  "localhost.localdomain",
  "ip6-localhost",
  "ip6-loopback",
  "metadata",
  "metadata.google.internal",
  "instance-data",
]);

// 后缀匹配覆盖 mDNS（.local）、容器/内网域名（.internal）、反解域（.arpa）等。
const BLOCKED_HOST_SUFFIXES = [".localhost", ".local", ".internal", ".home.arpa", ".arpa"];

const REDIRECT_STATUS = new Set([301, 302, 303, 307, 308]);

// 跨源跳转必须丢弃的凭据类请求头：URL 换了 origin 还带着它们，等于把令牌交给第三方。
const SENSITIVE_HEADERS = [
  "authorization",
  "cookie",
  "proxy-authorization",
  "x-api-key",
  "x-auth-token",
  "x-web-token",
];

const DEFAULT_MAX_REDIRECTS = 3;
const DEFAULT_TIMEOUT_MS = 15000;

// 提前把字符串清单编译成前缀结构，避免每次判定都重新解析（放在常量区末尾，避开 TDZ）
const PRIVATE_V4_NETS = PRIVATE_V4.map((cidr) => parseCidr(cidr));
const PRIVATE_V6_NETS = PRIVATE_V6.map((cidr) => parseCidr(cidr));

// ---------------------------------------------------------------------------
// 错误类型
// ---------------------------------------------------------------------------

/**
 * 守卫专用错误。code 用于上层区分「用户填错」和「目标危险」：
 * BAD_SCHEME / PRIVATE_ADDRESS / BAD_PORT / DNS_FAILED / TOO_MANY_REDIRECTS。
 */
export class NetGuardError extends Error {
  constructor(message, code = "NET_GUARD") {
    super(message);
    this.name = "NetGuardError";
    this.code = code;
  }
}

// ---------------------------------------------------------------------------
// IP / CIDR 解析
// ---------------------------------------------------------------------------

/**
 * 解析 IPv4 字面量，接受 inet_aton 的全部历史写法：
 * 点分四段、少段短写（127.1）、单整数（2130706433）、0x 十六进制、0 开头八进制。
 * 为什么必须支持这些：浏览器/代理/curl 都支持，攻击者靠它们绕过只认点分四段的黑名单。
 *
 * @returns {number|null} 32 位无符号整数；非法返回 null
 */
function parseIpv4(text) {
  const parts = String(text).split(".");
  if (parts.length === 0 || parts.length > 4) return null;

  const numbers = [];
  for (const part of parts) {
    if (part === "") return null;
    let value;
    if (HEX_INT_RE.test(part)) value = Number.parseInt(part.slice(2), 16);
    else if (/^0[0-7]+$/.test(part)) value = Number.parseInt(part, 8); // 0177 这类八进制
    else if (/^(0|[1-9][0-9]*)$/.test(part)) value = Number.parseInt(part, 10);
    else return null;
    if (!Number.isSafeInteger(value)) return null;
    numbers.push(value);
  }

  if (numbers.length === 1) {
    return numbers[0] <= 0xffffffff ? numbers[0] : null;
  }

  // 短写规则：最后一段吃掉剩余字节，前面每段只能占 8 位
  for (let i = 0; i < numbers.length - 1; i += 1) {
    if (numbers[i] > 0xff) return null;
  }
  const lastBits = 8 * (5 - numbers.length);
  const last = numbers[numbers.length - 1];
  if (last >= 2 ** lastBits) return null;

  let value = last;
  let shift = lastBits;
  for (let i = numbers.length - 2; i >= 0; i -= 1) {
    value += numbers[i] * 2 ** shift;
    shift += 8;
  }
  return value >>> 0;
}

/** 把 "a:b:c" 段切成 16 位组；最后一段允许内嵌 IPv4（::ffff:192.168.0.1）。 */
function splitIpv6Groups(text) {
  if (text === "") return [];
  const items = text.split(":");
  const groups = [];
  for (let i = 0; i < items.length; i += 1) {
    const item = items[i];
    if (item === "") return null;
    if (i === items.length - 1 && item.includes(".")) {
      const v4 = parseIpv4(item);
      if (v4 === null) return null;
      groups.push((v4 >>> 16) & 0xffff, v4 & 0xffff);
    } else if (/^[0-9a-f]{1,4}$/i.test(item)) {
      groups.push(Number.parseInt(item, 16));
    } else {
      return null;
    }
  }
  return groups;
}

/**
 * 解析 IPv6 字面量，支持压缩写法、内嵌 IPv4、方括号和 %zone 作用域后缀。
 *
 * @returns {bigint|null} 128 位整数；非法返回 null
 */
function parseIpv6(text) {
  let source = String(text).trim();
  if (source.startsWith("[")) source = source.slice(1);
  if (source.endsWith("]")) source = source.slice(0, -1);
  const zone = source.indexOf("%");
  if (zone !== -1) source = source.slice(0, zone); // fe80::1%eth0 的 scope id 不参与判定
  if (!source.includes(":")) return null;

  const compressedAt = source.indexOf("::");
  if (compressedAt !== -1 && source.indexOf("::", compressedAt + 2) !== -1) return null; // 只能压缩一次

  const headText = compressedAt === -1 ? source : source.slice(0, compressedAt);
  const tailText = compressedAt === -1 ? "" : source.slice(compressedAt + 2);
  const head = splitIpv6Groups(headText);
  const tail = splitIpv6Groups(tailText);
  if (head === null || tail === null) return null;

  let groups;
  if (compressedAt === -1) {
    if (head.length !== 8) return null;
    groups = head;
  } else {
    const missing = 8 - head.length - tail.length;
    if (missing < 1) return null; // "::" 至少要压缩一个 0 组
    groups = [...head, ...new Array(missing).fill(0), ...tail];
  }

  let value = 0n;
  for (const group of groups) value = (value << 16n) | BigInt(group);
  return value;
}

/** 统一解析入口：返回 { family, value }，非法返回 null。 */
function parseIp(text) {
  if (typeof text !== "string") return null;
  const source = text.trim();
  if (source === "") return null;
  if (source.includes(":")) {
    const v6 = parseIpv6(source);
    return v6 === null ? null : { family: 6, value: v6 };
  }
  const v4 = parseIpv4(source);
  return v4 === null ? null : { family: 4, value: BigInt(v4) };
}

/**
 * 解析 CIDR。
 *
 * family 沿用 IP 版本号 4 / 6（接口草稿里写的 "4|5" 按笔误处理，5 没有对应语义）。
 * base 会把主机位清零，方便直接做前缀比较。
 *
 * @returns {{ base: bigint, bits: number, family: 4|6, cidr: string }}
 */
export function parseCidr(cidr) {
  const text = String(cidr ?? "").trim();
  const cached = CIDR_CACHE.get(text);
  if (cached) return cached;

  const slash = text.lastIndexOf("/");
  const addressText = slash === -1 ? text : text.slice(0, slash);
  const bitsText = slash === -1 ? "" : text.slice(slash + 1);

  const parsed = parseIp(addressText);
  if (parsed === null) throw new TypeError(`非法 CIDR（地址部分无法解析）: ${text}`);

  const total = parsed.family === 4 ? V4_BITS : V6_BITS;
  let bits = total;
  if (slash !== -1) {
    if (!/^\d{1,3}$/.test(bitsText)) throw new TypeError(`非法 CIDR（前缀长度不是整数）: ${text}`);
    bits = Number(bitsText);
    if (bits < 0 || bits > total) throw new TypeError(`非法 CIDR（前缀长度应在 0..${total}）: ${text}`);
  }

  const shift = BigInt(total - bits);
  const base = bits === 0 ? 0n : (parsed.value >> shift) << shift; // 清掉主机位
  const result = { base, bits, family: parsed.family, cidr: text };
  CIDR_CACHE.set(text, result);
  return result;
}

/** 纯前缀比较；totalBits 是地址族总位数。 */
function prefixEquals(value, net, totalBits) {
  if (net.bits === 0) return true; // /0 匹配一切
  const shift = BigInt(totalBits - net.bits);
  return value >> shift === net.base >> shift;
}

/** 取 IPv4 映射地址（::ffff:a.b.c.d）里的 IPv4；不是映射形态返回 null。 */
function mappedIpv4(value) {
  return value >> 32n === MAPPED_PREFIX ? value & 0xffffffffn : null;
}

/**
 * 从 IPv6 里拆出被包裹的 IPv4：IPv4 映射、IPv4 兼容（::a.b.c.d）、NAT64、6to4。
 * 为什么要拆：这些写法的最终目的地就是那个 IPv4，按 IPv6 前缀判会漏掉 127/8、10/8。
 */
function embeddedIpv4(value) {
  const mapped = mappedIpv4(value);
  if (mapped !== null) return mapped;
  if (value >> 32n === NAT64_PREFIX) return value & 0xffffffffn;
  if (value >> 112n === SIX_TO_FOUR_PREFIX) return (value >> 80n) & 0xffffffffn;
  // ::/96 兼容段，排除 :: 和 ::1
  if (value > 1n && value >> 32n === 0n) return value & 0xffffffffn;
  return null;
}

function matchesV4(value) {
  for (const net of PRIVATE_V4_NETS) {
    if (prefixEquals(value, net, V4_BITS)) return true;
  }
  return false;
}

function matchesV6(value) {
  for (const net of PRIVATE_V6_NETS) {
    if (prefixEquals(value, net, V6_BITS)) return true;
  }
  return false;
}

/**
 * 判断一个地址是否属于「不可作为公网目标」的段。
 *
 * 输入不是合法 IP 时返回 true（fail-closed）：调用方多半是从 DNS/配置里拿到的字符串，
 * 解析失败说明它不在预期形态内，把它当公网放行比当私网拒绝危险得多。
 */
export function isPrivateAddress(ip) {
  const parsed = parseIp(ip);
  if (parsed === null) return true;
  if (parsed.family === 4) return matchesV4(parsed.value);

  const embedded = embeddedIpv4(parsed.value);
  if (embedded !== null) return matchesV4(embedded);
  return matchesV6(parsed.value);
}

/**
 * 判断 ip 是否落在 cidr 内（纯前缀运算，不做「公网」语义判断）。
 * 兼容跨族比较：::ffff:a.b.c.d 对 IPv4 网段、IPv4 对 ::ffff:0:0/96 都会按映射处理。
 *
 * CIDR 写错抛 TypeError（配置错误必须响）；ip 解析失败返回 false（外部数据，不抛）。
 */
export function inCidr(ip, cidr) {
  const net = parseCidr(cidr);
  const parsed = parseIp(ip);
  if (parsed === null) return false;

  if (parsed.family === net.family) {
    return prefixEquals(parsed.value, net, net.family === 4 ? V4_BITS : V6_BITS);
  }
  if (parsed.family === 6 && net.family === 4) {
    const v4 = mappedIpv4(parsed.value);
    return v4 === null ? false : prefixEquals(v4, net, V4_BITS);
  }
  // IPv4 对 IPv6 网段：按 ::ffff:0:0/96 映射后比较
  const mapped = (MAPPED_PREFIX << 32n) | parsed.value;
  return prefixEquals(mapped, net, V6_BITS);
}

// ---------------------------------------------------------------------------
// URL 静态校验
// ---------------------------------------------------------------------------

function fail(reason, message) {
  return { ok: false, reason, message };
}

/**
 * 从原始字符串里抠出 authority（不经过 URL 归一化）。
 * 用途：在归一化之前识别「整数/十六进制/短写 IP」以及端口、反斜杠等解析器差异点。
 */
function splitAuthority(raw) {
  const match = /^([a-z][a-z0-9+.-]*):\/\/([^/?#]*)/i.exec(raw);
  if (!match) return null;

  const fullAuthority = match[2];
  let authority = fullAuthority;
  const at = authority.lastIndexOf("@");
  if (at !== -1) authority = authority.slice(at + 1);

  let hostText = authority;
  let portText = null;
  if (authority.startsWith("[")) {
    const end = authority.indexOf("]");
    if (end !== -1) {
      hostText = authority.slice(0, end + 1);
      const rest = authority.slice(end + 1);
      if (rest.startsWith(":")) portText = rest.slice(1);
    }
  } else {
    const colon = authority.lastIndexOf(":");
    if (colon !== -1) {
      hostText = authority.slice(0, colon);
      portText = authority.slice(colon + 1);
    }
  }
  if (portText === "") portText = null;
  return { scheme: match[1].toLowerCase(), raw: fullAuthority, hostText, portText };
}

/** 主机名归一化：去括号、去 zone、Unicode 点转 ASCII、小写、去尾部点。 */
function normalizeHost(input) {
  let host = String(input ?? "").trim();
  if (host.startsWith("[")) host = host.slice(1);
  if (host.endsWith("]")) host = host.slice(0, -1);
  const zone = host.indexOf("%");
  if (zone !== -1) host = host.slice(0, zone);
  return host.replace(UNICODE_DOTS, ".").toLowerCase().replace(/\.+$/, "");
}

/**
 * 识别被「改写」过的 IPv4 字面量。
 * 为什么单独判：WHATWG URL 会把 2130706433 归一化成 127.0.0.1，判定结果虽然正确，
 * 但下游如果有另一套解析器（代理、旧 HTTP 客户端），它可能把同一串当成完全不同的主机。
 * 这类写法在正常业务里没有理由出现，直接拒绝最省心；同时不误杀 cafe.de / 0x.org 这类域名。
 */
function looksLikeObfuscatedIpv4(host) {
  if (!host || host.includes(":")) return false;
  const candidate = host.replace(/\.+$/, "");
  if (candidate === "") return false;
  if (/^[0-9]+$/.test(candidate) || HEX_INT_RE.test(candidate)) return true;
  if (!candidate.includes(".")) return false;

  const parts = candidate.split(".");
  const numericish = parts.every((part) => /^[0-9]+$/.test(part) || HEX_INT_RE.test(part));
  if (!numericish) return false;
  if (parts.length !== 4) return true; // 127.1、192.168.1 这类短写
  // 四段里出现十六进制或前导零（0177）也算改写
  return parts.some((part) => HEX_INT_RE.test(part) || (part.length > 1 && part.startsWith("0")));
}

/** 白名单端口统一成数字；配置写错直接抛（这是部署错误，不该被当成「目标非法」）。 */
function normalizeAllowPorts(list) {
  if (!Array.isArray(list) || list.length === 0) return [];
  const ports = [];
  for (const item of list) {
    const port = Number(item);
    if (!Number.isInteger(port) || port < 1 || port > 65535) {
      throw new TypeError(`allowPorts 里的端口非法: ${String(item)}`);
    }
    ports.push(port);
  }
  return ports;
}

/** 白名单主机统一成归一化后的集合，精确匹配（不支持通配符，避免白名单本身被绕）。 */
function normalizeAllowHosts(list) {
  const hosts = new Set();
  for (const item of Array.isArray(list) ? list : [list]) {
    if (item === undefined || item === null) continue;
    const host = normalizeHost(item);
    if (host !== "") hosts.add(host);
  }
  return hosts;
}

/**
 * 静态校验一个 URL，不解析 DNS、不发请求。
 * 目标本身的问题一律用 { ok:false, reason } 表达；只有 allowPorts 配错这类
 * 部署错误才抛 TypeError —— 那种错误必须在启动时就暴露，不能伪装成「目标非法」。
 *
 * @param {string} raw
 * @param {{allowPorts?: number[], allowHosts?: string[], allowPrivate?: boolean}} [options]
 * @returns {{ok: true, url: URL, host: string, port: number, isIpLiteral: boolean}
 *          | {ok: false, reason: string, message: string}}
 */
export function inspectUrl(raw, options = {}) {
  const {
    allowPorts = [],
    allowHosts = [],
    allowPrivate = false,
  } = options ?? {};

  const text = typeof raw === "string" ? raw.trim() : "";
  if (text === "") return fail("BAD_SCHEME", "目标 URL 为空");
  // 控制字符会被 URL 解析器悄悄删掉，但旧代理可能原样转发 —— 典型解析器差异向量
  if (CONTROL_CHARS.test(text)) return fail("BAD_SCHEME", "目标 URL 含控制字符");

  const authority = splitAuthority(text);
  // authority 里的反斜杠在 WHATWG 里等价于 /，在别的实现里可能被当成主机名的一部分
  // （经典例子 http://example.com\@127.0.0.1/：Python 侧会取 @ 后面的 127.0.0.1），
  // 所以检查整段 authority，而不是只看 @ 之后的主机部分
  if (authority !== null && authority.raw.includes("\\")) {
    return fail("BAD_SCHEME", "目标 URL 的 authority 含反斜杠");
  }
  // 端口预检：URL 构造器对 :99999 直接抛 TypeError，这里先给出明确的 BAD_PORT
  if (authority !== null && authority.portText !== null) {
    const port = Number(authority.portText);
    if (!Number.isInteger(port) || port < 1 || port > 65535) {
      return fail("BAD_PORT", `端口非法: ${authority.portText}`);
    }
  }

  let url;
  try {
    url = new URL(text);
  } catch {
    return fail("BAD_SCHEME", `URL 解析失败: ${text}`);
  }

  const scheme = url.protocol.slice(0, -1).toLowerCase();
  if (scheme !== "http" && scheme !== "https") {
    return fail("BAD_SCHEME", `只允许 http/https，收到 ${scheme || "(空)"}`);
  }
  // 内嵌凭据会被 Node fetch 直接拒绝，也容易在日志/重定向里泄漏，静态阶段就拦掉
  if (url.username !== "" || url.password !== "") {
    return fail("BAD_SCHEME", "目标 URL 不允许内嵌用户名或密码");
  }

  const host = normalizeHost(url.hostname);
  if (host === "") return fail("BAD_SCHEME", "目标 URL 缺少主机名");

  const allowedPorts = normalizeAllowPorts(allowPorts);
  const allowedHosts = normalizeAllowHosts(allowHosts);

  // 混淆写法优先拦截：它和「公网/私网」无关，是解析器不一致的风险
  if (authority !== null) {
    const rawHost = normalizeHost(authority.hostText);
    if (rawHost !== "" && looksLikeObfuscatedIpv4(rawHost)) {
      return fail("PRIVATE_ADDRESS", `禁止整数/十六进制/八进制/简写形式的 IP: ${rawHost}`);
    }
  }

  const parsedIp = parseIp(host);
  const isIpLiteral = parsedIp !== null;
  // allowHosts 是「显式信任这个主机（含它的 DNS 结果）」；allowPrivate 是全局开关
  const trusted = allowPrivate || allowedHosts.has(host);

  if (isIpLiteral) {
    if (!trusted && isPrivateAddress(host)) {
      return fail("PRIVATE_ADDRESS", `禁止访问内网/回环/保留 IP: ${host}`);
    }
  } else {
    const blockedName = BLOCKED_EXACT_HOSTS.has(host)
      || BLOCKED_HOST_SUFFIXES.some((suffix) => host.endsWith(suffix));
    if (blockedName && !trusted) {
      return fail("PRIVATE_ADDRESS", `禁止访问本机/内网保留主机名: ${host}`);
    }
    // 单标签主机名会被系统的 search domain 补全成内网地址（intranet -> intranet.corp）
    if (!host.includes(".") && !trusted) {
      return fail("PRIVATE_ADDRESS", `禁止访问单标签内网主机名: ${host}`);
    }
  }

  const defaultPort = scheme === "https" ? 443 : 80;
  const port = url.port === "" ? defaultPort : Number(url.port);
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    return fail("BAD_PORT", `端口非法: ${url.port}`);
  }
  if (allowedPorts.length > 0 && !allowedPorts.includes(port)) {
    return fail("BAD_PORT", `端口 ${port} 不在白名单 [${allowedPorts.join(", ")}] 内`);
  }

  return { ok: true, url, host, port, isIpLiteral };
}

/**
 * 静态校验并要求安全；不安全抛 NetGuardError。
 * 注意：它不解析 DNS，只能挡住字面量和主机名层面的绕过；需要防 rebinding 时用 guardedFetch。
 */
export function assertSafe(rawUrl, options = {}) {
  const result = inspectUrl(rawUrl, options);
  if (!result.ok) throw new NetGuardError(result.message ?? result.reason, result.reason);
  return result.url;
}

// ---------------------------------------------------------------------------
// DNS
// ---------------------------------------------------------------------------

function normalizeLookupResult(value) {
  if (value === null || value === undefined) return [];
  if (Array.isArray(value)) return value;
  if (typeof value === "string") return [value];
  if (typeof value === "object" && typeof value.address === "string") return [value];
  return [];
}

/**
 * 兼容三种注入形态的 lookup：dns.lookup 回调式、dns.promises.lookup、同步返回数组的桩。
 * 测试里注入不同形态很常见，守卫不应该因此挂死或漏判。
 */
function callLookup(lookup, host) {
  return new Promise((resolve, reject) => {
    let settled = false;
    const finish = (error, value) => {
      if (settled) return;
      settled = true;
      if (error) reject(error);
      else resolve(value);
    };
    let returned;
    try {
      returned = lookup(host, { all: true, verbatim: true }, (error, value) => finish(error, value));
    } catch (error) {
      finish(error);
      return;
    }
    if (returned && typeof returned.then === "function") {
      returned.then((value) => finish(null, value), (error) => finish(error));
    } else if (
      Array.isArray(returned)
      || typeof returned === "string"
      || (returned !== null && typeof returned === "object" && typeof returned.address === "string")
    ) {
      // 同步返回数据的桩；注意 dns.lookup 回调模式返回的是 GetAddrInfoReqWrap 句柄，
      // 既不是 Promise 也没有 address 字段，必须继续等回调而不是把它当结果
      finish(null, returned);
    }
  });
}

function raceTimeout(promise, timeoutMs, makeError) {
  if (!Number.isFinite(timeoutMs) || timeoutMs <= 0) return promise;
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(makeError()), timeoutMs);
    if (typeof timer.unref === "function") timer.unref();
    promise.then(
      (value) => {
        clearTimeout(timer);
        resolve(value);
      },
      (error) => {
        clearTimeout(timer);
        reject(error);
      },
    );
  });
}

async function resolveAll(host, settings) {
  let result;
  try {
    result = await raceTimeout(
      callLookup(settings.lookup, host),
      settings.timeoutMs,
      () => new NetGuardError(`DNS 解析超时: ${host}`, "DNS_FAILED"),
    );
  } catch (error) {
    if (error instanceof NetGuardError) throw error;
    throw new NetGuardError(
      `DNS 解析失败: ${host} (${error?.code ?? error?.message ?? String(error)})`,
      "DNS_FAILED",
    );
  }

  const entries = normalizeLookupResult(result);
  if (entries.length === 0) throw new NetGuardError(`DNS 解析结果为空: ${host}`, "DNS_FAILED");

  const addresses = [];
  for (const entry of entries) {
    const address = typeof entry === "string" ? entry : entry?.address;
    const text = typeof address === "string" ? address.trim() : "";
    // 解析不出来就失败，绝不把未知值当公网放行
    if (text === "" || parseIp(text) === null) {
      throw new NetGuardError(`DNS 返回不可解析地址: ${String(address)}`, "DNS_FAILED");
    }
    addresses.push(text);
  }
  return addresses;
}

/**
 * DNS 二次校验：域名必须解析到全部公网地址。
 * 为什么要求「全部」：同一个域名可能返回多条 A/AAAA，攻击者可以在里面夹一条 10.x，
 * 客户端选中哪条不可控；只要有一条私网就整单拒绝。
 */
async function assertResolvedPublic(info, settings) {
  if (info.isIpLiteral) return; // 字面量在静态阶段已判过，不存在解析环节
  if (normalizeAllowHosts(settings.allowHosts).has(info.host)) return;
  const addresses = await resolveAll(info.host, settings);
  for (const address of addresses) {
    if (isPrivateAddress(address)) {
      throw new NetGuardError(
        `域名 ${info.host} 解析到受限地址 ${address}，已阻断 DNS rebinding`,
        "PRIVATE_ADDRESS",
      );
    }
  }
}

// ---------------------------------------------------------------------------
// 请求 / 重定向
// ---------------------------------------------------------------------------

function combineSignals(signals) {
  if (signals.length === 0) return null;
  if (signals.length === 1) return signals[0];
  if (typeof AbortSignal.any === "function") return AbortSignal.any(signals);
  const controller = new AbortController();
  for (const signal of signals) {
    if (signal.aborted) {
      controller.abort(signal.reason);
      return controller.signal;
    }
    signal.addEventListener("abort", () => controller.abort(signal.reason), { once: true });
  }
  return controller.signal;
}

function buildRequestInit(request, timeoutMs) {
  const init = { ...request, redirect: "manual" }; // 必须手动跟，否则 30x 会绕过校验
  const signals = [];
  if (init.signal) signals.push(init.signal);
  if (Number.isFinite(timeoutMs) && timeoutMs > 0) signals.push(AbortSignal.timeout(timeoutMs));
  const signal = combineSignals(signals);
  if (signal) init.signal = signal;
  else delete init.signal;
  return init;
}

function stripSensitiveHeaders(headers) {
  for (const name of SENSITIVE_HEADERS) headers.delete(name);
}

/**
 * 计算下一跳的请求参数：
 * - 301/302/303 按浏览器语义改写为 GET 并丢弃 body，避免把表单内容转发给新目标；
 * - 307/308 保留方法和 body（这是它们的语义），但跨源时仍要剥凭据头。
 */
function nextRequestInit(request, status, fromUrl, toUrl) {
  const next = { ...request, headers: new Headers(request.headers) };
  const method = String(next.method ?? "GET").toUpperCase();
  const becomesGet = status === 303
    ? method !== "HEAD"
    : (status === 301 || status === 302) && method !== "GET" && method !== "HEAD";
  if (becomesGet) {
    next.method = "GET";
    delete next.body;
    next.headers.delete("content-length");
    next.headers.delete("content-type");
    next.headers.delete("transfer-encoding");
  }
  if (fromUrl.origin !== toUrl.origin) stripSensitiveHeaders(next.headers);
  return next;
}

async function discardBody(response) {
  try {
    if (response.body) await response.body.cancel();
  } catch {
    // 丢弃响应体失败不影响安全判定
  }
}

function normalizeSettings(options = {}) {
  const source = options ?? {};
  return {
    allowHosts: Array.isArray(source.allowHosts) ? source.allowHosts : [],
    allowPorts: normalizeAllowPorts(source.allowPorts),
    allowPrivate: source.allowPrivate === true,
    maxRedirects: Number.isInteger(source.maxRedirects) && source.maxRedirects >= 0
      ? source.maxRedirects
      : DEFAULT_MAX_REDIRECTS,
    lookup: source.lookup ?? dnsLookup,
    fetchImpl: source.fetchImpl ?? fetch,
    timeoutMs: Number.isFinite(source.timeoutMs) && source.timeoutMs > 0
      ? source.timeoutMs
      : DEFAULT_TIMEOUT_MS,
  };
}

/**
 * 带守卫的 fetch：静态校验 → DNS 校验 → 发请求 → 每遇到 3xx 对 Location 重跑前两步。
 * 默认 redirect: "manual"，所以任何一跳都逃不出校验。
 *
 * @param {string} rawUrl
 * @param {RequestInit} [init]
 * @param {{allowHosts?: string[], allowPorts?: number[], allowPrivate?: boolean,
 *          maxRedirects?: number, lookup?: Function, fetchImpl?: Function, timeoutMs?: number}} [options]
 * @returns {Promise<Response>}
 */
export async function guardedFetch(rawUrl, init = {}, options = {}) {
  const settings = normalizeSettings(options);
  const staticOptions = {
    allowHosts: settings.allowHosts,
    allowPorts: settings.allowPorts,
    allowPrivate: settings.allowPrivate,
  };

  let current = inspectUrl(rawUrl, staticOptions);
  if (!current.ok) throw new NetGuardError(current.message ?? current.reason, current.reason);
  if (!settings.allowPrivate) await assertResolvedPublic(current, settings);

  let request = { ...(init ?? {}), headers: new Headers(init?.headers ?? undefined) };
  if (request.method === undefined) request.method = "GET";

  for (let followed = 0; ; followed += 1) {
    const response = await settings.fetchImpl(
      current.url.href,
      buildRequestInit(request, settings.timeoutMs),
    );

    if (!REDIRECT_STATUS.has(response.status)) return response;
    const location = response.headers.get("location");
    if (!location) return response; // 3xx 却没有 Location，按最终响应返回

    await discardBody(response);
    if (followed >= settings.maxRedirects) {
      throw new NetGuardError(
        `重定向次数超过上限 ${settings.maxRedirects}（疑似循环跳转）`,
        "TOO_MANY_REDIRECTS",
      );
    }

    let nextUrl;
    try {
      nextUrl = new URL(location, current.url);
    } catch {
      throw new NetGuardError(`重定向 Location 非法: ${location}`, "BAD_SCHEME");
    }

    const next = inspectUrl(nextUrl.href, staticOptions);
    if (!next.ok) throw new NetGuardError(next.message ?? next.reason, next.reason);
    if (!settings.allowPrivate) await assertResolvedPublic(next, settings);

    request = nextRequestInit(request, response.status, current.url, next.url);
    current = next;
  }
}