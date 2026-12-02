// 延迟直方图：bucket 必须是累积的，否则 Prometheus 算 quantile 全错。
//
// 这是 Prometheus histogram 最经典的坑：
//   错误写法  le="10" → 只有 10ms 那一档的计数
//   正确写法  le="10" → 所有 ≤10ms 的计数之和

import { test } from "node:test";
import assert from "node:assert/strict";

const LATENCY_BUCKETS_MS = [5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10_000, 30_000, 60_000];

function makeHistogram() {
  return { counts: new Array(LATENCY_BUCKETS_MS.length).fill(0), sum: 0, count: 0, overflow: 0 };
}

function observe(histogram, ms) {
  histogram.sum += ms;
  histogram.count += 1;
  for (let index = 0; index < LATENCY_BUCKETS_MS.length; index++) {
    if (ms <= LATENCY_BUCKETS_MS[index]) {
      histogram.counts[index] += 1;
      return;
    }
  }
  histogram.overflow += 1;
}

function buckets(histogram) {
  const out = [];
  let cumulative = 0;
  for (let index = 0; index < LATENCY_BUCKETS_MS.length; index++) {
    cumulative += histogram.counts[index];
    out.push([LATENCY_BUCKETS_MS[index], cumulative]);
  }
  return out;
}

test("单次观测落到第一个够大的桶", () => {
  const h = makeHistogram();
  observe(h, 7);
  const rows = buckets(h);
  assert.equal(rows.find(([le]) => le === 5)[1], 0, "7ms 不该进 5ms 桶");
  assert.equal(rows.find(([le]) => le === 10)[1], 1, "7ms 应该进 10ms 桶");
  assert.equal(h.count, 1);
  assert.equal(h.sum, 7);
});

test("bucket 是累积的", () => {
  const h = makeHistogram();
  observe(h, 3); // → 5ms 桶
  observe(h, 20); // → 25ms 桶
  observe(h, 40); // → 50ms 桶

  const rows = Object.fromEntries(buckets(h));
  assert.equal(rows[5], 1);
  assert.equal(rows[10], 1, "10ms 应该包含 5ms 那个");
  assert.equal(rows[25], 2, "25ms 应该包含前两个");
  assert.equal(rows[50], 3);
  assert.equal(rows[100], 3, "更大的桶也要包含全部");
});

test("超最大桶的进 overflow，但不影响 +Inf", () => {
  const h = makeHistogram();
  observe(h, 90_000);
  assert.equal(h.overflow, 1);
  assert.equal(h.count, 1, "+Inf 必须等于总观测数");
  const rows = Object.fromEntries(buckets(h));
  assert.equal(rows[60_000], 0, "没落进任何具名桶");
});

test("sum 是毫秒累加", () => {
  const h = makeHistogram();
  observe(h, 100);
  observe(h, 250);
  assert.equal(h.sum, 350);
  assert.equal(h.count, 2);
});

test("空直方图全是 0", () => {
  const h = makeHistogram();
  for (const [, value] of buckets(h)) assert.equal(value, 0);
  assert.equal(h.sum, 0);
  assert.equal(h.count, 0);
});
