// 用量审计日志：每次成功/失败的请求记一行 JSONL。
//
// 为什么单独一个文件而不是塞进 store.json：
//   · store 是全量重写的，加日志进去会让文件无限膨胀
//   · 审计要能按时间切、能外部 tail、能直接喂给 jq
//   · 丢失几行日志可以接受，丢一个账号不行 —— 两者不该共用同一条写路径
//
// 格式（一行一条，UTF-8）：
//   {"ts":"…","requestId":"…","keyId":"…","keyLabel":"…","line":"…","model":"…",
//    "status":200,"promptTokens":12,"completionTokens":34,"ms":850,"stream":false}

import { appendFileSync, existsSync, mkdirSync, readFileSync, renameSync, statSync } from "node:fs";
import { dirname, join } from "node:path";

export function usageLogPath(repoRoot) {
  return join(repoRoot, "data", "usage.jsonl");
}

/** 一行一条，追加写。失败不该影响请求本身。 */
export function appendUsage(repoRoot, entry) {
  const path = usageLogPath(repoRoot);
  try {
    mkdirSync(dirname(path), { recursive: true });
    appendFileSync(path, `${JSON.stringify(entry)}\n`);
    return true;
  } catch {
    return false;
  }
}

/** 轮转：超过 maxMb 就把当前文件改名成 .1（保留一份历史）。 */
export function rotateUsageLog(repoRoot, { maxMb = 64 } = {}) {
  const path = usageLogPath(repoRoot);
  try {
    if (!existsSync(path)) return { rotated: false };
    const { size } = statSync(path);
    if (size < maxMb * 1024 * 1024) return { rotated: false, size };
    renameSync(path, `${path}.1`);
    return { rotated: true, size };
  } catch (error) {
    return { rotated: false, error: error.message };
  }
}

/** 读最近 N 行（倒序取尾部，避免整文件加载）。 */
export function tailUsage(repoRoot, { limit = 200, file = "" } = {}) {
  const path = file || usageLogPath(repoRoot);
  if (!existsSync(path)) return [];
  try {
    const text = readFileSync(path, "utf8");
    const lines = text.split(/\r?\n/).filter(Boolean);
    return lines
      .slice(-Math.max(1, Math.min(5000, limit)))
      .map((line) => {
        try {
          return JSON.parse(line);
        } catch {
          return null;
        }
      })
      .filter(Boolean);
  } catch {
    return [];
  }
}

/**
 * 聚合：按 key / line / day 汇总。
 *
 * 只读最近 `days` 天 —— 全量扫会把大文件读进内存。
 */
export function summarizeUsage(repoRoot, { days = 7, limit = 200_000 } = {}) {
  const cutoff = Date.now() - Math.max(1, days) * 86_400_000;
  const rows = tailUsage(repoRoot, { limit });

  const byKey = new Map();
  const byLine = new Map();
  const byDay = new Map();
  let requests = 0;
  let failures = 0;
  let promptTokens = 0;
  let completionTokens = 0;

  for (const row of rows) {
    const at = Date.parse(row.ts ?? "");
    if (Number.isFinite(at) && at < cutoff) continue;

    requests += 1;
    const ok = Number(row.status ?? 0) >= 200 && Number(row.status ?? 0) < 400;
    if (!ok) failures += 1;
    promptTokens += Number(row.promptTokens ?? 0);
    completionTokens += Number(row.completionTokens ?? 0);

    const keyName = row.keyLabel || row.keyId || "(admin)";
    const keyRow = byKey.get(keyName) ?? { key: keyName, requests: 0, failures: 0, tokens: 0 };
    keyRow.requests += 1;
    if (!ok) keyRow.failures += 1;
    keyRow.tokens += Number(row.promptTokens ?? 0) + Number(row.completionTokens ?? 0);
    byKey.set(keyName, keyRow);

    const lineName = row.line || "(none)";
    const lineRow = byLine.get(lineName) ?? { line: lineName, requests: 0, failures: 0, tokens: 0 };
    lineRow.requests += 1;
    if (!ok) lineRow.failures += 1;
    lineRow.tokens += Number(row.promptTokens ?? 0) + Number(row.completionTokens ?? 0);
    byLine.set(lineName, lineRow);

    const day = String(row.ts ?? "").slice(0, 10) || "unknown";
    const dayRow = byDay.get(day) ?? { day, requests: 0, failures: 0 };
    dayRow.requests += 1;
    if (!ok) dayRow.failures += 1;
    byDay.set(day, dayRow);
  }

  const sortByRequests = (a, b) => b.requests - a.requests;
  return {
    windowDays: days,
    totals: { requests, failures, promptTokens, completionTokens, tokens: promptTokens + completionTokens },
    byKey: [...byKey.values()].sort(sortByRequests),
    byLine: [...byLine.values()].sort(sortByRequests),
    byDay: [...byDay.values()].sort((a, b) => a.day.localeCompare(b.day)),
  };
}


