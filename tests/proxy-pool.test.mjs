// 代理池核心测试：解析、去重、健康度、轮询、粘性会话、提取源缓存与脱敏。
//
// 这里刻意不联网：所有测活/提取请求都通过 fetchImpl 注入假响应，
// 既能把失败路径跑全，也不会因为 CI 没外网而随机红。
import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import {
  ProxyPool,
  ProxySource,
  StickyGateway,
  maskProxy,
  parseProxyLine,
  parseProxyText,
} from "../src/proxy-pool.mjs";

function tempFile(name = "proxy-pool.json") {
  const dir = mkdtempSync(join(tmpdir(), "dcg-proxy-pool-"));
  return { dir, file: join(dir, name) };
}

function sample(overrides = {}) {
  return {
    protocol: "http",
    host: "proxy.example.com",
    port: 8080,
    username: "user",
    password: "secret",
    ...overrides,
  };
}

/* ------------------------------------------------------------------ 解析格式 */

test("parseProxyLine 支持 URL / user@host / host:port:user:pass / host:port 四种格式", () => {
  assert.deepEqual(parseProxyLine("http://alice:s3cr%40t@1.2.3.4:8080"), {
    protocol: "http",
    host: "1.2.3.4",
    port: 8080,
    username: "alice",
    password: "s3cr@t",
  });

  assert.deepEqual(parseProxyLine("bob:p%40ss@proxy.example.com:3128"), {
    protocol: "http",
    host: "proxy.example.com",
    port: 3128,
    username: "bob",
    password: "p@ss",
  });

  // 密码里的 @ 与冒号不能被误当成 host 分隔符。
  assert.deepEqual(parseProxyLine("10.0.0.1:9000:carol:p@ss:word"), {
    protocol: "http",
    host: "10.0.0.1",
    port: 9000,
    username: "carol",
    password: "p@ss:word",
  });

  assert.deepEqual(parseProxyLine("[2001:db8::1]:1080"), {
    protocol: "http",
    host: "2001:db8::1",
    port: 1080,
    username: "",
    password: "",
  });
});

test("parseProxyLine 识别 socks5/socks5h，并拒绝明显非法的输入", () => {
  assert.equal(parseProxyLine("socks5h://u:p@[::1]:1080").protocol, "socks5h");
  assert.equal(parseProxyLine("https://u:p@host.example:443").protocol, "https");
  assert.equal(parseProxyLine("http://host.example:0"), null);
  assert.equal(parseProxyLine("nonsense"), null);
  assert.equal(parseProxyLine(""), null);
  assert.equal(parseProxyLine("# comment"), null);
});

test("parseProxyText 兼容注释、空行、逗号分隔与常见 JSON 结构", () => {
  const text = [
    "# 静态代理",
    "1.1.1.1:8000",
    "",
    "u:p@2.2.2.2:9000,3.3.3.3:9001",
    "bad-line",
  ].join("\n");
  assert.equal(parseProxyText(text).length, 3);

  const json = JSON.stringify({
    code: 0,
    data: {
      list: [
        { ip: "4.4.4.4", port: 7000, user: "json-user", pass: "json-pass" },
        "socks5://5.5.5.5:1080",
      ],
    },
  });
  const rows = parseProxyText(json);
  assert.equal(rows.length, 2);
  assert.equal(rows[0].host, "4.4.4.4");
  assert.equal(rows[0].username, "json-user");
  assert.equal(rows[1].protocol, "socks5");
});

/* ------------------------------------------------------------------ 导入/列表 */

test("addMany 按 host:port:user 去重，并跳过坏行", () => {
  const { file } = tempFile();
  const pool = new ProxyPool({ path: file });
  const result = pool.addMany([
    sample(),
    sample({ protocol: "socks5" }), // 协议不同但 host:port:user 相同 -> 跳过
    sample({ host: "other.example.com" }),
    sample({ username: "second" }),
    { host: "", port: 1, username: "x", password: "y" },
  ]);
  assert.deepEqual(result, { added: 3, skipped: 2 });
  assert.equal(pool.stats().total, 3);
});

