// 全链路仿真：注册 → 入池 → 出 Key → 反代 → 观测 → 回收
//
// 真的起一个 mock 上游（不是打桩函数），把 DEEPAI_RELAY_MOCK 指向它，
// 然后跑完每条线从 import 到 delete 的完整闭环，验证：
//
//   1. 入池后池里能查到，且池视图不泄露上游 Key
//   2. 入池同时签发的网关 Key 能通过反代鉴权
//   3. 请求真的发到了上游，且带上正确的 Authorization（匿名线不带）
//   4. 路径没有被拼错（双斜杠那类 bug）
//   5. 请求计数、Key 列表、导出文件都对得上
//   6. 删号后池子回到 0
//
// 这套跑通 = 除了"真去注册"之外的链路全部闭合。

import { test } from "node:test";
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { existsSync, mkdtempSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

// 必须在 import server 之前设置：defineLine 在模块加载时读这个变量
const mock = createServer();
await new Promise((resolve) => mock.listen(0, "127.0.0.1", resolve));
const mockBase = `http://127.0.0.1:${mock.address().port}`;
process.env.DEEPAI_RELAY_MOCK = mockBase;

const { loadConfig } = await import("../src/config.mjs");
const { Store } = await import("../src/store.mjs");
const { createGateway } = await import("../src/server.mjs");

/** 上游收到的每个请求：{ line, path, auth } */
const seen = [];
/** 每条线要返回的状态码，默认 200 */
const statusByLine = new Map();

mock.on("request", (req, res) => {
  const url = new URL(req.url, "http://mock");
  const parts = url.pathname.split("/").filter(Boolean); // [line, ...rest]
  const line = parts[0] ?? "";
  seen.push({ line, path: url.pathname, auth: req.headers.authorization ?? null });

  const forced = statusByLine.get(line);
  if (forced) {
    res.writeHead(forced, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ error: { message: `mock ${forced}`, type: "mock" } }));
    return;
  }

  if (url.pathname.endsWith("/models")) {
    res.writeHead(200, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ object: "list", data: [{ id: "mock-model", object: "model" }] }));
    return;
  }

  if (url.pathname.endsWith("/chat/completions")) {
    let body = "";
    req.on("data", (chunk) => (body += chunk));
    req.on("end", () => {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(
        JSON.stringify({
          id: "mock-1",
          object: "chat.completion",
          model: "mock-model",
          choices: [{ index: 0, message: { role: "assistant", content: "ok" }, finish_reason: "stop" }],
        }),
      );
    });
    return;
  }

  res.writeHead(404, { "Content-Type": "application/json" });
  res.end(JSON.stringify({ error: { message: "mock 404" } }));
});

const IDS = ["agnes", "kilo", "oneai", "quadcode", "cerebras", "opencode-zen", "requesty", "unorouter", "giteeai", "pollinations"];
const UPSTREAM_KEY = {
  agnes: "sk-agnes-mock-0001",
  kilo: "",
  oneai: "sk-oneai-mock-0001",
  quadcode: "sess-quadcode-mock-0001",
  cerebras: "csk-cerebras-mock-0001",
  "opencode-zen": "sk-opencode-mock-0001",
  requesty: "sk-requesty-mock-0001",
  unorouter: "sk-unorouter-mock-0001",
  giteeai: "gitee-mock-0001",
  pollinations: "",
};
const ANONYMOUS = new Set(["kilo", "pollinations"]);

const admin = { Authorization: "Bearer test-token" };
const json = { "Content-Type": "application/json" };

async function withServer(run) {
  const dir = mkdtempSync(join(tmpdir(), "full-loop-"));
  const config = loadConfig(["--port", "18801", "--token", "test-token"]);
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
    await run({ base, dir, store });
  } finally {
    await new Promise((resolve) => gateway.server.close(resolve));
    store.flush?.();
  }
}

