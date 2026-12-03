// 站点适配器注册表：校验规则与匹配。

import { test } from "node:test";
import assert from "node:assert/strict";

import { adaptersForMode, defineAdapter, getAdapter, listAdapters, matchAdapter, registerAdapter, validateAdapter } from "../src/site-adapters.mjs";

const base = {
  id: "demo-site",
  name: "Demo",
  domains: ["demo.com"],
  mode: "protocol",
  steps: ["open", "email", "done"],
};

test("defineAdapter 补默认值并冻结", () => {
  const row = defineAdapter(base);
  assert.equal(row.registerPath, "/signup");
  assert.deepEqual(row.needs, { mail: true, captcha: false, phone: false, proxy: false });
  assert.ok(Object.isFrozen(row));
});

test("id 非法被拒", () => {
  assert.equal(validateAdapter({ ...base, id: "X" }).ok, false);
  assert.equal(validateAdapter({ ...base, id: "a" }).ok, false);
  assert.equal(validateAdapter({ ...base, id: "有中文" }).ok, false);
});

test("domains 不能为空", () => {
  assert.equal(validateAdapter({ ...base, domains: [] }).ok, false);
});

test("domain 不接受协议或路径", () => {
  assert.equal(validateAdapter({ ...base, domains: ["https://demo.com"] }).ok, false);
  assert.equal(validateAdapter({ ...base, domains: ["demo.com/api"] }).ok, false);
});

test("mode 必须三选一", () => {
  assert.equal(validateAdapter({ ...base, mode: "magic" }).ok, false);
  for (const mode of ["protocol", "browser", "hybrid"]) {
    assert.equal(validateAdapter({ ...base, mode }).ok, true, mode);
  }
});

test("steps 第一项必须是 open", () => {
  assert.equal(validateAdapter({ ...base, steps: ["email", "open"] }).ok, false);
});

test("steps 不能重复", () => {
  assert.equal(validateAdapter({ ...base, steps: ["open", "email", "email"] }).ok, false);
});

test("needs 未知键被拒", () => {
  assert.equal(validateAdapter({ ...base, needs: { sms: true } }).ok, false);
});

test("needs 值必须是布尔", () => {
  assert.equal(validateAdapter({ ...base, needs: { mail: "yes" } }).ok, false);
});

test("未知顶层字段被拒", () => {
  assert.equal(validateAdapter({ ...base, mod: "protocol" }).ok, false);
  assert.equal(validateAdapter({ ...base, note: "typo" }).ok, false);
});

test("endpoints 子键允许", () => {
  assert.equal(validateAdapter({ ...base, endpoints: { register: "/a", verify: "/b" } }).ok, true);
});

test("内置 8 条适配器都合法", () => {
  const rows = listAdapters();
  assert.ok(rows.length >= 8);
  for (const row of rows) assert.equal(validateAdapter(row).ok, true, row.id);
});

test("registerAdapter 去重", () => {
  registerAdapter({ ...base, id: "temp-adapter" });
  assert.throws(() => registerAdapter({ ...base, id: "temp-adapter" }), /已存在/);
});

test("getAdapter 未知返回 null", () => {
  assert.equal(getAdapter("nope"), null);
  assert.equal(getAdapter("kilo").id, "kilo");
});

test("matchAdapter 按域名和子域", () => {
  assert.equal(matchAdapter("https://kilo.ai/signup").id, "kilo");
  assert.equal(matchAdapter("https://api.kilo.ai/v1").id, "kilo");
  assert.equal(matchAdapter("https://chat.claude.ai/login").id, "claude");
  assert.equal(matchAdapter("https://nope.example/x"), null);
});

test("matchAdapter 接受裸 host", () => {
  assert.equal(matchAdapter("kilo.ai").id, "kilo");
});

test("adaptersForMode 过滤", () => {
  const browser = adaptersForMode("browser").map((row) => row.id);
  assert.ok(browser.includes("croli"));
  assert.ok(browser.includes("builderid"));
  assert.ok(!browser.includes("kilo"));
});
