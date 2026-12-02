// 跨进程写号池不能互相覆盖。
//
// 这是真会丢号的地方：网关主进程在 recordResult，注册 worker 同时回推新号，
// 裸写的话后写的那个把先写的整个覆盖——刚注册成功的账号直接消失。

import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { LinePool, defineLine, mergeLineAccounts } from "../src/openai-lines.mjs";

const line = defineLine({ id: "lock", name: "Lock" });

function poolAt(dir) {
  return new LinePool(line, join(dir, "pool.json"), { flushDelayMs: 0 });
}

test("两个池实例写同一文件，各自的号都不丢", () => {
  const dir = mkdtempSync(join(tmpdir(), "pool-lock-"));
  const a = poolAt(dir);
  const b = poolAt(dir);

  a.add({ email: "a@x.c", apiKey: "sk-a" });
  b.add({ email: "b@x.c", apiKey: "sk-b" });

  const disk = JSON.parse(readFileSync(join(dir, "pool.json"), "utf8"));
  const emails = disk.accounts.map((row) => row.email).sort();
  assert.deepEqual(emails, ["a@x.c", "b@x.c"], "B 写入时应该把 A 的号合并进来");
});

test("一个池删号，另一个池的写不会把它复活", () => {
  const dir = mkdtempSync(join(tmpdir(), "pool-lock-"));
  const a = poolAt(dir);
  const { account } = a.add({ email: "keep@x.c", apiKey: "sk-keep" });
  const gone = a.add({ email: "gone@x.c", apiKey: "sk-gone" }).account;

  const b = poolAt(dir);
  a.remove(gone.id);
  // b 还持有旧快照，它写盘时不能把 gone 带回来
  b.recordResult(account.id, { ok: true });
  b.flush();

  const disk = JSON.parse(readFileSync(join(dir, "pool.json"), "utf8"));
  const emails = disk.accounts.map((row) => row.email);
  assert.ok(emails.includes("keep@x.c"));
  assert.ok(!emails.includes("gone@x.c"), "被删的号不该被旧快照复活");
});

test("并发计数取最大值，不会被合并抹小", () => {
  const merged = mergeLineAccounts(
    [{ id: "1", email: "a@x.c", apiKey: "k", requests: 10, failures: 2, updatedAt: "2026-01-01T00:00:10Z" }],
    [{ id: "1", email: "a@x.c", apiKey: "k", requests: 5, failures: 1, updatedAt: "2026-01-01T00:00:05Z" }],
  );
  assert.equal(merged.length, 1);
  assert.equal(merged[0].requests, 10);
  assert.equal(merged[0].failures, 2);
});

test("同一 apiKey 出现两次时只留一个", () => {
  const merged = mergeLineAccounts(
    [
      { id: "1", email: "a@x.c", apiKey: "dup", updatedAt: "2026-01-01T00:00:05Z" },
      { id: "2", email: "b@x.c", apiKey: "dup", updatedAt: "2026-01-01T00:00:09Z" },
    ],
    [],
  );
  assert.equal(merged.length, 1);
  assert.equal(merged[0].id, "2", "新的赢");
});

test("磁盘上没有的本地号要保留（刚注册的）", () => {
  const merged = mergeLineAccounts(
    [{ id: "new", email: "n@x.c", apiKey: "sk-n" }],
    [{ id: "old", email: "o@x.c", apiKey: "sk-o" }],
  );
  assert.equal(merged.length, 2);
});

test("锁被占满时 flush 返回 false 且保留脏标记", () => {
  const dir = mkdtempSync(join(tmpdir(), "pool-lock-"));
  // 这个池子用延迟写，才能人为制造「脏但没写」的状态
  const pool = new LinePool(line, join(dir, "pool.json"), { flushDelayMs: 60_000 });
  const { account } = pool.add({ email: "a@x.c", apiKey: "sk-a" });
  pool.flush();
  pool.recordResult(account.id, { ok: true });
  assert.equal(pool.dirty, true);

  // 人为制造一个不过期的锁（pid 是自己，所以不会被当成崩溃残留回收）
  writeFileSync(join(dir, "pool.json.lock"), JSON.stringify({ pid: process.pid, at: Date.now() }));
  const wrote = pool.flush();
  assert.equal(wrote, false, "拿不到锁就不该写");
  assert.equal(pool.dirty, true, "脏标记要留着，下一轮重试");
});
