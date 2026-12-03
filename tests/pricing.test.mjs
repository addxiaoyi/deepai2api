// 价格表：把 token 换算成钱。
//
// 规则：精确匹配 > 最长前缀匹配 > default。

import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { DEFAULT_PRICING, costOf, priceFor, pricingPath, readPricing, summarizePricing, writePricing } from "../src/pricing.mjs";

test("精确匹配优先于前缀", () => {
  const models = { "gpt-6": { input: 2.5, output: 10 }, "gpt-": { input: 2, output: 8 }, default: { input: 0, output: 0 } };
  assert.equal(priceFor(models, "gpt-6").input, 2.5);
});

test("最长前缀赢", () => {
  const models = { "gpt-": { input: 2, output: 8 }, "gpt-6-": { input: 3, output: 12 }, default: { input: 0, output: 0 } };
  assert.equal(priceFor(models, "gpt-6-luna").input, 3);
});

test("匹配不到用 default", () => {
  const models = { "gpt-": { input: 2, output: 8 }, default: { input: 0.1, output: 0.2 } };
  assert.equal(priceFor(models, "totally-unknown").input, 0.1);
});

test("大小写不敏感", () => {
  const models = { "gpt-": { input: 2, output: 8 }, default: { input: 0, output: 0 } };
  assert.equal(priceFor(models, "GPT-6-Luna").input, 2);
});

test("空模型名用 default", () => {
  const models = { "gpt-": { input: 2, output: 8 }, default: { input: 0.5, output: 0.5 } };
  assert.equal(priceFor(models, "").input, 0.5);
});

test("成本计算：1k 输入 + 1k 输出", () => {
  const pricing = { models: { "gpt-6": { input: 2.5, output: 10 }, default: { input: 0, output: 0 } } };
  // 1000/1e6*2.5 + 1000/1e6*10 = 0.0025 + 0.01 = 0.0125
  assert.equal(costOf(pricing, { model: "gpt-6", promptTokens: 1000, completionTokens: 1000 }), 0.0125);
});

test("成本计算：1M 各一半", () => {
  const pricing = { models: { "claude-haiku": { input: 0.8, output: 4 }, default: { input: 0, output: 0 } } };
  assert.equal(costOf(pricing, { model: "claude-haiku-5-5", promptTokens: 1e6, completionTokens: 1e6 }), 4.8);
});

test("没有 token 就是 0", () => {
  assert.equal(costOf(DEFAULT_PRICING, { model: "gpt-6" }), 0);
});

test("匹配不到且 default 为 0 → 不计费", () => {
  assert.equal(costOf(DEFAULT_PRICING, { model: "unknown-xyz", promptTokens: 1e6, completionTokens: 1e6 }), 0);
});

test("负 token 不会变成负成本", () => {
  assert.equal(costOf(DEFAULT_PRICING, { model: "gpt-6", promptTokens: -100, completionTokens: -100 }), 0);
});

test("读不存在的项目返回默认价目", () => {
  const root = mkdtempSync(join(tmpdir(), "pricing-"));
  const pricing = readPricing(root);
  assert.ok(pricing.models["gpt-"]);
  assert.ok(pricing.models.default);
});

test("写价目后再读能合并", () => {
  const root = mkdtempSync(join(tmpdir(), "pricing-"));
  writePricing(root, { models: { "my-model": { input: 1, output: 2 } } });
  const pricing = readPricing(root);
  assert.equal(pricing.models["my-model"].input, 1);
  // 默认值还在
  assert.ok(pricing.models["gpt-"]);
});

test("坏掉的价目文件退回默认", () => {
  const root = mkdtempSync(join(tmpdir(), "pricing-"));
  writePricing(root, { models: {} });
  writeFileSync(pricingPath(root), "{broken", "utf8");
  assert.ok(readPricing(root).models.default, "坏文件不该崩");
});

test("summarize 带单位", () => {
  const summary = summarizePricing(DEFAULT_PRICING);
  assert.equal(summary.unit, "USD / 1M tokens");
  assert.ok(summary.rows.length > 5);
  assert.ok(summary.default);
});
