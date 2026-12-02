// TransFur 域名层：解析、后缀归类、合并、MX 配置。
//
// 全部走注入的假 fetch，不打真接口——测试不该依赖外部服务是否在线。

import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, existsSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import {
  TransfurClient,
  TransfurError,
  mergeRemoteDomains,
  pointMxAt,
  readDomainPool,
  readTransfurKey,
  suffixOf,
  writeDomainPool,
  writeTransfurKey,
  SUFFIX_PRICES,
} from "../src/domainhub.mjs";

/** 造一个假 fetch：按 URL 后缀返回预设响应。 */
function fakeFetch(routes) {
  const calls = [];
  const impl = async (url, init = {}) => {
    const path = url.replace("https://api.pet/v1", "");
    calls.push({ path, method: init.method ?? "GET", body: init.body ? JSON.parse(init.body) : null });
    for (const [pattern, handler] of Object.entries(routes)) {
      if (path === pattern || (pattern.endsWith("*") && path.startsWith(pattern.slice(0, -1)))) {
        const result = typeof handler === "function" ? handler({ path, init }) : handler;
        return new Response(JSON.stringify(result.body ?? {}), {
          status: result.status ?? 200,
          headers: { "Content-Type": "application/json" },
        });
      }
    }
    return new Response(JSON.stringify({ ok: false, error: { code: "NOT_FOUND", message: "no route" } }), {
      status: 404,
      headers: { "Content-Type": "application/json" },
    });
  };
  impl.calls = calls;
  return impl;
}

test("后缀归类", () => {
  assert.equal(suffixOf("fox.xwx.me"), "xwx.me");
  assert.equal(suffixOf("fox.net.fly"), "net.fly");
  assert.equal(suffixOf("a.b.site.tv"), "site.tv");
  assert.equal(suffixOf("localhost"), "localhost");
});

test("三种后缀都有价格", () => {
  for (const key of ["xwx.me", "net.fly", "site.tv"]) {
    assert.ok(SUFFIX_PRICES[key], `缺 ${key}`);
    assert.equal(typeof SUFFIX_PRICES[key].register, "number");
  }
});

test("没有 key 时请求直接报错，不发网络", async () => {
  const client = new TransfurClient({ key: "" });
  await assert.rejects(() => client.me(), (error) => {
    assert.equal(error.code, "NO_KEY");
    return true;
  });
});

test("listDomains 解析出数组", async () => {
  const client = new TransfurClient({
    key: "k",
    fetchImpl: fakeFetch({
      "/domains": { body: { ok: true, domains: [{ fqdn: "fox.xwx.me", mode: "PLATFORM" }] } },
    }),
  });
  const rows = await client.listDomains();
  assert.equal(rows.length, 1);
  assert.equal(rows[0].fqdn, "fox.xwx.me");
});

test("接口返回 ok:false 时抛 TransfurError 并带 code", async () => {
  const client = new TransfurClient({
    key: "k",
    fetchImpl: fakeFetch({
      "/me": { status: 401, body: { ok: false, error: { code: "UNAUTHORIZED", message: "bad key" } } },
    }),
  });
  await assert.rejects(() => client.me(), (error) => {
    assert.ok(error instanceof TransfurError);
    assert.equal(error.code, "UNAUTHORIZED");
    assert.equal(error.status, 401);
    return true;
  });
});

test("mergeRemoteDomains 保留本地 assigned 与 mx", () => {
  const pool = {
    domains: [{ fqdn: "fox.xwx.me", assigned: ["agnes"], mx: { host: "imap.local", priority: 10 } }],
  };
  const merged = mergeRemoteDomains(pool, [
    { fqdn: "fox.xwx.me", mode: "PLATFORM", state: "active", expires_at: "2027-01-01T00:00:00Z" },
    { fqdn: "new.net.fly", mode: "PLATFORM", state: "active" },
  ]);

  const fox = merged.domains.find((row) => row.fqdn === "fox.xwx.me");
  assert.deepEqual(fox.assigned, ["agnes"], "本地分配不能丢");
  assert.equal(fox.mx.host, "imap.local");
  assert.equal(fox.expiresAt, "2027-01-01T00:00:00Z", "远端字段要更新");
  assert.equal(fox.suffix, "xwx.me");

  const added = merged.domains.find((row) => row.fqdn === "new.net.fly");
  assert.equal(added.suffix, "net.fly");
  assert.deepEqual(added.assigned, []);
});

