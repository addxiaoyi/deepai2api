// 代理池 → 注册机的桥。
//
// 现状：注册机（tools/*-reg 的 cli.py）吃的是 `--proxy` 参数，一次可以传多条；
// 而代理池 `src/proxy-pool.mjs` 维护的是带健康度和轮询状态的对象。
// 中间差一层：把池里的可用代理导成「注册机能吃的字符串列表」。
//
// 为什么单独一个文件而不是塞进 proxy-pool.mjs：
//   池是「数据结构 + 健康度」，桥是「输出格式 + 文件落盘」。混在一起以后想换
//   导出格式（比如给 curl 用的 `-x`）就得改池的核心逻辑。

import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";

import { ProxyPool } from "./proxy-pool.mjs";
import { ProxyscrapePool } from "./proxyscrape-pool.mjs";

export function proxyPoolPath(repoRoot) {
  return join(repoRoot, "data", "proxy-pool.json");
}

export function proxyListPath(repoRoot) {
  return join(repoRoot, "data", "proxies.txt");
}

/** 打开池（不存在就返回空池，不抛）。 */
export function openPool(repoRoot, { log = () => {} } = {}) {
  return new ProxyPool({ path: proxyPoolPath(repoRoot), log }).load();
}

/**
 * 一条代理 → 注册机认的 URL。
 *
 * 注意：这里**要带密码**，因为注册机需要真的连上去。
 * 所以这个函数的返回值只能进命令行参数或 0600 文件，不能进日志/接口响应。
 */
export function toProxyUrl(proxy) {
  if (!proxy || !proxy.host) return "";
  const scheme = proxy.protocol || proxy.scheme || "http";
  const auth = proxy.username
    ? `${encodeURIComponent(proxy.username)}:${encodeURIComponent(proxy.password ?? "")}@`
    : "";
  return `${scheme}://${auth}${proxy.host}:${proxy.port}`;
}

/** 从池里挑 count 条可用代理（轮询，跳过 exclude）。 */
export function pickForRegistrar(repoRoot, { count = 1, exclude = [], log = () => {} } = {}) {
  const pool = openPool(repoRoot, { log });
  const picked = [];
  const skipped = [...exclude];
  for (let i = 0; i < count; i++) {
    const proxy = pool.pick({ exclude: skipped });
    if (!proxy) break;
    picked.push(proxy);
    skipped.push(proxy.id ?? proxy.host);
  }
  return picked.map(toProxyUrl).filter(Boolean);
}

/**
 * 把可用代理写成 `data/proxies.txt`（一行一条），给只认文件的工具用。
 *
 * 文件权限 0600：里面有密码。
 */
export function exportProxyList(repoRoot, { count = 0, path = "", log = () => {} } = {}) {
  const target = path || proxyListPath(repoRoot);
  // 项目里有两个池，历史原因：
  //   data/proxy-pool.json       —— 通用池，测活后 status=healthy
  //   data/proxyscrape-pool.json —— 账号制池，公开列表抓来的代理落在这里
  // 只读前者会让「刚灌进来的几十条」一条都导不出去（踩过）。
  const pool = openPool(repoRoot, { log });
  const rows = pool.list({ healthyOnly: true, limit: 5000 });

  let extra = [];
  try {
    const scrape = ProxyscrapePool.at(join(repoRoot, "data"), { log: () => {} });
    extra = scrape.usable().map((row) => row.endpoint).filter(Boolean);
  } catch {
    extra = [];
  }

  const urls = [...new Set([...rows.map(toProxyUrl).filter(Boolean), ...extra])];
  const picked = count > 0 ? urls.slice(0, count) : urls;
  const text = picked.join("\n");

  mkdirSync(dirname(target), { recursive: true });
  writeFileSync(target, text ? `${text}\n` : "", { mode: 0o600 });
  return { path: target, count: picked.length, bytes: Buffer.byteLength(text) };
}

/**
 * 反查：某个出口 IP 在池里是哪条代理。
 * 排障用 —— 注册失败时经常要问「刚才用的是哪条线」。
 */
export function findByEndpoint(repoRoot, endpoint) {
  if (!endpoint) return null;
  const pool = openPool(repoRoot);
  const needle = String(endpoint).toLowerCase();
  return (
    pool.list({ limit: 5000 }).find((proxy) => {
      const url = toProxyUrl(proxy).toLowerCase();
      return url === needle || url.includes(needle) || `${proxy.host}:${proxy.port}` === needle;
    }) ?? null
  );
}
