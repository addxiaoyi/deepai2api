// 失败分类与降级阶梯：一次 429 不该判死账号。

import { test } from "node:test";
import assert from "node:assert/strict";

import {
  COOLDOWN_MS,
  DEFAULT_THRESHOLDS,
  FAILURE_KIND,
  HEALTH_STATE,
  classifyFailure,
  explainHealth,
  nextHealth,
  selectionRank,
  stateForStrikes,
} from "../src/health.mjs";

// ---------------------------------------------------------------- 分类

test("429 是瞬时的，权重 1", () => {
  const result = classifyFailure({ status: 429, message: "rate limit" });
  assert.equal(result.kind, FAILURE_KIND.TRANSIENT);
  assert.equal(result.weight, 1);
  assert.equal(result.retryable, true);
});

test("5xx 是瞬时的", () => {
  for (const status of [500, 502, 503, 504]) {
    assert.equal(classifyFailure({ status }).kind, FAILURE_KIND.TRANSIENT, `HTTP ${status}`);
  }
});

test("超时是瞬时的", () => {
  assert.equal(classifyFailure({ code: "ETIMEDOUT" }).kind, FAILURE_KIND.TRANSIENT);
  assert.equal(classifyFailure({ name: "TimeoutError" }).kind, FAILURE_KIND.TRANSIENT);
  assert.equal(classifyFailure({ message: "request timed out after 30s" }).kind, FAILURE_KIND.TRANSIENT);
});

test("网络抖动是瞬时的", () => {
  for (const code of ["ECONNRESET", "ECONNREFUSED", "ENOTFOUND", "EAI_AGAIN", "UND_ERR_SOCKET"]) {
    assert.equal(classifyFailure({ code }).kind, FAILURE_KIND.TRANSIENT, code);
  }
});

test("401/403 是鉴权失败，权重 3", () => {
  for (const status of [401, 403]) {
    const result = classifyFailure({ status });
    assert.equal(result.kind, FAILURE_KIND.AUTH, `HTTP ${status}`);
    assert.equal(result.weight, 3);
  }
});

test("auth_ 前缀的错误码也算鉴权失败", () => {
  assert.equal(classifyFailure({ code: "auth_required" }).kind, FAILURE_KIND.AUTH);
});

test("400/422 是调用方的错，权重 0", () => {
  for (const status of [400, 422, 413, 415]) {
    const result = classifyFailure({ status });
    assert.equal(result.kind, FAILURE_KIND.CLIENT, `HTTP ${status}`);
    assert.equal(result.weight, 0, "不该赖账号");
  }
});

test("404/405 是配置问题，权重 0", () => {
  for (const status of [404, 405, 501]) {
    const result = classifyFailure({ status });
    assert.equal(result.kind, FAILURE_KIND.CONFIG);
    assert.equal(result.weight, 0);
  }
});

test("未知错误按 1 分处理", () => {
  const result = classifyFailure({ message: "something weird" });
  assert.equal(result.kind, FAILURE_KIND.UNKNOWN);
  assert.equal(result.weight, 1);
});

test("null / undefined 不炸", () => {
  assert.equal(classifyFailure(null).kind, FAILURE_KIND.UNKNOWN);
  assert.equal(classifyFailure(undefined).kind, FAILURE_KIND.UNKNOWN);
});

test("冷却时间：auth 比 transient 长", () => {
  assert.ok(COOLDOWN_MS.auth > COOLDOWN_MS.transient);
});

// ---------------------------------------------------------------- 阶梯

test("strikes 到阈值才升级状态", () => {
  assert.equal(stateForStrikes(0), HEALTH_STATE.HEALTHY);
  assert.equal(stateForStrikes(4), HEALTH_STATE.HEALTHY);
  assert.equal(stateForStrikes(5), HEALTH_STATE.DEGRADED);
  assert.equal(stateForStrikes(9), HEALTH_STATE.DEGRADED);
  assert.equal(stateForStrikes(10), HEALTH_STATE.QUARANTINED);
  assert.equal(stateForStrikes(19), HEALTH_STATE.QUARANTINED);
  assert.equal(stateForStrikes(20), HEALTH_STATE.RETIRED);
});

test("一次 429 不会把账号判死", () => {
  const next = nextHealth({ state: HEALTH_STATE.HEALTHY, strikes: 0 }, { ok: false, error: { status: 429 } });
  assert.equal(next.state, HEALTH_STATE.HEALTHY, "一次限流不该降级");
  assert.equal(next.healthy, true);
  assert.equal(next.strikes, 1);
});

test("一次超时不会把账号判死", () => {
  const next = nextHealth({}, { ok: false, error: { code: "ETIMEDOUT" } });
  assert.equal(next.healthy, true);
});

