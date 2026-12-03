// 短信通道配置（5sim / sms-activate / smspool / 手工）。
//
// 这三条线（poe / aws / apple）卡在手机验证。以前要么改代码，要么把 key 塞环境变量。
// 现在统一到 data/smshub.json，面板上填一次，注册机按线去取。
//
// 注意：注册机是 Python 子进程，读的是环境变量。所以这里的配置会被
// `applySmsEnv()` 转成环境变量，在 spawn 时注进去——不用改各线 CLI。

import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";

export const SMS_PROVIDERS = {
  "5sim": {
    label: "5sim.net",
    fields: ["api_key", "country", "operator"],
    balance: async (config, fetchImpl = fetch) => {
      const res = await fetchImpl("https://5sim.net/v1/user/profile", {
        headers: { Authorization: `Bearer ${config.api_key}`, Accept: "application/json" },
        signal: AbortSignal.timeout(15_000),
      });
      if (!res.ok) return { ok: false, error: `HTTP ${res.status}` };
      const data = await res.json().catch(() => ({}));
      return { ok: true, balance: Number(data.balance ?? 0), currency: "RUB", raw: data };
    },
  },
  "sms-activate": {
    label: "sms-activate.org",
    fields: ["api_key"],
    balance: async (config, fetchImpl = fetch) => {
      const url = `https://api.sms-activate.org/stubs/handler_api.php?api_key=${encodeURIComponent(config.api_key)}&action=getBalance`;
      const res = await fetchImpl(url, { signal: AbortSignal.timeout(15_000) });
      if (!res.ok) return { ok: false, error: `HTTP ${res.status}` };
      const text = (await res.text()).trim();
      // 返回形如 ACCESS_BALANCE:12.34
      const match = /ACCESS_BALANCE:([\d.]+)/.exec(text);
      if (!match) return { ok: false, error: text.slice(0, 120) };
      return { ok: true, balance: Number(match[1]), currency: "RUB" };
    },
  },
  "sms-activate-compat": {
    label: "SMS-Activate 兼容平台（grizzlysms / tiger-sms / smshub …）",
    // 这一族都用 handler_api.php，换个 base 就是另一家。便宜的一大半在这里。
    fields: ["api_key", "base", "country"],
    presets: {
      grizzlysms: "https://api.grizzlysms.com",
      "tiger-sms": "https://api.tiger-sms.com",
      smshub: "https://smshub.org",
      "sms-activate.io": "https://api.sms-activate.io",
    },
    balance: async (config, fetchImpl = fetch) => {
      const base = String(config.base ?? "").replace(/\/+$/, "");
      if (!base) return { ok: false, error: "缺 base（例如 https://api.grizzlysms.com）" };
      const url = `${base}/stubs/handler_api.php?api_key=${encodeURIComponent(config.api_key)}&action=getBalance`;
      const res = await fetchImpl(url, {
        headers: { Accept: "text/plain", "User-Agent": "dcg-smshub/1.0" },
        signal: AbortSignal.timeout(15_000),
      });
      const text = (await res.text().catch(() => "")).trim();
      if (!res.ok) return { ok: false, error: `HTTP ${res.status} ${text.slice(0, 80)}` };
      const match = /^ACCESS_BALANCE:([\d.]+)$/.exec(text);
      if (!match) return { ok: false, error: text.slice(0, 120) };
      return { ok: true, balance: Number(match[1]), currency: "", raw: text };
    },
  },
  "sms-man": {
    label: "sms-man.com",
    fields: ["api_key", "country"],
    // 自己的 JSON 协议：/control/get-balance?token=
    balance: async (config, fetchImpl = fetch) => {
      const url = `https://api.sms-man.com/control/get-balance?token=${encodeURIComponent(config.api_key)}`;
      const res = await fetchImpl(url, {
        headers: { Accept: "application/json", "User-Agent": "dcg-smshub/1.0" },
        signal: AbortSignal.timeout(15_000),
      });
      if (!res.ok) return { ok: false, error: `HTTP ${res.status}` };
      const data = await res.json().catch(() => ({}));
      if (data?.success === false) return { ok: false, error: data.error_msg || data.error_code || "unknown" };
      return { ok: true, balance: Number(data?.balance ?? 0), currency: "USD", raw: data };
    },
  },
  "1024sms": {
    label: "1024sms.com（短效接码）",
    fields: ["api_key", "country", "service"],
    // 这家不是 2captcha/sms-activate 的老协议，是 /api/member/open/v1 的 REST：
    //   GET  /balance   Bearer key
    // 下单流程在 Python 侧（tools/sms1024），这里只查余额。
    balance: async (config, fetchImpl = fetch) => {
      const res = await fetchImpl("https://1024sms.com/api/member/open/v1/balance", {
        headers: {
          Authorization: `Bearer ${config.api_key}`,
          Accept: "application/json",
          "User-Agent": "dcg-smshub/1.0",
        },
        signal: AbortSignal.timeout(15_000),
      });
      if (!res.ok) {
        const text = (await res.text().catch(() => "")).slice(0, 120);
        return { ok: false, error: `HTTP ${res.status} ${text}` };
      }
      const data = await res.json().catch(() => ({}));
      const balance = Number(data?.balance ?? data?.amount ?? 0);
      return { ok: true, balance, currency: "USD", raw: data };
    },
  },
  smspool: {
    label: "smspool.net",
    fields: ["api_key"],
    balance: async (config, fetchImpl = fetch) => {
      const url = `https://api.smspool.net/request/balance?key=${encodeURIComponent(config.api_key)}`;
      const res = await fetchImpl(url, { signal: AbortSignal.timeout(15_000) });
      if (!res.ok) return { ok: false, error: `HTTP ${res.status}` };
      const data = await res.json().catch(() => ({}));
      return { ok: true, balance: Number(data.balance ?? 0), currency: "USD", raw: data };
    },
  },
  manual: {
    label: "手工（自己提供号码和验证码）",
    fields: ["phone"],
    balance: async () => ({ ok: true, balance: null, currency: "", note: "手工模式没有余额" }),
  },
};

