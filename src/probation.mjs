// 恢复后观察期（probation）：捞回来的号先跑一阵「试用期」，通过才全量放行。
//
// 为什么需要：
//   一个号被判隔离，说明它连续失败了。探活能通只代表「此刻能通」，
//   不代表它稳定。直接放回全量调度，很可能用两次又挂 —— 来回抖动，
//   对调用方的伤害比一直隔离还大。
//
// 做法：恢复后进 probation，给一个**请求预算**和**失败上限**：
//   · 成功够 N 次 → 转正（healthy）
//   · 失败够 M 次 → 打回隔离（不用重新攒满 strikes）
//   · 预算用完还没达标 → 也打回（说明它只是勉强能通）
//
// 为什么用「请求预算」而不是「按比例放流量」：
//   按比例要随机数，测试不好写、行为也不好解释。
//   预算天然有终点：跑满 N 次一定出结果，不会永远吊着。

import { HEALTH_STATE } from "./health.mjs";

export const PROBATION_STATE = "probation";

export const DEFAULT_PROBATION = {
  enabled: true,
  // 试用期内最多跑多少次
  budget: 6,
  // 成功几次算转正
  minSuccesses: 4,
  // 失败几次打回隔离
  maxFailures: 2,
  // 最长观察期（超时未达标也打回）
  maxAgeMs: 2 * 3_600_000,
  // 观察期靠「定时探活」推进，而不是等用户流量
  probeIntervalMs: 5 * 60_000,
};

export function normalizeProbation(policy) {
  const value = policy ?? {};
  const num = (input, fallback, min = 0) => {
    const parsed = Number(input);
    return Number.isFinite(parsed) && parsed >= min ? parsed : fallback;
  };
  const budget = Math.max(1, Math.floor(num(value.budget, DEFAULT_PROBATION.budget, 1)));
  return {
    enabled: value.enabled !== false,
    budget,
    // 成功门槛不能超过预算，否则永远转不了正
    minSuccesses: Math.min(budget, Math.max(1, Math.floor(num(value.minSuccesses, DEFAULT_PROBATION.minSuccesses, 1)))),
    maxFailures: Math.max(1, Math.floor(num(value.maxFailures, DEFAULT_PROBATION.maxFailures, 1))),
    maxAgeMs: num(value.maxAgeMs, DEFAULT_PROBATION.maxAgeMs, 1000),
    probeIntervalMs: num(value.probeIntervalMs, DEFAULT_PROBATION.probeIntervalMs, 1000),
  };
}

/** 把一个刚恢复的号放进试用期。 */
export function startProbation(account, { now = Date.now(), policy } = {}) {
  const effective = normalizeProbation(policy);
  return {
    state: PROBATION_STATE,
    healthy: true, // 试用期是「能用」，只是限额
    strikes: 0,
    probationStartedAt: new Date(now).toISOString(),
    probationSuccesses: 0,
    probationFailures: 0,
    probationBudget: effective.budget,
  };
}

/**
 * 这个试用期的号现在还能不能接活。
 *
 * @returns {{ allow: boolean, reason: string, used: number, budget: number }}
 */
export function evaluateProbation(account, { now = Date.now(), policy } = {}) {
  const effective = normalizeProbation(policy);
  if (account.state !== PROBATION_STATE) return { allow: true, reason: "not-probation", used: 0, budget: 0 };

  const successes = Number(account.probationSuccesses ?? 0) || 0;
  const failures = Number(account.probationFailures ?? 0) || 0;
  const budget = Number(account.probationBudget ?? effective.budget) || effective.budget;
  const used = successes + failures;

  if (failures >= effective.maxFailures) return { allow: false, reason: "too-many-failures", used, budget };
  if (used >= budget) return { allow: false, reason: "budget-spent", used, budget };

  const started = Date.parse(account.probationStartedAt ?? "") || 0;
  if (started && now - started > effective.maxAgeMs) return { allow: false, reason: "expired", used, budget };

  return { allow: true, reason: "probation", used, budget };
}

/**
 * 记一次试用期结果，返回要写回的字段。
 *
 * 可能的结果：
 *   continue  继续试用
 *   pass      转正 → healthy
 *   fail      打回 → quarantined
 */
