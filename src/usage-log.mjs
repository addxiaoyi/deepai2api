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
