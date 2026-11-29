// AWS Quick 会话池 + 中继：池语义、脱敏、探活、管理面、无反代模型面。
import { test } from "node:test";
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { loadConfig } from "../src/config.mjs";
import { Store } from "../src/store.mjs";
import { createGateway } from "../src/server.mjs";
import { LINE, OUTPOST_DEFAULT, at as openPool, probeSession, sessionSummary } from "../src/quickwork-pool.mjs";

const admin = { Authorization: "Bearer test-token" };
const json = { "Content-Type": "application/json" };
const TOKEN = "eyJhbGciOiJIUzI1NiJ9.quick.token.payload";

async function withServer(run) {
  const dir = mkdtempSync(join(tmpdir(), "quickwork-"));
  const config = loadConfig(["--port", "18781", "--token", "test-token"]);
  config.dataDir = dir;
  const store = Store.at(dir);
  const lane = { base: "http://127.0.0.1:1", instance: "test", getCatalog: async () => [], getAllowance: async () => null, checkInFor: () => null };
  const scheduler = { candidates: () => [], record: () => {}, pin: () => {}, status: () => ({}) };
  const gateway = createGateway({ config, lane, store, scheduler, log: () => {} });
  await new Promise((resolve) => gateway.server.listen(0, "127.0.0.1", resolve));
  const base = `http://127.0.0.1:${gateway.server.address().port}`;
  try {
    await run({ base, dir });
  } finally {
    await new Promise((resolve) => gateway.server.close(resolve));
    store.flush?.();
  }
}

test("LINE is a session pool with no models and no signup", () => {
  assert.equal(LINE.id, "quickwork");
  assert.equal(LINE.kind, "session-pool");
  assert.equal(LINE.apiBase, OUTPOST_DEFAULT);
  assert.deepEqual(LINE.models, []);
  assert.ok(LINE.note.includes("无注册入口"));
});

test("sessionSummary counts healthy and outposts", () => {
  const dir = mkdtempSync(join(tmpdir(), "qw-pool-"));
  const pool = openPool(dir);
  pool.add({ email: "a", name: "laptop", apiKey: "t1", outpost: "http://127.0.0.1:8780" });
  pool.add({ email: "b", name: "desktop", apiKey: "t2", outpost: "http://127.0.0.1:8781" });
  const summary = sessionSummary(pool);
  assert.equal(summary.total, 2);
  assert.equal(summary.healthy, 2);
  assert.equal(summary.outposts, 2);
});

test("status reports that signup is unavailable", async () => {
  await withServer(async ({ base }) => {
    const body = await (await fetch(`${base}/api/admin/quickwork/status`, { headers: admin })).json();
    assert.equal(body.ok, true);
    assert.equal(body.signupAvailable, false);
    assert.match(body.note, /SSO/);
    assert.equal(body.outpostDefault, OUTPOST_DEFAULT);
  });
});

test("import stores a session and masks the token", async () => {
  await withServer(async ({ base }) => {
    const res = await fetch(`${base}/api/admin/quickwork/pool/import`, {
      method: "POST",
      headers: { ...admin, ...json },
      body: JSON.stringify({ label: "laptop", apiKey: TOKEN, outpost: "http://127.0.0.1:8780" }),
    });
    assert.equal(res.status, 201);
    const body = await res.json();
    assert.equal(body.created, true);
    assert.equal(body.session.tokenPreview.endsWith("load"), true);
    assert.ok(!JSON.stringify(body).includes(TOKEN), "不能回显完整 token");

    const pool = await (await fetch(`${base}/api/admin/quickwork/pool`, { headers: admin })).json();
    assert.equal(pool.stats.total, 1);
    assert.ok(!JSON.stringify(pool).includes(TOKEN));
  });
});

test("import rejects a missing token", async () => {
  await withServer(async ({ base }) => {
    const res = await fetch(`${base}/api/admin/quickwork/pool/import`, {
      method: "POST",
      headers: { ...admin, ...json },
      body: JSON.stringify({ label: "x" }),
    });
    assert.equal(res.status, 400);
  });
});

test("relay says no session when the pool is empty", async () => {
  await withServer(async ({ base }) => {
    const res = await fetch(`${base}/quickwork/v1/chat/completions`, {
      method: "POST",
      headers: { ...admin, ...json },
      body: JSON.stringify({ messages: [] }),
    });
    // 池子空：鉴权通过后应明确回 503 no_session（而不是 404/500）
    assert.equal(res.status, 503);
    const body = await res.json();
    assert.equal(body.error.code, "no_session");
  });
});

test("probeSession hits the local outpost routes", async () => {
  const hits = [];
  const outpost = createServer((req, res) => {
    hits.push(req.url ?? "");
    if (req.headers.authorization !== `Bearer ${TOKEN}`) {
      res.writeHead(401).end("{}");
      return;
    }
    res.writeHead(req.url === "/local/invoke_tool" ? 200 : 404, { "Content-Type": "application/json" });
    res.end("{}");
  });
  await new Promise((resolve) => outpost.listen(0, "127.0.0.1", resolve));
  const port = outpost.address().port;
  try {
    const info = await probeSession({ apiKey: TOKEN, outpost: `http://127.0.0.1:${port}` });
    assert.equal(info.reachable, true);
    assert.equal(info.authorized, true);
    assert.equal(info.ok, true);
    assert.ok(hits.includes("/local/invoke_tool"));

    const bad = await probeSession({ apiKey: "wrong", outpost: `http://127.0.0.1:${port}` });
    assert.equal(bad.authorized, false);
    assert.equal(bad.ok, false);
  } finally {
    await new Promise((resolve) => outpost.close(() => resolve()));
  }
});
