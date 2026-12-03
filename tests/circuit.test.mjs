// 熔断器状态机：closed → open → half-open → closed。
//
// 这是闭环里「回收」那一环：整条线上游挂了的时候，不能让每个请求都等超时。

import { test } from "node:test";
import assert from "node:assert/strict";

import { createBreaker, STATE } from "../src/circuit.mjs";

test("默认是 closed，放行", () => {
  const { allow } = createBreaker();
  assert.deepEqual(allow("a"), { allowed: true });
});

test("连续失败到阈值就 open", () => {
  const { allow, failure, rowFor } = createBreaker({ failureThreshold: 3 });
  for (let i = 0; i < 3; i++) failure("a", "boom");
  assert.equal(rowFor("a").state, STATE.OPEN);
  const verdict = allow("a");
  assert.equal(verdict.allowed, false);
  assert.equal(verdict.reason, "open");
  assert.ok(verdict.retryAfterMs > 0);
});

test("成功一次清零失败计数", () => {
  const { failure, success, rowFor } = createBreaker({ failureThreshold: 3 });
  failure("a");
  failure("a");
  success("a");
  assert.equal(rowFor("a").failures, 0);
  assert.equal(rowFor("a").state, STATE.CLOSED);
});

test("冷却期满转 half-open，只放一个探针", () => {
  let clock = 1000;
  const { allow, failure, rowFor } = createBreaker({ failureThreshold: 1, openMs: 5000, now: () => clock });
  failure("a");
  assert.equal(rowFor("a").state, STATE.OPEN);

  clock += 6000;
  const probe = allow("a");
  assert.equal(probe.allowed, true);
  assert.equal(probe.probe, true);
  assert.equal(rowFor("a").state, STATE.HALF_OPEN);

  // 探针还没回来，别的请求不该同时过去
  const second = allow("a");
  assert.equal(second.allowed, false);
  assert.equal(second.reason, "probing");
});

test("half-open 探针成功 → 回到 closed", () => {
  let clock = 0;
  const { allow, failure, success, rowFor } = createBreaker({ failureThreshold: 1, openMs: 100, now: () => clock });
  failure("a");
  clock += 200;
  allow("a"); // 探针
  success("a");
  assert.equal(rowFor("a").state, STATE.CLOSED);
  assert.equal(rowFor("a").failures, 0);
});

test("half-open 探针失败 → 重新 open 并重置计时", () => {
  let clock = 0;
  const { allow, failure, rowFor } = createBreaker({ failureThreshold: 1, openMs: 100, now: () => clock });
  failure("a");
  clock += 200;
  allow("a");
  failure("a", "still broken");
  assert.equal(rowFor("a").state, STATE.OPEN);
  assert.equal(rowFor("a").openedCount, 2);
  const verdict = allow("a");
  assert.equal(verdict.allowed, false, "刚重新打开，应该还在冷却");
});

test("不同线互不影响", () => {
  const { allow, failure, rowFor } = createBreaker({ failureThreshold: 1 });
  failure("a");
  assert.equal(rowFor("a").state, STATE.OPEN);
  assert.deepEqual(allow("b"), { allowed: true });
  assert.equal(rowFor("b").state, STATE.CLOSED);
});

test("snapshot 带 retryAfterMs", () => {
  let clock = 0;
  const { failure, snapshot } = createBreaker({ failureThreshold: 1, openMs: 1000, now: () => clock });
  failure("a");
  clock = 400;
  const [row] = snapshot();
  assert.equal(row.line, "a");
  assert.equal(row.state, STATE.OPEN);
  assert.equal(row.retryAfterMs, 600);
});

test("reset 单条 / 全部", () => {
  const { failure, reset, snapshot, rowFor } = createBreaker({ failureThreshold: 1 });
  failure("a");
  failure("b");
  reset("a");
  assert.equal(rowFor("a").state, STATE.CLOSED);
  assert.equal(rowFor("b").state, STATE.OPEN);
  reset();
  assert.deepEqual(snapshot(), []);
});

test("lastError 截断到 200 字符", () => {
  const { failure, rowFor } = createBreaker();
  failure("a", "x".repeat(1000));
  assert.equal(rowFor("a").lastError.length, 200);
});