test("list 支持协议、healthOnly 与 limit 过滤，且返回副本", () => {
  const { file } = tempFile();
  const pool = new ProxyPool({ path: file });
  pool.addMany([
    sample({ host: "h1", username: "u1" }),
    sample({ host: "h2", username: "u2", protocol: "socks5" }),
    sample({ host: "h3", username: "u3" }),
  ]);

  assert.equal(pool.list({ protocol: "socks5" }).length, 1);
  assert.equal(pool.list({ limit: 2 }).length, 2);
  const first = pool.list()[0];
  first.host = "mutated";
  assert.notEqual(pool.list()[0].host, "mutated", "list 返回的必须是副本");

  const id = pool.list()[0].id;
  for (let i = 0; i < 3; i++) pool.recordResult(id, { ok: false, error: "boom" });
  assert.equal(pool.list({ healthyOnly: true }).length, 2);
});

/* ------------------------------------------------------------------ 健康度 */

test("recordResult 连续三次失败降为 unhealthy，成功一次清零恢复", () => {
  const { file } = tempFile();
  const pool = new ProxyPool({ path: file });
  pool.addMany([sample()]);
  const id = pool.list()[0].id;

  pool.recordResult(id, { ok: false, error: "timeout", latencyMs: 30 });
  assert.equal(pool.stats().cooling, 1);
  assert.equal(pool.list()[0].failures, 1);

  pool.recordResult(id, { ok: false, error: "timeout" });
  assert.equal(pool.list()[0].failures, 2);

  pool.recordResult(id, { ok: false, error: "timeout" });
  assert.equal(pool.stats().unhealthy, 1);
  assert.equal(pool.list()[0].status, "unhealthy");
  assert.equal(pool.pick(), null, "unhealthy 不能再被调度");

  pool.recordResult(id, { ok: true, latencyMs: 12 });
  const recovered = pool.list()[0];
  assert.equal(recovered.status, "healthy");
  assert.equal(recovered.failures, 0);
  assert.equal(recovered.lastError, "");
  assert.equal(pool.pick().id, id);
});

test("stats 汇总 total/healthy/unhealthy/cooling/byProtocol", () => {
  const { file } = tempFile();
  const pool = new ProxyPool({ path: file });
  pool.addMany([
    sample({ host: "h1", username: "u1" }),
    sample({ host: "h2", username: "u2" }),
    sample({ host: "h3", username: "u3", protocol: "socks5" }),
  ]);
  const [a, b] = pool.list();
  pool.recordResult(a.id, { ok: false, error: "x" }); // cooling
  for (let i = 0; i < 3; i++) pool.recordResult(b.id, { ok: false, error: "x" }); // unhealthy

  assert.deepEqual(pool.stats(), {
    total: 3,
    healthy: 1,
    unhealthy: 1,
    cooling: 1,
    byProtocol: { http: 2, socks5: 1 },
  });
});

/* ------------------------------------------------------------------ 轮询/粘性 */

test("pick 支持按 id、host:port、host:port:user 排除", () => {
  const { file } = tempFile();
  const pool = new ProxyPool({ path: file });
  pool.addMany([
    sample({ host: "a.example", username: "ua" }),
    sample({ host: "b.example", username: "ub" }),
    sample({ host: "c.example", username: "uc" }),
  ]);
  const rows = pool.list();
  const first = pool.pick({ exclude: [rows[0].id] });
  assert.notEqual(first.id, rows[0].id);
  const second = pool.pick({ exclude: [`${rows[1].host}:${rows[1].port}`] });
  assert.notEqual(second.id, rows[1].id);
  const third = pool.pick({ exclude: [`${rows[2].host}:${rows[2].port}:${rows[2].username}`] });
  assert.notEqual(third.id, rows[2].id);
  assert.equal(pool.pick({ exclude: rows.map((row) => row.id) }), null);
});

