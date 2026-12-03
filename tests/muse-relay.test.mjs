// Muse 反代：接号、透传、媒体改写、任务轮询。

import { test } from "node:test";
import assert from "node:assert/strict";

import { MuseRelay, pickHeaders, pollTask, rewriteMediaUrl } from "../src/muse-relay.mjs";

function pool(rows) {
  return { accounts: rows };
}

function jsonResponse(body, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

test("pickHeaders 剔掉鉴权与上游专用头", () => {
  const out = pickHeaders({ authorization: "a", cookie: "c", accept: "json", "x-muse-task": "1", "content-type": "application/json" });
  assert.deepEqual(out, { accept: "json", "content-type": "application/json" });
});

test("rewriteMediaUrl 绝对地址改写成代理前缀", () => {
  const out = rewriteMediaUrl("https://cdn.muse.ai/a.mp4");
  assert.ok(out.startsWith("/muse/media/"));
  assert.ok(out.includes(encodeURIComponent("https://cdn.muse.ai/a.mp4")));
});

test("rewriteMediaUrl 幂等", () => {
  const once = rewriteMediaUrl("https://cdn.muse.ai/a.mp4");
  assert.equal(rewriteMediaUrl(once), once);
});

test("rewriteMediaUrl 空值原样返回", () => {
  assert.equal(rewriteMediaUrl(""), "");
});

test("acquire 空池抛 no_account/503", () => {
  const relay = new MuseRelay({ pool: pool([]) });
  assert.throws(() => relay.acquire(), (error) => error.code === "no_account" && error.status === 503);
});

test("acquire 跳过 registered（还没租工作区）", () => {
  const relay = new MuseRelay({ pool: pool([{ id: "a", status: "registered", token: "t" }]) });
  assert.throws(() => relay.acquire(), /没有可用账号/);
});

test("acquire 在 available 之间轮询", () => {
  const relay = new MuseRelay({
    pool: pool([
      { id: "a", status: "available", token: "t1" },
      { id: "b", status: "available", token: "t2" },
    ]),
  });
  assert.equal(relay.acquire().id, "a");
  assert.equal(relay.acquire().id, "b");
  assert.equal(relay.acquire().id, "a");
});

test("acquire 排除指定 id", () => {
  const relay = new MuseRelay({
    pool: pool([
      { id: "a", status: "available", token: "t1" },
      { id: "b", status: "available", token: "t2" },
    ]),
  });
  assert.equal(relay.acquire({ exclude: ["a"] }).id, "b");
});

test("forward 用账号 token 且不透传调用方 authorization", async () => {
  let seen = null;
  const relay = new MuseRelay({
    pool: pool([{ id: "a", status: "available", token: "tok-account" }]),
    upstreamBase: "https://up.test",
    fetchImpl: async (url, init) => {
      seen = { url, init };
      return jsonResponse({ ok: true });
    },
  });
  const result = await relay.forward({ method: "POST" }, "/v1/chat/completions", {
    body: { model: "muse-spark" },
    headers: { authorization: "Bearer caller", cookie: "x" },
  });
  assert.equal(result.account.id, "a");
  assert.equal(seen.init.headers.authorization, "Bearer tok-account");
  assert.equal(seen.init.headers.cookie, undefined);
  assert.equal(seen.url, "https://up.test/v1/chat/completions");
});

test("forward 401 换下一个账号", async () => {
  const calls = [];
  const relay = new MuseRelay({
    pool: pool([
      { id: "a", status: "available", token: "t1" },
      { id: "b", status: "available", token: "t2" },
    ]),
    upstreamBase: "https://up.test",
    fetchImpl: async (url, init) => {
      calls.push(init.headers.authorization);
      return calls.length === 1 ? jsonResponse({}, 401) : jsonResponse({ ok: true });
    },
  });
  const result = await relay.forward({ method: "POST" }, "/v1/chat/completions", { body: {} });
  assert.equal(result.account.id, "b");
  assert.deepEqual(calls, ["Bearer t1", "Bearer t2"]);
});

test("forward 全失败抛 all_keys_failed", async () => {
  const relay = new MuseRelay({
    pool: pool([
      { id: "a", status: "available", token: "t1" },
      { id: "b", status: "available", token: "t2" },
      { id: "c", status: "available", token: "t3" },
    ]),
    upstreamBase: "https://up.test",
    fetchImpl: async () => jsonResponse({}, 500),
  });
  await assert.rejects(() => relay.forward({ method: "POST" }, "/v1/chat/completions", { body: {} }), (error) => error.code === "all_keys_failed");
});

test("forward 空池抛 no_account 而不是 all_keys_failed", async () => {
  const relay = new MuseRelay({ pool: pool([]), upstreamBase: "https://up.test", fetchImpl: async () => jsonResponse({}) });
  await assert.rejects(() => relay.forward({ method: "POST" }, "/v1/chat/completions", { body: {} }), (error) => error.code === "no_account");
});

test("forward body 对象被 JSON 序列化", async () => {
  let body = null;
  const relay = new MuseRelay({
    pool: pool([{ id: "a", status: "available", token: "t" }]),
    upstreamBase: "https://up.test",
    fetchImpl: async (url, init) => {
      body = init.body;
      return jsonResponse({});
    },
  });
  await relay.forward({ method: "POST" }, "/v1/chat/completions", { body: { model: "x" } });
  assert.equal(body, JSON.stringify({ model: "x" }));
});

test("registerMedia / resolveMedia 往返", () => {
  const relay = new MuseRelay({ pool: pool([]) });
  const path = relay.registerMedia("https://cdn/a.png");
  const key = path.split("/").pop();
  assert.equal(relay.resolveMedia(key), "https://cdn/a.png");
});

test("resolveMedia 未知返回 null", () => {
  const relay = new MuseRelay({ pool: pool([]) });
  assert.equal(relay.resolveMedia("nope"), null);
});

test("status 汇总池与媒体数", () => {
  const relay = new MuseRelay({ pool: pool([{ id: "a", status: "available", token: "t" }, { id: "b", status: "registered", token: "t" }]) });
  relay.registerMedia("https://cdn/x.png");
  const status = relay.status();
  assert.equal(status.pool.total, 2);
  assert.equal(status.pool.available, 1);
  assert.equal(status.media, 1);
});

test("pollTask 成功", async () => {
  let n = 0;
  const result = await pollTask(
    async () => {
      n += 1;
      return jsonResponse(n === 1 ? { status: "running" } : { status: "succeeded", url: "https://cdn/v.mp4" });
    },
    { base: "https://up.test", token: "t", taskId: "t1", sleep: async () => {} },
  );
  assert.equal(result.status, "succeeded");
});

test("pollTask 失败状态抛 TASK_FAILED", async () => {
  await assert.rejects(
    () => pollTask(async () => jsonResponse({ status: "failed", error: "boom" }), { base: "https://u", token: "t", taskId: "x", sleep: async () => {} }),
    (error) => error.code === "TASK_FAILED",
  );
});

test("pollTask 超时抛 TASK_TIMEOUT", async () => {
  await assert.rejects(
    () => pollTask(async () => jsonResponse({ status: "running" }), { base: "https://u", token: "t", taskId: "x", timeoutMs: 1, sleep: async () => {} }),
    (error) => error.code === "TASK_TIMEOUT",
  );
});

test("pollTask 空 taskId 抛错", async () => {
  await assert.rejects(() => pollTask(async () => jsonResponse({}), {}), /taskId/);
});
