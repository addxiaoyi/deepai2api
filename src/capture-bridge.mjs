// 浏览器抓包桥：接 CDP，把一次真实会话的请求/脚本落盘，给新线做协议逆向。
//
// 为什么不用 Playwright：
//   我们要的东西 CDP 原生就有（Network.* / Runtime.*）。浏览器抓包这类工具
//   最怕的是「装了一堆依赖，结果在客户机上跑不起来」——browser-capture
//   整个项目零依赖，这个决定是对的，照抄。
//
// 与上游的差别：
//   上游有三档模式（stealth/standard/deep）和反调试对抗（--strip-script-debugger）。
//   我们只保留 standard 一档：**抓包是给协议逆向用的，不是给绕过检测用的**。
//   反调试对抗那一套在本项目没有使用场景，不做。

import { createHash } from "node:crypto";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";

export class CaptureError extends Error {
  constructor(message, code = "CAPTURE_ERROR") {
    super(message);
    this.name = "CaptureError";
    this.code = code;
  }
}

const SENSITIVE_HEADERS = new Set([
  "authorization",
  "cookie",
  "set-cookie",
  "x-api-key",
  "x-auth-token",
  "proxy-authorization",
]);

/** 头对象 → 只保留名字，值打成 ***。抓包文件经常被共享，值不能留。 */
export function redactHeaders(headers = {}) {
  const out = {};
  for (const [key, value] of Object.entries(headers ?? {})) {
    out[key] = SENSITIVE_HEADERS.has(key.toLowerCase()) ? "***" : value;
  }
  return out;
}

export function sha256(text) {
  return createHash("sha256").update(text).digest("hex");
}

/**
 * 一次抓包会话。
 *
 * `connect` 注入：生产环境传一个真的 CDP 连接工厂，测试传假的。
 * 工厂签名 `() => Promise<{ send(method, params), on(event, cb), close() }>`
 */
export class CaptureSession {
  constructor({ outDir = "", cdpUrl = "http://127.0.0.1:9222", log = () => {}, connect = null } = {}) {
    this.outDir = outDir || join(process.cwd(), "data", "captures");
    this.cdpUrl = cdpUrl;
    this.log = log;
    this.connect = connect;
    this.id = "";
    this.dir = "";
    this.connection = null;
    this.requests = [];
    this.scripts = new Map();
    this.startedAt = 0;
    this.stopped = null;
    this.listeners = new Map();
  }

  on(event, handler) {
    const list = this.listeners.get(event) ?? [];
    list.push(handler);
    this.listeners.set(event, list);
    return this;
  }

  emit(event, payload) {
    for (const handler of this.listeners.get(event) ?? []) {
      try {
        handler(payload);
      } catch {
        // 监听器自己的错不该影响抓包
      }
    }
  }

  async start({ url = "", hooks = "network" } = {}) {
    if (this.connection) throw new CaptureError("会话已经启动", "ALREADY_STARTED");
    if (typeof this.connect !== "function") {
      throw new CaptureError("没有可用的 CDP 连接工厂（connect 未注入）", "NO_CONNECT");
    }

    this.startedAt = Date.now();
    this.id = `cap-${this.startedAt.toString(36)}`;
    this.dir = join(this.outDir, this.id);
    mkdirSync(this.dir, { recursive: true });

    this.connection = await this.connect({ cdpUrl: this.cdpUrl, url });

    if (typeof this.connection.on === "function") {
      this.connection.on("request", (row) => {
        const entry = {
          ts: Date.now(),
          method: String(row?.method ?? "GET").toUpperCase(),
          url: String(row?.url ?? ""),
          status: Number(row?.status ?? 0) || 0,
          mimeType: String(row?.mimeType ?? ""),
          requestHeaders: redactHeaders(row?.requestHeaders),
          responseHeaders: redactHeaders(row?.responseHeaders),
          size: Number(row?.size ?? 0) || 0,
        };
        this.requests.push(entry);
        this.emit("request", entry);
      });

      this.connection.on("script", (row) => {
        const source = String(row?.source ?? "");
        if (!source) return;
        const digest = sha256(source);
        if (this.scripts.has(digest)) return; // 同源码只留一份
        this.scripts.set(digest, { url: String(row?.url ?? ""), source, digest });
        this.emit("script", { url: row?.url ?? "", digest });
      });
    }

    if (url && typeof this.connection.send === "function") {
      await this.connection.send("Page.navigate", { url });
    }

    this.log("info", `抓包开始：${this.id}（hooks=${hooks}）`);
    return { sessionId: this.id, outDir: this.dir };
  }

