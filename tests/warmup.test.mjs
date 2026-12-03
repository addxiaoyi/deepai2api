// 养号策略：什么时候该动、动完怎么记账。

import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import {
  DEFAULT_POLICY,
  applyWarmResult,
  evaluateAccount,
  normalizePolicy,
  planWarmup,
  policyForLine,
  readWarmupConfig,
  summarizeWarmup,
  writeWarmupConfig,
} from "../src/warmup.mjs";
import { readWarmupState, runWarmupRound, warmupStatePath } from "../src/warmup-runner.mjs";

const DAY = 86_400_000;
const NOW = Date.parse("2026-12-03T12:00:00Z");

function account(overrides = {}) {
  return {
    id: "a1",
    label: "test",
    line: "deepai",
    linkedAt: new Date(NOW - 30 * DAY).toISOString(),
    lastUsedAt: new Date(NOW - 10 * DAY).toISOString(),
    healthy: true,
    cooldownUntil: 0,
    ...overrides,
  };
}

// ---------------------------------------------------------------- 策略

test("默认策略：7 天不动就养", () => {
  assert.equal(normalizePolicy({}).idleDays, 7);
});

test("策略值被 clamp 到合法范围", () => {
  const policy = normalizePolicy({ idleDays: -5, maxPerRound: 0, minIntervalHours: -1 });
  assert.equal(policy.idleDays, DEFAULT_POLICY.idleDays);
  assert.equal(policy.maxPerRound, DEFAULT_POLICY.maxPerRound, "非法值回落到默认，而不是猜个 1");
  assert.equal(policy.minIntervalHours, DEFAULT_POLICY.minIntervalHours);
});

test("activeHours 过滤非法小时", () => {
  const policy = normalizePolicy({ activeHours: [1, 25, -1, "8", 3.5] });
  assert.deepEqual(policy.activeHours, [1, 8]);
});

test("线级预设：deepai 5 天、apple 30 天", () => {
  assert.equal(policyForLine({}, "deepai").idleDays, 5);
  assert.equal(policyForLine({}, "apple").idleDays, 30);
  assert.equal(policyForLine({}, "unknown-line").idleDays, 7);
});

test("配置文件里的 lines 覆盖内置预设", () => {
  const policy = normalizePolicy({ lines: { deepai: { idleDays: 2 } } });
  assert.equal(policyForLine(policy, "deepai").idleDays, 2);
});

test("模式：deepai 用 chat，apple 用 probe", () => {
  assert.equal(policyForLine({}, "deepai").mode, "chat");
  assert.equal(policyForLine({}, "apple").mode, "probe");
});

// ---------------------------------------------------------------- 判定

test("刚用过 → fresh", () => {
  const verdict = evaluateAccount(account({ lastUsedAt: new Date(NOW - DAY).toISOString() }), {
    policy: { idleDays: 7, newbornGraceDays: 0 },
    state: {},
    now: NOW,
  });
  assert.equal(verdict.due, false);
  assert.equal(verdict.reason, "fresh");
});

test("超过 idleDays → due/idle", () => {
  const verdict = evaluateAccount(account({ lastUsedAt: new Date(NOW - 10 * DAY).toISOString() }), {
    policy: { idleDays: 7, lines: { deepai: { idleDays: 7 } }, newbornGraceDays: 0 },
    state: {},
    now: NOW,
  });
  assert.equal(verdict.due, true);
  assert.equal(verdict.reason, "idle");
  assert.equal(verdict.idleDays, 10);
});

test("从没记录 → never-warmed", () => {
  const verdict = evaluateAccount(account({ lastUsedAt: null }), {
    policy: { idleDays: 7, newbornGraceDays: 0 },
    state: {},
    now: NOW,
  });
  assert.equal(verdict.due, true);
  assert.equal(verdict.reason, "never-warmed");
});

test("新号在 grace 期内不动", () => {
  const verdict = evaluateAccount(account({ linkedAt: new Date(NOW - DAY).toISOString(), lastUsedAt: null }), {
    policy: { idleDays: 7, newbornGraceDays: 3 },
    state: {},
    now: NOW,
  });
  assert.equal(verdict.due, false);
  assert.equal(verdict.reason, "newborn");
});

