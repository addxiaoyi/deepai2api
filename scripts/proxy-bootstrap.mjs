// 公开代理灌池：抓列表 → TCP 预筛 → HTTP 验证 → 写入代理池。
//
// 为什么要三段：
//   公开列表 90% 以上是死的。直接全塞进池里，注册机会把时间全花在连超时上，
//   而且 recordResult 的失败计数会被这些垃圾代理灌满，真正能用的也被连累。
//   所以：TCP 只花 1 秒就能刷掉一批，HTTP 验证才值得做。
//
// 用法：
//   node scripts/proxy-bootstrap.mjs --file .tmpdata/http.txt --limit 300 --apply
//   node scripts/proxy-bootstrap.mjs --url https://.../http.txt --apply
//
// 默认 dry-run：只打印统计，不写池。

import { readFileSync } from "node:fs";
import { connect } from "node:net";
import { parseArgs } from "node:util";
import { fileURLToPath } from "node:url";

import { ProxyscrapePool } from "../src/proxyscrape-pool.mjs";

const DEFAULT_HEALTH = "http://api.ipify.org/";
const USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) DCG/proxy-bootstrap";

function normalizeLine(line) {
  const text = String(line).trim();
  if (!text || text.startsWith("#")) return "";
  // 支持 host:port / http://host:port / user:pass@host:port
  if (/^[a-z0-9+.-]+:\/\//i.test(text)) return text;
  if (/^\d{1,3}(\.\d{1,3}){3}:\d+$/.test(text)) return `http://${text}`;
  if (/^[\w.-]+:\d+$/.test(text)) return `http://${text}`;
  return "";
}

export function parseList(text) {
  const out = new Set();
  for (const line of String(text).split(/\r?\n/)) {
    const url = normalizeLine(line);
    if (url) out.add(url);
  }
  return [...out];
}

/** TCP 层探活：能连上不代表能转发，但连不上一定不能用。 */
export function tcpProbe(endpoint, timeoutMs = 1500) {
  return new Promise((resolve) => {
    let url;
    try {
      url = new URL(endpoint);
    } catch {
      return resolve(false);
    }
    const host = url.hostname;
    const port = Number(url.port || (url.protocol === "https:" ? 443 : 80));
    const socket = connect({ host, port });
    const done = (ok) => {
      socket.removeAllListeners();
      socket.destroy();
      resolve(ok);
    };
    socket.setTimeout(timeoutMs);
    socket.once("connect", () => done(true));
    socket.once("timeout", () => done(false));
    socket.once("error", () => done(false));
  });
}

/** HTTP 层验证：真的能通过这条代理取回内容才算活。
 *
 * 用裸 socket 走「绝对 URI」请求 —— 这是 HTTP 代理的标准用法，
 * 而且不依赖 Node 的 fetch 是否支持 proxy（原生 fetch 不支持）。
 */
async function httpProbe(endpoint, healthUrl, timeoutMs = 6000) {
  return new Promise((resolve) => {
    let proxy;
    let target;
    try {
      proxy = new URL(endpoint);
      target = new URL(healthUrl);
    } catch {
      return resolve(false);
    }

    const socket = connect({ host: proxy.hostname, port: Number(proxy.port || 80) });
    let buffer = "";
    let settled = false;
    const done = (ok) => {
      if (settled) return;
      settled = true;
      socket.removeAllListeners();
      socket.destroy();
      resolve(ok);
    };

    socket.setTimeout(timeoutMs);
    socket.once("timeout", () => done(false));
    socket.once("error", () => done(false));
    socket.once("connect", () => {
      socket.write(
        `GET ${target.href} HTTP/1.1\r\n` +
          `Host: ${target.host}\r\n` +
          `User-Agent: ${USER_AGENT}\r\n` +
          `Accept: */*\r\n` +
          `Connection: close\r\n\r\n`,
      );
    });
    socket.on("data", (chunk) => {
      buffer += chunk.toString("latin1");
      // 只看状态行，够了就断 —— 不用等 body 下完
      const match = buffer.match(/^HTTP\/\d\.\d\s+(\d{3})/);
      if (match) done(Number(match[1]) < 400);
      if (buffer.length > 4096) done(false);
    });
    socket.once("close", () => done(false));
  });
}

/** 限制并发跑一批任务，避免一次性开几千个 socket。 */
export async function mapLimit(items, limit, worker) {
  const results = new Array(items.length);
  let cursor = 0;
  const runners = Array.from({ length: Math.min(limit, items.length) }, async () => {
    while (true) {
      const index = cursor++;
      if (index >= items.length) return;
      results[index] = await worker(items[index], index);
    }
  });
  await Promise.all(runners);
  return results;
}

async function main() {
  const { values } = parseArgs({
    options: {
      file: { type: "string" },
      url: { type: "string" },
      limit: { type: "string", default: "200" },
      apply: { type: "boolean", default: false },
      "tcp-only": { type: "boolean", default: false },
      health: { type: "string", default: DEFAULT_HEALTH },
      concurrency: { type: "string", default: "60" },
      data: { type: "string", default: "data" },
    },
  });

  let text = "";
  if (values.file) text = readFileSync(values.file, "utf8");
  else if (values.url) {
    const res = await fetch(values.url, { headers: { "User-Agent": USER_AGENT } });
    if (!res.ok) throw new Error(`下载失败 HTTP ${res.status}`);
    text = await res.text();
  } else {
    console.error("需要 --file 或 --url");
    process.exit(2);
  }

  const all = parseList(text);
  const limit = Math.max(1, Number(values.limit) || 200);
  const sample = all.slice(0, limit);
  console.log(`列表 ${all.length} 条，本轮检查 ${sample.length} 条`);

  const concurrency = Math.max(1, Number(values.concurrency) || 60);
  const tcp = await mapLimit(sample, concurrency, (item) => tcpProbe(item));
  const alive = sample.filter((_, i) => tcp[i]);
  console.log(`TCP 探活：${alive.length}/${sample.length}`);

  let usable = alive;
  if (!values["tcp-only"] && alive.length) {
    const http = await mapLimit(alive, Math.min(concurrency, 20), (item) => httpProbe(item, values.health));
    usable = alive.filter((_, i) => http[i]);
    console.log(`HTTP 验证：${usable.length}/${alive.length}`);
  }

  if (!values.apply) {
    console.log("dry-run，未写入。加 --apply 落库。");
    console.log(usable.slice(0, 10).join("\n"));
    return;
  }

  const pool = ProxyscrapePool.at(values.data, { log: () => {} });
  const before = pool.stats().proxies;
  // 用一个合成账号承载这批公开代理：池的结构是「账号持有代理」，
  // 单独给个邮箱能让人一眼看出这批是从公开列表来的，而不是某个真账号的。
  pool.add({
    email: "public-free-list@local",
    proxies: usable,
  });
  const after = pool.stats().proxies;
  console.log(`入池：${before} → ${after}（+${after - before}）`);
}

// Windows 上 import.meta.url 是 file:///D:/...，手拼很容易差一个斜杠，用 fileURLToPath 比
if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  main().catch((error) => {
    console.error(error.message);
    process.exit(1);
  });
}