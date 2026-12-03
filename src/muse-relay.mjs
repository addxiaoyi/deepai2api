// Muse 反代：OpenAI 兼容聊天 + 生图 + 生视频任务。
//
import { createHash } from "node:crypto";

// 和普通 OpenAI 反代最大的差别：
//   1. 生图/生视频返回的 URL 是**上游签名地址**，直接透传会过期、也会暴露账号。
//      所以要改写成网关自己的 /muse/media/<id>，由网关再取一次。
//   2. 视频是异步任务：提交拿 taskId → 轮询 → 拿 URL。不能当同步接口用。

const DEFAULT_MEDIA_TTL_MS = 30 * 60 * 1000;

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

const SENSITIVE = new Set(["authorization", "cookie", "x-api-key", "host", "content-length"]);

/** 只保留业务头，鉴权/主机相关一律重建。 */
export function pickHeaders(headers = {}) {
  const out = {};
  for (const [key, value] of Object.entries(headers ?? {})) {
    if (SENSITIVE.has(key.toLowerCase())) continue;
    if (key.toLowerCase().startsWith("x-muse-")) continue;
    out[key] = value;
  }
  return out;
}

/**
 * 把上游媒体 URL 改写成本网关的代理地址。
 *
 * 已经是 /muse/media/... 的原样返回（幂等）—— 否则重试会把前缀叠两层。
 */
export function rewriteMediaUrl(url, { base = "", proxyPrefix = "/muse/media/", id = "" } = {}) {
  const text = String(url ?? "").trim();
  if (!text) return text;
  if (text.startsWith(proxyPrefix)) return text;

  let key = id;
  if (!key) {
    // 用 URL 的 sha256 前 16 位当 id：稳定、不泄露原地址
    key = createHash("sha256").update(text).digest("hex").slice(0, 16);
  }
  return `${proxyPrefix}${key}?src=${encodeURIComponent(text)}`;
}

export class MuseRelay {
  constructor({ line = {}, pool = null, log = () => {}, fetchImpl = fetch, upstreamBase = "", mediaTtlMs = DEFAULT_MEDIA_TTL_MS } = {}) {
    this.line = line;
    this.pool = pool;
    this.log = log;
    this.fetchImpl = fetchImpl;
    this.upstreamBase = (upstreamBase || line.apiBase || "").replace(/\/+$/, "");
    this.mediaTtlMs = mediaTtlMs;
    this.cursor = 0;
    // 媒体 id → { url, expiresAt }
    this.media = new Map();
  }

  accounts() {
    if (typeof this.pool?.accounts === "function") return this.pool.accounts();
    return Array.isArray(this.pool?.accounts) ? this.pool.accounts : [];
  }

  status() {
    const rows = this.accounts();
    const counts = { total: rows.length, registered: 0, available: 0, leased: 0, disabled: 0 };
    for (const row of rows) counts[row.status] = (counts[row.status] ?? 0) + 1;
    return { line: this.line.id ?? "muse", pool: counts, media: this.media.size };
  }

  /** 只领 available：registered 还没租工作区，派出去必然 403。 */
  acquire({ exclude = [] } = {}) {
    const rows = this.accounts().filter((row) => row.status === "available" && row.token);
    const skip = new Set(exclude.map(String));
    const usable = rows.filter((row) => !skip.has(String(row.id)));
    if (!usable.length) {
      const error = new Error("号池里没有可用账号（muse）：先注册并租工作区");
      error.status = 503;
      error.code = "no_account";
      throw error;
    }
    const account = usable[this.cursor % usable.length];
    this.cursor += 1;
    return account;
  }

  async forward(req, path, { body = null, headers = {}, exclude = [], signal = null } = {}) {
    const attempts = [];
    const tried = [...exclude];
    let lastError = null;

    for (let i = 0; i < 3; i++) {
      let account;
      try {
        account = this.acquire({ exclude: tried });
      } catch (error) {
        throw lastError ?? error;
      }
      tried.push(account.id);

      const url = `${this.upstreamBase}${path.startsWith("/") ? path : `/${path}`}`;
      const controller = new AbortController();
      if (signal) signal.addEventListener("abort", () => controller.abort(), { once: true });

      try {
        const response = await this.fetchImpl(url, {
          method: req?.method ?? "POST",
          headers: {
            ...pickHeaders(headers),
            "content-type": "application/json",
            authorization: `Bearer ${account.token}`,
            "user-agent":
              "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36",
          },
          body: body == null ? undefined : typeof body === "string" || Buffer.isBuffer(body) ? body : JSON.stringify(body),
          signal: controller.signal,
        });

        if ([401, 403, 429].includes(response.status) || response.status >= 500) {
          lastError = Object.assign(new Error(`上游 ${response.status}`), { status: response.status });
          attempts.push({ account: account.id, status: response.status });
          continue;
        }
        return { response, account, path };
      } catch (error) {
        lastError = error;
        attempts.push({ account: account.id, error: String(error?.message ?? error) });
      }
    }

    const error = new Error(`Muse 全部账号失败（试了 ${attempts.length} 个）`);
    error.status = lastError?.status ?? 503;
    error.code = "all_keys_failed";
    error.attempts = attempts;
    throw error;
  }

  /** 媒体代取地址登记。返回网关路径。 */
  registerMedia(url) {
    const key = createHash("sha256").update(String(url)).digest("hex").slice(0, 16);
    this.media.set(key, { url: String(url), expiresAt: Date.now() + this.mediaTtlMs });
    return `/muse/media/${key}`;
  }

  resolveMedia(key) {
    const row = this.media.get(String(key));
    if (!row) return null;
    if (row.expiresAt < Date.now()) {
      this.media.delete(String(key));
      return null;
    }
    return row.url;
  }
}

/**
 * 轮询异步任务。
 *
 * `sleep` 可注入：测试不用真等。返回最后一次拿到的 payload。
 */
export async function pollTask(fetchImpl, { base = "", token = "", taskId = "", timeoutMs = 180000, intervalMs = 3000, sleep: sleeper = sleep } = {}) {
  if (!taskId) throw new Error("taskId 不能为空");
  const deadline = Date.now() + timeoutMs;
  let last = null;

  while (Date.now() < deadline) {
    const response = await fetchImpl(`${base.replace(/\/+$/, "")}/v1/tasks/${encodeURIComponent(taskId)}`, {
      headers: { authorization: `Bearer ${token}`, accept: "application/json" },
    });
    if (response.status === 404) throw Object.assign(new Error("任务不存在"), { code: "NOT_FOUND" });
    if (response.status >= 500) {
      // 上游抖动：继续等，不要立刻判死
      await sleeper(intervalMs);
      continue;
    }
    last = await response.json();
    const status = String(last?.status ?? "").toLowerCase();
    if (status === "succeeded" || status === "success" || status === "completed") return last;
    if (status === "failed" || status === "error") {
      throw Object.assign(new Error(last?.error ?? "任务失败"), { code: "TASK_FAILED", payload: last });
    }
    await sleeper(intervalMs);
  }

  throw Object.assign(new Error(`任务超时：${taskId}`), { code: "TASK_TIMEOUT", payload: last });
}
