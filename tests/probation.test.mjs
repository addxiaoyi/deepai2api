// 观察期：捞回来的号先跑一阵，达标才转正。

import { test } from "node:test";
import assert from "node:assert/strict";

import { HEALTH_STATE } from "../src/health.mjs";
import {
  DEFAULT_PROBATION,
  PROBATION_STATE,
  applyProbationResult,
  evaluateProbation,
  explainProbation,
  normalizeProbation,
  planProbationProbes,
  probationProgress,
  startProbation,
} from "../src/probation.mjs";

const NOW = Date.parse("2026-12-03T12:00:00Z");

function probationAccount(overrides = {}) {
  return {
    id: "a1",
    state: PROBATION_STATE,
    healthy: true,
    strikes: 0,
    probationStartedAt: new Date(NOW).toISOString(),
    probationSuccesses: 0,
    probationFailures: 0,
    probationBudget: 6,
    ...overrides,
  };
}

// ---------------------------------------------------------------- 策略

test("默认：预算 6、成功 4 转正、失败 2 打回", () => {
  const policy = normalizeProbation({});
  assert.equal(policy.budget, 6);
  assert.equal(policy.minSuccesses, 4);
  assert.equal(policy.maxFailures, 2);
});

test("成功门槛不能超过预算", () => {
  const policy = normalizeProbation({ budget: 3, minSuccesses: 99 });
  assert.equal(policy.minSuccesses, 3);
});

test("非法值回落默认", () => {
  const policy = normalizeProbation({ budget: 0, maxFailures: -1 });
  assert.equal(policy.budget, DEFAULT_PROBATION.budget);
  assert.equal(policy.maxFailures, DEFAULT_PROBATION.maxFailures);
});

// ---------------------------------------------------------------- 进入 / 判定

test("startProbation 给初始字段", () => {
  const fields = startProbation({}, { now: NOW });
  assert.equal(fields.state, PROBATION_STATE);
  assert.equal(fields.healthy, true, "观察期是能用的");
  assert.equal(fields.strikes, 0);
  assert.equal(fields.probationSuccesses, 0);
  assert.equal(fields.probationBudget, 6);
});

test("新观察期允许接活", () => {
  const verdict = evaluateProbation(probationAccount(), { now: NOW });
  assert.equal(verdict.allow, true);
  assert.equal(verdict.reason, "probation");
});

test("非观察期一律放行（这不归它管）", () => {
  const verdict = evaluateProbation({ state: HEALTH_STATE.HEALTHY }, { now: NOW });
  assert.equal(verdict.allow, true);
  assert.equal(verdict.reason, "not-probation");
});

test("失败够 maxFailures 就停派活", () => {
  const verdict = evaluateProbation(probationAccount({ probationFailures: 2 }), { now: NOW });
  assert.equal(verdict.allow, false);
  assert.equal(verdict.reason, "too-many-failures");
});

test("预算用完就停派活", () => {
  const verdict = evaluateProbation(probationAccount({ probationSuccesses: 3, probationFailures: 1, probationBudget: 4 }), {
    now: NOW,
  });
  assert.equal(verdict.allow, false);
  assert.equal(verdict.reason, "budget-spent");
});

test("观察期超时就停派活", () => {
  const verdict = evaluateProbation(probationAccount(), { now: NOW + 3 * 3_600_000 });
  assert.equal(verdict.allow, false);
  assert.equal(verdict.reason, "expired");
});

// ---------------------------------------------------------------- 推进

test("成功但不够 → 继续", () => {
  const step = applyProbationResult(probationAccount(), { ok: true, now: NOW });
  assert.equal(step.outcome, "continue");
  assert.equal(step.fields.probationSuccesses, 1);
});

test("成功到 minSuccesses → 转正", () => {
  const step = applyProbationResult(probationAccount({ probationSuccesses: 3 }), { ok: true, now: NOW });
  assert.equal(step.outcome, "pass");
  assert.equal(step.fields.state, HEALTH_STATE.HEALTHY);
  assert.equal(step.fields.strikes, 0);
  assert.equal(step.fields.probationStartedAt, null);
});

