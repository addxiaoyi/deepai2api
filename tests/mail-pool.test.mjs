// 邮箱池桥：stats 缓存、阈值判定、补货调用。

import { test } from "node:test";
import { readFileSync } from "node:fs";
import assert from "node:assert/strict";

import { createMailPool } from "../src/mail-pool.mjs";

function poolWith(handler) {
  const calls = [];
  const pool = createMailPool({
    repoRoot: ".",
    run: (args) => {
      calls.push(args.join(" "));
      return handler(args);
    },
  });
  return { pool, calls };
}

const okStats = (available, leased = 0) => () => ({
  status: 0,
  stdout: JSON.stringify({ ok: true, total: available + leased, available, leased, used: 0, disabled: 0 }),
  stderr: "",
});

test("stats 解析一行 JSON", () => {
  const { pool } = poolWith(okStats(3));
  const stats = pool.stats({ fresh: true });
  assert.equal(stats.ok, true);
  assert.equal(stats.available, 3);
});

test("stats 命中缓存", () => {
  const { pool, calls } = poolWith(okStats(2));
  pool.stats();
  const second = pool.stats();
  assert.equal(second.cached, true);
  assert.equal(calls.length, 1);
});

test("stats fresh 绕缓存", () => {
  const { pool, calls } = poolWith(okStats(2));
  pool.stats();
  pool.stats({ fresh: true });
  assert.equal(calls.length, 2);
});

test("CLI 失败返回 CLI_FAILED", () => {
  const { pool } = poolWith(() => ({ status: 2, stdout: "", stderr: "Traceback\nModuleNotFoundError: mailhub" }));
  const stats = pool.stats({ fresh: true });
  assert.equal(stats.ok, false);
  assert.equal(stats.code, "CLI_FAILED");
  assert.match(stats.error, /ModuleNotFoundError/);
});

test("空输出返回 NO_OUTPUT", () => {
  const { pool } = poolWith(() => ({ status: 0, stdout: "", stderr: "" }));
  assert.equal(pool.stats({ fresh: true }).code, "NO_OUTPUT");
});

test("坏 JSON 返回 NO_OUTPUT", () => {
  const { pool } = poolWith(() => ({ status: 0, stdout: "not json", stderr: "" }));
  assert.equal(pool.stats({ fresh: true }).code, "NO_OUTPUT");
});

test("runner 抛异常返回 SPAWN_FAILED", () => {
  const { pool } = poolWith(() => {
    throw new Error("ENOENT");
  });
  assert.equal(pool.stats({ fresh: true }).code, "SPAWN_FAILED");
});

test("replenish 够用时不调 CLI", () => {
  const { pool, calls } = poolWith(okStats(10));
  const result = pool.replenish({ target: 5 });
  assert.equal(result.needed, 0);
  // 只调了 stats，没有 replenish
  assert.equal(calls.length, 1);
});

test("replenish 把 leased 也算进可用量", () => {
  // available=2 + leased=3 = 5，target=5 → 不需要补
  const { pool, calls } = poolWith(okStats(2, 3));
  const result = pool.replenish({ target: 5 });
  assert.equal(result.needed, 0);
  assert.equal(calls.length, 1);
});

test("replenish 缺货时调用 CLI 并透传 target/batch", () => {
  const handler = (args) => {
    if (args.includes("stats")) return { status: 0, stdout: JSON.stringify({ ok: true, available: 1, leased: 0 }), stderr: "" };
    return { status: 0, stdout: JSON.stringify({ ok: true, added: 4, minted: 5, skipped: 1 }), stderr: "" };
  };
  const { pool, calls } = poolWith(handler);
  const result = pool.replenish({ target: 8, batch: 5 });
  assert.equal(result.ok, true);
  assert.equal(result.added, 4);
  assert.equal(result.needed, 7);
  assert.ok(calls.some((row) => row.includes("--target 8") && row.includes("--batch 5")));
});

test("replenish dry-run 带 --dry-run", () => {
  const handler = (args) => {
    if (args.includes("stats")) return { status: 0, stdout: JSON.stringify({ ok: true, available: 0, leased: 0 }), stderr: "" };
    return { status: 0, stdout: JSON.stringify({ ok: true, needed: 5, dryRun: true }), stderr: "" };
  };
  const { pool, calls } = poolWith(handler);
  pool.replenish({ target: 5, dryRun: true });
  assert.ok(calls.some((row) => row.includes("--dry-run")));
});

test("replenish 在 stats 失败时直接返回错误", () => {
  const { pool } = poolWith(() => ({ status: 1, stdout: "", stderr: "boom" }));
  const result = pool.replenish({ target: 5 });
  assert.equal(result.ok, false);
  assert.equal(result.stage, "stats");
  assert.equal(result.code, "CLI_FAILED", "保留底层 code，别糊成统一错误");
});

test("check 只看阈值不补货", () => {
  const { pool, calls } = poolWith(okStats(2));
  const result = pool.check({ target: 10 });
  assert.equal(result.ok, true);
  assert.equal(result.usable, 2);
  assert.equal(result.shortfall, 8);
  assert.equal(calls.length, 1);
});

test("check 够用时 shortfall 为 0", () => {
  const { pool } = poolWith(okStats(20));
  assert.equal(pool.check({ target: 10 }).shortfall, 0);
});

test("check stats 失败时带 target 返回", () => {
  const { pool } = poolWith(() => ({ status: 1, stdout: "", stderr: "x" }));
  const result = pool.check({ target: 7 });
  assert.equal(result.ok, false);
  assert.equal(result.target, 7);
});

test("解释器按平台选（Windows=python / Linux=python3）", () => {
  // 服务器上只有 python3，写死 python 会 ENOENT，接口返回 503 但池其实是好的
  const expected = process.platform === "win32" ? "python" : "python3";
  const source = readFileSync(new URL("../src/mail-pool.mjs", import.meta.url), "utf8");
  assert.ok(source.includes(`process.platform === "win32" ? "python" : "python3"`), "应保留平台分支");
  assert.ok(source.includes("DCG_PYTHON"), "应允许用环境变量覆盖");
  assert.ok(expected === "python" || expected === "python3");
});
