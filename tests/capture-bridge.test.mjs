// 抓包桥：会话生命周期、脱敏、HAR、API 候选提炼。

import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, readdirSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { CaptureError, CaptureSession, buildHar, extractApiCandidates, normalizePath, redactHeaders, sha256, summarizeHar } from "../src/capture-bridge.mjs";

function fakeConnect() {
  const handlers = {};
  let closed = 0;
  return {
    handlers,
    get closed() {
      return closed;
    },
    factory: async () => ({
      on(event, cb) {
        (handlers[event] ??= []).push(cb);
      },
      async send() {},
      async close() {
        closed += 1;
      },
    }),
    emit(event, payload) {
      for (const cb of handlers[event] ?? []) cb(payload);
    },
  };
}

test("redactHeaders 只保留敏感头的名字", () => {
  const out = redactHeaders({ Authorization: "Bearer abc", Cookie: "sid=1", Accept: "json" });
  assert.equal(out.Authorization, "***");
  assert.equal(out.Cookie, "***");
  assert.equal(out.Accept, "json");
});

test("sha256 稳定", () => {
  assert.equal(sha256("x"), sha256("x"));
  assert.notEqual(sha256("x"), sha256("y"));
});

test("start 需要 connect", async () => {
  const session = new CaptureSession({ outDir: mkdtempSync(join(tmpdir(), "cap-")) });
  await assert.rejects(() => session.start({}), CaptureError);
});

test("重复 start 抛错", async () => {
  const fake = fakeConnect();
  const session = new CaptureSession({ outDir: mkdtempSync(join(tmpdir(), "cap-")), connect: fake.factory });
  await session.start({});
  await assert.rejects(() => session.start({}), /已经启动/);
  await session.stop();
});

test("start 返回 sessionId 和目录", async () => {
  const root = mkdtempSync(join(tmpdir(), "cap-"));
  const fake = fakeConnect();
  const session = new CaptureSession({ outDir: root, connect: fake.factory });
  const info = await session.start({ url: "https://x.test" });
  assert.ok(info.sessionId.startsWith("cap-"));
  assert.ok(info.outDir.includes(info.sessionId));
  await session.stop();
});

test("请求落盘且敏感头脱敏", async () => {
  const root = mkdtempSync(join(tmpdir(), "cap-"));
  const fake = fakeConnect();
  const session = new CaptureSession({ outDir: root, connect: fake.factory });
  await session.start({});
  fake.emit("request", {
    method: "post",
    url: "https://x.test/api/login",
    status: 200,
    mimeType: "application/json",
    requestHeaders: { authorization: "Bearer secret", accept: "*/*" },
    size: 12,
  });
  const stats = await session.stop();
  const lines = readFileSync(stats.requestsPath, "utf8").trim().split("\n");
  assert.equal(lines.length, 1);
  const row = JSON.parse(lines[0]);
  assert.equal(row.method, "POST");
  assert.equal(row.requestHeaders.authorization, "***");
  assert.ok(!JSON.stringify(row).includes("Bearer secret"));
});

test("脚本按 sha256 去重", async () => {
  const root = mkdtempSync(join(tmpdir(), "cap-"));
  const fake = fakeConnect();
  const session = new CaptureSession({ outDir: root, connect: fake.factory });
  await session.start({});
  fake.emit("script", { url: "a.js", source: "console.log(1)" });
  fake.emit("script", { url: "b.js", source: "console.log(1)" });
  const stats = await session.stop();
  assert.equal(stats.scripts, 1);
  assert.equal(readdirSync(join(stats.dir, "scripts")).length, 1);
});

test("stop 幂等", async () => {
  const fake = fakeConnect();
  const session = new CaptureSession({ outDir: mkdtempSync(join(tmpdir(), "cap-")), connect: fake.factory });
  await session.start({});
  const a = await session.stop();
  const b = await session.stop();
  assert.equal(a.requests, b.requests);
  assert.equal(a.dir, b.dir);
});

test("stop 会关闭连接", async () => {
  const fake = fakeConnect();
  const session = new CaptureSession({ outDir: mkdtempSync(join(tmpdir(), "cap-")), connect: fake.factory });
  await session.start({});
  await session.stop();
  assert.equal(fake.closed, 1);
});

test("空会话也能 stop", async () => {
  const fake = fakeConnect();
  const session = new CaptureSession({ outDir: mkdtempSync(join(tmpdir(), "cap-")), connect: fake.factory });
  await session.start({});
  const stats = await session.stop();
  assert.equal(stats.requests, 0);
  assert.equal(stats.scripts, 0);
});

test("buildHar 结构合法", () => {
  const har = buildHar([
    { ts: Date.now(), method: "GET", url: "https://x.test/a", status: 200, requestHeaders: {}, responseHeaders: {}, size: 1, mimeType: "text/plain" },
  ]);
  assert.equal(har.log.version, "1.2");
  assert.equal(har.log.entries.length, 1);
  assert.equal(har.log.entries[0].request.method, "GET");
});

test("summarizeHar 聚合 host 与 endpoint", () => {
  const requests = [
    { ts: 1, method: "GET", url: "https://a.test/x", status: 200 },
    { ts: 2, method: "GET", url: "https://a.test/y", status: 200 },
    { ts: 3, method: "POST", url: "https://b.test/z", status: 500 },
  ];
  const har = buildHar(requests);
  const summary = summarizeHar(har);
  assert.equal(summary.count, 3);
  assert.equal(summary.hosts[0].host, "a.test");
  assert.equal(summary.hosts[0].count, 2);
});

test("normalizePath 归一数字段与 uuid", () => {
  assert.equal(normalizePath("/api/users/123/posts/456"), "/api/users/:id/posts/:id");
  assert.equal(normalizePath("/api/u/550e8400-e29b-41d4-a716-446655440000"), "/api/u/:id");
});

test("extractApiCandidates 过滤静态资源并排序", () => {
  const entries = [
    { request: { method: "GET", url: "https://x.test/static/app.js" }, response: { content: { mimeType: "text/javascript" } } },
    { request: { method: "GET", url: "https://x.test/api/users/1" }, response: { content: { mimeType: "application/json" } } },
    { request: { method: "GET", url: "https://x.test/api/users/2" }, response: { content: { mimeType: "application/json" } } },
    { request: { method: "POST", url: "https://x.test/api/login" }, response: { content: { mimeType: "application/json" } } },
  ];
  const rows = extractApiCandidates(entries);
  assert.equal(rows[0].path, "/api/users/:id");
  assert.equal(rows[0].count, 2);
  assert.ok(rows.some((row) => row.path === "/api/login" && row.method === "POST"));
  assert.ok(!rows.some((row) => row.path.includes("app.js")));
});

test("extractApiCandidates 空输入", () => {
  assert.deepEqual(extractApiCandidates([]), []);
});