test("pick 的 stickyKey 在同一批健康出口内保持稳定分配", () => {
  const { file } = tempFile();
  const pool = new ProxyPool({ path: file });
  pool.addMany([sample({ host: "s1" }), sample({ host: "s2" })]);

  const first = pool.pick({ stickyKey: "account-1" });
  const same = pool.pick({ stickyKey: "account-1" });
  assert.equal(first.id, same.id);

  const second = pool.pick({ stickyKey: "account-2" });
  assert.notEqual(first.id, second.id, "不同 key 应尽量分到不同出口");
});

/* ------------------------------------------------------------------ 持久化 */

test("save/load 原子落盘并保留代理凭据与健康状态", () => {
  const { dir, file } = tempFile();
  const pool = new ProxyPool({ path: file });
  pool.addMany([sample({ password: "persist-me" })]);
  const id = pool.list()[0].id;
  pool.recordResult(id, { ok: false, error: "first failure" });
  pool.save();

  const disk = JSON.parse(readFileSync(file, "utf8"));
  assert.equal(disk.schema, "dcg.proxy-pool@1");
  assert.equal(disk.proxies.length, 1);
  assert.equal(disk.proxies[0].password, "persist-me");
  assert.ok(!readdirSync(dir).some((name) => name.endsWith(".tmp")), "临时文件必须被 rename 掉");

  const again = new ProxyPool({ path: file });
  assert.equal(again.stats().total, 1);
  assert.equal(again.list()[0].password, "persist-me");
  assert.equal(again.list()[0].failures, 1);
  assert.equal(again.list()[0].status, "cooling");
});

test("load 遇到损坏 JSON 时不抛出，按空池启动并告警", () => {
  const { file } = tempFile();
  writeFileSync(file, "{not-json", "utf8");
  const logs = [];
  const pool = new ProxyPool({ path: file, log: (...args) => logs.push(args.join(" ")) });
  assert.equal(pool.stats().total, 0);
  assert.ok(logs.some((line) => line.includes("不可读")));
});

/* ------------------------------------------------------------------ 日志脱敏 */

test("日志与错误字段都会脱敏，密码绝不出现在 log 输出", () => {
  const { file } = tempFile();
  const logs = [];
  const pool = new ProxyPool({ path: file, log: (...args) => logs.push(args.join(" ")) });
  pool.addMany([sample({ username: "log-user", password: "super-secret-9527" })]);
  const id = pool.list()[0].id;
  pool.recordResult(id, {
    ok: false,
    error: "connect http://log-user:super-secret-9527@proxy.example.com:8080 failed password=super-secret-9527",
  });

  const joined = logs.join("\n");
  assert.ok(!joined.includes("super-secret-9527"), "密码不能进日志");
  assert.ok(!joined.includes("log-user:super-secret"), "账密组合不能进日志");
  assert.ok(joined.includes("proxy.example.com:8080"), "保留可排查的 host:port");
  assert.equal(maskProxy(sample()), "http://***@proxy.example.com:8080");
});

/* --------------------------------------------------------------- 粘性住宅网关 */

test("StickyGateway 同一 key 在 TTL 内同 URL，过期后换 session", () => {
  let clock = 1000;
  const gateway = new StickyGateway({
    template: "http://user-{session}:secret@gate.example.com:7000",
    ttlMs: 1000,
    now: () => clock,
  });

  const first = gateway.urlFor("account-1");
  const again = gateway.urlFor("account-1");
  assert.equal(first, again);
  assert.match(first, /^http:\/\/user-[a-z0-9]{10}:secret@gate\.example\.com:7000$/);

  const other = gateway.urlFor("account-2");
  assert.notEqual(first, other);

  clock += 1001;
  const refreshed = gateway.urlFor("account-1");
  assert.notEqual(first, refreshed, "TTL 过期后必须换新 session");

  // account-2 仍是过期状态；account-1 刚续期，所以只清掉 1 条。
  assert.equal(gateway.expire(), 1);
  assert.equal(gateway.expire(), 0);
});

test("StickyGateway 无 {session} 占位符时原样返回模板", () => {
  const gateway = new StickyGateway({ template: "http://fixed:secret@gw.example:8000" });
  assert.equal(gateway.urlFor("a"), "http://fixed:secret@gw.example:8000");
});

