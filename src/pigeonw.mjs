// Pigeonw（cloudflare.pigeonw.com）配置与探活。
//
// 定位：Cloudflare 系打码的**备用**通道。本地 OhMyCaptcha 过不去时才用它，
// 按成功计费，所以要能看余额、能随时关掉。
//
// 协议是 Turnstile-Solver 那套 GET 接口（不是 YesCaptcha 的 POST /createTask）：
//   GET /turnstile?url=&sitekey=     → {errorId:0, taskId}
//   GET /result?id=                  → {status:"processing"|"ready", solution:{token}}
//   GET /balance
//
// 令牌存 data/captchahub.json 的 providers.pigeonw.key —— 和 Python 侧
// captchahub 共用同一份配置，不用两处各填一遍。

import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { randomUUID } from "node:crypto";
import { dirname, join } from "node:path";

export const PIGEONW_BASE = "https://cloudflare.pigeonw.com";

export function configPath(repoRoot) {
  return join(repoRoot, "data", "captchahub.json");
}

export function readCaptchaHubConfig(repoRoot) {
  const path = configPath(repoRoot);
  try {
    if (!existsSync(path)) return { providers: {} };
    const parsed = JSON.parse(readFileSync(path, "utf8"));
    return { ...parsed, providers: parsed.providers ?? {} };
  } catch {
    return { providers: {} };
  }
}

export function writeCaptchaHubConfig(repoRoot, next) {
  const path = configPath(repoRoot);
  mkdirSync(dirname(path), { recursive: true });
  const tmp = `${path}.${randomUUID()}.tmp`;
  writeFileSync(tmp, JSON.stringify(next, null, 2), { mode: 0o600 });
  renameSync(tmp, path);
  return next;
}

/** 读 pigeonw 配置（key / base / enabled）。 */
export function readPigeonwConfig(repoRoot) {
  const config = readCaptchaHubConfig(repoRoot);
  const row = config.providers?.pigeonw ?? {};
  return {
    key: String(row.key ?? row.token ?? "").trim(),
    base: String(row.base ?? PIGEONW_BASE).replace(/\/+$/, ""),
    enabled: row.enabled !== false,
  };
}

/** 写 pigeonw 配置，其它 provider 原样保留。 */
export function writePigeonwConfig(repoRoot, patch) {
  const config = readCaptchaHubConfig(repoRoot);
  const current = config.providers?.pigeonw ?? {};
  const next = {
    ...config,
    providers: {
      ...config.providers,
      pigeonw: {
        ...current,
        ...patch,
        // 只存这两个字段，别把 UI 传来的杂项写进去
        ...(patch.key !== undefined ? { key: String(patch.key).trim() } : {}),
        ...(patch.base !== undefined ? { base: String(patch.base).replace(/\/+$/, "") } : {}),
      },
    },
  };
  // 清掉可能残留的 token 别名，避免两处不一致
  if (next.providers.pigeonw.token !== undefined && next.providers.pigeonw.key) {
    delete next.providers.pigeonw.token;
  }
  writeCaptchaHubConfig(repoRoot, next);
  return readPigeonwConfig(repoRoot);
}

async function call(base, path, { key, signal } = {}) {
  const response = await fetch(`${base}${path}`, {
    headers: {
      Accept: "application/json",
      // Python 内置 urllib 的默认 UA 会被 Cloudflare 拦；这里给个正常 UA
      "User-Agent": "dcg-gateway/1.0",
      ...(key ? { Authorization: `Bearer ${key}` } : {}),
    },
    signal: signal ?? AbortSignal.timeout(15_000),
  });
  const text = await response.text().catch(() => "");
  let body = {};
  try {
    body = text ? JSON.parse(text) : {};
  } catch {
    body = { raw: text.slice(0, 200) };
  }
  return { status: response.status, body };
}

/** 综合状态：配了没 / 余额 / 连通性。 */
export async function status(repoRoot) {
  const config = readPigeonwConfig(repoRoot);
  const out = {
    configured: Boolean(config.key),
    enabled: config.enabled,
    base: config.base,
    keyPreview: config.key ? `${config.key.slice(0, 6)}…` : "",
    reachable: false,
    balance: null,
    error: null,
  };

  if (!config.key) {
    // 没配也要能看出服务在不在
    try {
      const probe = await call(config.base, "/api/public/settings", {});
      out.reachable = probe.status < 400;
    } catch (error) {
      out.error = error.message;
    }
    return out;
  }

  try {
    const probe = await call(config.base, "/balance", { key: config.key });
    out.reachable = probe.status < 500;
    if (probe.body?.errorId) {
      out.error = `${probe.body.errorCode}: ${probe.body.errorDescription}`;
    } else {
      // 字段名随版本变，原样带回去让面板自己显示
      out.balance = probe.body?.balance ?? probe.body?.quota ?? probe.body?.data ?? probe.body;
    }
  } catch (error) {
    out.error = error.message;
  }
  return out;
}

/** 直接打一次，排障用。 */
export async function solveOnce(repoRoot, { kind = "turnstile", url, sitekey, action, proxy, timeout = 90 } = {}) {
  const config = readPigeonwConfig(repoRoot);
  if (!config.key) throw new Error("还没配 Pigeonw 令牌");

  const path = kind === "cf_clearance" ? "/cf_clearance" : "/turnstile";
  const params = new URLSearchParams({ url: String(url ?? "") });
  if (kind !== "cf_clearance") params.set("sitekey", String(sitekey ?? ""));
  if (action) params.set("action", action);
  if (proxy) params.set("proxy", proxy);
  params.set("timeout", String(Math.min(180, Math.max(10, Number(timeout) || 90))));

  const created = await call(config.base, `${path}?${params.toString()}`, { key: config.key });
  if (created.body?.errorId) {
    return { ok: false, stage: "create", error: `${created.body.errorCode}: ${created.body.errorDescription}` };
  }
  const taskId = created.body?.taskId;
  if (!taskId) return { ok: false, stage: "create", response: created.body };

  const deadline = Date.now() + 200_000;
  while (Date.now() < deadline) {
    await new Promise((resolve) => setTimeout(resolve, 1000));
    const polled = await call(config.base, `/result?id=${encodeURIComponent(taskId)}`, { key: config.key });
    if (polled.body?.errorId) {
      return { ok: false, stage: "result", taskId, error: `${polled.body.errorCode}: ${polled.body.errorDescription}` };
    }
    const state = String(polled.body?.status ?? "").toLowerCase();
    if (state === "processing") continue;
    const solution = polled.body?.solution ?? {};
    const token = solution.token || solution.cf_clearance || solution.cookie || "";
    if (token) return { ok: true, taskId, token, solution, billingUnits: polled.body?.billing_units };
    if (state) return { ok: false, stage: "result", taskId, response: polled.body };
  }
  return { ok: false, stage: "timeout", taskId };
}