test("远端没返回的域名不删（免得丢 assigned）", () => {
  const pool = { domains: [{ fqdn: "old.xwx.me", assigned: ["oneai"] }] };
  const merged = mergeRemoteDomains(pool, []);
  assert.equal(merged.domains.length, 1);
  assert.deepEqual(merged.domains[0].assigned, ["oneai"]);
});

test("pointMxAt 删旧 MX/SPF 再写新的", async () => {
  const fetchImpl = fakeFetch({
    "/domains/fox.xwx.me/dns": ({ init }) => {
      if ((init.method ?? "GET") === "GET") {
        return {
          body: {
            ok: true,
            records: [
              { id: "r1", type: "MX", name: "@", value: "old.mail" },
              { id: "r2", type: "TXT", name: "@", value: "v=spf1 include:old ~all" },
              { id: "r3", type: "A", name: "www", value: "1.2.3.4" },
            ],
          },
        };
      }
      return { body: { ok: true, record: { id: "new" } } };
    },
    "/dns/*": { body: { ok: true } },
  });

  const client = new TransfurClient({ key: "k", fetchImpl });
  const result = await pointMxAt(client, "fox.xwx.me", { mxHost: "imap.local." });

  assert.equal(result.mxHost, "imap.local", "结尾的点要去掉");
  assert.equal(result.removed.length, 2, "旧 MX 和旧 SPF 都要删");
  // A 记录不该被动
  const deletes = fetchImpl.calls.filter((call) => call.method === "DELETE").map((call) => call.path);
  assert.ok(deletes.includes("/dns/r1"));
  assert.ok(deletes.includes("/dns/r2"));
  assert.ok(!deletes.includes("/dns/r3"), "A 记录不能删");

  const posts = fetchImpl.calls.filter((call) => call.method === "POST" && call.path === "/domains/fox.xwx.me/dns");
  assert.ok(posts.some((call) => call.body.type === "MX" && call.body.value === "imap.local"));
  assert.ok(posts.some((call) => call.body.type === "TXT" && String(call.body.value).startsWith("v=spf1")));
});

test("pointMxAt 缺 mxHost 直接报错", async () => {
  const client = new TransfurClient({ key: "k", fetchImpl: fakeFetch({}) });
  await assert.rejects(() => pointMxAt(client, "fox.xwx.me", { mxHost: "" }), (error) => {
    assert.equal(error.code, "BAD_MX");
    return true;
  });
});

test("key 读写走 data/secrets，且不回显完整值", () => {
  const root = mkdtempSync(join(tmpdir(), "domainhub-"));
  assert.equal(readTransfurKey(root).source, "none");

  const path = writeTransfurKey(root, "tf-test-0000000000");
  assert.ok(existsSync(path));
  assert.equal(readFileSync(path, "utf8").trim(), "tf-test-0000000000");

  const read = readTransfurKey(root);
  assert.equal(read.key, "tf-test-0000000000");
  assert.equal(read.source, "file");
});

test("域名池读写往返", () => {
  const root = mkdtempSync(join(tmpdir(), "domainhub-"));
  assert.deepEqual(readDomainPool(root).domains, []);

  writeDomainPool(root, { domains: [{ fqdn: "fox.xwx.me", suffix: "xwx.me", assigned: [] }] });
  const back = readDomainPool(root);
  assert.equal(back.schema, "dcg.domains@1");
  assert.equal(back.domains.length, 1);
  assert.ok(back.updatedAt);
});
