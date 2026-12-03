// 账号健康：一次 429 不该把号判死，连续多次才降级。

import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { Store } from "../src/store.mjs";
import { HEALTH_STATE } from "../src/health.mjs";

function makeStore() {
  const root = mkdtempSync(join(tmpdir(), "store-health-"));
  return Store.at(root);
}

function seed(store) {
  return store.upsertAccount({ apiKey: "test-key-not-real", username: "warm" });
}

test("一次 429 不会把账号标成不健康", () => {
  const store = makeStore();
  const account = seed(store);
  store.recordAccount(account.id, { ok: false, error: { status: 429, message: "rate limited" } });
  const row = store.getAccount(account.id);
  assert.equal(row.healthy, true, "限流是暂时的，不该判死");
  assert.equal(row.state, HEALTH_STATE.HEALTHY);
  assert.equal(row.strikes, 1);
});

test("一次超时不会把账号标成不健康", () => {
  const store = makeStore();
  const account = seed(store);
  store.recordAccount(account.id, { ok: false, error: { code: "ETIMEDOUT", message: "timeout" } });
  assert.equal(store.getAccount(account.id).healthy, true);
});

test("一次 502 不会把账号标成不健康", () => {
  const store = makeStore();
  const account = seed(store);
  store.recordAccount(account.id, { ok: false, error: { status: 502 } });
  assert.equal(store.getAccount(account.id).healthy, true);
});

test("连续 5 次限流才降级（但仍可用）", () => {
  const store = makeStore();
  const account = seed(store);
  for (let i = 0; i < 5; i++) {
    store.recordAccount(account.id, { ok: false, error: { status: 429 } });
  }
  const row = store.getAccount(account.id);
  assert.equal(row.state, HEALTH_STATE.DEGRADED);
  assert.equal(row.healthy, true, "降级还能用");
  assert.equal(row.strikes, 5);
});

test("连续 10 次限流才隔离", () => {
  const store = makeStore();
  const account = seed(store);
  for (let i = 0; i < 10; i++) {
    store.recordAccount(account.id, { ok: false, error: { status: 429 } });
  }
  const row = store.getAccount(account.id);
  assert.equal(row.state, HEALTH_STATE.QUARANTINED);
  assert.equal(row.healthy, false);
});

test("连续 20 次判下线", () => {
  const store = makeStore();
  const account = seed(store);
  for (let i = 0; i < 20; i++) {
    store.recordAccount(account.id, { ok: false, error: { status: 500 } });
  }
  assert.equal(store.getAccount(account.id).state, HEALTH_STATE.RETIRED);
});

test("两次 401 就降级（鉴权是强信号）", () => {
  const store = makeStore();
  const account = seed(store);
  store.recordAccount(account.id, { ok: false, error: { status: 401 } });
  assert.equal(store.getAccount(account.id).state, HEALTH_STATE.HEALTHY);
  store.recordAccount(account.id, { ok: false, error: { status: 401 } });
  assert.equal(store.getAccount(account.id).state, HEALTH_STATE.DEGRADED);
});

test("一次成功把 strikes 清零", () => {
  const store = makeStore();
  const account = seed(store);
  for (let i = 0; i < 6; i++) store.recordAccount(account.id, { ok: false, error: { status: 429 } });
  assert.equal(store.getAccount(account.id).state, HEALTH_STATE.DEGRADED);

  store.recordAccount(account.id, { ok: true });
  const row = store.getAccount(account.id);
  assert.equal(row.state, HEALTH_STATE.HEALTHY);
  assert.equal(row.strikes, 0);
  assert.equal(row.healthy, true);
});

test("400 不推进健康度（调用方的错）", () => {
  const store = makeStore();
  const account = seed(store);
  store.recordAccount(account.id, { ok: false, error: { status: 400, message: "bad request" } });
  const row = store.getAccount(account.id);
  assert.equal(row.strikes, 0);
  assert.equal(row.state, HEALTH_STATE.HEALTHY);
});

test("限流给短冷却，鉴权给长冷却", () => {
  const store = makeStore();
  const a = seed(store);
  const before = Date.now();
  store.recordAccount(a.id, { ok: false, error: { status: 429 } });
  const limited = store.getAccount(a.id).cooldownUntil - before;
  assert.ok(limited >= 50_000 && limited <= 70_000, `限流冷却应在 60s 左右，实际 ${limited}`);

  const b = seed(store);
  const before2 = Date.now();
  store.recordAccount(b.id, { ok: false, error: { status: 401 } });
  const auth = store.getAccount(b.id).cooldownUntil - before2;
  assert.ok(auth >= 500_000, `鉴权冷却应在 10 分钟左右，实际 ${auth}`);
});

test("显式 cooldownMs 取较大值", () => {
  const store = makeStore();
  const account = seed(store);
  const before = Date.now();
  store.recordAccount(account.id, { ok: false, error: { status: 429 }, cooldownMs: 5 * 60_000 });
  const delta = store.getAccount(account.id).cooldownUntil - before;
  assert.ok(delta >= 5 * 60_000 - 1000, "显式要求 5 分钟就该是 5 分钟");
});

test("记录 lastFailureKind 便于排障", () => {
  const store = makeStore();
  const account = seed(store);
  store.recordAccount(account.id, { ok: false, error: { status: 403 } });
  assert.equal(store.getAccount(account.id).lastFailureKind, "auth");
});


// ---------------------------------------------------------------- 观察期

test("观察期的号成功够次数就转正", () => {
  const store = makeStore();
  const account = seed(store);
  Object.assign(store.getAccount(account.id), {
    state: "probation",
    healthy: true,
    strikes: 0,
    probationStartedAt: new Date().toISOString(),
    probationSuccesses: 0,
    probationFailures: 0,
    probationBudget: 6,
  });

  for (let i = 0; i < 4; i++) store.recordAccount(account.id, { ok: true });
  const row = store.getAccount(account.id);
  assert.equal(row.state, "healthy");
  assert.equal(row.probationSuccesses, 0, "转正后清空进度");
});

test("观察期失败两次打回隔离", () => {
  const store = makeStore();
  const account = seed(store);
  Object.assign(store.getAccount(account.id), {
    state: "probation",
    healthy: true,
    strikes: 0,
    probationStartedAt: new Date().toISOString(),
    probationSuccesses: 0,
    probationFailures: 0,
    probationBudget: 6,
  });

  store.recordAccount(account.id, { ok: false, error: { status: 429 } });
  assert.equal(store.getAccount(account.id).state, "probation", "一次失败还没到上限");
  store.recordAccount(account.id, { ok: false, error: { status: 429 } });
  const row = store.getAccount(account.id);
  assert.equal(row.state, "quarantined");
  assert.equal(row.healthy, false);
});

test("观察期不累加 strikes（走自己的预算）", () => {
  const store = makeStore();
  const account = seed(store);
  Object.assign(store.getAccount(account.id), {
    state: "probation",
    healthy: true,
    strikes: 0,
    probationStartedAt: new Date().toISOString(),
    probationSuccesses: 0,
    probationFailures: 0,
    probationBudget: 6,
  });

  store.recordAccount(account.id, { ok: false, error: { status: 429 } });
  assert.equal(store.getAccount(account.id).strikes, 0, "观察期内失败只计预算，不计 strikes");

  // 第二次失败到上限 → 打回隔离；这一步之后才回到正常阶梯
  store.recordAccount(account.id, { ok: false, error: { status: 429 } });
  assert.equal(store.getAccount(account.id).state, "quarantined");
});
