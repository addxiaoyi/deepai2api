// 六条 OpenAI 兼容线的路由测试：总览 / 单线管理面 / 反代鉴权 / 互不干扰。
import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, existsSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { loadConfig } from "../src/config.mjs";
import { Store } from "../src/store.mjs";
import { createGateway } from "../src/server.mjs";

const IDS = ["agnes", "kilo", "oneai", "quadcode", "cerebras", "opencode-zen", "requesty", "unorouter", "giteeai", "pollinations"];
const KEYS = {
  agnes: "sk-agnes1234567890",
  cerebras: "csk-cerebras1234567890",
  "opencode-zen": "sk-opencode1234567890",
  requesty: "sk-requesty1234567890",
  unorouter: "sk-unorouter1234567890",
  pollinations: "",
  giteeai: "gitee-token-0123456789abcdef",
  kilo: "",
  oneai: "sk-oneai1234567890",
  quadcode: "sess-quadcode-1234567890",
};

async function withServer(run) {
  const dir = mkdtempSync(join(tmpdir(), "lines-routes-"));
  const config = loadConfig(["--port", "18791", "--token", "test-token"]);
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

const admin = { Authorization: "Bearer test-token" };
const json = { "Content-Type": "application/json" };

test("health and panel state list all six lines", async () => {
  await withServer(async ({ base }) => {
    const health = await (await fetch(`${base}/health`)).json();
    for (const id of IDS) assert.ok(health[id], `health 缺 ${id}`);
    assert.equal(health.pollinations.anonymous, true);

    const state = await (await fetch(`${base}/api/admin/state`, { headers: admin })).json();
    for (const id of IDS) {
      assert.ok(state.lines[id], `state.lines 缺 ${id}`);
      assert.equal(state.lines[id].schema, `dcg.pool/${id}@1`);
    }
    // 老线还在
    assert.ok(state.jevai && state.proxyscrape && state.cleverai);
  });
});

test("overview endpoint returns every line with its relay prefix", async () => {
  await withServer(async ({ base }) => {
    const body = await (await fetch(`${base}/api/admin/lines`, { headers: admin })).json();
    assert.equal(body.ok, true);
    // 反代线：relay 前缀 / apiBase / models 必须齐全
    const relays = body.lines.filter((l) => l.kind === "openai-relay");
    // 反代线 = 有 relay 字面量的那批 + 各自路由的协议线（cleverai/gabai/jevai/…）
    const relayIds = relays.map((l) => l.id);
    for (const id of IDS) {
      assert.ok(relayIds.includes(id), `${id} 必须出现在反代线里`);
    }
    for (const id of ["cleverai", "gabai", "jevai", "allmodels", "poe", "deepai"]) {
      assert.ok(relayIds.includes(id), `${id} 必须在侧边栏里独立成页`);
    }
    for (const line of relays) {
      // deepai 是主网关，反代前缀就是 /v1/（不是 /deepai/v1/）
      const expectedRelay = line.id === "deepai" ? "/v1/" : `/${line.id}/v1/`;
      assert.equal(line.relayPrefix, expectedRelay, `${line.id} 的反代前缀不对`);
      // 云端网关必须 https；应用型（Quadcode 反代进桌面应用的本地口）允许回环 http
      const localApp = /^http:\/\/(127\.0\.0\.1|localhost|\[::1\]):\d+$/.test(line.apiBase ?? "");
      const inlineState = line.id === "deepai"; // 这条走 state，不暴露 apiBase
      assert.ok(
        inlineState || (line.apiBase ?? "").startsWith("https://") || localApp,
        `${line.id} 的 apiBase 不合法`,
      );
      assert.ok(Array.isArray(line.models));
    }
    const poll = relays.find((l) => l.id === "pollinations");
    assert.equal(poll.anonymous, true);
    assert.equal(relays.find((l) => l.id === "unorouter").anthropic, true);

    // 非反代线也要出现在同一份列表里（侧边栏才能给它们独立成页）
    const extras = body.lines.filter((l) => l.kind !== "openai-relay");
    const extraIds = extras.map((l) => l.id);
    for (const id of ["amd", "quickwork", "aws", "apple"]) {
      assert.ok(extraIds.includes(id), `${id} 应出现在线列表里`);
    }
    assert.equal(extras.find((l) => l.id === "amd").kind, "gpu-pool");
    assert.equal(extras.find((l) => l.id === "quickwork").kind, "session-pool");
    assert.equal(extras.find((l) => l.id === "aws").kind, "registrar");
    for (const line of extras) {
      assert.ok(line.adminPath, `${line.id} 要有 adminPath 供面板跳转`);
      assert.equal(typeof line.stats === "object" || line.stats === null, true);
    }
  });
});

test("every line exposes status/keys/pool and imports a key", async () => {
  await withServer(async ({ base, dir }) => {
    for (const id of IDS) {
      const status = await (await fetch(`${base}/api/admin/${id}/status`, { headers: admin })).json();
      assert.equal(status.ok, true, `${id} status`);
      assert.equal(status.toolPresent, true, `${id} 要能找到 worker`);
      assert.equal(status.line, id);
      assert.equal(status.pool.schema, `dcg.pool/${id}@1`);

      const importRes = await fetch(`${base}/api/admin/${id}/pool/import`, {
        method: "POST",
        headers: { ...admin, ...json },
        body: JSON.stringify({ email: `${id}@example.com`, apiKey: KEYS[id] }),
      });
      assert.equal(importRes.status, 201, `${id} import`);
      const imported = await importRes.json();
      assert.ok(imported.gatewayKey.plaintext.startsWith("sk-dcg-"));
      assert.equal(imported.apply.keys > 0 || id === "pollinations" || id === "kilo", true);
      assert.ok(existsSync(join(dir, "keys", `${id}.json`)), `${id} 要写出接入描述`);

      const pool = await (await fetch(`${base}/api/admin/${id}/pool`, { headers: admin })).json();
      assert.equal(pool.stats.total, 1);
      assert.ok(!JSON.stringify(pool).includes(KEYS[id] || "@@"), `${id} 池视图不能泄露上游 Key`);

      const keys = await (await fetch(`${base}/api/admin/${id}/keys`, { headers: admin })).json();
      assert.equal(keys.keys.length, 1);
      assert.equal(keys.apiBase, pool.apiBase);
    }
    const connection = JSON.parse(readFileSync(join(dir, "keys", "agnes.json"), "utf8"));
    assert.equal(connection.provider, "agnes");
    assert.deepEqual(connection.keys, [KEYS.agnes]);
  });
});

test("anonymous line rejects an import without apiKey but accepts an empty one", async () => {
  await withServer(async ({ base }) => {
    const noEmail = await fetch(`${base}/api/admin/pollinations/pool/import`, {
      method: "POST",
      headers: { ...admin, ...json },
      body: JSON.stringify({ apiKey: "" }),
    });
    assert.equal(noEmail.status, 400, "匿名线也要 email");

    // 匿名线允许没有上游 Key；非匿名线不行
    const anon = await fetch(`${base}/api/admin/pollinations/pool/import`, {
      method: "POST",
      headers: { ...admin, ...json },
      body: JSON.stringify({ email: "anon2@pollinations" }),
    });
    assert.equal(anon.status, 201);

    const keyless = await fetch(`${base}/api/admin/agnes/pool/import`, {
      method: "POST",
      headers: { ...admin, ...json },
      body: JSON.stringify({ email: "a@example.com" }),
    });
    assert.equal(keyless.status, 400, "非匿名线必须给 Key");

    const ok = await fetch(`${base}/api/admin/pollinations/pool/import`, {
      method: "POST",
      headers: { ...admin, ...json },
      body: JSON.stringify({ email: "anon@pollinations", apiKey: "" }),
    });
    assert.equal(ok.status, 201);
  });
});

test("relay requires a gateway key and is wired per line", async () => {
  await withServer(async ({ base }) => {
    for (const id of IDS) {
      const res = await fetch(`${base}/${id}/v1/models`);
      assert.equal(res.status, 401, `${id} 反代必须鉴权`);
    }
    const imported = await (
      await fetch(`${base}/api/admin/agnes/pool/import`, {
        method: "POST",
        headers: { ...admin, ...json },
        body: JSON.stringify({ email: "relay@example.com", apiKey: KEYS.agnes }),
      })
    ).json();
    const res = await fetch(`${base}/agnes/v1/models`, {
      headers: { Authorization: `Bearer ${imported.gatewayKey.plaintext}` },
    });
    // 网关自己的 401（缺 Key）和上游的 401 长得一样，所以不能靠状态码区分。
    // 用 X-Line-Account 判断：有它说明请求已经过了网关鉴权、真的发到这条线上游了。
    // （上游可能回 401 —— 这里的 apiKey 本来就是假的）
    assert.ok(res.headers.get("x-line-account"), "错误响应要能定位到具体账号");
  });
});

test("apply and connect return usable info per line", async () => {
  await withServer(async ({ base }) => {
    await fetch(`${base}/api/admin/cerebras/pool/import`, {
      method: "POST",
      headers: { ...admin, ...json },
      body: JSON.stringify({ email: "c@example.com", apiKey: KEYS.cerebras }),
    });
    const applied = await (await fetch(`${base}/api/admin/cerebras/apply`, { method: "POST", headers: admin })).json();
    assert.equal(applied.ok, true);
    assert.ok(applied.files.txt.endsWith("cerebras.txt"));
    assert.equal(applied.connect.keyPrefix, "csk-");

    const connect = await (await fetch(`${base}/api/admin/cerebras/connect`, { headers: admin })).json();
    assert.ok(connect.gatewayBase.endsWith("/cerebras/v1/"));
    assert.equal(connect.upstreamBase, "https://api.cerebras.ai/v1");
  });
});

test("lines do not shadow each other or the older surfaces", async () => {
  await withServer(async ({ base }) => {
    assert.equal((await fetch(`${base}/jevai/v1/models`)).status, 401);
    assert.equal((await fetch(`${base}/cleverai/v1/models`)).status, 401);
    assert.equal((await fetch(`${base}/gab/v1/models`)).status, 401);
    const unknown = await fetch(`${base}/api/admin/agnes/nope`, { headers: admin });
    assert.equal(unknown.status, 404);
    const unknownLine = await fetch(`${base}/api/admin/notaline/status`, { headers: admin });
    assert.equal(unknownLine.status, 404);
  });
});

// 侧边栏会为每条线都打 status/pool/keys/connect 四个接口。
// 少一个就是一个 404，控制台会红一片——所以这条必须全绿。
test("every declared line answers status/pool/keys/connect", async () => {
  await withServer(async ({ base }) => {
    const body = await (await fetch(`${base}/api/admin/lines`, { headers: admin })).json();
    assert.ok(body.lines.length >= 20, "线列表太短");
    const bad = [];
    for (const line of body.lines) {
      for (const action of ["status", "pool", "keys", "connect"]) {
        const res = await fetch(`${base}/api/admin/${line.id}/${action}`, { headers: admin });
        if (res.status !== 200) bad.push(`${line.id}/${action}=${res.status}`);
      }
    }
    assert.deepEqual(bad, [], `这些接口必须 200：${bad.join(", ")}`);
  });
});
