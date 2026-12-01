// 运维与回归：`/readyz` `/metrics` 的行为。
//
// 这两个端点是监控接进来的入口，坏了不会有人立刻发现，所以固定住。

import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { loadConfig } from "../src/config.mjs";
import { Store } from "../src/store.mjs";
import { createGateway } from "../src/server.mjs";

const admin = { Authorization: "Bearer test-token" };

async function withServer(run) {
  const dir = mkdtempSync(join(tmpdir(), "ops-"));
  const config = loadConfig(["--port", "18790", "--token", "test-token"]);
  config.dataDir = dir;
  const store = Store.at(dir);
  const lane = {
    base: "http://127.0.0.1:1",
    instance: "test",
    getCatalog: async () => [],
    getAllowance: async () => null,
    checkInFor: () => null,
  };
  const scheduler = { candidates: () => [], record: () => {}, pin: () => {}, status: () => ({}) };
  const gateway = createGateway({ config, lane, store, scheduler, log: () => {} });
  await new Promise((resolve) => gateway.server.listen(0, "127.0.0.1", resolve));
  const base = `http://127.0.0.1:${gateway.server.address().port}`;
  try {
    await run({ base, store });
  } finally {
    await new Promise((resolve) => gateway.server.close(resolve));
    store.flush?.();
  }
}

test("readyz 在没有 Key 时返回 503，并说明缺什么", async () => {
  await withServer(async ({ base }) => {
    const res = await fetch(`${base}/readyz`, { headers: admin });
    assert.equal(res.status, 503, "没有 Key 时不该说就绪");
    const body = await res.json();
    assert.equal(body.ok, false);
    assert.equal(body.checks.keys.ok, false);
    assert.equal(body.checks.keys.count, 0);
    assert.equal(body.checks.dataDir.ok, true, "数据目录必须可写");
  });
});

test("readyz 在签发 Key 后变成 200", async () => {
  await withServer(async ({ base }) => {
    const created = await fetch(`${base}/api/admin/keys`, {
      method: "POST",
      headers: { ...admin, "Content-Type": "application/json" },
      body: JSON.stringify({ label: "probe" }),
    });
    assert.equal(created.status, 201);

    const res = await fetch(`${base}/readyz`, { headers: admin });
    assert.equal(res.status, 200);
    const body = await res.json();
    assert.equal(body.ok, true);
    assert.equal(body.checks.keys.count, 1);
  });
});

test("metrics 输出 Prometheus 文本格式", async () => {
  await withServer(async ({ base }) => {
    const res = await fetch(`${base}/metrics`, { headers: admin });
    assert.equal(res.status, 200);
    assert.match(res.headers.get("content-type") ?? "", /text\/plain/);
    const text = await res.text();

    // 必须有 TYPE / HELP 声明，否则 Prometheus 会当成无效样本
    assert.match(text, /# TYPE dcg_line_accounts gauge/);
    assert.match(text, /# TYPE dcg_gateway_keys gauge/);
    assert.match(text, /dcg_gateway_keys \d+/);
    // 每条线一行，标签带 line
    assert.match(text, /dcg_line_accounts\{line="agnes"\} \d+/);
  });
});

test("metrics 需要鉴权", async () => {
  await withServer(async ({ base }) => {
    const res = await fetch(`${base}/metrics`);
    assert.equal(res.status, 401);
  });
});

test("健康检查不需要鉴权（给探针用）", async () => {
  await withServer(async ({ base }) => {
    for (const path of ["/health", "/healthz", "/readyz"]) {
      const res = await fetch(`${base}${path}`);
      assert.notEqual(res.status, 401, `${path} 不该要求鉴权`);
    }
  });
});