test("一次 500 不会把账号判死", () => {
  const next = nextHealth({}, { ok: false, error: { status: 503 } });
  assert.equal(next.healthy, true);
});

test("连续 5 次限流才降级", () => {
  let account = { state: HEALTH_STATE.HEALTHY, strikes: 0 };
  for (let i = 0; i < 4; i++) {
    const next = nextHealth(account, { ok: false, error: { status: 429 } });
    assert.equal(next.healthy, true, `第 ${i + 1} 次不该降级`);
    account = { state: next.state, strikes: next.strikes };
  }
  const fifth = nextHealth(account, { ok: false, error: { status: 429 } });
  assert.equal(fifth.state, HEALTH_STATE.DEGRADED);
  assert.equal(fifth.healthy, true, "降级但还能用");
});

test("降级后再连续 5 次才隔离", () => {
  let account = { state: HEALTH_STATE.HEALTHY, strikes: 0 };
  for (let i = 0; i < 10; i++) account = nextHealth(account, { ok: false, error: { status: 429 } });
  assert.equal(account.state, HEALTH_STATE.QUARANTINED);
  assert.equal(account.healthy, false, "隔离就不能用了");
});

test("两次 401 就能降级（权重 3）", () => {
  let account = { state: HEALTH_STATE.HEALTHY, strikes: 0 };
  account = nextHealth(account, { ok: false, error: { status: 401 } });
  assert.equal(account.state, HEALTH_STATE.HEALTHY, "第一次还不到 5 分");
  account = nextHealth(account, { ok: false, error: { status: 401 } });
  assert.equal(account.state, HEALTH_STATE.DEGRADED, "第二次累计 6 分");
});

test("成功一次就清零", () => {
  const next = nextHealth({ state: HEALTH_STATE.QUARANTINED, strikes: 15 }, { ok: true });
  assert.equal(next.state, HEALTH_STATE.HEALTHY);
  assert.equal(next.strikes, 0);
  assert.equal(next.healthy, true);
  assert.equal(next.changed, true);
});

test("客户端错误不加分", () => {
  const next = nextHealth({ strikes: 4 }, { ok: false, error: { status: 400 } });
  assert.equal(next.strikes, 4, "400 是我们的错，不该把号往前推");
  assert.equal(next.state, HEALTH_STATE.HEALTHY);
});

test("404 不加分", () => {
  const next = nextHealth({ strikes: 0 }, { ok: false, error: { status: 404 } });
  assert.equal(next.strikes, 0);
});

test("限流会给冷却，客户端错误不给", () => {
  const now = 1_000_000;
  const limited = nextHealth({}, { ok: false, error: { status: 429 }, now });
  assert.equal(limited.cooldownUntil, now + COOLDOWN_MS.transient);
  const bad = nextHealth({}, { ok: false, error: { status: 422 }, now });
  assert.equal(bad.cooldownUntil, 0);
});

test("自定义阈值生效", () => {
  const next = nextHealth({ strikes: 0 }, { ok: false, error: { status: 429 }, thresholds: { degradeAt: 1, quarantineAt: 2, retireAt: 3 } });
  assert.equal(next.state, HEALTH_STATE.DEGRADED);
});

test("默认阈值是 5 / 10 / 20", () => {
  assert.deepEqual(DEFAULT_THRESHOLDS, { degradeAt: 5, quarantineAt: 10, retireAt: 20 });
});

// ---------------------------------------------------------------- 排序 / 文案

test("selectionRank：healthy < degraded < quarantined < retired", () => {
  assert.ok(selectionRank({ state: HEALTH_STATE.HEALTHY }) < selectionRank({ state: HEALTH_STATE.DEGRADED }));
  assert.ok(selectionRank({ state: HEALTH_STATE.DEGRADED }) < selectionRank({ state: HEALTH_STATE.QUARANTINED }));
  assert.ok(selectionRank({ state: HEALTH_STATE.QUARANTINED }) < selectionRank({ state: HEALTH_STATE.RETIRED }));
});

test("selectionRank：没有 state 时按 healthy 布尔推断", () => {
  assert.equal(selectionRank({ healthy: true }), 0);
  // 加入了 probation 之后，quarantined 的序号后移一位
  assert.equal(selectionRank({ healthy: false }), 3);
});

test("explainHealth 说人话", () => {
  assert.equal(explainHealth({ state: HEALTH_STATE.HEALTHY }), "正常");
  assert.ok(explainHealth({ state: HEALTH_STATE.DEGRADED, strikes: 6 }).includes("降级"));
  assert.ok(explainHealth({ state: HEALTH_STATE.QUARANTINED, strikes: 12 }).includes("隔离"));
  assert.ok(explainHealth({ state: HEALTH_STATE.RETIRED, strikes: 21 }).includes("下线"));
});