test("失败到 maxFailures → 打回隔离", () => {
  const step = applyProbationResult(probationAccount({ probationFailures: 1 }), { ok: false, error: "401", now: NOW });
  assert.equal(step.outcome, "fail");
  assert.equal(step.fields.state, HEALTH_STATE.QUARANTINED);
  assert.equal(step.fields.healthy, false);
});

test("失败但没到上限 → 继续", () => {
  const step = applyProbationResult(probationAccount(), { ok: false, error: "429", now: NOW });
  assert.equal(step.outcome, "continue");
  assert.equal(step.fields.probationFailures, 1);
  assert.equal(step.fields.state, undefined, "不该改状态");
});

test("预算耗尽还没达标 → 也打回", () => {
  // 预算 4：3 成功 + 1 失败 = 4 用完，成功数 3 < minSuccesses 4
  const step = applyProbationResult(
    probationAccount({ probationSuccesses: 3, probationFailures: 0, probationBudget: 4 }),
    { ok: false, error: "boom", now: NOW, policy: { budget: 4, minSuccesses: 4, maxFailures: 3 } },
  );
  assert.equal(step.outcome, "fail");
});

test("转正后不带 probation 字段", () => {
  const step = applyProbationResult(probationAccount({ probationSuccesses: 3 }), { ok: true, now: NOW });
  assert.equal(step.fields.probationSuccesses, 0);
  assert.equal(step.fields.probationBudget, null);
});

// ---------------------------------------------------------------- 展示

test("probationProgress 算进度", () => {
  const progress = probationProgress(probationAccount({ probationSuccesses: 2, probationFailures: 1 }));
  assert.equal(progress.used, 3);
  assert.equal(progress.remaining, 3);
});

test("非观察期没有进度", () => {
  assert.equal(probationProgress({ state: HEALTH_STATE.HEALTHY }), null);
});

test("explainProbation 说人话", () => {
  const text = explainProbation(probationAccount({ probationSuccesses: 2, probationFailures: 1 }));
  assert.ok(text.includes("2/6"));
  assert.ok(text.includes("1 失败"));
});


// ---------------------------------------------------------------- 主动探活

test("planProbationProbes：到点就该探", () => {
  const plan = planProbationProbes({
    accounts: [probationAccount({ probationStartedAt: new Date(NOW - 10 * 60_000).toISOString() })],
    policy: { probeIntervalMs: 1000 },
    state: {},
    now: NOW,
  });
  assert.equal(plan.plan.length, 1);
});

test("planProbationProbes：刚探过就跳过", () => {
  const plan = planProbationProbes({
    accounts: [probationAccount({ probationStartedAt: new Date(NOW - 10 * 60_000).toISOString() })],
    policy: { probeIntervalMs: 300_000 },
    state: { accounts: { a1: { lastProbationProbeAt: new Date(NOW - 60_000).toISOString() } } },
    now: NOW,
  });
  assert.equal(plan.plan.length, 0);
});

test("planProbationProbes：预算用完的不探", () => {
  const plan = planProbationProbes({
    accounts: [probationAccount({ probationSuccesses: 6, probationStartedAt: new Date(NOW - 600_000).toISOString() })],
    policy: { probeIntervalMs: 1000 },
    state: {},
    now: NOW,
  });
  assert.equal(plan.plan.length, 0);
});

test("planProbationProbes：非观察期不探", () => {
  const plan = planProbationProbes({
    accounts: [{ ...probationAccount(), state: HEALTH_STATE.HEALTHY }],
    policy: { probeIntervalMs: 1 },
    state: {},
    now: NOW,
  });
  assert.equal(plan.plan.length, 0);
});

test("planProbationProbes：关掉就不探", () => {
  const plan = planProbationProbes({
    accounts: [probationAccount()],
    policy: { enabled: false },
    state: {},
    now: NOW,
  });
  assert.equal(plan.plan.length, 0);
});