export function applyProbationResult(account, { ok, error = "", now = Date.now(), policy } = {}) {
  const effective = normalizeProbation(policy);
  const successes = Number(account.probationSuccesses ?? 0) || 0;
  const failures = Number(account.probationFailures ?? 0) || 0;
  const budget = Number(account.probationBudget ?? effective.budget) || effective.budget;

  if (ok) {
    const nextSuccesses = successes + 1;
    if (nextSuccesses >= effective.minSuccesses) {
      return {
        outcome: "pass",
        fields: {
          state: HEALTH_STATE.HEALTHY,
          healthy: true,
          strikes: 0,
          probationStartedAt: null,
          probationSuccesses: 0,
          probationFailures: 0,
          probationBudget: null,
          lastError: null,
        },
      };
    }
    return {
      outcome: "continue",
      fields: {
        probationSuccesses: nextSuccesses,
        probationFailures: failures,
        lastError: null,
      },
    };
  }

  const nextFailures = failures + 1;
  if (nextFailures >= effective.maxFailures) {
    return {
      outcome: "fail",
      fields: {
        state: HEALTH_STATE.QUARANTINED,
        healthy: false,
        probationSuccesses: successes,
        probationFailures: nextFailures,
        lastError: String(error ?? "").slice(0, 200),
      },
    };
  }

  // 预算用完还没达标，同样打回
  if (successes + nextFailures >= budget) {
    return {
      outcome: "fail",
      fields: {
        state: HEALTH_STATE.QUARANTINED,
        healthy: false,
        probationSuccesses: successes,
        probationFailures: nextFailures,
        lastError: String(error ?? "").slice(0, 200),
      },
    };
  }

  return {
    outcome: "continue",
    fields: {
      probationSuccesses: successes,
      probationFailures: nextFailures,
      lastError: String(error ?? "").slice(0, 200),
    },
  };
}

/** 试用期进度，给面板用。 */
export function probationProgress(account) {
  if (account?.state !== PROBATION_STATE) return null;
  const successes = Number(account.probationSuccesses ?? 0) || 0;
  const failures = Number(account.probationFailures ?? 0) || 0;
  const budget = Number(account.probationBudget ?? DEFAULT_PROBATION.budget) || DEFAULT_PROBATION.budget;
  return {
    successes,
    failures,
    budget,
    used: successes + failures,
    remaining: Math.max(0, budget - successes - failures),
    startedAt: account.probationStartedAt ?? null,
  };
}

/** 一句话说明。 */
export function explainProbation(account) {
  const progress = probationProgress(account);
  if (!progress) return "";
  return `观察期 ${progress.successes}/${progress.budget} 成功、${progress.failures} 失败`;
}


/**
 * 排一批「该探活的观察期号」。
 *
 * 为什么要主动探，而不是等用户流量：
 *   观察期在调度里排在 healthy 后面 —— 只要池里有健康的号，它永远轮不到。
 *   那样预算永远耗不完，最后只能等 maxAge 超时打回，观察期就成了摆设。
 *
 *   主动探活解决这个问题：不看用户流量，按 probeIntervalMs 推进，
 *   成功够次数就转正，然后才真正参与调度。
 */
export function planProbationProbes({ accounts = [], policy, state = {}, now = Date.now() } = {}) {
  const effective = normalizeProbation(policy);
  if (!effective.enabled) return { plan: [], total: 0, policy: effective };

  const rows = [];
  for (const account of accounts) {
    if (account.state !== PROBATION_STATE) continue;
    const verdict = evaluateProbation(account, { now, policy: effective });
    if (!verdict.allow) continue;

    const record = state?.accounts?.[account.id] ?? {};
    const lastAt = record.lastProbationProbeAt ? Date.parse(record.lastProbationProbeAt) : 0;
    const started = Date.parse(account.probationStartedAt ?? "") || 0;
    const anchor = lastAt || started;
    if (anchor && now - anchor < effective.probeIntervalMs) continue;

    rows.push({
      accountId: account.id,
      label: account.label ?? account.id,
      line: account.line ?? "",
      successes: Number(account.probationSuccesses ?? 0) || 0,
      failures: Number(account.probationFailures ?? 0) || 0,
      budget: Number(account.probationBudget ?? effective.budget) || effective.budget,
    });
  }

  return { plan: rows.slice(0, effective.budget), total: rows.length, policy: effective };
}

/** 记一次观察期探活。 */
export function applyProbationProbe(state, { accountId, at = new Date().toISOString() } = {}) {
  const next = { accounts: { ...(state?.accounts ?? {}) } };
  const record = { ...(next.accounts[accountId] ?? {}) };
  record.lastProbationProbeAt = at;
  next.accounts[accountId] = record;
  return next;
}
