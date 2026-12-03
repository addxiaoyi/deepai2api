// 用量小时账本：把逐条 JSONL 日志折成「按小时 × 线路 × 模型」的永久桶。
//
// 为什么不能只靠 usage.jsonl：
//   原始日志会轮转（usage.jsonl.1），一旦滚掉，历史就没了。
//   面板要看「最近 7 天 / 30 天」的趋势，必须有一份不会被轮转带走的聚合。
//
// 为什么按小时而不是按天：
//   小时桶既能算日，也能算「最近 24 小时」这种滑动窗口；按天做不到。
//
// 幂等是硬要求：
//   backfill 可能重复跑（重启、补数据），跑两遍数字必须一样。
//   游标记的是「处理到哪一条」，用 ts + requestId 做复合键，避免同一毫秒多条互相覆盖。

import { closeSync, existsSync, mkdirSync, openSync, readFileSync, renameSync, statSync, unlinkSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { randomUUID } from "node:crypto";

const LOCK_SUFFIX = ".lock";
const LOCK_RETRY_MS = 25;
const LOCK_TIMEOUT_MS = 5_000;

/** 毫秒/秒/字符串 → "YYYY-MM-DDTHH"（UTC）。 */
export function hourKey(ts) {
  let date;
  if (ts instanceof Date) date = ts;
  else if (typeof ts === "number" && Number.isFinite(ts)) date = new Date(ts);
  else if (typeof ts === "string" && ts.trim()) date = new Date(ts);
  else throw new TypeError(`hourKey 收到非法时间：${String(ts)}`);

  if (Number.isNaN(date.getTime())) throw new TypeError(`hourKey 无法解析时间：${String(ts)}`);
  const iso = date.toISOString(); // 2026-12-03T21:04:05.123Z
  return `${iso.slice(0, 13)}`;
}

/** 一条日志 → 一个桶的增量。 */
export function bucketOf(entry) {
  const hour = hourKey(entry?.ts ?? Date.now());
  const line = String(entry?.line ?? "") || "(none)";
  const model = String(entry?.model ?? "") || "(unknown)";
  return {
    hour,
    line,
    model,
    requests: 1,
    promptTokens: Number(entry?.promptTokens ?? 0) || 0,
    completionTokens: Number(entry?.completionTokens ?? 0) || 0,
    costUSD: Number(entry?.costUSD ?? 0) || 0,
  };
}

const round6 = (value) => Number((Number(value) || 0).toFixed(6));

function sleepSync(ms) {
  const shared = new Int32Array(new SharedArrayBuffer(4));
  Atomics.wait(shared, 0, 0, ms);
}

/** 极简跨进程锁：O_EXCL 建文件，内容写 pid/时间。 */
function withLock(file, fn) {
  const lockPath = `${file}${LOCK_SUFFIX}`;
  const deadline = Date.now() + LOCK_TIMEOUT_MS;
  mkdirSync(dirname(file), { recursive: true });

  for (;;) {
    try {
      const fd = openSync(lockPath, "wx");
      try {
        writeFileSync(fd, JSON.stringify({ pid: process.pid, at: Date.now() }));
      } finally {
        closeSync(fd);
      }
      break;
    } catch (error) {
      if (error?.code !== "EEXIST") throw error;
      // 只回收「确实很久没动」的锁：刚建出来还没写内容的活锁不能删，
      // 否则两个进程会同时进临界区（这个坑在 src/lock.mjs 里踩过一次）。
      try {
        const age = Date.now() - statSync(lockPath).mtimeMs;
        if (age > LOCK_TIMEOUT_MS * 2) {
          unlinkSync(lockPath);
          continue;
        }
      } catch {
        continue;
      }
      if (Date.now() >= deadline) throw new Error(`拿不到账本锁：${lockPath}`);
      sleepSync(LOCK_RETRY_MS);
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

export class UsageLedger {
  constructor({ path = "", log = () => {} } = {}) {
    this.path = path || join(process.cwd(), "data", "usage-hourly.json");
    this.log = log;
    this.state = { version: 1, cursor: "", hours: {} };
  }

  load() {
    if (!existsSync(this.path)) return this;
    try {
      const parsed = JSON.parse(readFileSync(this.path, "utf8"));
      const hours = parsed?.hours && typeof parsed.hours === "object" ? parsed.hours : {};
      this.state = { version: 1, cursor: String(parsed?.cursor ?? ""), hours };
    } catch (error) {
      // 坏文件不该让整个网关起不来：备份一份，然后从空账本开始。
      const backup = `${this.path}.corrupt.${Date.now()}`;
      try {
        renameSync(this.path, backup);
      } catch {
        // 备份失败也无所谓，下面会覆盖写
      }
      this.log("warn", `用量账本损坏，已备份到 ${backup}：${error?.message ?? error}`);
      this.state = { version: 1, cursor: "", hours: {} };
    }
    return this;
  }

  save() {
    withLock(this.path, () => {
      const tmp = `${this.path}.${randomUUID()}.tmp`;
      writeFileSync(tmp, JSON.stringify(this.state, null, 2), { mode: 0o600 });
      renameSync(tmp, this.path);
    });
  }

  record(entry) {
    const bucket = bucketOf(entry);
    const hour = (this.state.hours[bucket.hour] ??= {});
    const key = `${bucket.line}|${bucket.model}`;
    const row = (hour[key] ??= { requests: 0, promptTokens: 0, completionTokens: 0, costUSD: 0 });
    row.requests += 1;
    row.promptTokens += bucket.promptTokens;
    row.completionTokens += bucket.completionTokens;
    row.costUSD = round6(row.costUSD + bucket.costUSD);
    return bucket;
  }

  recordMany(entries) {
    let recorded = 0;
    for (const entry of entries ?? []) {
      this.record(entry);
      recorded += 1;
    }
    if (recorded) this.save();
    return { recorded };
  }

  /**
   * 从 usage.jsonl 回填。
   *
   * 游标 = `ts|requestId`，只处理「严格大于游标」的行。
   * 好处是重复跑不会重复计数；代价是乱序写入的日志会漏 —— 但日志本来就是追加写，
   * 时间单调，这个假设成立。
   */
  backfill(jsonlPath, { fromCursor = "" } = {}) {
    if (!existsSync(jsonlPath)) return { processed: 0, skipped: 0, cursor: this.state.cursor };
    const cursor = fromCursor || this.state.cursor || "";
    let processed = 0;
    let skipped = 0;
    let nextCursor = cursor;

    const text = readFileSync(jsonlPath, "utf8");
    for (const line of text.split(/\r?\n/)) {
      if (!line.trim()) continue;
      let row;
      try {
        row = JSON.parse(line);
      } catch {
        skipped += 1;
        continue;
      }
      const stamp = `${row?.ts ?? ""}|${row?.requestId ?? ""}`;
      if (cursor && stamp <= cursor) {
        skipped += 1;
        continue;
      }
      this.record(row);
      processed += 1;
      if (stamp > nextCursor) nextCursor = stamp;
    }

    this.state.cursor = nextCursor;
    if (processed) this.save();
    return { processed, skipped, cursor: nextCursor };
  }

  query({ hours = 24, from = "", to = "", line = "", model = "" } = {}) {
    const keys = Object.keys(this.state.hours).sort();
    const floor = hours > 0 ? hourKey(Date.now() - hours * 3_600_000) : "";
    const rows = [];

    for (const hour of keys) {
      if (floor && hour < floor) continue;
      if (from && hour < from) continue;
      if (to && hour > to) continue;
      for (const [key, value] of Object.entries(this.state.hours[hour] ?? {})) {
        const [rowLine, ...rest] = key.split("|");
        const rowModel = rest.join("|");
        if (line && rowLine !== line) continue;
        if (model && rowModel !== model) continue;
        rows.push({
          hour,
          line: rowLine,
          model: rowModel,
          requests: value.requests ?? 0,
          promptTokens: value.promptTokens ?? 0,
          completionTokens: value.completionTokens ?? 0,
          costUSD: round6(value.costUSD ?? 0),
        });
      }
    }
    return rows;
  }

  rank({ by = "cost", limit = 10, hours = 24 } = {}) {
    const rows = this.query({ hours });
    const field = by === "requests" ? "requests" : by === "tokens" ? "tokens" : "costUSD";

    const fold = (dimension) => {
      const map = new Map();
      for (const row of rows) {
        const name = row[dimension];
        const acc = map.get(name) ?? { key: name, requests: 0, tokens: 0, costUSD: 0 };
        acc.requests += row.requests;
        acc.tokens += row.promptTokens + row.completionTokens;
        acc.costUSD = round6(acc.costUSD + row.costUSD);
        map.set(name, acc);
      }
      return [...map.values()]
        .sort((a, b) => (field === "costUSD" ? b.costUSD - a.costUSD : b[field] - a[field]))
        .slice(0, limit);
    };

    return { models: fold("model"), lines: fold("line") };
  }

  totals({ hours = 24 } = {}) {
    const rows = this.query({ hours });
    return rows.reduce(
      (acc, row) => {
        acc.requests += row.requests;
        acc.promptTokens += row.promptTokens;
        acc.completionTokens += row.completionTokens;
        acc.costUSD = round6(acc.costUSD + row.costUSD);
        return acc;
      },
      { requests: 0, promptTokens: 0, completionTokens: 0, costUSD: 0 },
    );
  }

  exportCsv(rows) {
    const header = "hour,line,model,requests,promptTokens,completionTokens,costUSD";
    const escape = (value) => {
      const text = String(value ?? "");
      return /[",\n\r]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
    };
    const body = (rows ?? []).map((row) =>
      [row.hour, row.line, row.model, row.requests, row.promptTokens, row.completionTokens, row.costUSD].map(escape).join(","),
    );
    // BOM：Excel 打开中文列名不乱码
    return `\uFEFF${[header, ...body].join("\n")}\n`;
  }
}
