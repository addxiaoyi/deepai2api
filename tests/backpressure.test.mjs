// 背压：并发满了要立刻 429，而且**必须释放**。
//
// 释放漏掉是最阴的 bug —— 不会报错，只是过一会儿全线 429，
// 重启才能恢复。所以这里既测限流，也测释放。

import { test } from "node:test";
import assert from "node:assert/strict";

/** 从 src/server.mjs 复刻的并发控制（保持同步）。 */
function makeLimiter({ maxConcurrent = 64, maxConcurrentPerLine = 16 } = {}) {
  const inflight = { total: 0, byLine: new Map(), rejections: 0, peak: 0 };
  const inflightOf = (lineId) => inflight.byLine.get(lineId) ?? 0;

  const acquireSlot = (lineId) => {
    if (inflight.total >= maxConcurrent) return null;
    if (lineId && inflightOf(lineId) >= maxConcurrentPerLine) return null;
    inflight.total += 1;
    inflight.peak = Math.max(inflight.peak, inflight.total);
    if (lineId) inflight.byLine.set(lineId, inflightOf(lineId) + 1);
    let released = false;
    return () => {
      if (released) return;
      released = true;
      inflight.total = Math.max(0, inflight.total - 1);
      if (lineId) inflight.byLine.set(lineId, Math.max(0, inflightOf(lineId) - 1));
    };
  };
  return { inflight, acquireSlot };
}

test("并发未满时全部放行", () => {
  const { inflight, acquireSlot } = makeLimiter({ maxConcurrent: 3 });
  const releases = [acquireSlot("a"), acquireSlot("a"), acquireSlot("a")];
  assert.ok(releases.every(Boolean));
  assert.equal(inflight.total, 3);
  assert.equal(inflight.peak, 3);
});

test("全局并发满后返回 null", () => {
  const { inflight, acquireSlot } = makeLimiter({ maxConcurrent: 2 });
  acquireSlot("a");
  acquireSlot("b");
  assert.equal(acquireSlot("c"), null);
  assert.equal(inflight.total, 2);
});

test("释放后可以再拿", () => {
  const { inflight, acquireSlot } = makeLimiter({ maxConcurrent: 1 });
  const first = acquireSlot("a");
  assert.equal(acquireSlot("a"), null);
  first();
  assert.equal(inflight.total, 0);
  const second = acquireSlot("a");
  assert.ok(second, "释放后应该能再拿");
  second();
});

test("重复释放不会把计数压成负数", () => {
  const { inflight, acquireSlot } = makeLimiter({ maxConcurrent: 4 });
  const release = acquireSlot("a");
  release();
  release();
  release();
  assert.equal(inflight.total, 0, "重复调用 release 必须是幂等的");
  assert.equal(inflight.byLine.get("a"), 0);
});

test("单条线有独立上限，不拖死别的线", () => {
  const { inflight, acquireSlot } = makeLimiter({ maxConcurrent: 100, maxConcurrentPerLine: 2 });
  acquireSlot("agnes");
  acquireSlot("agnes");
  assert.equal(acquireSlot("agnes"), null, "agnes 满了");
  assert.ok(acquireSlot("oneai"), "别的线还能用");

  assert.equal(inflight.byLine.get("agnes"), 2);
  assert.equal(inflight.byLine.get("oneai"), 1);
});

test("peak 记录历史最高", () => {
  const { inflight, acquireSlot } = makeLimiter({ maxConcurrent: 10 });
  const a = acquireSlot("x");
  const b = acquireSlot("y");
  assert.equal(inflight.peak, 2);
  a();
  b();
  const c = acquireSlot("z");
  assert.equal(inflight.peak, 2, "峰值不会被拉低");
  assert.equal(inflight.total, 1);
  c();
});

test("release 幂等：并发场景下 close 和 finish 都会触发", () => {
  // Node 里 res 的 close 和 finish 可能都触发，release 必须能承受
  const { inflight, acquireSlot } = makeLimiter({ maxConcurrent: 2 });
  const release = acquireSlot("a");
  const other = acquireSlot("a");
  release();
  release(); // close + finish
  assert.equal(inflight.total, 1, "只该释放一次");
  other();
  assert.equal(inflight.total, 0);
});

test("没传 lineId 时只算全局", () => {
  const { inflight, acquireSlot } = makeLimiter({ maxConcurrent: 2 });
  acquireSlot(null);
  acquireSlot(undefined);
  assert.equal(inflight.total, 2);
  assert.equal(inflight.byLine.size, 0, "没有线就不该建线计数");
  assert.equal(acquireSlot(null), null);
});
