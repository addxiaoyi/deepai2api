// 自动恢复：隔离/下线的号要能自己回来，不能等人手动放行。
//
// 为什么需要：上一轮加了降级阶梯，`quarantined` / `retired` 的号会被剔出候选。
// 但如果只是「上游抽风 10 分钟」，那些号本身是好的 —— 没人捞就永远躺在那儿。
//
// 设计：
//   · **退避重试**：隔离后 5 分钟探一次，失败就翻倍，最长 24 小时一次
//   · **一次探活成功就完全恢复**（strikes 归零）—— 号能正常返回就是活着
//   · **单飞**：同一个号同一时刻只允许一个探活，避免把「恢复」变成「压测」
//   · **retired 单独一档**：退避更长，且默认需要更多次成功证据
//
// 只做决策，不做执行 —— 执行在 recovery-runner，便于纯函数测试。

import { HEALTH_STATE } from "./health.mjs";

/** 隔离后的首次等待（毫秒）。 */
export const BASE_BACKOFF_MS = 5 * 60_000;
/** 退避上限。 */
export const MAX_BACKOFF_MS = 24 * 3_600_000;

/** retired 的退避从更晚开始 —— 它被判「失效」，捞回来要更谨慎。 */
export const RETIRED_BASE_MS = 60 * 60_000;

export const DEFAULT_RECOVERY = {
  enabled: true,
  // 隔离后多久开始第一次探活
  baseBackoffMs: BASE_BACKOFF_MS,
  maxBackoffMs: MAX_BACKOFF_MS,
  // 每轮最多探几个（探活要花钱/花时间）
  maxPerRound: 2,
  // retired 的号要不要自动捞
  reviveRetired: false,
  // 连续多少次探活成功才算真的恢复（retired 用）
  retiredSuccesses: 2,
};

export function normalizeRecovery(policy) {
  const value = policy ?? {};
  const num = (input, fallback, min = 0) => {
    const parsed = Number(input);
    return Number.isFinite(parsed) && parsed >= min ? parsed : fallback;
  };
  return {
    enabled: value.enabled !== false,
    baseBackoffMs: num(value.baseBackoffMs, DEFAULT_RECOVERY.baseBackoffMs, 1000),
    maxBackoffMs: num(value.maxBackoffMs, DEFAULT_RECOVERY.maxBackoffMs, 1000),
    maxPerRound: Math.max(1, Math.floor(num(value.maxPerRound, DEFAULT_RECOVERY.maxPerRound, 1))),
    reviveRetired: value.reviveRetired === true,
    retiredSuccesses: Math.max(1, Math.floor(num(value.retiredSuccesses, DEFAULT_RECOVERY.retiredSuccesses, 1))),
  };
}

/**
 * 指数退避：第 n 次尝试等多久。
 *
 * n=1 → base，n=2 → 2×base，n=3 → 4×base …，封顶 maxBackoffMs。
 */
export function backoffFor(attempts, { baseBackoffMs = BASE_BACKOFF_MS, maxBackoffMs = MAX_BACKOFF_MS } = {}) {
  const n = Math.max(1, Math.floor(Number(attempts) || 1));
  const raw = baseBackoffMs * 2 ** (n - 1);
  return Math.min(maxBackoffMs, raw);
}

/**
 * 判断一个号现在该不该探活。
 *
 * @returns {{ due: boolean, reason: string, waitMs?: number }}
 */
export function evaluateRecovery(account, { policy, state, now = Date.now() } = {}) {
  const effective = normalizeRecovery(policy);
  if (!effective.enabled) return { due: false, reason: "disabled" };

  const record = state?.accounts?.[account.id] ?? {};
  const currentState = account.state ?? (account.healthy === false ? HEALTH_STATE.QUARANTINED : HEALTH_STATE.HEALTHY);

  // 只捞隔离和下线的
  if (currentState === HEALTH_STATE.HEALTHY || currentState === HEALTH_STATE.DEGRADED) {
    return { due: false, reason: "in-service" };
  }
  if (currentState === HEALTH_STATE.RETIRED && !effective.reviveRetired) {
    return { due: false, reason: "retired-manual" };
  }
  if (record.probeInFlight) return { due: false, reason: "probing" };

  const attempts = Number(record.recoverAttempts ?? 0) || 0;
  const base = currentState === HEALTH_STATE.RETIRED ? Math.max(RETIRED_BASE_MS, effective.baseBackoffMs) : effective.baseBackoffMs;
  const wait = backoffFor(attempts + 1, { baseBackoffMs: base, maxBackoffMs: effective.maxBackoffMs });

  const lastAt = record.lastRecoverAt ? Date.parse(record.lastRecoverAt) : 0;
  // 从「进入隔离的时刻」算起，没有就退回最后一次失败
  const anchor = lastAt || Number(account.cooldownUntil ?? 0) || 0;
  if (anchor && now - anchor < wait) {
    return { due: false, reason: "backoff", waitMs: wait - (now - anchor) };
  }

  return { due: true, reason: attempts ? "retry" : "first", attempts };
}

