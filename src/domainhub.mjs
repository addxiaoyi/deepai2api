// TransFur.io 域名层：批量管域名、改 DNS、给域名配 catch-all 邮箱。
//
// API 基址 https://api.pet/v1，认证是单个 Bearer key（my.transfur.io/account 生成）。
//
// 能力边界（照官方文档，别指望更多）：
//   ✅ 列域名 / 查单个域名
//   ✅ 增删 DNS 记录（A/AAAA/CNAME/MX/TXT/SRV/CAA/NS）
//   ✅ 切托管模式（PLATFORM / EXTERNAL，切换会清空所有记录）
//   ✅ 续期 / 转永久
//   ❌ 注册新域名 —— 文档明说 "Registering domains is out of scope for the API —
//      it needs a human to confirm"，只能在网页上点。所以"批量获取域名"实际是
//      "批量管理已有域名 + 自动配好邮箱记录"，注册那一步躲不掉。
//
// 真正的价值在这里：TransFur 免费给 .xwx.me / .net.fly / .site.tv 子域，带完整 DNS。
// 配上 MX 指向自己的 IMAP，就有了**自有域 catch-all**——这正是邮箱矩阵里
// 大部分线最想要的那种地址（allmodels 拒 Gmail，oneai 拒一次性邮箱）。

import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { randomUUID } from "node:crypto";
import { dirname, join } from "node:path";

export const TRANSFUR_BASE = "https://api.pet/v1";

/** 三种后缀的价格（盒子数），用于估算余额够不够。 */
export const SUFFIX_PRICES = {
  "xwx.me": { register: 10, renew: 5 },
  "net.fly": { register: 50, renew: 5 },
  "site.tv": { register: 50, renew: 20 },
};

export class TransfurError extends Error {
  constructor(message, { code = "", status = 0, detail = "" } = {}) {
    super(message);
    this.name = "TransfurError";
    this.code = code;
    this.status = status;
    this.detail = detail;
  }
}

/** 读 key：环境变量 > data/secrets/transfur.key。 */
export function readTransfurKey(repoRoot) {
  const fromEnv = String(process.env.TRANSFUR_KEY ?? "").trim();
  if (fromEnv) return { key: fromEnv, source: "env" };
  const path = join(repoRoot, "data", "secrets", "transfur.key");
  try {
    if (existsSync(path)) {
      const value = readFileSync(path, "utf8").trim();
      if (value) return { key: value, source: "file", path };
    }
  } catch {
    /* 读不了就当没配 */
  }
  return { key: "", source: "none" };
}

export function writeTransfurKey(repoRoot, key) {
  const path = join(repoRoot, "data", "secrets", "transfur.key");
  mkdirSync(dirname(path), { recursive: true });
  const tmp = `${path}.${randomUUID()}.tmp`;
  writeFileSync(tmp, `${String(key).trim()}\n`, { mode: 0o600 });
  renameSync(tmp, path);
  return path;
}

/** 薄封装：一个 key 一个客户端。 */
export class TransfurClient {
  constructor({ key, base = TRANSFUR_BASE, fetchImpl = fetch, timeoutMs = 20_000 } = {}) {
    this.key = String(key ?? "").trim();
    this.base = String(base).replace(/\/+$/, "");
    this.fetchImpl = fetchImpl;
    this.timeoutMs = timeoutMs;
  }

  async #call(path, { method = "GET", body } = {}) {
    if (!this.key) {
      throw new TransfurError("没有 TransFur API key", { code: "NO_KEY" });
    }
    let response;
    try {
      response = await this.fetchImpl(`${this.base}${path}`, {
        method,
        headers: {
          Authorization: `Bearer ${this.key}`,
          Accept: "application/json",
          ...(body ? { "Content-Type": "application/json" } : {}),
        },
        ...(body ? { body: JSON.stringify(body) } : {}),
        signal: AbortSignal.timeout(this.timeoutMs),
      });
    } catch (cause) {
      throw new TransfurError(`连不上 TransFur：${cause.message}`, { code: "NETWORK" });
    }

    const text = await response.text().catch(() => "");
    let payload = {};
    try {
      payload = text ? JSON.parse(text) : {};
    } catch {
      payload = { raw: text.slice(0, 300) };
    }

    if (!response.ok || payload?.ok === false) {
      const error = payload?.error ?? {};
      throw new TransfurError(error.message || `HTTP ${response.status}`, {
        code: error.code || `HTTP_${response.status}`,
        status: response.status,
        detail: text.slice(0, 300),
      });
    }
    return payload;
  }

  /** 连通性检查 + 余额。 */
  async me() {
    return this.#call("/me");
  }

  /** 列全部域名。 */
  async listDomains() {
    const payload = await this.#call("/domains");
    return Array.isArray(payload.domains) ? payload.domains : [];
  }

  async getDomain(fqdn) {
    return this.#call(`/domains/${encodeURIComponent(fqdn)}`);
  }

  async listRecords(fqdn) {
    const payload = await this.#call(`/domains/${encodeURIComponent(fqdn)}/dns`);
    return Array.isArray(payload.records) ? payload.records : [];
  }

  async addRecord(fqdn, record) {
    return this.#call(`/domains/${encodeURIComponent(fqdn)}/dns`, { method: "POST", body: record });
  }

  async deleteRecord(id) {
    return this.#call(`/dns/${encodeURIComponent(id)}`, { method: "DELETE" });
  }

  async setMode(fqdn, mode) {
    return this.#call(`/domains/${encodeURIComponent(fqdn)}/mode`, { method: "POST", body: { mode } });
  }

  async renew(fqdn) {
    return this.#call(`/domains/${encodeURIComponent(fqdn)}/renew`, { method: "POST" });
  }

  async makePermanent(fqdn) {
    return this.#call(`/domains/${encodeURIComponent(fqdn)}/permanent`, { method: "POST" });
  }
}

