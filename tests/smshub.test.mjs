// 短信通道配置的回归：字段、默认值、环境变量映射。

import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { applySmsEnv, normalizeSmsChain, readSmsConfig, SMS_PROVIDERS, writeSmsChain } from "../src/smshub.mjs";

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


// ---------------------------------------------------------------- 通道链


test("normalizeSmsChain：旧格式当单条", () => {
  const rows = normalizeSmsChain({ provider: "1024sms", api_key: "k", country: "usa" });
  assert.equal(rows.length, 1);
  assert.equal(rows[0].provider, "1024sms");
  assert.equal(rows[0].country, "usa");
});

test("normalizeSmsChain：新格式保序", () => {
  const rows = normalizeSmsChain({
    providers: [
      { provider: "sms-activate-compat", api_key: "a", base: "https://api.grizzlysms.com" },
      { provider: "1024sms", api_key: "b" },
    ],
  });
  assert.deepEqual(rows.map((r) => r.provider), ["sms-activate-compat", "1024sms"]);
});

test("normalizeSmsChain：新旧混写不重复", () => {
  const rows = normalizeSmsChain({
    provider: "1024sms",
    api_key: "x",
    providers: [{ provider: "1024sms", api_key: "y" }, { provider: "5sim", api_key: "z" }],
  });
  assert.equal(rows.length, 2, "顶层那条和 providers 里同名，不该重复");
});

test("normalizeSmsChain：空配置返回空数组", () => {
  assert.deepEqual(normalizeSmsChain(null), []);
  assert.deepEqual(normalizeSmsChain({}), []);
});

test("readSmsConfig：链里只要有一条可用就算配好", () => {
  const root = mkdtempSync(join(tmpdir(), "smschain-"));
  mkdirSync(join(root, "data"), { recursive: true });
  writeFileSync(
    join(root, "data", "smshub.json"),
    JSON.stringify({ providers: [{ provider: "1024sms", api_key: "" }, { provider: "5sim", api_key: "ok" }] }),
  );
  const config = readSmsConfig(root);
  assert.equal(config.configured, true);
  assert.equal(config.usableCount, 1);
  assert.equal(config.chainLength, 2);
});

test("readSmsConfig：全没 key 就是没配", () => {
  const root = mkdtempSync(join(tmpdir(), "smschain-"));
  mkdirSync(join(root, "data"), { recursive: true });
  writeFileSync(join(root, "data", "smshub.json"), JSON.stringify({ providers: [{ provider: "1024sms" }] }));
  assert.equal(readSmsConfig(root).configured, false);
});

test("readSmsConfig：未知 provider 不算可用", () => {
  const root = mkdtempSync(join(tmpdir(), "smschain-"));
  mkdirSync(join(root, "data"), { recursive: true });
  writeFileSync(join(root, "data", "smshub.json"), JSON.stringify({ providers: [{ provider: "nope", api_key: "k" }] }));
  const config = readSmsConfig(root);
  assert.equal(config.configured, false);
  assert.equal(config.providers[0].known, false);
});

test("readSmsConfig：key 只给 preview", () => {
  const root = mkdtempSync(join(tmpdir(), "smschain-"));
  mkdirSync(join(root, "data"), { recursive: true });
  writeFileSync(join(root, "data", "smshub.json"), JSON.stringify({ providers: [{ provider: "1024sms", api_key: "abcdefgh" }] }));
  const [row] = readSmsConfig(root).providers;
  assert.equal(row.keyPreview, "abcd***");
  assert.equal(JSON.stringify(row).includes("abcdefgh"), false, "完整 key 不该出现在响应里");
});

test("writeSmsChain：写进去能读回来", () => {
  const root = mkdtempSync(join(tmpdir(), "smschain-"));
  writeSmsChain(root, [
    { provider: "1024sms", api_key: "k1", country: "usa" },
    { provider: "5sim", api_key: "k2", operator: "any" },
  ]);
  const config = readSmsConfig(root);
  assert.equal(config.chainLength, 2);
  assert.deepEqual(config.providers.map((r) => r.provider), ["1024sms", "5sim"]);
});

test("writeSmsChain：丢掉空 provider", () => {
  const root = mkdtempSync(join(tmpdir(), "smschain-"));
  const result = writeSmsChain(root, [{ provider: "" }, { provider: "5sim", api_key: "k" }]);
  assert.equal(result.providers.length, 1);
});

test("writeSmsChain：不认识的字段不会写进去", () => {
  const root = mkdtempSync(join(tmpdir(), "smschain-"));
  writeSmsChain(root, [{ provider: "5sim", api_key: "k", evil: "x" }]);
  const raw = JSON.parse(readFileSync(join(root, "data", "smshub.json"), "utf8"));
  assert.equal(raw.providers[0].evil, undefined);
});

test("applySmsEnv：单通道不发链", () => {
  const root = mkdtempSync(join(tmpdir(), "smschain-"));
  mkdirSync(join(root, "data"), { recursive: true });
  writeFileSync(join(root, "data", "smshub.json"), JSON.stringify({ provider: "1024sms", api_key: "k" }));
  const env = applySmsEnv(readSmsConfig(root), {}, root);
  assert.equal(env.APPLE_SMS_CHAIN, undefined);
  assert.equal(env.APPLE_SMS_PROVIDER, "1024sms");
});

test("applySmsEnv：多通道发 JSON 链", () => {
  const root = mkdtempSync(join(tmpdir(), "smschain-"));
  mkdirSync(join(root, "data"), { recursive: true });
  writeFileSync(
    join(root, "data", "smshub.json"),
    JSON.stringify({ providers: [{ provider: "5sim", api_key: "a" }, { provider: "1024sms", api_key: "b" }] }),
  );
  const env = applySmsEnv(readSmsConfig(root), {}, root);
  const chain = JSON.parse(env.APPLE_SMS_CHAIN);
  assert.deepEqual(chain.map((r) => r.provider), ["5sim", "1024sms"]);
  assert.equal(chain[0].api_key, "a");
});

test("applySmsEnv：没配就不改环境", () => {
  const root = mkdtempSync(join(tmpdir(), "smschain-"));
  const env = applySmsEnv({ configured: false }, { EXISTING: "1" }, root);
  assert.deepEqual(env, { EXISTING: "1" });
});