/**
 * 把配置文件规整成有序的通道列表。
 *
 * 两种写法都认：
 *   旧：{ provider, api_key, base, country }          → 单通道
 *   新：{ providers: [{provider, api_key, ...}, ...] } → 主力 + 备用（顺序即优先级）
 *
 * 混着写也行：providers 在前，顶层单条当兜底。
 */
export function normalizeSmsChain(file) {
  const rows = [];
  if (Array.isArray(file?.providers)) {
    for (const row of file.providers) {
      if (row && typeof row === "object" && String(row.provider ?? "").trim()) rows.push({ ...row });
    }
  }
  const single = String(file?.provider ?? "").trim();
  if (single && !rows.some((row) => String(row.provider).trim() === single)) {
    rows.push({
      provider: single,
      api_key: file?.api_key,
      base: file?.base,
      country: file?.country,
      operator: file?.operator,
      phone: file?.phone,
    });
  }
  return rows;
}

function sanitizeChainRow(row, index) {
  const provider = String(row.provider ?? "").trim();
  const known = Boolean(SMS_PROVIDERS[provider]);
  return {
    index,
    provider,
    label: SMS_PROVIDERS[provider]?.label ?? provider,
    known,
    hasKey: Boolean(row.api_key),
    keyPreview: row.api_key ? `${String(row.api_key).slice(0, 4)}***` : null,
    base: row.base ?? null,
    country: row.country ?? null,
    phone: row.phone ? `${String(row.phone).slice(0, 3)}****${String(row.phone).slice(-3)}` : null,
    // manual 只认 phone，别的只认 api_key
    ready: provider === "manual" ? Boolean(row.phone) : Boolean(row.api_key),
  };
}

/** 读 data/smshub.json。 */
export function readSmsConfig(repoRoot) {
  const path = join(repoRoot, "data", "smshub.json");
  let file = null;
  if (existsSync(path)) {
    try {
      file = JSON.parse(readFileSync(path, "utf8"));
    } catch {
      file = null;
    }
  }
  const chain = normalizeSmsChain(file);
  const rows = chain.map(sanitizeChainRow);
  const usable = rows.filter((row) => row.ready && row.known);
  const primary = rows[0] ?? null;
  return {
    path,
    present: existsSync(path),
    provider: primary?.provider ?? null,
    known: primary?.known ?? false,
    // 只要链里有一条能用，就算配好了
    configured: usable.length > 0,
    providers: rows,
    chainLength: rows.length,
    usableCount: usable.length,
    detail: {
      hasKey: primary?.hasKey ?? false,
      keyPreview: primary?.keyPreview ?? null,
      base: primary?.base ?? null,
      country: primary?.country ?? null,
      phone: primary?.phone ?? null,
    },
  };
}

