// 自动恢复的执行层：探活隔离/下线的号，成功就放回池里。
//
// 和养号一样，只做「探」和「记账」，具体怎么探由调用方注入 —— 便于测试。

import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";

import { HEALTH_STATE } from "./health.mjs";
import { applyRecoverResult, normalizeRecovery, planRecovery } from "./recovery.mjs";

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

/** 恢复成功后要写回账号的健康字段。 */
export function recoveredFields() {
  return {
    state: HEALTH_STATE.HEALTHY,
    strikes: 0,
    healthy: true,
    cooldownUntil: 0,
    lastError: null,
    lastFailureKind: null,
    retiredAt: null,
    status: "active",
  };
}
