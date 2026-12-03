// 自动恢复执行层：探活 → 记账 → 回调放回池里。

import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { HEALTH_STATE } from "../src/health.mjs";
import {
  readRecoveryState,
  recoveredFields,
  recoveryStatePath,
  runProbationRound,
  runRecoveryRound,
  writeRecoveryState,
} from "../src/recovery-runner.mjs";

const NOW = Date.parse("2026-12-03T12:00:00Z");

function account(overrides = {}) {
  return {
    id: "a1",
    label: "test",
    line: "deepai",
    state: HEALTH_STATE.QUARANTINED,
    strikes: 12,
    healthy: false,
    cooldownUntil: NOW - 10 * 60_000,
    ...overrides,
  };
}

test("探活成功：写 state 并回调", async () => {
  const root = mkdtempSync(join(tmpdir(), "recover-"));
  const revived = [];
  const result = await runRecoveryRound({
    repoRoot: root,
    accounts: [account()],
    policy: { maxPerRound: 5 },
    probe: async () => ({ ok: true, detail: "HTTP 200" }),
    onRecovered: (id) => revived.push(id),
    now: NOW,
  });
  assert.equal(result.recovered, 1);
  assert.deepEqual(revived, ["a1"]);
  assert.equal(readRecoveryState(root).accounts.a1.recoverAttempts, 0);
});

test("探活失败：不回调，记失败", async () => {
  const root = mkdtempSync(join(tmpdir(), "recover-"));
  const revived = [];
  const result = await runRecoveryRound({
    repoRoot: root,
    accounts: [account()],
    policy: { maxPerRound: 5 },
    probe: async () => ({ ok: false, error: "401" }),
    onRecovered: (id) => revived.push(id),
    now: NOW,
  });
  assert.equal(result.recovered, 0);
  assert.equal(result.stillOut, 1);
  assert.deepEqual(revived, []);
  assert.equal(readRecoveryState(root).accounts.a1.recoverAttempts, 1);
});

test("probe 抛异常也算失败但不中断", async () => {
  const root = mkdtempSync(join(tmpdir(), "recover-"));
  const result = await runRecoveryRound({
    repoRoot: root,
    accounts: [account({ id: "a1" }), account({ id: "a2" })],
    policy: { maxPerRound: 5 },
    probe: async (acc) => {
      if (acc.id === "a1") throw new Error("boom");
      return { ok: true };
    },
    now: NOW,
  });
  assert.equal(result.stillOut, 1);
  assert.equal(result.recovered, 1);
});

test("dryRun 不调 probe 也不写文件", async () => {
  const root = mkdtempSync(join(tmpdir(), "recover-"));
  let called = 0;
  const result = await runRecoveryRound({
    repoRoot: root,
    accounts: [account()],
    policy: { maxPerRound: 5 },
    probe: async () => {
      called += 1;
      return { ok: true };
    },
    dryRun: true,
    now: NOW,
  });
  assert.equal(called, 0);
  assert.equal(result.planned, 1);
  assert.equal(result.results[0].dry, true);
  assert.throws(() => readFileSync(recoveryStatePath(root), "utf8"));
});

test("回调抛异常不影响整轮", async () => {
  const root = mkdtempSync(join(tmpdir(), "recover-"));
  const result = await runRecoveryRound({
    repoRoot: root,
    accounts: [account({ id: "a1" }), account({ id: "a2" })],
    policy: { maxPerRound: 5 },
    probe: async () => ({ ok: true }),
    onRecovered: () => {
      throw new Error("pool broken");
    },
    now: NOW,
  });
  assert.equal(result.recovered, 2);
});

test("retired 需要多次成功才回调", async () => {
  const root = mkdtempSync(join(tmpdir(), "recover-"));
  const revived = [];
  const policy = { maxPerRound: 5, reviveRetired: true, retiredSuccesses: 2 };
  const dead = account({ state: HEALTH_STATE.RETIRED, cooldownUntil: NOW - 3 * 3_600_000 });

  await runRecoveryRound({
    repoRoot: root,
    accounts: [dead],
    policy,
    probe: async () => ({ ok: true }),
    onRecovered: (id) => revived.push(id),
    now: NOW,
  });
  assert.deepEqual(revived, [], "第一次成功还不够");

  // 把 lastRecoverAt 推回去，让它够得上第二次退避
  const state = readRecoveryState(root);
  state.accounts.a1.lastRecoverAt = new Date(NOW - 3 * 3_600_000).toISOString();
  writeRecoveryState(root, state);

  await runRecoveryRound({
    repoRoot: root,
    accounts: [dead],
    policy,
    probe: async () => ({ ok: true }),
    onRecovered: (id) => revived.push(id),
    now: NOW,
  });
  assert.deepEqual(revived, ["a1"], "第二次成功才放回");
});