test("不健康的号不养", () => {
  const verdict = evaluateAccount(account({ healthy: false }), { policy: {}, state: {}, now: NOW });
  assert.equal(verdict.due, false);
  assert.equal(verdict.reason, "unhealthy");
});

test("冷却中的号不养", () => {
  const verdict = evaluateAccount(account({ cooldownUntil: NOW + 60_000 }), { policy: {}, state: {}, now: NOW });
  assert.equal(verdict.reason, "cooling");
});

test("刚养过不重复养", () => {
  const verdict = evaluateAccount(account({ lastUsedAt: new Date(NOW - 30 * DAY).toISOString() }), {
    policy: { minIntervalHours: 24, idleDays: 1 },
    state: { accounts: { a1: { lastWarmAt: new Date(NOW - 3_600_000).toISOString() } } },
    now: NOW,
  });
  assert.equal(verdict.due, false);
  assert.equal(verdict.reason, "recently-warmed");
});

test("enabled=false 全都不养", () => {
  const verdict = evaluateAccount(account(), { policy: { enabled: false }, state: {}, now: NOW });
  assert.equal(verdict.reason, "disabled");
});

// ---------------------------------------------------------------- 排期

test("planWarmup 按闲置时长排序", () => {
  const accounts = [
    account({ id: "short", lastUsedAt: new Date(NOW - 8 * DAY).toISOString() }),
    account({ id: "long", lastUsedAt: new Date(NOW - 30 * DAY).toISOString() }),
    account({ id: "fresh", lastUsedAt: new Date(NOW - DAY).toISOString() }),
  ];
  const result = planWarmup({
    accounts,
    policy: { idleDays: 5, newbornGraceDays: 0, maxPerRound: 10, lines: { deepai: { idleDays: 5 } } },
    state: {},
    now: NOW,
  });
  assert.deepEqual(result.plan.map((row) => row.accountId), ["long", "short"]);
});

test("planWarmup 有上限", () => {
  const accounts = Array.from({ length: 10 }, (_, i) =>
    account({ id: `a${i}`, lastUsedAt: new Date(NOW - (10 + i) * DAY).toISOString() }),
  );
  const result = planWarmup({
    accounts,
    policy: { idleDays: 5, newbornGraceDays: 0, maxPerRound: 3, lines: { deepai: { idleDays: 5 } } },
    state: {},
    now: NOW,
  });
  assert.equal(result.plan.length, 3);
  assert.equal(result.total, 10);
});

test("activeHours 之外不排", () => {
  const result = planWarmup({
    accounts: [account()],
    policy: { activeHours: [new Date(NOW).getHours() + 2].map((h) => (h + 24) % 24) },
    state: {},
    now: NOW,
  });
  assert.equal(result.plan.length, 0);
  assert.equal(result.skipped, "outside-active-hours");
});

test("never-warmed 排在最前", () => {
  const accounts = [
    account({ id: "old", lastUsedAt: new Date(NOW - 100 * DAY).toISOString() }),
    account({ id: "never", lastUsedAt: null }),
  ];
  const result = planWarmup({
    accounts,
    policy: { idleDays: 5, newbornGraceDays: 0, maxPerRound: 10, lines: { deepai: { idleDays: 5 } } },
    state: {},
    now: NOW,
  });
  assert.equal(result.plan[0].accountId, "never");
});

// ---------------------------------------------------------------- 记账

test("成功：清零失败计数、加次数", () => {
  const state = { accounts: { a1: { failStreak: 2, warmCount: 3 } } };
  const next = applyWarmResult(state, { accountId: "a1", ok: true, at: "2026-12-03T00:00:00Z" });
  assert.equal(next.accounts.a1.failStreak, 0);
  assert.equal(next.accounts.a1.warmCount, 4);
  assert.equal(next.accounts.a1.lastWarmAt, "2026-12-03T00:00:00Z");
  // 不改原对象
  assert.equal(state.accounts.a1.failStreak, 2);
});

test("失败：累加失败计数并记错误", () => {
  const next = applyWarmResult({ accounts: {} }, { accountId: "a1", ok: false, error: "401" });
  assert.equal(next.accounts.a1.failStreak, 1);
  assert.equal(next.accounts.a1.lastError, "401");
});