/**
 * 把域名的 MX 指向一台 IMAP 主机（`host:priority`），顺带写好 SPF。
 *
 * 这是"自动化创建域名邮箱"的关键一步：TransFur 只提供 DNS，邮箱本身跑在
 * 自己的 IMAP 上；MX 一改，`任意前缀@这个域名` 就能收信（catch-all）。
 *
 * @param {TransfurClient} client
 * @param {string} fqdn
 * @param {{ mxHost: string, priority?: number, spf?: string, replace?: boolean }} options
 */
export async function pointMxAt(client, fqdn, { mxHost, priority = 10, spf = "", replace = true } = {}) {
  const host = String(mxHost ?? "").trim().replace(/\.$/, "");
  if (!host) throw new TransfurError("mxHost 不能为空", { code: "BAD_MX" });

  const existing = await client.listRecords(fqdn);
  const removed = [];
  if (replace) {
    for (const record of existing) {
      if (record.type === "MX" || (record.type === "TXT" && String(record.value ?? "").includes("v=spf1"))) {
        try {
          await client.deleteRecord(record.id);
          removed.push({ type: record.type, name: record.name, value: record.value });
        } catch (error) {
          // 单条删不掉不该让整步失败，但要报出来
          removed.push({ type: record.type, name: record.name, value: record.value, error: error.message });
        }
      }
    }
  }

  const added = [];
  const mx = await client.addRecord(fqdn, { type: "MX", name: "@", value: host, priority, ttl: 300 });
  added.push({ type: "MX", name: "@", value: host, priority });

  const spfValue = String(spf ?? "").trim() || `v=spf1 mx ~all`;
  try {
    await client.addRecord(fqdn, { type: "TXT", name: "@", value: spfValue, ttl: 300 });
    added.push({ type: "TXT", name: "@", value: spfValue });
  } catch (error) {
    // SPF 失败不影响收信
    added.push({ type: "TXT", name: "@", value: spfValue, error: error.message });
  }

  return { fqdn, mxHost: host, priority, removed, added, raw: mx };
}

/** 域名池落盘位置。 */
export function domainPoolPath(repoRoot) {
  return join(repoRoot, "data", "domains.json");
}

export function readDomainPool(repoRoot) {
  const path = domainPoolPath(repoRoot);
  const empty = { schema: "dcg.domains@1", updatedAt: null, domains: [] };
  try {
    if (!existsSync(path)) return empty;
    const parsed = JSON.parse(readFileSync(path, "utf8"));
    return {
      ...empty,
      ...parsed,
      domains: Array.isArray(parsed.domains) ? parsed.domains : [],
    };
  } catch {
    return empty;
  }
}

export function writeDomainPool(repoRoot, pool) {
  const path = domainPoolPath(repoRoot);
  mkdirSync(dirname(path), { recursive: true });
  const next = { ...pool, schema: "dcg.domains@1", updatedAt: new Date().toISOString() };
  const tmp = `${path}.${randomUUID()}.tmp`;
  writeFileSync(tmp, JSON.stringify(next, null, 2), { mode: 0o600 });
  renameSync(tmp, path);
  return next;
}

/** 后缀归类：`fox.net.fly` → `net.fly`。 */
export function suffixOf(fqdn) {
  const parts = String(fqdn ?? "").toLowerCase().split(".").filter(Boolean);
  if (parts.length < 3) return parts.join(".");
  return parts.slice(-2).join(".");
}

/**
 * 同步远端域名列表到本地池。
 *
 * 本地记录的 `assigned`（分给了哪条线）、`mx`（配过没）这些字段要保留，
 * 只更新远端能提供的那部分。
 */
export function mergeRemoteDomains(pool, remote) {
  const byFqdn = new Map(pool.domains.map((row) => [row.fqdn, row]));
  const now = new Date().toISOString();

  for (const row of remote) {
    const fqdn = String(row.fqdn ?? "").toLowerCase();
    if (!fqdn) continue;
    const existing = byFqdn.get(fqdn) ?? { fqdn, assigned: [], mx: null, createdAt: now };
    byFqdn.set(fqdn, {
      ...existing,
      fqdn,
      suffix: suffixOf(fqdn),
      mode: row.mode ?? existing.mode ?? "PLATFORM",
      state: row.state ?? existing.state ?? "active",
      expiresAt: row.expires_at ?? existing.expiresAt ?? null,
      permanent: row.is_permanent === true,
      canRenew: row.can_renew === true,
      tier: row.tier ?? existing.tier ?? null,
      priceRenew: row.price_renew ?? existing.priceRenew ?? null,
      pricePermanent: row.price_permanent ?? existing.pricePermanent ?? null,
      syncedAt: now,
    });
  }

  // 远端没有的域名不删：可能只是这次没返回，删了会丢 assigned 信息
  return { ...pool, domains: [...byFqdn.values()].sort((a, b) => a.fqdn.localeCompare(b.fqdn)) };
}
