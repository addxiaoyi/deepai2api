// 写盘合并的回归测试。
//
// 优化前 recordResult 每次请求同步 writeFileSync + renameSync，实测
// 100 个号时单次 2.7ms，单进程上限被压到约 377 请求/秒。
// 改成 100ms 合并写之后必须保证：
//   1. 结构性变更（增删号）仍然立即落盘
//   2. 统计类变更在 flush 后能读到
//   3. 高频调用不再同步写盘

import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, existsSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { LinePool, defineLine } from "../src/openai-lines.mjs";

const line = defineLine({ id: "perf", name: "Perf" });

function makePool() {
  const dir = mkdtempSync(join(tmpdir(), "pool-flush-"));
  return { pool: new LinePool(line, join(dir, "pool.json")), path: join(dir, "pool.json") };
}

test("add 立即落盘（不等 100ms）", () => {
  const { pool, path } = makePool();
  pool.add({ email: "a@b.c", apiKey: "sk-a" });
  assert.equal(existsSync(path), true, "add 之后文件必须已经存在");
  const disk = JSON.parse(readFileSync(path, "utf8"));
  assert.equal(disk.accounts.length, 1);
});

test("remove 立即落盘", () => {
  const { pool, path } = makePool();
  const { account } = pool.add({ email: "a@b.c", apiKey: "sk-a" });
  pool.remove(account.id);
  assert.equal(JSON.parse(readFileSync(path, "utf8")).accounts.length, 0);
});

test("update 立即落盘", () => {
  const { pool, path } = makePool();
  const { account } = pool.add({ email: "a@b.c", apiKey: "sk-a" });
  pool.update(account.id, { status: "disabled" });
  assert.equal(JSON.parse(readFileSync(path, "utf8")).accounts[0].status, "disabled");
});

test("recordResult 是延迟写，flush 后能读到", () => {
  const { pool, path } = makePool();
  const { account } = pool.add({ email: "a@b.c", apiKey: "sk-a" });
  pool.recordResult(account.id, { ok: true });

  // 内存里立刻可见
  assert.equal(pool.getAccount(account.id).requests, 1);
  // flush 之前盘上还是 0
  const before = JSON.parse(readFileSync(path, "utf8"));
  assert.equal(before.accounts[0].requests, 0, "不该同步写");

  pool.flush();
  const after = JSON.parse(readFileSync(path, "utf8"));
  assert.equal(after.accounts[0].requests, 1);
});

test("flush 可重复调用且不重复写", () => {
  const { pool } = makePool();
  pool.add({ email: "a@b.c", apiKey: "sk-a" });
  assert.equal(pool.flush(), false, "没有脏数据时不该写");
});

test("500 次 recordResult 不产生 500 次同步写", () => {
  const { pool } = makePool();
  const { account } = pool.add({ email: "a@b.c", apiKey: "sk-a" });
  const started = process.hrtime.bigint();
  for (let i = 0; i < 500; i++) pool.recordResult(account.id, { ok: true });
  const ms = Number(process.hrtime.bigint() - started) / 1e6;

  // 优化前 500 次约 1500ms；合并写后应该远低于 100ms
  assert.ok(ms < 200, `500 次 recordResult 用了 ${ms.toFixed(1)}ms，仍然太慢`);
  assert.equal(pool.getAccount(account.id).requests, 500);
  pool.flush();
});

test("flushDelayMs=0 时退回同步写（给测试和导出用）", () => {
  const dir = mkdtempSync(join(tmpdir(), "pool-sync-"));
  const path = join(dir, "pool.json");
  const pool = new LinePool(line, path, { flushDelayMs: 0 });
  const { account } = pool.add({ email: "a@b.c", apiKey: "sk-a" });
  pool.recordResult(account.id, { ok: true });
  assert.equal(JSON.parse(readFileSync(path, "utf8")).accounts[0].requests, 1);
});
