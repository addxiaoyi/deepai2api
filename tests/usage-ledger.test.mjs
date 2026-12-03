// 用量小时账本：分桶、累加、幂等回填、多维排行。

import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { UsageLedger, bucketOf, hourKey } from "../src/usage-ledger.mjs";

function sandbox() {
  return mkdtempSync(join(tmpdir(), "ledger-"));
}

function entry(overrides = {}) {
  return {
    ts: "2026-12-03T21:04:05.000Z",
    requestId: "r1",
    line: "deepai",
    model: "gpt-6-luna",
    promptTokens: 10,
    completionTokens: 20,
    costUSD: 0.001,
    ...overrides,
  };
}

test("hourKey：UTC 小时，补零", () => {
  assert.equal(hourKey("2026-12-03T05:04:05Z"), "2026-12-03T05");
  assert.equal(hourKey(Date.parse("2026-01-02T03:00:00Z")), "2026-01-02T03");
});

test("hourKey：非法输入抛 TypeError", () => {
  assert.throws(() => hourKey("not-a-date"), TypeError);
  assert.throws(() => hourKey(null), TypeError);
});

test("bucketOf：缺省字段有兜底", () => {
  const bucket = bucketOf({ ts: "2026-12-03T21:00:00Z" });
  assert.equal(bucket.line, "(none)");
  assert.equal(bucket.model, "(unknown)");
  assert.equal(bucket.requests, 1);
});

test("跨天分到两个桶", () => {
  const ledger = new UsageLedger({ path: join(sandbox(), "l.json") });
  ledger.record(entry({ ts: "2026-12-03T23:59:00Z" }));
  ledger.record(entry({ ts: "2026-12-04T00:01:00Z" }));
  const keys = Object.keys(ledger.state.hours).sort();
  assert.deepEqual(keys, ["2026-12-03T23", "2026-12-04T00"]);
});

test("同一桶累加", () => {
  const ledger = new UsageLedger({ path: join(sandbox(), "l.json") });
  ledger.record(entry({ costUSD: 0.001 }));
  ledger.record(entry({ costUSD: 0.002, promptTokens: 5, completionTokens: 5 }));
  const row = Object.values(ledger.state.hours["2026-12-03T21"])[0];
  assert.equal(row.requests, 2);
  assert.equal(row.promptTokens, 15);
  assert.equal(row.completionTokens, 25);
  assert.equal(row.costUSD, 0.003);
});

test("costUSD 保留 6 位，避免浮点噪声", () => {
  const ledger = new UsageLedger({ path: join(sandbox(), "l.json") });
  for (let i = 0; i < 3; i++) ledger.record(entry({ costUSD: 0.000001 }));
  const row = Object.values(ledger.state.hours["2026-12-03T21"])[0];
  assert.equal(row.costUSD, 0.000003);
});

test("query 按 line / model 过滤", () => {
  const ledger = new UsageLedger({ path: join(sandbox(), "l.json") });
  ledger.record(entry({ line: "a", model: "m1" }));
  ledger.record(entry({ line: "b", model: "m2" }));
  assert.equal(ledger.query({ hours: 0, line: "a" }).length, 1);
  assert.equal(ledger.query({ hours: 0, model: "m2" }).length, 1);
  assert.equal(ledger.query({ hours: 0 }).length, 2);
});

test("query 按小时区间过滤", () => {
  const ledger = new UsageLedger({ path: join(sandbox(), "l.json") });
  ledger.record(entry({ ts: "2026-12-01T10:00:00Z" }));
  ledger.record(entry({ ts: "2026-12-02T10:00:00Z" }));
  const rows = ledger.query({ hours: 0, from: "2026-12-02T00", to: "2026-12-02T23" });
  assert.equal(rows.length, 1);
});

test("rank：按 cost / requests / tokens", () => {
  const ledger = new UsageLedger({ path: join(sandbox(), "l.json") });
  ledger.record(entry({ model: "cheap", costUSD: 0.001, promptTokens: 100 }));
  ledger.record(entry({ model: "pricey", costUSD: 0.5, promptTokens: 1 }));
  assert.equal(ledger.rank({ by: "cost", hours: 0 }).models[0].key, "pricey");
  assert.equal(ledger.rank({ by: "tokens", hours: 0 }).models[0].key, "cheap");
});

