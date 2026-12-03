// 调度器的健康排序：degraded 的号要排在 healthy 后面，但不能被剔除。
//
// 这个测试是为了兜住一类错误：改了 scheduler 里的引用但忘了加 import，
// 单元测试全绿、服务一启动 /healthz 就 500。

import { test } from "node:test";
import assert from "node:assert/strict";

import { makeScheduler, cooldownFor } from "../src/scheduler.mjs";
import { HEALTH_STATE } from "../src/health.mjs";

function fakeStore(accounts) {
  return {
    accounts,
    recordAccount() {},
  };
}

function account(overrides = {}) {
  return {
    id: "a1",
    label: "a",
    healthy: true,
    state: HEALTH_STATE.HEALTHY,
    strikes: 0,
    cooldownUntil: 0,
    lastUsedAt: "2026-12-01T00:00:00Z",
    ...overrides,
  };
}

test("candidates 能跑通（回归：漏 import 会在这里炸）", () => {
  const scheduler = makeScheduler({ store: fakeStore([account()]) });
  const rows = scheduler.candidates({ keyId: "k", model: "m" });
  assert.equal(rows.length, 1);
});

test("healthy 排在 degraded 前面", () => {
  const degraded = account({
    id: "degraded",
    state: HEALTH_STATE.DEGRADED,
    strikes: 6,
    lastUsedAt: "2026-11-01T00:00:00Z", // 更久没用，但健康度差
  });
  const healthy = account({ id: "healthy", lastUsedAt: "2026-12-02T00:00:00Z" });
  const scheduler = makeScheduler({ store: fakeStore([degraded, healthy]) });
  const rows = scheduler.candidates({ keyId: "k", model: "m" });
  assert.equal(rows[0].id, "healthy");
});

test("degraded 仍然在候选里（不是被剔除）", () => {
  const degraded = account({ id: "degraded", state: HEALTH_STATE.DEGRADED, strikes: 6 });
  const scheduler = makeScheduler({ store: fakeStore([degraded]) });
  assert.equal(scheduler.candidates({ keyId: "k", model: "m" }).length, 1);
});

test("quarantined 被剔除", () => {
  const bad = account({ id: "bad", healthy: false, state: HEALTH_STATE.QUARANTINED, strikes: 12 });
  const scheduler = makeScheduler({ store: fakeStore([bad]) });
  assert.equal(scheduler.candidates({ keyId: "k", model: "m" }).length, 0);
});

test("retired 被剔除", () => {
  const bad = account({ id: "dead", healthy: false, state: HEALTH_STATE.RETIRED, strikes: 25 });
  const scheduler = makeScheduler({ store: fakeStore([bad]) });
  assert.equal(scheduler.candidates({ keyId: "k", model: "m" }).length, 0);
});

test("冷却中的被剔除", () => {
  const cooling = account({ cooldownUntil: Date.now() + 60_000 });
  const scheduler = makeScheduler({ store: fakeStore([cooling]) });
  assert.equal(scheduler.candidates({ keyId: "k", model: "m" }).length, 0);
});

test("cooldownFor：401 比 429 久", () => {
  assert.ok(cooldownFor({ status: 401 }) > cooldownFor({ status: 429 }));
});

test("cooldownFor：400 不冷却", () => {
  assert.equal(cooldownFor({ status: 400 }), 0);
});
