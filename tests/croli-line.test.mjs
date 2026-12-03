// Croli 免费模型线元数据与号池适配的离线测试。
// 覆盖：模型表、线描述字段、前缀剥离、模型归属判断、默认池路径、
// 坏文件容错，以及 poolStats 的互斥五态统计。
import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import {
  CROLI_CORE_MODELS,
  CROLI_MODELS,
  croliLine,
  defaultPoolPath,
  isCroliModel,
  loadCroliPool,
  poolStats,
  stripCroliPrefix,
} from "../src/line-croli.mjs";

test("CROLI_MODELS 有 8 条且 CROLI_CORE_MODELS 有 2 条", () => {
  assert.equal(CROLI_MODELS.length, 8);
  assert.equal(CROLI_CORE_MODELS.length, 2);

  const ids = CROLI_MODELS.map((model) => model.id);
  assert.equal(new Set(ids).size, 8, "模型 id 不应重复");

  for (const core of CROLI_CORE_MODELS) {
    assert.ok(ids.includes(core), `核心模型 ${core} 应在模型表里`);
  }
});

test("croliLine 暴露线 id、反代前缀、schema 与 8 个模型", () => {
  const line = croliLine();

  assert.equal(line.id, "croli");
  assert.equal(line.relayPrefix, "/croli/v1/");
  assert.equal(line.schema, "dcg.pool/croli@1");
  assert.equal(line.models.length, 8);
  assert.equal(line.kind, "openai-relay");
});

test("stripCroliPrefix 剥离 croli/ 前缀，裸 id 原样返回", () => {
  assert.equal(stripCroliPrefix("croli/gpt-6-luna"), "gpt-6-luna");
  assert.equal(stripCroliPrefix("gpt-6-luna"), "gpt-6-luna");
  assert.equal(stripCroliPrefix("  gpt-6-luna  "), "gpt-6-luna", "首尾空白应去掉");
  assert.equal(stripCroliPrefix("CROLI/gpt-6-luna"), "gpt-6-luna", "前缀大小写不敏感");
});

test("isCroliModel 对带前缀与不带前缀都成立，未知模型为 false", () => {
  assert.equal(isCroliModel("croli/gpt-6-luna"), true);
  assert.equal(isCroliModel("gpt-6-luna"), true);
  assert.equal(isCroliModel("croli/DeepSeek-V4.1-Flash"), true);
  assert.equal(isCroliModel("unknown-model"), false);
  assert.equal(isCroliModel("gpt-6-luna-extra"), false);
  assert.equal(isCroliModel(""), false);
});

test("defaultPoolPath(root) 以 data/croli-pool.json 结尾", () => {
  const suffix = join("data", "croli-pool.json");
  assert.ok(defaultPoolPath("C:\\repo\\deepaiapi").endsWith(suffix));
  assert.ok(defaultPoolPath("/srv/deepaiapi").endsWith(suffix));
  assert.ok(defaultPoolPath().endsWith(suffix), "缺省 root 也应以同一路径结尾");
});

test("loadCroliPool：文件不存在时返回空池且不抛", () => {
  const root = mkdtempSync(join(tmpdir(), "croli-line-missing-"));
  const pool = loadCroliPool(root);

  assert.equal(pool.accounts.length, 0);
  assert.equal(pool.schema, "dcg.pool/croli@1");
  assert.equal(pool.provider, "croli");
});

test("loadCroliPool：坏 JSON 返回空池且不抛", () => {
  const root = mkdtempSync(join(tmpdir(), "croli-line-broken-"));
  mkdirSync(join(root, "data"), { recursive: true });
  writeFileSync(join(root, "data", "croli-pool.json"), '{"accounts": [', "utf8");

  const pool = loadCroliPool(root);

  assert.equal(pool.accounts.length, 0);
  assert.equal(pool.version, 1);
  assert.equal(pool.apiBase, "https://ds.croli.net/v1");
});

test("poolStats：四种账号各一条时分类互斥且合计等于 total", () => {
  const now = 1_800_000_000_000;
  const accounts = [
    { id: "ok", status: "active", healthy: true },
    { id: "cooling", status: "active", cooldownUntil: now + 60_000 },
    { id: "unhealthy", status: "active", healthy: false },
    { id: "retired", status: "retired" },
  ];

  const stats = poolStats({ accounts }, now);

  assert.deepEqual(stats, {
    total: 4,
    healthy: 1,
    cooling: 1,
    unhealthy: 1,
    retired: 1,
  });
  assert.equal(stats.healthy + stats.cooling + stats.unhealthy + stats.retired, stats.total);
});