/* --------------------------------------------------------------- API 提取源 */

test("ProxySource 缓存命中与 force 强制刷新", async () => {
  const calls = [];
  let payload = "1.1.1.1:8000\n2.2.2.2:8001\n";
  const source = new ProxySource({
    apiUrl: "https://provider.example/api?token=secret-token",
    minIntervalMs: 60000,
    fetchImpl: async (url, options) => {
      calls.push({ url, options });
      return { ok: true, status: 200, text: async () => payload };
    },
  });

  const first = await source.refresh();
  assert.equal(first.fromCache, false);
  assert.equal(first.proxies.length, 2);
  assert.equal(calls.length, 1);
  assert.ok(calls[0].options.proxy === undefined, "ProxySource 不应当携带代理选项");

  const second = await source.refresh();
  assert.equal(second.fromCache, true);
  assert.equal(second.proxies.length, 2);
  assert.equal(calls.length, 1, "缓存窗口内不能再发请求");

  payload = "3.3.3.3:9000\n";
  const forced = await source.refresh(true);
  assert.equal(forced.fromCache, false);
  assert.equal(forced.proxies.length, 1);
  assert.equal(forced.proxies[0].host, "3.3.3.3");
  assert.equal(calls.length, 2);
});

test("ProxySource 默认解析 JSON 提取响应，并支持注入 parser", async () => {
  const json = JSON.stringify({ data: { proxies: ["4.4.4.4:7000", "socks5://5.5.5.5:1080"] } });
  const jsonSource = new ProxySource({
    apiUrl: "https://provider.example/json",
    minIntervalMs: 0,
    fetchImpl: async () => ({ ok: true, status: 200, text: async () => json }),
  });
  const parsed = await jsonSource.refresh();
  assert.equal(parsed.proxies.length, 2);
  assert.equal(parsed.proxies[1].protocol, "socks5");

  let seenText = "";
  const custom = new ProxySource({
    apiUrl: "https://provider.example/custom",
    minIntervalMs: 0,
    fetchImpl: async () => ({ ok: true, status: 200, text: async () => "raw" }),
    parser: async (text) => {
      seenText = text;
      return [sample({ host: "custom.example" })];
    },
  });
  const customRows = await custom.refresh();
  assert.equal(seenText, "raw");
  assert.equal(customRows.proxies[0].host, "custom.example");
});

test("ProxySource 在 HTTP 错误时抛出，force 刷新失败不破坏已有缓存", async () => {
  let fail = false;
  const source = new ProxySource({
    apiUrl: "https://provider.example/switch",
    minIntervalMs: 60000,
    fetchImpl: async () => {
      if (fail) return { ok: false, status: 502, text: async () => "" };
      return { ok: true, status: 200, text: async () => "6.6.6.6:6000\n" };
    },
  });
  await source.refresh();
  fail = true;
  await assert.rejects(() => source.refresh(true), /HTTP 502/);
  const cached = await source.refresh();
  assert.equal(cached.fromCache, true);
  assert.equal(cached.proxies[0].host, "6.6.6.6");
});

/* ------------------------------------------------------------------ 测活注入 */

test("ProxyPool 构造与导入不联网；probe 使用注入的 fetchImpl", async () => {
  const { file } = tempFile();
  let calls = 0;
  const fetchImpl = async (url, options) => {
    calls += 1;
    assert.equal(url, "https://probe.example/ip");
    assert.match(options.proxy, /^http:\/\/probe-user:probe-pass@127\.0\.0\.1:8888$/);
    return { ok: true, status: 200 };
  };
  const pool = new ProxyPool({ path: file, fetchImpl });
  pool.addMany([sample({ host: "127.0.0.1", port: 8888, username: "probe-user", password: "probe-pass" })]);
  assert.equal(calls, 0, "构造和导入阶段不能主动联网");

  const id = pool.list()[0].id;
  const result = await pool.probe(id, { url: "https://probe.example/ip", fetchImpl });
  assert.equal(result.ok, true);
  assert.equal(calls, 1);
  assert.equal(pool.list()[0].status, "healthy");
});