/** CSV 转义：逗号、引号、换行。 */
function csvCell(value) {
  const text = String(value ?? "");
  return /[",\n\r]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

const CSV_COLUMNS = [
  "ts",
  "requestId",
  "keyLabel",
  "keyId",
  "line",
  "model",
  "method",
  "path",
  "status",
  "ms",
  "stream",
  "promptTokens",
  "completionTokens",
  "costUSD",
];

/** 导出成 CSV（带表头）。 */
export function toCsv(rows) {
  const lines = [CSV_COLUMNS.join(",")];
  for (const row of rows) {
    lines.push(CSV_COLUMNS.map((column) => csvCell(row?.[column])).join(","));
  }
  return `${lines.join("\n")}\n`;
}

/**
 * 账单：按 key 汇总一段时间内的请求数 / token / 金额。
 *
 * 和 summarizeUsage 的区别：这个是给「开账单」用的，字段固定、按金额排序。
 */
export function billUsage(repoRoot, { days = 30, limit = 500_000 } = {}) {
  const cutoff = Date.now() - Math.max(1, days) * 86_400_000;
  const rows = tailUsage(repoRoot, { limit });

  const bills = new Map();
  for (const row of rows) {
    const at = Date.parse(row.ts ?? "");
    if (Number.isFinite(at) && at < cutoff) continue;

    const name = row.keyLabel || row.keyId || "(admin)";
    const bill = bills.get(name) ?? {
      key: name,
      requests: 0,
      failures: 0,
      promptTokens: 0,
      completionTokens: 0,
      costUSD: 0,
      firstAt: row.ts,
      lastAt: row.ts,
    };
    bill.requests += 1;
    const status = Number(row.status ?? 0);
    if (status < 200 || status >= 400) bill.failures += 1;
    bill.promptTokens += Number(row.promptTokens ?? 0) || 0;
    bill.completionTokens += Number(row.completionTokens ?? 0) || 0;
    bill.costUSD += Number(row.costUSD ?? 0) || 0;
    if (row.ts < bill.firstAt) bill.firstAt = row.ts;
    if (row.ts > bill.lastAt) bill.lastAt = row.ts;
    bills.set(name, bill);
  }

  const list = [...bills.values()]
    .map((bill) => ({ ...bill, costUSD: Number(bill.costUSD.toFixed(6)) }))
    .sort((a, b) => b.costUSD - a.costUSD || b.requests - a.requests);

  const totalCost = Number(list.reduce((sum, bill) => sum + bill.costUSD, 0).toFixed(6));
  return { windowDays: days, currency: "USD", totalCost, keys: list };
}

/** 按时间窗口筛出原始行，供 CSV 导出。 */
export function exportRows(repoRoot, { days = 30, key = "", limit = 500_000 } = {}) {
  const cutoff = Date.now() - Math.max(1, days) * 86_400_000;
  return tailUsage(repoRoot, { limit }).filter((row) => {
    const at = Date.parse(row.ts ?? "");
    if (Number.isFinite(at) && at < cutoff) return false;
    if (key && (row.keyLabel || row.keyId || "(admin)") !== key) return false;
    return true;
  });
}