test("totals 汇总", () => {
  const ledger = new UsageLedger({ path: join(sandbox(), "l.json") });
  ledger.record(entry());
  ledger.record(entry({ promptTokens: 1, completionTokens: 2, costUSD: 0.5 }));
  const totals = ledger.totals({ hours: 0 });
  assert.equal(totals.requests, 2);
  assert.equal(totals.promptTokens, 11);
  assert.equal(totals.costUSD, 0.501);
});

test("save / load 往返", () => {
  const root = sandbox();
  const path = join(root, "l.json");
  const a = new UsageLedger({ path });
  a.record(entry());
  a.save();

  const b = new UsageLedger({ path }).load();
  assert.equal(b.totals({ hours: 0 }).requests, 1);
});

test("坏 JSON：备份并从空账本开始", () => {
  const root = sandbox();
  const path = join(root, "l.json");
  writeFileSync(path, "{broken", "utf8");
  const ledger = new UsageLedger({ path }).load();
  assert.deepEqual(ledger.state.hours, {});

  // 坏文件被改名备份（不是删掉），原路径暂时不存在，下次 save 会重建
  const backups = readdirSync(root).filter((name) => name.startsWith("l.json.corrupt."));
  assert.equal(backups.length, 1, "坏文件应该被备份而不是静默丢弃");
  assert.equal(readFileSync(join(root, backups[0]), "utf8"), "{broken");
});

test("backfill 幂等：跑两遍数字不变", () => {
  const root = sandbox();
  const jsonl = join(root, "usage.jsonl");
  writeFileSync(
    jsonl,
    [entry({ requestId: "r1" }), entry({ requestId: "r2", ts: "2026-12-03T21:05:00Z" })].map((r) => JSON.stringify(r)).join("\n"),
    "utf8",
  );
  const ledger = new UsageLedger({ path: join(root, "l.json") });
  const first = ledger.backfill(jsonl);
  assert.equal(first.processed, 2);
  const second = ledger.backfill(jsonl);
  assert.equal(second.processed, 0, "第二遍不该重复计数");
  assert.equal(ledger.totals({ hours: 0 }).requests, 2);
});

test("backfill 游标续跑只处理新增", () => {
  const root = sandbox();
  const jsonl = join(root, "usage.jsonl");
  writeFileSync(jsonl, JSON.stringify(entry({ requestId: "r1" })), "utf8");
  const ledger = new UsageLedger({ path: join(root, "l.json") });
  ledger.backfill(jsonl);

  writeFileSync(
    jsonl,
    [JSON.stringify(entry({ requestId: "r1" })), JSON.stringify(entry({ requestId: "r2", ts: "2026-12-03T21:10:00Z" }))].join("\n"),
    "utf8",
  );
  const second = ledger.backfill(jsonl);
  assert.equal(second.processed, 1);
  assert.equal(ledger.totals({ hours: 0 }).requests, 2);
});

test("backfill 跳过坏行", () => {
  const root = sandbox();
  const jsonl = join(root, "usage.jsonl");
  writeFileSync(jsonl, `${JSON.stringify(entry())}\n{broken\n`, "utf8");
  const result = new UsageLedger({ path: join(root, "l.json") }).backfill(jsonl);
  assert.equal(result.processed, 1);
  assert.equal(result.skipped, 1);
});

test("exportCsv 带 BOM 和表头", () => {
  const ledger = new UsageLedger({ path: join(sandbox(), "l.json") });
  ledger.record(entry());
  const csv = ledger.exportCsv(ledger.query({ hours: 0 }));
  assert.ok(csv.startsWith("\uFEFFhour,line,model"));
  assert.equal(csv.trimEnd().split("\n").length, 2);
});

test("exportCsv 转义逗号", () => {
  const ledger = new UsageLedger({ path: join(sandbox(), "l.json") });
  const csv = ledger.exportCsv([{ hour: "h", line: "a,b", model: "m", requests: 1, promptTokens: 0, completionTokens: 0, costUSD: 0 }]);
  assert.ok(csv.includes('"a,b"'));
});

test("空账本 query/totals 不炸", () => {
  const ledger = new UsageLedger({ path: join(sandbox(), "l.json") });
  assert.deepEqual(ledger.query({ hours: 0 }), []);
  assert.equal(ledger.totals({ hours: 0 }).requests, 0);
});
