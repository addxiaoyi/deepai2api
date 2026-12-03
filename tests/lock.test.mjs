// 跨进程文件锁：不能把「刚创建还没写内容」的活锁当成崩溃残留删掉。

import { test } from "node:test";
import assert from "node:assert/strict";
import { existsSync, mkdtempSync, readFileSync, utimesSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { lockPathFor, withFileLock } from "../src/lock.mjs";

function sandbox() {
  const root = mkdtempSync(join(tmpdir(), "lock-"));
  return join(root, "state.json");
}

test("拿到锁时执行回调", () => {
  const target = sandbox();
  const result = withFileLock(target, () => 42);
  assert.equal(result.ok, true);
  assert.equal(result.value, 42);
});

test("执行完锁文件被删掉", () => {
  const target = sandbox();
  withFileLock(target, () => 1);
  assert.equal(existsSync(lockPathFor(target)), false);
});

test("回调抛异常也会释放锁", () => {
  const target = sandbox();
  const result = withFileLock(target, () => {
    throw new Error("boom");
  });
  assert.equal(result.ok, false);
  assert.equal(existsSync(lockPathFor(target)), false);
});

test("锁被同进程占用时等待超时返回 busy", () => {
  const target = sandbox();
  // 手工造一把「活着」的锁（当前 pid）
  writeFileSync(lockPathFor(target), JSON.stringify({ pid: process.pid, at: Date.now() }));
  const result = withFileLock(target, () => 1, { timeoutMs: 120 });
  assert.equal(result.ok, false);
  assert.equal(result.reason, "busy");
});

test("空的锁文件不会被当成崩溃残留立刻删掉", () => {
  const target = sandbox();
  // 这正是 bug 现场：持有者 openSync("wx") 之后、writeSync 之前，文件是空的。
  // 以前这里会被 unlink，导致两个进程同时进临界区。
  writeFileSync(lockPathFor(target), "");
  const result = withFileLock(target, () => 1, { timeoutMs: 120 });
  assert.equal(result.ok, false, "空但年轻的锁仍然算被占用");
  assert.equal(result.reason, "busy");
  assert.equal(existsSync(lockPathFor(target)), true, "不该把别人的活锁删掉");
});

test("足够老的锁才会被回收", () => {
  const target = sandbox();
  writeFileSync(lockPathFor(target), "");
  // 把 mtime 推到很久以前
  const old = new Date(Date.now() - 60_000);
  utimesSync(lockPathFor(target), old, old);

  const result = withFileLock(target, () => "reclaimed", { timeoutMs: 500, staleMs: 1000 });
  assert.equal(result.ok, true);
  assert.equal(result.value, "reclaimed");
});

test("死进程的锁会被回收", () => {
  const target = sandbox();
  writeFileSync(lockPathFor(target), JSON.stringify({ pid: 999999, at: Date.now() - 60_000 }));
  const old = new Date(Date.now() - 60_000);
  utimesSync(lockPathFor(target), old, old);

  const result = withFileLock(target, () => "ok", { timeoutMs: 500, staleMs: 1000 });
  assert.equal(result.ok, true);
});

test("并发调用不会互相覆盖", async () => {
  const target = sandbox();
  writeFileSync(target, "0", "utf8");
  const increment = () =>
    new Promise((resolve) => {
      setImmediate(() => {
        const result = withFileLock(target, () => {
          const value = Number(readFileSync(target, "utf8"));
          writeFileSync(target, String(value + 1), "utf8");
          return value + 1;
        });
        resolve(result.ok);
      });
    });
  await Promise.all(Array.from({ length: 20 }, increment));
  assert.equal(readFileSync(target, "utf8"), "20");
});
