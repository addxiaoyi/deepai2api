// Pigeonw 配置层：共用 data/captchahub.json，不重复填两遍令牌。

import { test } from "node:test";
import assert from "node:assert/strict";
import { existsSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import {
  PIGEONW_BASE,
  readCaptchaHubConfig,
  readPigeonwConfig,
  writeCaptchaHubConfig,
  writePigeonwConfig,
} from "../src/pigeonw.mjs";

test("默认 base 是 cloudflare.pigeonw.com", () => {
  assert.equal(PIGEONW_BASE, "https://cloudflare.pigeonw.com");
});

test("没有配置文件时返回空配置", () => {
  const root = mkdtempSync(join(tmpdir(), "pigeon-"));
  const config = readPigeonwConfig(root);
  assert.equal(config.key, "");
  assert.equal(config.enabled, true);
  assert.equal(config.base, PIGEONW_BASE);
});

test("写 key 之后能读回来", () => {
  const root = mkdtempSync(join(tmpdir(), "pigeon-"));
  writePigeonwConfig(root, { key: "abc12345" });
  const config = readPigeonwConfig(root);
  assert.equal(config.key, "abc12345");
  assert.ok(existsSync(join(root, "data", "captchahub.json")));
});

test("写 pigeonw 不会清掉别的 provider", () => {
  const root = mkdtempSync(join(tmpdir(), "pigeon-"));
  writeCaptchaHubConfig(root, {
    providers: { external: { key: "keep-me" }, pigeonw: {} },
    solverUrl: "http://127.0.0.1:5000",
  });
  writePigeonwConfig(root, { key: "new-key-123" });

  const config = readCaptchaHubConfig(root);
  assert.equal(config.providers.external.key, "keep-me", "别的 provider 不能被顺手删掉");
  assert.equal(config.providers.pigeonw.key, "new-key-123");
  assert.equal(config.solverUrl, "http://127.0.0.1:5000");
});

test("key 会去掉首尾空格", () => {
  const root = mkdtempSync(join(tmpdir(), "pigeon-"));
  const saved = writePigeonwConfig(root, { key: "  spaced-key  " });
  assert.equal(saved.key, "spaced-key");
});

test("base 结尾斜杠会被去掉", () => {
  const root = mkdtempSync(join(tmpdir(), "pigeon-"));
  const saved = writePigeonwConfig(root, { base: "https://example.test///" });
  assert.equal(saved.base, "https://example.test");
});

test("enabled=false 能持久化", () => {
  const root = mkdtempSync(join(tmpdir(), "pigeon-"));
  writePigeonwConfig(root, { key: "k-12345678", enabled: false });
  assert.equal(readPigeonwConfig(root).enabled, false);
});

test("key 传空串等于清空（停用）", () => {
  const root = mkdtempSync(join(tmpdir(), "pigeon-"));
  writePigeonwConfig(root, { key: "k-12345678" });
  writePigeonwConfig(root, { key: "" });
  assert.equal(readPigeonwConfig(root).key, "");
});

test("坏掉的配置文件不抛异常", () => {
  const root = mkdtempSync(join(tmpdir(), "pigeon-"));
  writeCaptchaHubConfig(root, { providers: {} });
  // 手动写坏
  const path = join(root, "data", "captchahub.json");
  writeFileSync(path, "{broken", "utf8");
  const config = readPigeonwConfig(root);
  assert.equal(config.key, "", "坏配置退回默认，不崩");
});

test("旧字段 token 仍能读（兼容两种写法）", () => {
  const root = mkdtempSync(join(tmpdir(), "pigeon-"));
  writeCaptchaHubConfig(root, { providers: { pigeonw: { token: "legacy-token" } } });
  assert.equal(readPigeonwConfig(root).key, "legacy-token");
});