test("每条线：入池 → 出 Key → 反代 → 观测 → 回收", async () => {
  await withServer(async ({ base, dir }) => {
    for (const id of IDS) {
      seen.length = 0;

      // 1) 入池（真实注册机的产出物就是这个形状）
      const importRes = await fetch(`${base}/api/admin/${id}/pool/import`, {
        method: "POST",
        headers: { ...admin, ...json },
        body: JSON.stringify({ email: `${id}@mock.local`, apiKey: UPSTREAM_KEY[id] }),
      });
      assert.equal(importRes.status, 201, `${id}: 入池失败`);
      const imported = await importRes.json();
      assert.ok(imported.gatewayKey?.plaintext?.startsWith("sk-dcg-"), `${id}: 没签发网关 Key`);

      // 2) 池里能查到，且不泄露上游 Key
      const pool = await (await fetch(`${base}/api/admin/${id}/pool`, { headers: admin })).json();
      assert.equal(pool.stats.total, 1, `${id}: 池里应有 1 个号`);
      if (UPSTREAM_KEY[id]) {
        assert.equal(JSON.stringify(pool).includes(UPSTREAM_KEY[id]), false, `${id}: 池视图泄露上游 Key`);
      }

      // 3) 反代：拿刚签发的网关 Key 调 /<line>/v1/models
      const relay = await fetch(`${base}/${id}/v1/models`, {
        headers: { Authorization: `Bearer ${imported.gatewayKey.plaintext}` },
      });
      assert.equal(relay.status, 200, `${id}: 反代应 200，实际 ${relay.status}`);
      const relayBody = await relay.json();
      assert.equal(relayBody.object, "list", `${id}: 模型列表形状不对`);

      // 4) 上游真的收到了，路径没拼错，鉴权头正确
      assert.equal(seen.length, 1, `${id}: 上游应收到 1 个请求，实际 ${seen.length}`);
      assert.equal(seen[0].line, id, `${id}: 请求打到了 ${seen[0].line}`);
      assert.equal(seen[0].path.includes("//"), false, `${id}: 路径出现双斜杠 ${seen[0].path}`);
      if (ANONYMOUS.has(id)) {
        assert.equal(seen[0].auth ?? null, null, `${id}: 匿名线不该带 Authorization`);
      } else {
        assert.equal(seen[0].auth, `Bearer ${UPSTREAM_KEY[id]}`, `${id}: 上游鉴权头不对`);
      }

      // 5) 观测：请求计数、Key 列表、导出文件
      const status = await (await fetch(`${base}/api/admin/${id}/status`, { headers: admin })).json();
      assert.ok(status.pool.requests >= 1, `${id}: 请求计数没涨`);
      const keys = await (await fetch(`${base}/api/admin/${id}/keys`, { headers: admin })).json();
      assert.equal(keys.keys.length, 1, `${id}: Key 列表应有 1 把`);
      assert.ok(existsSync(join(dir, "keys", `${id}.json`)), `${id}: 没写出接入描述`);

      // 6) 回收（模拟"这个号废了"）
      const removed = await fetch(`${base}/api/admin/${id}/pool/${imported.account.id}`, {
        method: "DELETE",
        headers: admin,
      });
      assert.ok([200, 204].includes(removed.status), `${id}: 删号失败 ${removed.status}`);
      const after = await (await fetch(`${base}/api/admin/${id}/pool`, { headers: admin })).json();
      assert.equal(after.stats.total, 0, `${id}: 删号后池子应回到 0`);
    }
  });
});

test("上游 401 时错误能定位到具体账号，且不会假装成功", async () => {
  await withServer(async ({ base }) => {
    statusByLine.set("agnes", 401);
    try {
      const imported = await (
        await fetch(`${base}/api/admin/agnes/pool/import`, {
          method: "POST",
          headers: { ...admin, ...json },
          body: JSON.stringify({ email: "bad@mock.local", apiKey: "sk-bad" }),
        })
      ).json();

      const res = await fetch(`${base}/agnes/v1/models`, {
        headers: { Authorization: `Bearer ${imported.gatewayKey.plaintext}` },
      });
      assert.equal(res.status, 401, "上游 401 应原样透传");
      assert.ok(res.headers.get("x-line-account"), "必须能定位到哪个账号");
    } finally {
      statusByLine.delete("agnes");
    }
  });
});

test("chat/completions 也走通（不只是模型列表）", async () => {
  await withServer(async ({ base }) => {
    const imported = await (
      await fetch(`${base}/api/admin/agnes/pool/import`, {
        method: "POST",
        headers: { ...admin, ...json },
        body: JSON.stringify({ email: "chat@mock.local", apiKey: "sk-chat" }),
      })
    ).json();

    const res = await fetch(`${base}/agnes/v1/chat/completions`, {
      method: "POST",
      headers: { Authorization: `Bearer ${imported.gatewayKey.plaintext}`, ...json },
      body: JSON.stringify({ model: "mock-model", messages: [{ role: "user", content: "hi" }] }),
    });
    assert.equal(res.status, 200);
    const body = await res.json();
    assert.equal(body.choices?.[0]?.message?.content, "ok");
  });
});

test("没有网关 Key 时反代一律 401（每条线都验）", async () => {
  await withServer(async ({ base }) => {
    for (const id of IDS) {
      const res = await fetch(`${base}/${id}/v1/models`);
      assert.equal(res.status, 401, `${id}: 缺 Key 应 401`);
    }
  });
});

test("未知路径不会误命中反代", async () => {
  await withServer(async ({ base }) => {
    const res = await fetch(`${base}/agnes/v1/..%2f..%2fetc`, { headers: admin });
    assert.notEqual(res.status, 200, "路径穿越不该成功");
  });
});

test.after(() => {
  return new Promise((resolve) => mock.close(resolve));
});
