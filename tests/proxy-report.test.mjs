// 代理报告回写：把注册机的真实使用结果灌回池里。

import { test } from "node:test";
import assert from "node:assert/strict";
import { appendFileSync, existsSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { ProxyPool } from "../src/proxy-pool.mjs";
import { ingestProxyReport, proxyReportPath } from "../src/proxy-report.mjs";

function sandbox() {
  const root = mkdtempSync(join(tmpdir(), "prep-"));
  const pool = new ProxyPool({ path: join(root, "data", "proxy-pool.json") });
  pool.addMany([
    { protocol: "http", host: "1.1.1.1", port: 8080 },
    { protocol: "http", host: "2.2.2.2", port: 8080 },
  ]);
  return { root, pool };
}

function write(root, rows) {
  const file = proxyReportPath(root);
  for (const row of rows) appendFileSync(file, `${JSON.stringify(row)}\n`, "utf8");
  return file;
}

test("没有报告文件时什么都不做", () => {
  const { root, pool } = sandbox();
  const result = ingestProxyReport(root, pool);
  assert.deepEqual(result, { processed: 0, okCount: 0, failed: 0, ignored: 0, truncated: false });
});

test("空文件也不做", () => {
  const { root, pool } = sandbox();
  writeFileSync(proxyReportPath(root), "", "utf8");
  assert.equal(ingestProxyReport(root, pool).processed, 0);
});

test("成功报告让代理保持健康", () => {
  const { root, pool } = sandbox();
  write(root, [{ proxy: "http://1.1.1.1:8080", ok: true, status: 200 }]);
  const result = ingestProxyReport(root, pool);
  assert.equal(result.processed, 1);
  assert.equal(result.okCount, 1);
  const row = pool.list().find((p) => p.host === "1.1.1.1");
  assert.notEqual(row.healthy, false);
});

test("失败报告累加失败次数", () => {
  const { root, pool } = sandbox();
  write(root, [
    { proxy: "http://1.1.1.1:8080", ok: false, error: "ECONNRESET" },
    { proxy: "http://1.1.1.1:8080", ok: false, error: "ECONNRESET" },
    { proxy: "http://1.1.1.1:8080", ok: false, error: "ECONNRESET" },
  ]);
  const result = ingestProxyReport(root, pool);
  assert.equal(result.failed, 3);
  const row = pool.list().find((p) => p.host === "1.1.1.1");
  assert.equal(row.healthy, false, "连续三次失败应该降级");
});

test("处理完文件被清空（幂等）", () => {
  const { root, pool } = sandbox();
  const file = write(root, [{ proxy: "http://1.1.1.1:8080", ok: true }]);
  ingestProxyReport(root, pool);
  assert.equal(readFileSync(file, "utf8"), "");
  const second = ingestProxyReport(root, pool);
  assert.equal(second.processed, 0, "第二遍不该重复应用");
});

test("坏行被跳过，不影响其它行", () => {
  const { root, pool } = sandbox();
  const file = proxyReportPath(root);
  appendFileSync(file, '{broken\n', "utf8");
  appendFileSync(file, `${JSON.stringify({ proxy: "http://2.2.2.2:8080", ok: true })}\n`, "utf8");
  const result = ingestProxyReport(root, pool);
  assert.equal(result.processed, 1);
});

test("没有 proxy 字段的行被忽略", () => {
  const { root, pool } = sandbox();
  write(root, [{ ok: true }, { proxy: "", ok: true }]);
  assert.equal(ingestProxyReport(root, pool).processed, 0);
});

test("报告里的代理不在池里也不报错", () => {
  const { root, pool } = sandbox();
  write(root, [{ proxy: "http://9.9.9.9:1", ok: false, error: "x" }]);
  const result = ingestProxyReport(root, pool);
  assert.equal(result.processed, 0, "池里没有的代理不该算处理过");
  assert.equal(result.ignored, 1);
});

test("truncate 标记为 true", () => {
  const { root, pool } = sandbox();
  write(root, [{ proxy: "http://1.1.1.1:8080", ok: true }]);
  assert.equal(ingestProxyReport(root, pool).truncated, true);
});

test("锁文件在处理后被清掉", () => {
  const { root, pool } = sandbox();
  write(root, [{ proxy: "http://1.1.1.1:8080", ok: true }]);
  ingestProxyReport(root, pool);
  assert.equal(existsSync(`${proxyReportPath(root)}.lock`), false);
});