/** 排一轮要探活的号。隔离的优先于下线的。 */
export function planRecovery({ accounts = [], policy = DEFAULT_RECOVERY, state = {}, now = Date.now() } = {}) {
  const effective = normalizeRecovery(policy);
  const rows = [];

  for (const account of accounts) {
    const verdict = evaluateRecovery(account, { policy: effective, state, now });
    if (!verdict.due) continue;
    const currentState = account.state ?? (account.healthy === false ? HEALTH_STATE.QUARANTINED : HEALTH_STATE.HEALTHY);
    rows.push({
      accountId: account.id,
      label: account.label ?? account.id,
      line: account.line ?? "",
      state: currentState,
      attempts: verdict.attempts ?? 0,
      reason: verdict.reason,
    });
  }

  // quarantined 先捞（它只是「暂时摘掉」），retired 后捞
  rows.sort((a, b) => {
    const rank = (row) => (row.state === HEALTH_STATE.QUARANTINED ? 0 : 1);
    if (rank(a) !== rank(b)) return rank(a) - rank(b);
    return b.attempts - a.attempts;
  });

  return { plan: rows.slice(0, effective.maxPerRound), total: rows.length, policy: effective };
}

/** 记一次探活结果。成功就把 strikes 清零、状态复位。 */
export function applyRecoverResult(
  state,
  { accountId, ok, at = new Date().toISOString(), error = "", retiredSuccesses = 2, wasState = "" } = {},
) {
  const next = { accounts: { ...(state?.accounts ?? {}) } };
  const record = { ...(next.accounts[accountId] ?? {}) };
  record.lastRecoverAt = at;
  record.probeInFlight = false;

  if (ok) {
    record.recoverAttempts = 0;
    record.recoverOkStreak = (record.recoverOkStreak ?? 0) + 1;
    record.lastRecoverError = "";
    // retired 需要连续多次成功证据才真的放回池里
    const need = wasState === HEALTH_STATE.RETIRED ? Math.max(1, retiredSuccesses) : 1;
    record.recovered = record.recoverOkStreak >= need;
  } else {
    record.recoverAttempts = (record.recoverAttempts ?? 0) + 1;
    record.recoverOkStreak = 0;
    record.lastRecoverError = String(error).slice(0, 300);
    record.recovered = false;
  }

  next.accounts[accountId] = record;
  return next;
}

/** 面板汇总。 */
export function summarizeRecovery({ accounts = [], policy = DEFAULT_RECOVERY, state = {}, now = Date.now() } = {}) {
  const effective = normalizeRecovery(policy);
  const rows = accounts.map((account) => {
    const record = state?.accounts?.[account.id] ?? {};
    const currentState = account.state ?? (account.healthy === false ? HEALTH_STATE.QUARANTINED : HEALTH_STATE.HEALTHY);
    const verdict = evaluateRecovery(account, { policy: effective, state, now });
    return {
      accountId: account.id,
      label: account.label ?? account.id,
      line: account.line ?? "",
      state: currentState,
      due: verdict.due,
      reason: verdict.reason,
      waitMs: verdict.waitMs ?? 0,
      recoverAttempts: record.recoverAttempts ?? 0,
      lastRecoverAt: record.lastRecoverAt ?? null,
      lastRecoverError: record.lastRecoverError ?? "",
    };
  });

  const out = rows.filter((row) => row.state === HEALTH_STATE.QUARANTINED || row.state === HEALTH_STATE.RETIRED);
  return {
    policy: effective,
    total: accounts.length,
    outOfService: out.length,
    // 观察期是「已捞回、还没转正」，单独统计
    inProbation: rows.filter((row) => row.state === "probation").length,
    due: rows.filter((row) => row.due).length,
    accounts: rows.sort((a, b) => Number(b.due) - Number(a.due)),
  };
}
