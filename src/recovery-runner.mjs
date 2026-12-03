// 自动恢复的执行层：探活隔离/下线的号，成功就放回池里。
//
// 和养号一样，只做「探」和「记账」，具体怎么探由调用方注入 —— 便于测试。

import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";

import { HEALTH_STATE } from "./health.mjs";
import { applyRecoverResult, normalizeRecovery, planRecovery } from "./recovery.mjs";
import { applyProbationProbe, applyProbationResult, normalizeProbation, planProbationProbes, startProbation } from "./probation.mjs";

export function recoveryStatePath(repoRoot) {
  return join(repoRoot, "data", "recovery-state.json");
}

export function readRecoveryState(repoRoot) {
  const path = recoveryStatePath(repoRoot);
  if (!existsSync(path)) return { accounts: {} };
  try {
    const parsed = JSON.parse(readFileSync(path, "utf8"));
    return { accounts: parsed?.accounts ?? {} };
  } catch {
    return { accounts: {} };
  }
}

export function writeRecoveryState(repoRoot, state) {
  const path = recoveryStatePath(repoRoot);
  mkdirSync(dirname(path), { recursive: true });
  const tmp = `${path}.${process.pid}.tmp`;
  writeFileSync(tmp, JSON.stringify(state, null, 2), { mode: 0o600 });
  renameSync(tmp, path);
  return state;
}

/**
 * 跑一轮恢复。
 *
 * @param {object} options
 * @param {(account: object) => Promise<{ok:boolean, error?:string, detail?:any}>} options.probe
 * @param {(accountId: string) => void} [options.onRecovered] 恢复成功后的回调（把号放回池里）
 */
export async function runRecoveryRound({
  repoRoot,
  accounts = [],
  policy = {},
  probe,
  onRecovered = null,
  dryRun = false,
  now = Date.now(),
} = {}) {
  const state = readRecoveryState(repoRoot);
  const effective = normalizeRecovery(policy);
  const planned = planRecovery({ accounts, policy: effective, state, now });

  const results = [];
  let nextState = state;

  for (const row of planned.plan) {
    const account = accounts.find((item) => item.id === row.accountId);
    if (!account) continue;

    if (dryRun) {
      results.push({ ...row, ok: null, dry: true });
      continue;
    }

    let outcome;
    try {
      outcome = await probe(account);
    } catch (error) {
      outcome = { ok: false, error: error?.message ?? String(error) };
    }

    const ok = outcome?.ok === true;
    results.push({ ...row, ok, detail: outcome?.detail ?? null, error: outcome?.error ?? null });

    nextState = applyRecoverResult(nextState, {
      accountId: account.id,
      ok,
      at: new Date(now).toISOString(),
      error: outcome?.error ?? "",
      retiredSuccesses: effective.retiredSuccesses,
      wasState: row.state,
    });

    if (ok && nextState.accounts[account.id]?.recovered && onRecovered) {
      try {
        onRecovered(account.id, account);
      } catch {
        // 放回池失败不该让整轮挂掉
      }
    }
  }

  if (!dryRun && results.length) writeRecoveryState(repoRoot, nextState);

  return {
    planned: planned.total,
    probed: results.filter((row) => row.ok !== null).length,
    recovered: results.filter((row) => row.ok === true).length,
    stillOut: results.filter((row) => row.ok === false).length,
    results,
    state: nextState,
  };
}

/**
 * 恢复成功后要写回账号的健康字段。
 *
 * 默认进**观察期**而不是直接 healthy —— 探活只能证明「此刻能通」，
 * 不能证明它稳定。观察期跑够成功次数才真正转正。
 */
export function recoveredFields({ probation, now = Date.now() } = {}) {
  const base = {
    strikes: 0,
    healthy: true,
    cooldownUntil: 0,
    lastError: null,
    lastFailureKind: null,
    retiredAt: null,
    status: "active",
  };

  const policy = normalizeProbation(probation);
  if (!policy.enabled) return { ...base, state: HEALTH_STATE.HEALTHY };

  return { ...base, ...startProbation({}, { now, policy }) };
}


/**
 * 跑一轮观察期探活。
 *
 * 观察期在调度里排在 healthy 后面，靠用户流量永远轮不到 ——
 * 所以这里主动探，达标才让它转正去接真实流量。
 */
export async function runProbationRound({ repoRoot, accounts = [], policy = {}, probe, onPassed = null, onAdvanced = null, dryRun = false, now = Date.now() } = {}) {
  const state = readRecoveryState(repoRoot);
  const planned = planProbationProbes({ accounts, policy, state, now });

  const results = [];
  let nextState = state;

  for (const row of planned.plan) {
    const account = accounts.find((item) => item.id === row.accountId);
    if (!account) continue;

    if (dryRun) {
      results.push({ ...row, ok: null, dry: true });
      continue;
    }

    let outcome;
    try {
      outcome = await probe(account);
    } catch (error) {
      outcome = { ok: false, error: error?.message ?? String(error) };
    }
    const ok = outcome?.ok === true;
    const step = applyProbationResult(account, { ok, error: outcome?.error ?? "", now, policy });
    results.push({ ...row, ok, outcome: step.outcome, error: outcome?.error ?? null });

    nextState = applyProbationProbe(nextState, { accountId: account.id, at: new Date(now).toISOString() });
    // 记录推进结果到 recovery state，便于下一轮判断
    const record = { ...(nextState.accounts[account.id] ?? {}) };
    record.probationOutcome = step.outcome;
    nextState.accounts[account.id] = record;

    if (onAdvanced) {
      try {
        onAdvanced(account.id, account, step.fields, step.outcome);
      } catch {
        // 写回失败不该让整轮挂掉
      }
    }

    if (step.outcome === "pass" && onPassed) {
      try {
        onPassed(account.id, account);
      } catch {
        // 转正失败不该让整轮挂掉
      }
    }
  }

  if (!dryRun && results.length) writeRecoveryState(repoRoot, nextState);

  return {
    planned: planned.total,
    probed: results.filter((row) => row.ok !== null).length,
    passed: results.filter((row) => row.outcome === "pass").length,
    failed: results.filter((row) => row.outcome === "fail").length,
    results,
  };
}