  async stop() {
    if (this.stopped) return this.stopped; // 幂等

    const dir = this.dir || join(this.outDir, this.id || "unknown");
    mkdirSync(dir, { recursive: true });

    const requestsPath = join(dir, "requests.jsonl");
    const body = this.requests.map((row) => JSON.stringify(row)).join("\n");
    writeFileSync(requestsPath, body ? `${body}\n` : "", "utf8");

    const scriptsDir = join(dir, "scripts");
    mkdirSync(scriptsDir, { recursive: true });
    for (const [digest, row] of this.scripts) {
      writeFileSync(join(scriptsDir, `${digest}.js`), row.source, "utf8");
    }

    const harPath = join(dir, "capture.har");
    writeFileSync(harPath, JSON.stringify(buildHar(this.requests), null, 2), "utf8");

    if (this.connection && typeof this.connection.close === "function") {
      try {
        await this.connection.close();
      } catch {
        // 关连接失败不影响产物
      }
    }
    this.connection = null;

    let bytes = 0;
    for (const row of this.scripts.values()) bytes += Buffer.byteLength(row.source);

    this.stopped = {
      requests: this.requests.length,
      scripts: this.scripts.size,
      bytes,
      harPath,
      dir,
      requestsPath,
    };
    this.log("info", `抓包结束：${this.requests.length} 请求 / ${this.scripts.size} 脚本`);
    return this.stopped;
  }
}

/** 极简 HAR 1.2：字段够 Chrome DevTools 打开就行，不求全。 */
export function buildHar(requests = []) {
  return {
    log: {
      version: "1.2",
      creator: { name: "dcg-capture", version: "1.0" },
      entries: requests.map((row) => ({
        startedDateTime: new Date(row.ts || Date.now()).toISOString(),
        time: 0,
        request: {
          method: row.method,
          url: row.url,
          httpVersion: "HTTP/1.1",
          headers: Object.entries(row.requestHeaders ?? {}).map(([name, value]) => ({ name, value: String(value) })),
          queryString: [],
          cookies: [],
          headersSize: -1,
          bodySize: -1,
        },
        response: {
          status: row.status,
          statusText: "",
          httpVersion: "HTTP/1.1",
          headers: Object.entries(row.responseHeaders ?? {}).map(([name, value]) => ({ name, value: String(value) })),
          cookies: [],
          content: { size: row.size ?? 0, mimeType: row.mimeType ?? "" },
          redirectURL: "",
          headersSize: -1,
          bodySize: row.size ?? 0,
        },
        cache: {},
        timings: { send: 0, wait: 0, receive: 0 },
      })),
    },
  };
}

export function summarizeHar(har) {
  const entries = har?.log?.entries ?? [];
  const hosts = new Map();
  const endpoints = new Map();

  for (const entry of entries) {
    let host = "";
    let path = entry.request?.url ?? "";
    try {
      const parsed = new URL(entry.request.url);
      host = parsed.host;
      path = parsed.pathname;
    } catch {
      // 相对 URL 直接跳过
    }
    if (host) hosts.set(host, (hosts.get(host) ?? 0) + 1);

    const key = `${entry.request?.method ?? "GET"} ${path} ${entry.response?.status ?? 0}`;
    endpoints.set(key, (endpoints.get(key) ?? 0) + 1);
  }

  return {
    count: entries.length,
    hosts: [...hosts.entries()].map(([host, count]) => ({ host, count })).sort((a, b) => b.count - a.count),
    endpoints: [...endpoints.entries()]
      .map(([key, count]) => {
        const [method, path, status] = key.split(" ");
        return { method, path, status: Number(status), count };
      })
      .sort((a, b) => b.count - a.count),
  };
}

const STATIC_RE = /\.(?:js|mjs|css|png|jpe?g|gif|svg|ico|woff2?|ttf|eot|map|webp|avif)(?:\?|$)/i;

/** 数字段归一成 :id，方便把「看起来一样」的接口聚在一起。 */
export function normalizePath(path) {
  return String(path ?? "")
    .replace(/\/\d+(?=\/|$)/g, "/:id")
    .replace(/\/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?=\/|$)/gi, "/:id")
    .replace(/\/[0-9a-f]{16,}(?=\/|$)/gi, "/:id");
}

/** 从 HAR entries 里挑出「像 API 的」请求。 */
export function extractApiCandidates(entries = []) {
  const rows = new Map();

  for (const entry of entries) {
    const url = entry?.request?.url ?? "";
    const mime = entry?.response?.content?.mimeType ?? entry?.mimeType ?? "";
    if (STATIC_RE.test(url)) continue;
    if (/^(?:image|font|text\/css)/i.test(mime) && !/json/i.test(mime)) continue;

    let path = "";
    try {
      path = new URL(url).pathname;
    } catch {
      continue;
    }
    if (!path || path === "/") continue;

    const method = String(entry?.request?.method ?? "GET").toUpperCase();
    const key = `${method} ${normalizePath(path)}`;
    const current = rows.get(key) ?? { method, path: normalizePath(path), contentType: mime || "", count: 0, statuses: new Set() };
    current.count += 1;
    if (entry?.response?.status) current.statuses.add(Number(entry.response.status));
    rows.set(key, current);
  }

  return [...rows.values()]
    .map((row) => ({ method: row.method, path: row.path, contentType: row.contentType, count: row.count, statuses: [...row.statuses] }))
    .sort((a, b) => b.count - a.count);
}