test("失败不更新 lastWarmAt（下次还要重试）", () => {
  const next = applyWarmResult({ accounts: {} }, { accountId: "a1", ok: false, error: "x" });
  assert.equal(next.accounts.a1.lastWarmAt, undefined);
});

test("summarize：统计 due / suspicious", () => {
  const accounts = [account({ id: "a" }), account({ id: "b" })];
  const summary = summarizeWarmup({
    accounts,
    policy: { idleDays: 5, newbornGraceDays: 0, maxFailStreak: 2, lines: { deepai: { idleDays: 5 } } },
    state: { accounts: { b: { failStreak: 3 } } },
    now: NOW,
  });
  assert.equal(summary.total, 2);
  assert.equal(summary.suspicious, 1);
  assert.ok(summary.due >= 1);
});

// ---------------------------------------------------------------- 配置

test("readWarmupConfig 没有文件时用默认", () => {
  const root = mkdtempSync(join(tmpdir(), "warm-"));
  const config = readWarmupConfig(root);
  assert.equal(config.policy.idleDays, 7);
});

test("writeWarmupConfig 写进去能读回来", () => {
  const root = mkdtempSync(join(tmpdir(), "warm-"));
  writeWarmupConfig(root, { policy: { idleDays: 3, maxPerRound: 5 } });
  const config = readWarmupConfig(root);
  assert.equal(config.policy.idleDays, 3);
  assert.equal(config.policy.maxPerRound, 5);
});

// ---------------------------------------------------------------- 执行

test("runWarmupRound：调 probe 并写 state", async () => {
  const root = mkdtempSync(join(tmpdir(), "warm-"));
  const calls = [];
  const result = await runWarmupRound({
    repoRoot: root,
    accounts: [account({ id: "a1", lastUsedAt: new Date(NOW - 20 * DAY).toISOString() })],
    policy: { idleDays: 5, newbornGraceDays: 0, maxPerRound: 5, lines: { deepai: { idleDays: 5 } } },
    probe: async (acc, mode) => {
      calls.push([acc.id, mode]);
      return { ok: true, detail: mode };
    },
    now: NOW,
  });
  assert.equal(result.ran, 1);
  assert.equal(calls[0][1], "chat");
  const state = readWarmupState(root);
  assert.equal(state.accounts.a1.warmCount, 1);
});

test("runWarmupRound：probe 抛异常也算失败但不中断", async () => {
  const root = mkdtempSync(join(tmpdir(), "warm-"));
  const result = await runWarmupRound({
    repoRoot: root,
    accounts: [
      account({ id: "a1", lastUsedAt: new Date(NOW - 20 * DAY).toISOString() }),
      account({ id: "a2", lastUsedAt: new Date(NOW - 30 * DAY).toISOString() }),
    ],
    policy: { idleDays: 5, newbornGraceDays: 0, maxPerRound: 5, lines: { deepai: { idleDays: 5 } } },
    probe: async (acc) => {
      if (acc.id === "a1") throw new Error("boom");
      return { ok: true };
    },
    now: NOW,
  });
  assert.equal(result.failed, 1);
  assert.equal(result.ran, 1);
});

test("runWarmupRound：dryRun 不调 probe 也不写 state", async () => {
  const root = mkdtempSync(join(tmpdir(), "warm-"));
  let called = 0;
  const result = await runWarmupRound({
    repoRoot: root,
    accounts: [account({ id: "a1", lastUsedAt: new Date(NOW - 20 * DAY).toISOString() })],
    policy: { idleDays: 5, newbornGraceDays: 0, maxPerRound: 5, lines: { deepai: { idleDays: 5 } } },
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
  assert.equal(readWarmupState(root).accounts.a1, undefined);
});

test("runWarmupRound：没有要养的就不写文件", async () => {
  const root = mkdtempSync(join(tmpdir(), "warm-"));
  await runWarmupRound({
    repoRoot: root,
    accounts: [account({ id: "a1", lastUsedAt: new Date(NOW - DAY).toISOString() })],
    policy: { idleDays: 30, lines: { deepai: { idleDays: 30 } }, newbornGraceDays: 0 },
    probe: async () => ({ ok: true }),
    now: NOW,
  });
  assert.throws(() => readFileSync(warmupStatePath(root), "utf8"));
});
