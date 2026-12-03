// 代理池 → 注册机的桥：导出格式、脱敏、文件落盘。

import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { ProxyPool } from "../src/proxy-pool.mjs";
import { exportProxyList, findByEndpoint, openPool, pickForRegistrar, proxyListPath, proxyPoolPath, toProxyUrl } from "../src/proxy-bridge.mjs";

function seed(root, rows = [{ host: "1.1.1.1", port: 8080 }]) {
  const pool = new ProxyPool({ path: proxyPoolPath(root) });
  pool.addMany(
    rows.map((row) => ({ protocol: "http", host: row.host, port: row.port, username: row.username ?? "", password: row.password ?? "" })),
  );
  pool.save();
  return pool;
}

test("toProxyUrl：无认证", () => {
  assert.equal(toProxyUrl({ protocol: "http", host: "1.2.3.4", port: 8080 }), "http://1.2.3.4:8080");
});

test("toProxyUrl：带认证且编码特殊字符", () => {
  const url = toProxyUrl({ protocol: "socks5", host: "h", port: 1080, username: "u@x", password: "p:w" });
  assert.equal(url, "socks5://u%40x:p%3Aw@h:1080");
});

test("toProxyUrl：空代理返回空串", () => {
  assert.equal(toProxyUrl(null), "");
  assert.equal(toProxyUrl({}), "");
});

test("openPool：文件不存在时返回空池", () => {
  const root = mkdtempSync(join(tmpdir(), "bridge-"));
  const pool = openPool(root);
  assert.equal(pool.list().length, 0);
});

test("pickForRegistrar：按数量取，且不重复", () => {
  const root = mkdtempSync(join(tmpdir(), "bridge-"));
  seed(root, [
    { host: "1.1.1.1", port: 1 },
    { host: "2.2.2.2", port: 2 },
    { host: "3.3.3.3", port: 3 },
  ]);
  const picked = pickForRegistrar(root, { count: 2 });
  assert.equal(picked.length, 2);
  assert.equal(new Set(picked).size, 2);
});

test("pickForRegistrar：池空返回空数组", () => {
  const root = mkdtempSync(join(tmpdir(), "bridge-"));
  assert.deepEqual(pickForRegistrar(root, { count: 3 }), []);
});

test("pickForRegistrar：exclude 生效", () => {
  const root = mkdtempSync(join(tmpdir(), "bridge-"));
  seed(root, [{ host: "1.1.1.1", port: 1 }, { host: "2.2.2.2", port: 2 }]);
  const all = pickForRegistrar(root, { count: 2 });
  const second = pickForRegistrar(root, { count: 1, exclude: [all[0]] });
  assert.equal(second[0], all[1]);
});

test("exportProxyList：写文件且是 0600 语义（内容一行一条）", () => {
  const root = mkdtempSync(join(tmpdir(), "bridge-"));
  seed(root, [{ host: "1.1.1.1", port: 1 }, { host: "2.2.2.2", port: 2 }]);
  const result = exportProxyList(root);
  assert.equal(result.count, 2);
  const lines = readFileSync(proxyListPath(root), "utf8").trim().split("\n");
  assert.equal(lines.length, 2);
  assert.ok(lines[0].startsWith("http://"));
});

test("exportProxyList：count 限制条数", () => {
  const root = mkdtempSync(join(tmpdir(), "bridge-"));
  seed(root, [{ host: "1.1.1.1", port: 1 }, { host: "2.2.2.2", port: 2 }]);
  const result = exportProxyList(root, { count: 1 });
  assert.equal(result.count, 1);
});

test("exportProxyList：池空写空文件", () => {
  const root = mkdtempSync(join(tmpdir(), "bridge-"));
  const result = exportProxyList(root);
  assert.equal(result.count, 0);
  assert.equal(readFileSync(proxyListPath(root), "utf8"), "");
});

test("findByEndpoint：host:port 能反查到", () => {
  const root = mkdtempSync(join(tmpdir(), "bridge-"));
  seed(root, [{ host: "9.9.9.9", port: 3128 }]);
  assert.ok(findByEndpoint(root, "9.9.9.9:3128"));
});

test("findByEndpoint：查不到返回 null", () => {
  const root = mkdtempSync(join(tmpdir(), "bridge-"));
  seed(root, [{ host: "9.9.9.9", port: 3128 }]);
  assert.equal(findByEndpoint(root, "8.8.8.8:1"), null);
});
