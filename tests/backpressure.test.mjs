// 背压：并发满了要立刻 429，而且**必须释放**。
//
// 释放漏掉是最阴的 bug —— 不会报错，只是过一会儿全线 429，重启才能恢复。
//
// 这里直接 import src/concurrency.mjs 的真代码。
// 之前是复制一份逻辑来测，测的是副本 —— 真代码改坏了测试还是绿的。

import { test } from "node:test";
import assert from "node:assert/strict";

import { createLimiter } from "../src/concurrency.mjs";

test("并发未满时全部放行", () => {
  const { state, acquire } = createLimiter({ maxConcurrent: 3 });
  const releases = [acquire("a"), acquire("a"), acquire("a")];
  assert.ok(releases.every(Boolean));
  assert.equal(state.total, 3);
  assert.equal(state.peak, 3);
});

test("全局并发满后返回 null", () => {
  const { state, acquire } = createLimiter({ maxConcurrent: 2 });
  acquire("a");
  acquire("b");
  assert.equal(acquire("c"), null);
  assert.equal(state.total, 2);
});

test("释放后可以再拿", () => {
  const { state, acquire } = createLimiter({ maxConcurrent: 1 });
  const first = acquire("a");
  assert.equal(acquire("a"), null);
  first();
  assert.equal(state.total, 0);
  const second = acquire("a");
  assert.ok(second, "释放后应该能再拿");
  second();
});

test("重复释放不会把计数压成负数", () => {
  const { state, acquire } = createLimiter({ maxConcurrent: 4 });
  const release = acquire("a");
  release();
  release();
  release();
  assert.equal(state.total, 0, "重复调用 release 必须是幂等的");
  assert.equal(state.byLine.get("a"), 0);
});

test("单条线有独立上限，不拖死别的线", () => {
  const { state, acquire } = createLimiter({ maxConcurrent: 100, maxConcurrentPerLine: 2 });
  acquire("agnes");
  acquire("agnes");
  assert.equal(acquire("agnes"), null, "agnes 满了");
  assert.ok(acquire("oneai"), "别的线还能用");

  assert.equal(state.byLine.get("agnes"), 2);
  assert.equal(state.byLine.get("oneai"), 1);
});

test("peak 记录历史最高", () => {
  const { state, acquire } = createLimiter({ maxConcurrent: 10 });
  const a = acquire("x");
  const b = acquire("y");
  assert.equal(state.peak, 2);
  a();
  b();
  const c = acquire("z");
  assert.equal(state.peak, 2, "峰值不会被拉低");
  assert.equal(state.total, 1);
  c();
});

test("release 幂等：close 和 finish 都会触发", () => {
  const { state, acquire } = createLimiter({ maxConcurrent: 2 });
  const release = acquire("a");
  const other = acquire("a");
  release();
  release(); // close + finish
  assert.equal(state.total, 1, "只该释放一次");
  other();
  assert.equal(state.total, 0);
});

test("没传 lineId 时只算全局", () => {
  const { state, acquire } = createLimiter({ maxConcurrent: 2 });
  acquire(null);
  acquire(undefined);
  assert.equal(state.total, 2);
  assert.equal(state.byLine.size, 0, "没有线就不该建线计数");
  assert.equal(acquire(null), null);
});

test("reject 只加计数，不占位", () => {
  const { state, reject } = createLimiter({ maxConcurrent: 1 });
  reject();
  reject();
  assert.equal(state.rejections, 2);
  assert.equal(state.total, 0);
});

test("inflightOf 对未知线返回 0", () => {
  const { inflightOf } = createLimiter({ maxConcurrent: 2 });
  assert.equal(inflightOf("nope"), 0);
});

test("默认上限是 64 / 16", () => {
  const { state, acquire } = createLimiter();
  for (let index = 0; index < 16; index++) acquire("x");
  assert.equal(acquire("x"), null, "单线默认 16");
  assert.equal(state.total, 16);
});