/**
 * 写通道链（面板用）。
 *
 * 只接受已知 provider；未知的留着但标记 —— 让人能先填后改，不至于整份配置被拒。
 */
export function writeSmsChain(repoRoot, rows) {
  const path = join(repoRoot, "data", "smshub.json");
  const clean = [];
  for (const row of Array.isArray(rows) ? rows : []) {
    const provider = String(row?.provider ?? "").trim();
    if (!provider) continue;
    const entry = { provider };
    if (row.api_key) entry.api_key = String(row.api_key);
    if (row.base) entry.base = String(row.base);
    if (row.country) entry.country = String(row.country);
    if (row.operator) entry.operator = String(row.operator);
    if (row.phone) entry.phone = String(row.phone);
    clean.push(entry);
  }
  const next = { providers: clean };
  mkdirSync(dirname(path), { recursive: true });
  const tmp = `${path}.${process.pid}.tmp`;
  writeFileSync(tmp, JSON.stringify(next, null, 2), { mode: 0o600 });
  renameSync(tmp, path);
  return { providers: clean };
}

/**
 * 把 smshub 配置翻译成各注册机认的环境变量。
 *
 * apple-reg / poe-reg / aws-reg 都读 `--sms-provider` + 对应 key 的环境变量，
 * 这里统一成 APPLE_SMS_* / POE_SMS_* / AWS_SMS_* 三套（都指向同一份配置）。
 */
export function applySmsEnv(config, base = process.env, repoRoot = process.cwd()) {
  if (!config?.configured) return { ...base };
  const env = { ...base };
  // 具体 key 只在内部使用，不进日志、不进 API 响应
  let raw = {};
  try {
    raw = JSON.parse(readFileSync(join(repoRoot, "data", "smshub.json"), "utf8"));
  } catch {
    raw = {};
  }
  // 链：按顺序，第一家用完再用第二家。注册机读 *_SMS_CHAIN（JSON 数组）。
  const chain = normalizeSmsChain(raw)
    .filter((row) => (String(row.provider) === "manual" ? row.phone : row.api_key))
    .map((row) => ({
      provider: String(row.provider).trim(),
      ...(row.api_key ? { api_key: row.api_key } : {}),
      ...(row.base ? { base: row.base } : {}),
      ...(row.country ? { country: row.country } : {}),
      ...(row.phone ? { phone: row.phone } : {}),
    }));
  const chainJson = chain.length > 1 ? JSON.stringify(chain) : "";

  for (const line of ["APPLE", "POE", "AWS", "AMD"]) {
    if (chainJson) env[`${line}_SMS_CHAIN`] = chainJson;
    env[`${line}_SMS_PROVIDER`] = config.provider;
    if (raw.api_key) {
      env[`${line}_SMS_API_KEY`] = raw.api_key;
      env[`${line}_SMS_KEY`] = raw.api_key;
    }
    if (raw.base) env[`${line}_SMS_BASE`] = raw.base;
    if (raw.country) env[`${line}_SMS_COUNTRY`] = raw.country;
    if (raw.operator) env[`${line}_SMS_OPERATOR`] = raw.operator;
    if (raw.phone) env[`${line}_SMS_PHONE`] = raw.phone;
  }
  return env;
}

/** 余额查询。 */
export async function smsBalance(repoRoot, fetchImpl = fetch) {
  const path = join(repoRoot, "data", "smshub.json");
  if (!existsSync(path)) return { ok: false, error: "还没配置 data/smshub.json" };
  let file;
  try {
    file = JSON.parse(readFileSync(path, "utf8"));
  } catch (error) {
    return { ok: false, error: `配置读不了：${error.message}` };
  }
  const provider = SMS_PROVIDERS[file.provider];
  if (!provider) return { ok: false, error: `未知 provider：${file.provider}` };
  if (provider.fields.includes("api_key") && !file.api_key) return { ok: false, error: "缺 api_key" };
  try {
    return { provider: file.provider, ...(await provider.balance(file, fetchImpl)) };
  } catch (error) {
    return { ok: false, provider: file.provider, error: error.message };
  }
}
