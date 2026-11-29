// /api/admin/introspect：把定时任务落的快照/diff/overlay 暴露成只读接口。
import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { loadConfig } from "../src/config.mjs";
import { Store } from "../src/store.mjs";
import { createGateway } from "../src/server.mjs";

const admin = { Authorization: "Bearer test-token" };

async function withServer(run) {
  const dir = mkdtempSync(join(tmpdir(), "intr-api-"));
  const config = loadConfig(["--port", "18782", "--token", "test-token"]);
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

function seed(dir) {
  const out = join(dir, "introspect");
  mkdirSync(out, { recursive: true });
  writeFileSync(
    join(out, "jevai.json"),
    JSON.stringify({ schema: "dcg.introspect@1", line: "jevai", at: "2026-11-27T00:00:00Z", counts: { apis: 2, headers: 12, sitekeys: 0 } }),
  );
  writeFileSync(
    join(out, "jevai-drift.json"),
    JSON.stringify({
      line: "jevai",
      diff: { changed: true },
      actions: [{ kind: "add-candidates", auto: true, reason: "上游新增接口" }],
      applied: { candidates: 3, applied: 1 },
    }),
  );
  writeFileSync(
    join(out, "jevai-overlay.json"),
    JSON.stringify({ schema: "dcg.introspect-overlay@1", line: "jevai", candidates: ["/api/keys", "/api/user/api-keys"] }),
  );
}

test("introspect endpoint reports snapshots, drift and overlay", async () => {
  await withServer(async ({ base, dir }) => {
    seed(dir);
    const body = await (await fetch(`${base}/api/admin/introspect`, { headers: admin })).json();
    assert.equal(body.ok, true);

    const jevai = body.lines.find((row) => row.line === "jevai");
    assert.equal(jevai.snapshotAt, "2026-11-27T00:00:00Z");
    assert.equal(jevai.counts.apis, 2);
    assert.equal(jevai.changed, true);
    assert.equal(jevai.actions[0].kind, "add-candidates");
    assert.equal(jevai.actions[0].auto, true);
    assert.deepEqual(jevai.candidates, ["/api/keys", "/api/user/api-keys"]);
    assert.ok(body.drifted.includes("jevai"));

    // 没有快照的线返回 null，但不能 500
    const other = body.lines.find((row) => row.line === "agnes");
    assert.equal(other.snapshotAt, null);
    assert.equal(other.changed, false);
  });
});

test("introspect endpoint can filter to one line", async () => {
  await withServer(async ({ base, dir }) => {
    seed(dir);
    const body = await (await fetch(`${base}/api/admin/introspect?line=jevai`, { headers: admin })).json();
    assert.equal(body.lines.length, 1);
    assert.equal(body.lines[0].line, "jevai");
  });
});

test("introspect endpoint requires the admin token", async () => {
  await withServer(async ({ base }) => {
    const res = await fetch(`${base}/api/admin/introspect`);
    assert.equal(res.status, 401);
  });
});
