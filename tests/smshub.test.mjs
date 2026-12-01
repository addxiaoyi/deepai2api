// 短信通道配置的回归：字段、默认值、环境变量映射。

import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { readSmsConfig, SMS_PROVIDERS } from "../src/smshub.mjs";

function sandbox() {
  const root = mkdtempSync(join(tmpdir(), "smshub-"));
  mkdirSync(join(root, "data"), { recursive: true });
  return root;
}

test("四种 provider 都登记了", () => {
  for (const id of ["5sim", "sms-activate", "smspool", "manual"]) {
    assert.ok(SMS_PROVIDERS[id], `缺 ${id}`);
    assert.ok(SMS_PROVIDERS[id].label);
  }
});

test("没有 smshub.json 时报告未配置", () => {
  const root = sandbox();
  const sms = readSmsConfig(root);
  assert.equal(sms.present, false);
  assert.equal(sms.configured, false);
});

test("5sim 有 api_key 就算配置好，且不泄露完整 key", () => {
  const root = sandbox();
  writeFileSync(
    join(root, "data", "smshub.json"),
    JSON.stringify({ provider: "5sim", api_key: "abcd1234567890", country: "england" }),
  );
  const sms = readSmsConfig(root);
  assert.equal(sms.configured, true);
  assert.equal(sms.provider, "5sim");
  assert.equal(sms.detail.hasKey, true);
  assert.equal(JSON.stringify(sms).includes("abcd1234567890"), false);
  assert.equal(sms.detail.keyPreview, "abcd***");
});

test("未知 provider 不算配置好", () => {
  const root = sandbox();
  writeFileSync(join(root, "data", "smshub.json"), JSON.stringify({ provider: "nope", api_key: "x" }));
  assert.equal(readSmsConfig(root).configured, false);
});

test("manual 模式要 phone 才算配置好", () => {
  const root = sandbox();
  writeFileSync(join(root, "data", "smshub.json"), JSON.stringify({ provider: "manual" }));
  assert.equal(readSmsConfig(root).configured, false);

  writeFileSync(join(root, "data", "smshub.json"), JSON.stringify({ provider: "manual", phone: "+447700900000" }));
  const sms = readSmsConfig(root);
  assert.equal(sms.configured, true);
  assert.equal(JSON.stringify(sms).includes("447700900000"), false, "号码要打码");
});