test("没有该恢复的就不写文件", async () => {
  const root = mkdtempSync(join(tmpdir(), "recover-"));
  await runRecoveryRound({
    repoRoot: root,
    accounts: [account({ state: HEALTH_STATE.HEALTHY, healthy: true })],
    policy: {},
    probe: async () => ({ ok: true }),
    now: NOW,
  });
  assert.throws(() => readFileSync(recoveryStatePath(root), "utf8"));
});

test("recoveredFields 默认进观察期", () => {
  const fields = recoveredFields();
  assert.equal(fields.state, "probation");
  assert.equal(fields.strikes, 0);
  assert.equal(fields.healthy, true, "观察期能用");
  assert.equal(fields.status, "active");
  assert.equal(fields.retiredAt, null);
  assert.equal(fields.probationBudget > 0, true);
});

test("recoveredFields 关掉观察期就直接 healthy", () => {
  const fields = recoveredFields({ probation: { enabled: false } });
  assert.equal(fields.state, HEALTH_STATE.HEALTHY);
  assert.equal(fields.probationBudget, undefined);
});

test("readRecoveryState 坏文件不炸", () => {
  const root = mkdtempSync(join(tmpdir(), "recover-"));
  writeRecoveryState(root, { accounts: {} });
  assert.deepEqual(readRecoveryState(root).accounts, {});
});


// ---------------------------------------------------------------- 观察期轮

function probationAccount(overrides = {}) {
  return {
    id: "a1",
    label: "test",
    line: "deepai",
    state: "probation",
    healthy: true,
    strikes: 0,
    probationStartedAt: new Date(NOW - 600_000).toISOString(),
    probationSuccesses: 0,
    probationFailures: 0,
    probationBudget: 6,
    ...overrides,
  };
}

test("runProbationRound：成功推进并写回字段", async () => {
  const root = mkdtempSync(join(tmpdir(), "prob-"));
  const advanced = [];
  const result = await runProbationRound({
    repoRoot: root,
    accounts: [probationAccount()],
    policy: { probeIntervalMs: 1000 },
    probe: async () => ({ ok: true }),
    onAdvanced: (_id, _acc, fields, outcome) => advanced.push({ fields, outcome }),
    now: NOW,
  });
  assert.equal(result.probed, 1);
  assert.equal(advanced.length, 1);
  assert.equal(advanced[0].fields.probationSuccesses, 1);
  assert.equal(advanced[0].outcome, "continue");
});

test("runProbationRound：够次数就转正并回调", async () => {
  const root = mkdtempSync(join(tmpdir(), "prob-"));
  const passed = [];
  const result = await runProbationRound({
    repoRoot: root,
    accounts: [probationAccount({ probationSuccesses: 3 })],
    policy: { probeIntervalMs: 1000 },
    probe: async () => ({ ok: true }),
    onPassed: (id) => passed.push(id),
    now: NOW,
  });
  assert.equal(result.passed, 1);
  assert.deepEqual(passed, ["a1"]);
});

test("runProbationRound：失败到上限就打回", async () => {
  const root = mkdtempSync(join(tmpdir(), "prob-"));
  const result = await runProbationRound({
    repoRoot: root,
    accounts: [probationAccount({ probationFailures: 1 })],
    policy: { probeIntervalMs: 1000 },
    probe: async () => ({ ok: false, error: "401" }),
    now: NOW,
  });
  assert.equal(result.failed, 1);
  assert.equal(result.results[0].outcome, "fail");
});

test("runProbationRound：dryRun 不探不写", async () => {
  const root = mkdtempSync(join(tmpdir(), "prob-"));
  let called = 0;
  const result = await runProbationRound({
    repoRoot: root,
    accounts: [probationAccount()],
    policy: { probeIntervalMs: 1000 },
    probe: async () => {
      called += 1;
      return { ok: true };
    },
    dryRun: true,
    now: NOW,
  });
  assert.equal(called, 0);
  assert.equal(result.planned, 1);
});
