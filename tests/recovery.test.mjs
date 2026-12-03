// 自动恢复：隔离的号要能自己回来。

import { test } from "node:test";
import assert from "node:assert/strict";

import { HEALTH_STATE } from "../src/health.mjs";
import {
  BASE_BACKOFF_MS,
  DEFAULT_RECOVERY,
  MAX_BACKOFF_MS,
  RETIRED_BASE_MS,
  applyRecoverResult,
  backoffFor,
  evaluateRecovery,
  normalizeRecovery,
  planRecovery,
  summarizeRecovery,
} from "../src/recovery.mjs";

const NOW = Date.parse("2026-12-03T12:00:00Z");

function account(overrides = {}) {
  return {
    id: "a1",
    label: "test",
    line: "deepai",
    state: HEALTH_STATE.QUARANTINED,
    strikes: 12,
    healthy: false,
    cooldownUntil: 0,
    ...overrides,
  };
}

// ---------------------------------------------------------------- 退避

test("退避：5min → 10min → 20min → 40min", () => {
  assert.equal(backoffFor(1), BASE_BACKOFF_MS);
  assert.equal(backoffFor(2), BASE_BACKOFF_MS * 2);
  assert.equal(backoffFor(3), BASE_BACKOFF_MS * 4);
  assert.equal(backoffFor(4), BASE_BACKOFF_MS * 8);
});

test("退避封顶 24 小时", () => {
  assert.equal(backoffFor(50), MAX_BACKOFF_MS);
});

test("退避：0 或负数当第一次", () => {
  assert.equal(backoffFor(0), BASE_BACKOFF_MS);
  assert.equal(backoffFor(-3), BASE_BACKOFF_MS);
});

test("retired 的退避起点更晚", () => {
  const policy = normalizeRecovery({ reviveRetired: true });
  const row = account({ state: HEALTH_STATE.RETIRED, cooldownUntil: NOW - 30 * 60_000 });
  // 30 分钟前失败的，隔离号该捞了，retired 还不够
  assert.equal(evaluateRecovery(row, { policy, state: {}, now: NOW }).reason, "backoff");
  assert.equal(evaluateRecovery({ ...row, state: HEALTH_STATE.QUARANTINED }, { policy, state: {}, now: NOW }).due, true);
});

// ---------------------------------------------------------------- 判定

test("healthy 的号不需要恢复", () => {
  const verdict = evaluateRecovery(account({ state: HEALTH_STATE.HEALTHY, healthy: true }), { policy: {}, state: {}, now: NOW });
  assert.equal(verdict.reason, "in-service");
});

test("degraded 的号还在服务，不需要恢复", () => {
  const verdict = evaluateRecovery(account({ state: HEALTH_STATE.DEGRADED, healthy: true }), { policy: {}, state: {}, now: NOW });
  assert.equal(verdict.reason, "in-service");
});

test("quarantined 冷却够了就该捞", () => {
  const verdict = evaluateRecovery(account({ cooldownUntil: NOW - 10 * 60_000 }), { policy: {}, state: {}, now: NOW });
  assert.equal(verdict.due, true);
  assert.equal(verdict.reason, "first");
});

test("quarantined 还在退避期就不捞", () => {
  const verdict = evaluateRecovery(account({ cooldownUntil: NOW - 60_000 }), { policy: {}, state: {}, now: NOW });
  assert.equal(verdict.due, false);
  assert.equal(verdict.reason, "backoff");
  assert.ok(verdict.waitMs > 0);
});

test("retired 默认不自动捞", () => {
  const verdict = evaluateRecovery(account({ state: HEALTH_STATE.RETIRED }), { policy: {}, state: {}, now: NOW });
  assert.equal(verdict.reason, "retired-manual");
});

test("retired 开了 reviveRetired 才捞", () => {
  const verdict = evaluateRecovery(account({ state: HEALTH_STATE.RETIRED, cooldownUntil: NOW - 2 * 3_600_000 }), {
    policy: { reviveRetired: true },
    state: {},
    now: NOW,
  });
  assert.equal(verdict.due, true);
});

test("正在探活的不重复探", () => {
  const verdict = evaluateRecovery(account({ cooldownUntil: NOW - 10 * 60_000 }), {
    policy: {},
    state: { accounts: { a1: { probeInFlight: true } } },
    now: NOW,
  });
  assert.equal(verdict.reason, "probing");
});

test("enabled=false 全都不捞", () => {
  assert.equal(evaluateRecovery(account(), { policy: { enabled: false }, state: {}, now: NOW }).reason, "disabled");
});

test("重试次数越多，等得越久", () => {
  // 第 1 次尝试等 5 分钟；第 2 次等 10 分钟；第 4 次等 40 分钟
  const fresh = evaluateRecovery(account({ cooldownUntil: NOW - 6 * 60_000 }), {
    policy: {},
    state: { accounts: { a1: { recoverAttempts: 0, lastRecoverAt: new Date(NOW - 6 * 60_000).toISOString() } } },
    now: NOW,
  });
  assert.equal(fresh.due, true, "第 1 次只等 5 分钟，6 分钟够了");

  const second = evaluateRecovery(account({ cooldownUntil: NOW - 6 * 60_000 }), {
    policy: {},
    state: { accounts: { a1: { recoverAttempts: 1, lastRecoverAt: new Date(NOW - 6 * 60_000).toISOString() } } },
    now: NOW,
  });
  assert.equal(second.due, false, "第 2 次等 10 分钟，6 分钟不够");

  const fourth = evaluateRecovery(account({ cooldownUntil: NOW - 6 * 60_000 }), {
    policy: {},
    state: { accounts: { a1: { recoverAttempts: 3, lastRecoverAt: new Date(NOW - 6 * 60_000).toISOString() } } },
    now: NOW,
  });
  assert.equal(fourth.due, false, "第 4 次要等 40 分钟");
  assert.ok(fourth.waitMs > second.waitMs, "重试越多次，剩余等待越久");
});

