// 养号的执行层：拿到「该养谁」之后，真去上游动一下。
//
// 三种模式：
//   probe  只探活 —— 最便宜。拉一次模型列表或账号信息，能通就说明号没死
//   chat   真发一条 1 token 的消息 —— 让平台看到「有调用」，能刷新活跃度
//   none   不碰上游，只记一笔（给手工养的线用）
//
// 关键约束：**失败不抛**。养号是后台任务，一个号失败不能拖垮整轮；
// 失败信息记到 state 里，连续失败到阈值由 autopilot 告警。

import { readFileSync, writeFileSync, renameSync, mkdirSync, existsSync } from "node:fs";
import { dirname, join } from "node:path";

import { applyWarmResult, normalizePolicy, planWarmup } from "./warmup.mjs";
import { classifyFailure } from "./health.mjs";

export function warmupStatePath(repoRoot) {
  return join(repoRoot, "data", "warmup-state.json");
}

export function readWarmupState(repoRoot) {
  const path = warmupStatePath(repoRoot);
  if (!existsSync(path)) return { accounts: {} };
  try {
    const parsed = JSON.parse(readFileSync(path, "utf8"));
    return { accounts: parsed?.accounts ?? {} };
  } catch {
    return { accounts: {} };
  }
}

export function writeWarmupState(repoRoot, state) {
  const path = warmupStatePath(repoRoot);
  mkdirSync(dirname(path), { recursive: true });
  const tmp = `${path}.${process.pid}.tmp`;
  writeFileSync(tmp, JSON.stringify(state, null, 2), { mode: 0o600 });
  renameSync(tmp, path);
  return state;
}

/**
 * 跑一轮养号。
 *
 * @param {object} options
 * @param {string} options.repoRoot
 * @param {Array} options.accounts        账号列表（含 id / label / line / lastUsedAt / healthy）
 * @param {object} options.policy         策略
 * @param {(account: object, mode: string) => Promise<object>} options.probe
 *        真正干活的函数，返回 { ok, detail } —— 由调用方注入，便于测试
 * @param {boolean} [options.dryRun]
 */
export async function runWarmupRound({ repoRoot, accounts = [], policy = {}, probe, dryRun = false, now = Date.now() } = {}) {
  const state = readWarmupState(repoRoot);
  const effective = normalizePolicy(policy);
  const planned = planWarmup({ accounts, policy: effective, state, now });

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
      outcome = await probe(account, row.mode);
    } catch (error) {
      outcome = { ok: false, error: error?.message ?? String(error) };
    }

    const ok = outcome?.ok === true;
    results.push({ ...row, ok, detail: outcome?.detail ?? null, error: outcome?.error ?? null });
    // 失败要分类：限流/超时不等于号死了
    const classified = ok ? null : classifyFailure({ message: outcome?.error ?? "", status: outcome?.status, code: outcome?.code });
    nextState = applyWarmResult(nextState, {
      accountId: account.id,
      ok,
      at: new Date(now).toISOString(),
      error: outcome?.error ?? "",
      weight: classified?.weight ?? 1,
      kind: classified?.kind ?? "",
    });
  }

  if (!dryRun && results.length) writeWarmupState(repoRoot, nextState);

  return {
    ran: results.filter((row) => row.ok === true).length,
    failed: results.filter((row) => row.ok === false).length,
    planned: planned.total,
    skipped: planned.skipped ?? null,
    results,
    state: nextState,
  };
}
