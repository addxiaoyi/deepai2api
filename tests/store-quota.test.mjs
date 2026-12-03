// 令牌额度闭环：借鉴 one-api 的「令牌 = 额度 + 过期 + 模型白名单」。
//
// 这是「回收」那一环的关键：Key 用完了要能自动停，不能一直白送。

import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { Store } from "../src/store.mjs";

function makeStore() {
  const root = mkdtempSync(join(tmpdir(), "store-quota-"));
  return Store.at(root);
}

function mint(store, limits = {}) {
  return store.addKey({ label: "test", hash: `h-${Math.random()}`, prefix: "sk-dcg-test", limits });
}

test("默认不限额度", () => {
  const store = makeStore();
  const key = mint(store);
  assert.equal(key.limits.totalRequests, 0);
  assert.equal(key.limits.totalTokens, 0);
  assert.equal(key.limits.expiresAt, null);
  assert.equal(store.touchKey(key.id).allowed, true);
});

test("totalRequests 用满后拒绝", () => {
  const store = makeStore();
  const key = mint(store, { totalRequests: 2 });
  assert.equal(store.touchKey(key.id).allowed, true);
  assert.equal(store.touchKey(key.id).allowed, true);
  const verdict = store.touchKey(key.id);
  assert.equal(verdict.allowed, false);
  assert.equal(verdict.reason, "quota_exhausted");
  assert.equal(verdict.limit, 2);
});

test("totalTokens 用满后拒绝", () => {
  const store = makeStore();
  const key = mint(store, { totalTokens: 100 });
  assert.equal(store.touchKey(key.id).allowed, true);
  store.recordKeyUsage(key.id, { promptTokens: 60, completionTokens: 40 });
  const verdict = store.touchKey(key.id);
  assert.equal(verdict.allowed, false);
  assert.equal(verdict.reason, "quota_exhausted");
  assert.equal(verdict.used, 100);
});

test("过期时间到了就拒绝", () => {
  const store = makeStore();
  const past = new Date(Date.now() - 60_000).toISOString();
  const key = mint(store, { expiresAt: past });
  const verdict = store.touchKey(key.id);
  assert.equal(verdict.allowed, false);
  assert.equal(verdict.reason, "expired");
});

test("未到期的放行", () => {
  const store = makeStore();
  const future = new Date(Date.now() + 60_000).toISOString();
  const key = mint(store, { expiresAt: future });
  assert.equal(store.touchKey(key.id).allowed, true);
});

test("模型白名单：不在名单里返回 403 语义", () => {
  const store = makeStore();
  const key = mint(store, { allowedModels: ["gpt-", "claude-"] });
  assert.equal(store.touchKey(key.id, { model: "gpt-6-luna" }).allowed, true);
  const verdict = store.touchKey(key.id, { model: "llama-3" });
  assert.equal(verdict.allowed, false);
  assert.equal(verdict.reason, "model_not_allowed");
});

test("模型白名单支持前缀与通配", () => {
  const store = makeStore();
  const a = mint(store, { allowedModels: ["gpt-*"] });
  assert.equal(store.touchKey(a.id, { model: "gpt-6-luna" }).allowed, true);
  const b = mint(store, { allowedModels: ["claude-haiku"] });
  assert.equal(store.touchKey(b.id, { model: "claude-haiku-5-5" }).allowed, true);
});

test("线路白名单", () => {
  const store = makeStore();
  const key = mint(store, { allowedLines: ["agnes", "oneai"] });
  assert.equal(store.touchKey(key.id, { line: "agnes" }).allowed, true);
  const verdict = store.touchKey(key.id, { line: "quadcode" });
  assert.equal(verdict.allowed, false);
  assert.equal(verdict.reason, "line_not_allowed");
});

test("空白名单 = 不限", () => {
  const store = makeStore();
  const key = mint(store, { allowedModels: [], allowedLines: [] });
  assert.equal(store.touchKey(key.id, { model: "anything", line: "anyline" }).allowed, true);
});

test("recordKeyUsage 累加 token", () => {
  const store = makeStore();
  const key = mint(store);
  store.recordKeyUsage(key.id, { promptTokens: 5, completionTokens: 7 });
  store.recordKeyUsage(key.id, { promptTokens: 1, completionTokens: 2 });
  const found = store.listKeys().find((row) => row.id === key.id);
  assert.equal(found.promptTokens, 6);
  assert.equal(found.completionTokens, 9);
});

test("recordKeyUsage 对未知 key 返回 false", () => {
  const store = makeStore();
  assert.equal(store.recordKeyUsage("nope", { promptTokens: 1 }), false);
});

test("recordKeyUsage 全 0 不写盘", () => {
  const store = makeStore();
  const key = mint(store);
  assert.equal(store.recordKeyUsage(key.id, {}), false);
});

test("remainingTokens 反映剩余额度", () => {
  const store = makeStore();
  const key = mint(store, { totalTokens: 100 });
  store.recordKeyUsage(key.id, { promptTokens: 30, completionTokens: 20 });
  const found = store.listKeys().find((row) => row.id === key.id);
  assert.equal(found.remainingTokens, 50);
});

test("不限额度时 remainingTokens 是 null", () => {
  const store = makeStore();
  const key = mint(store);
  assert.equal(store.listKeys().find((row) => row.id === key.id).remainingTokens, null);
});

test("额度用尽后还能读出来（不会消失）", () => {
  const store = makeStore();
  const key = mint(store, { totalRequests: 1 });
  store.touchKey(key.id);
  store.touchKey(key.id);
  const found = store.listKeys().find((row) => row.id === key.id);
  assert.ok(found, "额度用尽不等于删号");
  assert.equal(found.requests, 1);
});


test("budgetUSD 用满后拒绝", () => {
  const store = makeStore();
  const key = mint(store, { budgetUSD: 1 });
  assert.equal(store.touchKey(key.id).allowed, true);
  store.recordKeyUsage(key.id, { promptTokens: 1e6, completionTokens: 0, costUSD: 1 });
  const verdict = store.touchKey(key.id);
  assert.equal(verdict.allowed, false);
  assert.equal(verdict.reason, "budget_exhausted");
  assert.equal(verdict.limit, 1);
});

test("recordKeyUsage 累加 costUSD", () => {
  const store = makeStore();
  const key = mint(store, { budgetUSD: 10 });
  store.recordKeyUsage(key.id, { costUSD: 0.25 });
  store.recordKeyUsage(key.id, { costUSD: 0.75 });
  const found = store.listKeys().find((row) => row.id === key.id);
  assert.equal(found.spentUSD, 1);
  assert.equal(found.remainingUSD, 9);
});

test("只有 cost 没有 token 也要记", () => {
  const store = makeStore();
  const key = mint(store);
  assert.equal(store.recordKeyUsage(key.id, { costUSD: 0.01 }), true);
  assert.equal(store.listKeys().find((row) => row.id === key.id).spentUSD, 0.01);
});

test("不限预算时 remainingUSD 是 null", () => {
  const store = makeStore();
  const key = mint(store);
  assert.equal(store.listKeys().find((row) => row.id === key.id).remainingUSD, null);
});
