// line-docs 的回归测试。
//
// 这些说明会直接显示在面板上，写错一个字段前端就渲染不出来（或者显示空）。
// 所以固定几件事：
//
//   1. 21 条线全部有登记
//   2. 每条都有 displayName / tagline / usage / notes
//   3. registrar.type 只用 4 个合法值
//   4. browser/protocol 类型的线必须有 command（否则面板上「注册命令」是空的）
//   5. docs 指向的文件必须真实存在
//   6. describeLine 不认识的 id 不能抛，要返回安全空壳

import { test } from "node:test";
import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { join } from "node:path";

import { LINE_DOCS, describeLine, docsOf } from "../src/line-docs.mjs";

const KINDS = new Set(["protocol", "browser", "none", "external"]);

// 必须和 /api/admin/lines 里出现的线一致
const LINES = [
  "agnes", "kilo", "oneai", "quadcode", "cerebras", "opencode-zen",
  "requesty", "unorouter", "giteeai", "pollinations", "cleverai",
  "gabai", "jevai", "allmodels", "poe", "proxyscrape", "deepai",
  "amd", "quickwork", "aws", "apple",
];

test("每条线都有说明", () => {
  const missing = LINES.filter((id) => !LINE_DOCS[id]);
  assert.deepEqual(missing, [], `这些线没有登记说明：${missing.join(", ")}`);
});

test("说明字段完整", () => {
  const broken = [];
  for (const id of LINES) {
    const doc = LINE_DOCS[id];
    if (!doc) continue;
    if (!doc.displayName) broken.push(`${id}.displayName`);
    if (!doc.tagline) broken.push(`${id}.tagline`);
    if (!Array.isArray(doc.usage) || doc.usage.length === 0) broken.push(`${id}.usage`);
    if (!Array.isArray(doc.notes) || doc.notes.length === 0) broken.push(`${id}.notes`);
  }
  assert.deepEqual(broken, [], `字段缺失：${broken.join(", ")}`);
});

test("registrar.type 只用合法值", () => {
  const bad = [];
  for (const id of LINES) {
    const type = LINE_DOCS[id]?.registrar?.type;
    if (!KINDS.has(type)) bad.push(`${id}=${type}`);
  }
  assert.deepEqual(bad, [], `非法 type：${bad.join(", ")}`);
});

test("有注册机的线必须给出命令", () => {
  const bad = [];
  for (const id of LINES) {
    const doc = LINE_DOCS[id];
    if (!doc) continue;
    const type = doc.registrar?.type;
    if ((type === "protocol" || type === "browser") && !doc.registrar?.command) {
      bad.push(id);
    }
    // 反过来：none/external 不该有命令，否则面板会给出误导性的"注册命令"
    if ((type === "none" || type === "external") && doc.registrar?.command) {
      bad.push(`${id}（${type} 不该有命令）`);
    }
  }
  assert.deepEqual(bad, [], `命令字段不匹配：${bad.join(", ")}`);
});

test("docs 指向的文件真实存在", () => {
  const bad = [];
  for (const id of LINES) {
    const rel = LINE_DOCS[id]?.docs;
    if (!rel) continue;
    if (!existsSync(join(process.cwd(), rel))) bad.push(`${id} -> ${rel}`);
  }
  assert.deepEqual(bad, [], `文档不存在：${bad.join(", ")}`);
});

test("未知 id 返回安全空壳而不是抛错", () => {
  const doc = docsOf("no-such-line");
  assert.equal(doc.registrar.type, "unknown");
  assert.deepEqual(doc.usage, []);
  assert.deepEqual(doc.notes, []);

  const described = describeLine("no-such-line", { id: "no-such-line", name: "X" });
  assert.equal(described.id, "no-such-line");
  assert.equal(described.name, "X");
  assert.equal(described.displayName, "no-such-line");
});

test("describeLine 保留原始字段并补上说明", () => {
  const row = describeLine("agnes", { id: "agnes", kind: "openai-relay", stats: { total: 3 } });
  assert.equal(row.kind, "openai-relay");
  assert.deepEqual(row.stats, { total: 3 });
  assert.equal(row.displayName, "Agnes AI");
  assert.ok(row.usage.length > 0);
});
