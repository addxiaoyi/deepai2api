// OhMyCaptcha 服务层：配置读写 + 环境变量映射。
//
// 这里最容易错的是 env：上游服务对变量名和取值很敏感，
// 少一个 NO_PROXY 覆盖就会直接启动失败（真踩过）。

import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, existsSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { DEFAULT_CONFIG, envFor, readConfig, writeConfig, configPath, vendorDir, venvPython } from "../src/ohmycaptcha.mjs";

test("默认配置端口是 8901", () => {
  // 8000 被本机其它服务占过，特意避开
  assert.equal(DEFAULT_CONFIG.port, 8901);
});

test("读不存在的配置返回默认值", () => {
  const root = mkdtempSync(join(tmpdir(), "ohmy-"));
  const config = readConfig(root);
  assert.equal(config.port, 8901);
  assert.equal(config.host, "127.0.0.1");
});

test("写配置后能读回来", () => {
  const root = mkdtempSync(join(tmpdir(), "ohmy-"));
  writeConfig(root, { port: 9999, browserHeadless: false });
  const config = readConfig(root);
  assert.equal(config.port, 9999);
  assert.equal(config.browserHeadless, false);
  // 没传的字段保留默认
  assert.equal(config.clientKey, DEFAULT_CONFIG.clientKey);
  assert.ok(existsSync(configPath(root)));
});

test("坏掉的配置文件不抛异常，退回默认", () => {
  const root = mkdtempSync(join(tmpdir(), "ohmy-"));
  writeConfig(root, { port: 9000 });
  // 手动写坏
  writeFileSync(configPath(root), "{not json", "utf8");
  const config = readConfig(root);
  assert.equal(config.port, 8901, "坏配置应该退回默认而不是崩");
});

test("envFor 把配置翻译成上游认的变量名", () => {
  const env = envFor({ ...DEFAULT_CONFIG, port: 8901, clientKey: "k1" });
  assert.equal(env.SERVER_HOST, "127.0.0.1");
  assert.equal(env.SERVER_PORT, "8901");
  assert.equal(env.CLIENT_KEY, "k1");
  assert.equal(env.BROWSER_HEADLESS, "true");
  assert.equal(env.LOCAL_MODEL, DEFAULT_CONFIG.localModel);
});

test("NO_PROXY 被覆盖成干净值（[::1] 会让 httpx 崩）", () => {
  const env = envFor(DEFAULT_CONFIG);
  // 系统里的 NO_PROXY 带 "[::1]"，httpx 解析端口时报
  // invalid literal for int() with base 10: ':1]'
  assert.ok(!env.NO_PROXY.includes("[::1]"), "不能带方括号");
  assert.ok(env.NO_PROXY.includes("127.0.0.1"));
  assert.equal(env.no_proxy, env.NO_PROXY, "大小写两份都要给");
});

test("没配 cloud 时不输出 cloud 变量", () => {
  const env = envFor({ ...DEFAULT_CONFIG, cloudBaseUrl: "" });
  assert.equal(env.CLOUD_BASE_URL, undefined, "空值不该传，让上游用自己的默认");
});

test("配了 cloud 时三个变量都传", () => {
  const env = envFor({
    ...DEFAULT_CONFIG,
    cloudBaseUrl: "http://127.0.0.1:8787/v1",
    cloudApiKey: "sk-dcg-x",
    cloudModel: "gpt-4o",
  });
  assert.equal(env.CLOUD_BASE_URL, "http://127.0.0.1:8787/v1");
  assert.equal(env.CLOUD_MODEL, "gpt-4o");
  assert.equal(env.CLOUD_API_KEY, "sk-dcg-x");
});

test("browserHeadless=false 映射成字符串 false", () => {
  const env = envFor({ ...DEFAULT_CONFIG, browserHeadless: false });
  assert.equal(env.BROWSER_HEADLESS, "false");
});

test("路径约定：vendor/ohmycaptcha 与 venv 位置", () => {
  const root = join("C:", "repo");
  assert.ok(vendorDir(root).endsWith(join("vendor", "ohmycaptcha")));
  const python = venvPython(root);
  assert.ok(python.includes(".venv"));
  assert.ok(python.endsWith("python.exe") || python.endsWith("python"));
});
