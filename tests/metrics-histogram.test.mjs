// 延迟直方图：bucket 必须是累积的，否则 Prometheus 算 quantile 全错。
//
// 直接 import src/metrics.mjs 的真代码（以前复制了一份逻辑来测副本）。

import { test } from "node:test";
import assert from "node:assert/strict";

import {
  LATENCY_BUCKETS_MS,
  escapeLabel,
  makeHistogram,
  observe,
  renderHistogram,
} from "../src/metrics.mjs";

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
  observe(h, 3); // → 5ms
  observe(h, 20); // → 25ms
  observe(h, 40); // → 50ms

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

test("渲染出的行能被 Prometheus 解析（结构正确）", () => {
  const h = makeHistogram();
  observe(h, 12);
  const rows = renderHistogram("dcg_test", "help text", h);
  assert.ok(rows[0].startsWith("# HELP dcg_test "));
  assert.ok(rows[1].startsWith("# TYPE dcg_test histogram"));
  // 每个 _bucket 行都要有 le
  for (const row of rows.filter((line) => line.includes("_bucket{"))) {
    assert.match(row, /le="[0-9+Inf]+"/);
  }
  assert.ok(rows.some((row) => row.startsWith("dcg_test_bucket{le=\"+Inf\"} 1")));
  assert.ok(rows.some((row) => row.startsWith("dcg_test_count{} 1")));
});

test("sum 单位是秒（毫秒 / 1000）", () => {
  const h = makeHistogram();
  observe(h, 1500);
  const rows = renderHistogram("dcg_test", "help", h);
  const sumRow = rows.find((row) => row.startsWith("dcg_test_sum"));
  assert.equal(sumRow, "dcg_test_sum{} 1.500");
});

test("带 label 时 bucket 和 sum 都带", () => {
  const h = makeHistogram();
  observe(h, 5);
  const rows = renderHistogram("dcg_test", "help", h, 'line="agnes"');
  assert.ok(rows.some((row) => row.includes('dcg_test_bucket{line="agnes",le="5"}')));
  assert.ok(rows.some((row) => row.includes('dcg_test_sum{line="agnes"}')));
});

test("label 里的引号和反斜杠被转义", () => {
  assert.equal(escapeLabel('a"b'), 'a\\"b');
  assert.equal(escapeLabel("a\\b"), "a\\\\b");
  assert.equal(escapeLabel("plain"), "plain");
});

test("带引号的 label 不会破坏格式", () => {
  const h = makeHistogram();
  observe(h, 5);
  const rows = renderHistogram("dcg_test", "help", h, `line="${escapeLabel('weird"name')}"`);
  const bucket = rows.find((row) => row.includes("_bucket{"));

  // 引号必须被转义：line="weird"name",le="5"
  // 不转义的话 Prometheus 会把 name 之后的内容当成新 label
  assert.ok(bucket.includes('line="weird\\"name"'), `实际输出：${bucket}`);
  assert.ok(bucket.endsWith('le="5"} 1'), `实际输出：${bucket}`);
});

test("13 个 bucket，覆盖 5ms~60s", () => {
  assert.equal(LATENCY_BUCKETS_MS.length, 13);
  assert.equal(LATENCY_BUCKETS_MS[0], 5);
  assert.equal(LATENCY_BUCKETS_MS.at(-1), 60_000);
});