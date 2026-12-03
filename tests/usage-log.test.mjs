// 用量审计日志：追加、尾部读取、聚合、轮转。

import { test } from "node:test";
import assert from "node:assert/strict";
import { existsSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { appendUsage, rotateUsageLog, summarizeUsage, tailUsage, usageLogPath } from "../src/usage-log.mjs";

function row(overrides = {}) {
  return {
    ts: new Date().toISOString(),
    requestId: "r1",
    keyId: "k1",
    keyLabel: "test-key",
    line: "agnes",
    model: "gpt-x",
    status: 200,
    promptTokens: 10,
    completionTokens: 20,
    ms: 100,
    ...overrides,
  };
}

test("追加后能读回来", () => {
  const root = mkdtempSync(join(tmpdir(), "usage-"));
  assert.equal(appendUsage(root, row()), true);
  const rows = tailUsage(root, { limit: 10 });
  assert.equal(rows.length, 1);
  assert.equal(rows[0].line, "agnes");
});

test("一行一条，不会被合并", () => {
  const root = mkdtempSync(join(tmpdir(), "usage-"));
  appendUsage(root, row({ requestId: "a" }));
  appendUsage(root, row({ requestId: "b" }));
  const text = readFileSync(usageLogPath(root), "utf8");
  assert.equal(text.trimEnd().split("\n").length, 2);
});

test("tail 只返回最后 N 条", () => {
  const root = mkdtempSync(join(tmpdir(), "usage-"));
  for (let i = 0; i < 10; i++) appendUsage(root, row({ requestId: `r${i}` }));
  const rows = tailUsage(root, { limit: 3 });
  assert.deepEqual(rows.map((r) => r.requestId), ["r7", "r8", "r9"]);
});

test("坏行被跳过，不影响其它行", () => {
  const root = mkdtempSync(join(tmpdir(), "usage-"));
  appendUsage(root, row({ requestId: "good1" }));
  writeFileSync(usageLogPath(root), `${readFileSync(usageLogPath(root), "utf8")}{broken json\n`, "utf8");
  appendUsage(root, row({ requestId: "good2" }));
  const rows = tailUsage(root, { limit: 10 });
  assert.deepEqual(rows.map((r) => r.requestId), ["good1", "good2"]);
});

test("没有文件时返回空数组", () => {
  const root = mkdtempSync(join(tmpdir(), "usage-"));
  assert.deepEqual(tailUsage(root), []);
});

test("summary 按 key / line / day 聚合", () => {
  const root = mkdtempSync(join(tmpdir(), "usage-"));
  const today = new Date().toISOString();
  appendUsage(root, row({ ts: today, keyLabel: "k-a", line: "agnes", promptTokens: 5, completionTokens: 5 }));
  appendUsage(root, row({ ts: today, keyLabel: "k-a", line: "agnes", status: 500, promptTokens: 0, completionTokens: 0 }));
  appendUsage(root, row({ ts: today, keyLabel: "k-b", line: "oneai", promptTokens: 1, completionTokens: 2 }));

  const summary = summarizeUsage(root, { days: 1 });
  assert.equal(summary.totals.requests, 3);
  assert.equal(summary.totals.failures, 1);
  assert.equal(summary.totals.tokens, 13);

  const agnes = summary.byLine.find((r) => r.line === "agnes");
  assert.equal(agnes.requests, 2);
  assert.equal(agnes.failures, 1);

  const kA = summary.byKey.find((r) => r.key === "k-a");
  assert.equal(kA.requests, 2);
});

test("summary 按请求数排序", () => {
  const root = mkdtempSync(join(tmpdir(), "usage-"));
  for (let i = 0; i < 3; i++) appendUsage(root, row({ line: "busy" }));
  appendUsage(root, row({ line: "quiet" }));
  const summary = summarizeUsage(root, { days: 1 });
  assert.equal(summary.byLine[0].line, "busy");
});

test("summary 过滤掉窗口外的记录", () => {
  const root = mkdtempSync(join(tmpdir(), "usage-"));
  const old = new Date(Date.now() - 30 * 86_400_000).toISOString();
  appendUsage(root, row({ ts: old, line: "old" }));
  appendUsage(root, row({ line: "new" }));
  const summary = summarizeUsage(root, { days: 1 });
  assert.equal(summary.totals.requests, 1, "30 天前的记录不该算进 1 天窗口");
  assert.equal(summary.byLine[0].line, "new");
});

test("没有 keyLabel 时用 keyId 兜底", () => {
  const root = mkdtempSync(join(tmpdir(), "usage-"));
  appendUsage(root, row({ keyLabel: "", keyId: "key-123" }));
  assert.equal(summarizeUsage(root, { days: 1 }).byKey[0].key, "key-123");
});

test("没有 key 时算作 admin", () => {
  const root = mkdtempSync(join(tmpdir(), "usage-"));
  appendUsage(root, row({ keyLabel: "", keyId: "" }));
  assert.equal(summarizeUsage(root, { days: 1 }).byKey[0].key, "(admin)");
});

test("轮转：超过上限就改名", () => {
  const root = mkdtempSync(join(tmpdir(), "usage-"));
  appendUsage(root, row());
  // 把上限设成 0.000001MB 必然触发
  const result = rotateUsageLog(root, { maxMb: 0.000001 });
  assert.equal(result.rotated, true);
  assert.equal(existsSync(`${usageLogPath(root)}.1`), true);
  assert.equal(existsSync(usageLogPath(root)), false);
});

test("轮转：没超上限不动", () => {
  const root = mkdtempSync(join(tmpdir(), "usage-"));
  appendUsage(root, row());
  const result = rotateUsageLog(root, { maxMb: 64 });
  assert.equal(result.rotated, false);
  assert.equal(existsSync(usageLogPath(root)), true);
});

test("轮转：没有文件也不报错", () => {
  const root = mkdtempSync(join(tmpdir(), "usage-"));
  assert.equal(rotateUsageLog(root, { maxMb: 1 }).rotated, false);
});
