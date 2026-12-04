// 代理健康回写：把注册机写下的 proxy-report.jsonl 灌回代理池。
//
// 为什么需要：
//   代理池自己测活只能证明「能连目标站」，证明不了「目标站不封这条 IP」。
//   注册机跑注册时拿到的 403/超时才是真实信号。之前这些信号随进程退出就丢了。
//
// 数据流：
//   注册机（Python，tools/linekit/net.py）→ data/proxy-report.jsonl（追加）
//   → autopilot 每轮调本模块 → pool.recordResult() → 坏代理降级
//
// 幂等：用文件偏移量记「读到哪了」，处理完把文件截断，避免重复应用。

import { closeSync, existsSync, mkdirSync, openSync, readSync, statSync, truncateSync, unlinkSync } from "node:fs";
import { dirname, join } from "node:path";

function sleepSync(ms) {
  const shared = new Int32Array(new SharedArrayBuffer(4));
  Atomics.wait(shared, 0, 0, ms);
}

/** 极简锁：处理报告时不能有两个进程同时截断同一个文件。 */
function withLock(file, fn) {
  const lockPath = `${file}.lock`;
  const deadline = Date.now() + 5_000;
  mkdirSync(dirname(file), { recursive: true });
  for (;;) {
    try {
      const fd = openSync(lockPath, "wx");
      try {
        closeSync(fd);
      } catch {
        // 忽略
      }
      break;
    } catch (error) {
      if (error?.code !== "EEXIST") throw error;
      if (Date.now() >= deadline) throw new Error(`拿不到代理报告锁：${lockPath}`);
      sleepSync(25);
    }
  }
  try {
    return fn();
  } finally {
    try {
      unlinkSync(lockPath);
    } catch {
      // 已经没了
    }
  }
}

export function proxyReportPath(repoRoot) {
  return join(repoRoot, "data", "proxy-report.jsonl");
}

/**
 * 读并应用报告文件，然后清空。
 *
 * @returns {{ processed: number, ok: number, failed: number, truncated: boolean }}
 */
export function ingestProxyReport(repoRoot, pool, { path = "", log = () => {} } = {}) {
  const file = path || proxyReportPath(repoRoot);
  if (!existsSync(file)) return { processed: 0, okCount: 0, failed: 0, ignored: 0, truncated: false };

  let size = 0;
  try {
    size = statSync(file).size;
  } catch {
    return { processed: 0, okCount: 0, failed: 0, ignored: 0, truncated: false };
  }
  if (size === 0) return { processed: 0, okCount: 0, failed: 0, ignored: 0, truncated: false };

  return withLock(file, () => {
    const fd = openSync(file, "r");
    const buffer = Buffer.alloc(size);
    let read = 0;
    try {
      read = readSync(fd, buffer, 0, size, 0);
    } finally {
      closeSync(fd);
    }

    let processed = 0;
    let okCount = 0;
    let failed = 0;
    let ignored = 0;
    const text = buffer.subarray(0, read).toString("utf8");

    // 报告里写的是 URL，池的 recordResult 要的是 id。
    // 建一张 URL / host:port → id 的索引，避免每条都线性扫一遍池。
    const index = new Map();
    // 兼容两种池：
    //   ProxyPool       —— list()  返回代理行，有 id
    //   ProxyscrapePool —— usable() 返回代理行，**没有 id**，只能拿 endpoint 当键
    // 注意别用 records()：那个返回的是「账号」，不是代理行（踩过，
    // 结果索引里全是 undefined，每一行报告都被判成 ignored）。
    const rows =
      typeof pool.list === "function"
        ? pool.list({ limit: 10_000 })
        : typeof pool.usable === "function"
          ? pool.usable()
          : [];
    for (const proxy of rows) {
      const key = proxy.id ?? proxy.endpoint;
      if (!key) continue;
      const scheme = proxy.protocol || proxy.scheme || "http";
      const auth = proxy.username ? `${encodeURIComponent(proxy.username)}:${encodeURIComponent(proxy.password ?? "")}@` : "";
      const url = proxy.endpoint || `${scheme}://${auth}${proxy.host}:${proxy.port}`;
      index.set(url.toLowerCase(), key);
      if (proxy.host && proxy.port) index.set(`${proxy.host}:${proxy.port}`.toLowerCase(), key);
    }

    for (const line of text.split(/\r?\n/)) {
      if (!line.trim()) continue;
      let row;
      try {
        row = JSON.parse(line);
      } catch {
        continue; // 写到一半的行下次再处理（但我们下面会截断，所以只跳过）
      }
      const endpoint = String(row?.proxy ?? "").trim();
      if (!endpoint) continue;
      const proxyId = index.get(endpoint.toLowerCase()) ?? index.get(endpoint.replace(/^\w+:\/\//, "").toLowerCase());
      if (!proxyId) {
        ignored += 1; // 池里没有这条：可能是手工测试用的临时代理，不算错误
        continue;
      }
      processed += 1;
      const apply = (payload) => {
        if (typeof pool.recordResult === "function") pool.recordResult(proxyId, payload);
        else pool.recordProxy?.(proxyId, payload);
      };
      if (row.ok === true) {
        okCount += 1;
        apply({ ok: true, latencyMs: Number(row.ms ?? 0) || 0 });
      } else {
        failed += 1;
        apply({ ok: false, error: String(row.error ?? `HTTP ${row.status ?? 0}`) });
      }
    }

    // 处理完就清空。用 truncate 而不是删文件：保留 inode，注册机那边的追加写不会断。
    let truncated = false;
    try {
      truncateSync(file, 0);
      truncated = true;
    } catch (error) {
      log("warn", `代理报告截断失败：${error?.message ?? error}`);
    }

    if (processed) log("info", `代理报告：处理 ${processed} 条（成功 ${okCount}，失败 ${failed}）`);
    return { processed, okCount, failed, ignored, truncated };
  });
}