// ---------------------------------------------------------------- 排期

test("planRecovery 先捞 quarantined 再捞 retired", () => {
  const rows = planRecovery({
    accounts: [
      account({ id: "dead", state: HEALTH_STATE.RETIRED, cooldownUntil: NOW - 10 * 3_600_000 }),
      account({ id: "sick", state: HEALTH_STATE.QUARANTINED, cooldownUntil: NOW - 10 * 60_000 }),
    ],
    policy: { reviveRetired: true, maxPerRound: 5 },
    state: {},
    now: NOW,
  });
  assert.equal(rows.plan[0].accountId, "sick");
});

test("planRecovery 有上限", () => {
  const accounts = Array.from({ length: 6 }, (_, i) =>
    account({ id: `a${i}`, cooldownUntil: NOW - 10 * 60_000 }),
  );
  const rows = planRecovery({ accounts, policy: { maxPerRound: 2 }, state: {}, now: NOW });
  assert.equal(rows.plan.length, 2);
  assert.equal(rows.total, 6);
});

test("planRecovery 不排 healthy 的", () => {
  const rows = planRecovery({
    accounts: [account({ state: HEALTH_STATE.HEALTHY, healthy: true })],
    policy: {},
    state: {},
    now: NOW,
  });
  assert.equal(rows.plan.length, 0);
});

// ---------------------------------------------------------------- 记账

test("探活成功：清零重试次数", () => {
  const next = applyRecoverResult({ accounts: { a1: { recoverAttempts: 3 } } }, { accountId: "a1", ok: true });
  assert.equal(next.accounts.a1.recoverAttempts, 0);
  assert.equal(next.accounts.a1.recovered, true);
});

test("探活失败：累加重试次数", () => {
  const next = applyRecoverResult({ accounts: {} }, { accountId: "a1", ok: false, error: "401" });
  assert.equal(next.accounts.a1.recoverAttempts, 1);
  assert.equal(next.accounts.a1.lastRecoverError, "401");
  assert.equal(next.accounts.a1.recovered, false);
});

test("retired 需要连续多次成功才恢复", () => {
  let state = { accounts: {} };
  state = applyRecoverResult(state, { accountId: "a1", ok: true, wasState: HEALTH_STATE.RETIRED, retiredSuccesses: 2 });
  assert.equal(state.accounts.a1.recovered, false, "第一次成功还不够");
  state = applyRecoverResult(state, { accountId: "a1", ok: true, wasState: HEALTH_STATE.RETIRED, retiredSuccesses: 2 });
  assert.equal(state.accounts.a1.recovered, true);
});

test("retired 中途失败，成功计数归零", () => {
  let state = { accounts: {} };
  state = applyRecoverResult(state, { accountId: "a1", ok: true, wasState: HEALTH_STATE.RETIRED, retiredSuccesses: 2 });
  state = applyRecoverResult(state, { accountId: "a1", ok: false, wasState: HEALTH_STATE.RETIRED });
  assert.equal(state.accounts.a1.recoverOkStreak, 0);
});

test("quarantined 一次成功就恢复", () => {
  const next = applyRecoverResult({ accounts: {} }, { accountId: "a1", ok: true, wasState: HEALTH_STATE.QUARANTINED });
  assert.equal(next.accounts.a1.recovered, true);
});

test("不改入参", () => {
  const state = { accounts: { a1: { recoverAttempts: 1 } } };
  applyRecoverResult(state, { accountId: "a1", ok: false });
  assert.equal(state.accounts.a1.recoverAttempts, 1);
});

// ---------------------------------------------------------------- 汇总

test("summarize 统计 outOfService 和 due", () => {
  const summary = summarizeRecovery({
    accounts: [
      account({ id: "a", cooldownUntil: NOW - 10 * 60_000 }),
      account({ id: "b", cooldownUntil: NOW - 60_000 }),
      account({ id: "c", state: HEALTH_STATE.HEALTHY, healthy: true }),
    ],
    policy: {},
    state: {},
    now: NOW,
  });
  assert.equal(summary.total, 3);
  assert.equal(summary.outOfService, 2);
  assert.equal(summary.due, 1);
});

test("normalizeRecovery 默认值", () => {
  const policy = normalizeRecovery({});
  assert.equal(policy.enabled, true);
  assert.equal(policy.reviveRetired, false);
  assert.equal(policy.maxPerRound, DEFAULT_RECOVERY.maxPerRound);
});

test("normalizeRecovery 非法值回落", () => {
  const policy = normalizeRecovery({ maxPerRound: 0, baseBackoffMs: 10 });
  assert.equal(policy.maxPerRound, DEFAULT_RECOVERY.maxPerRound, "非法值回落默认，而不是猜个 1");
  assert.equal(policy.baseBackoffMs, DEFAULT_RECOVERY.baseBackoffMs);
});
