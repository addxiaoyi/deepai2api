// 全链路演练：不用真账号，把每条线从「入池」到「反代」跑一遍，打印清单。
//
//   node scripts/simulate-full-loop.mjs
//   node scripts/simulate-full-loop.mjs --keep     # 保留临时数据目录
//
// 做的事：
//   1. 起一个 mock 上游（记录每个请求的路径与鉴权头）
//   2. 用临时 data 目录起一个网关，DEEPAI_RELAY_MOCK 指向 mock
//   3. 对 21 条线逐个：入池（能入的）→ 反代 → 统计 → 导出 → 删号
//   4. 打印一张表，任何一步失败都会标红并给出原因
//
// 这不是测试替身：走的是真实的 HTTP 路由、真实的号池文件、真实的 Key 签发。

import { createServer } from "node:http";
import { existsSync, mkdtempSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const KEEP = process.argv.includes("--keep");

// ---------------------------------------------------------------- mock 上游
const seen = [];
const mock = createServer((req, res) => {
  const url = new URL(req.url, "http://mock");
  const line = url.pathname.split("/").filter(Boolean)[0] ?? "";
  seen.push({ line, path: url.pathname, auth: req.headers.authorization ?? null });

  if (url.pathname.endsWith("/models")) {
    res.writeHead(200, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ object: "list", data: [{ id: "mock-model", object: "model" }] }));
    return;
  }
  if (url.pathname.endsWith("/chat/completions")) {
    let body = "";
    req.on("data", (chunk) => (body += chunk));
    req.on("end", () => {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(
        JSON.stringify({
          id: "mock",
          object: "chat.completion",
          model: "mock-model",
          choices: [{ index: 0, message: { role: "assistant", content: "ok" }, finish_reason: "stop" }],
        }),
      );
    });
    return;
  }
  res.writeHead(404, { "Content-Type": "application/json" });
  res.end(JSON.stringify({ error: { message: "mock 404" } }));
});
await new Promise((resolve) => mock.listen(0, "127.0.0.1", resolve));
const mockBase = `http://127.0.0.1:${mock.address().port}`;
process.env.DEEPAI_RELAY_MOCK = mockBase;

const { loadConfig } = await import("../src/config.mjs");
const { Store } = await import("../src/store.mjs");
const { createGateway } = await import("../src/server.mjs");

const dir = mkdtempSync(join(tmpdir(), "dcg-sim-"));
const config = loadConfig(["--port", "18811", "--token", "sim-token"]);
config.dataDir = dir;
const store = Store.at(dir);
const lane = { base: "http://127.0.0.1:1", instance: "sim", getCatalog: async () => [], getAllowance: async () => null, checkInFor: () => null };
const scheduler = { candidates: () => [], record: () => {}, pin: () => {}, status: () => ({}) };
const gateway = createGateway({ config, lane, store, scheduler, log: () => {} });
await new Promise((resolve) => gateway.server.listen(0, "127.0.0.1", resolve));
const base = `http://127.0.0.1:${gateway.server.address().port}`;

const admin = { Authorization: "Bearer sim-token" };
const json = { "Content-Type": "application/json" };

// ---------------------------------------------------------------- 线清单
const OPENAI_IDS = [
  "agnes", "kilo", "oneai", "quadcode", "cerebras", "opencode-zen",
  "requesty", "unorouter", "giteeai", "pollinations",
];
const EXTRA_IDS = ["cleverai", "gabai", "jevai", "allmodels", "poe", "proxyscrape", "deepai", "amd", "quickwork", "aws", "apple"];

const rows = [];
function record(name, ok, note = "") {
  rows.push({ name, ok, note });
}

async function api(path, options = {}) {
  const res = await fetch(`${base}${path}`, { ...options, headers: { ...admin, ...(options.headers ?? {}) } });
  let body = null;
  try {
    body = await res.json();
  } catch {
    body = null;
  }
  return { status: res.status, body };
}

// ---------------------------------------------------------------- 1. 管理面
{
  const lines = await api("/api/admin/lines");
  record("线列表", lines.status === 200 && lines.body.lines.length === 21, `${lines.body?.lines?.length ?? 0} 条`);
}

// ---------------------------------------------------------------- 2. 每条 OpenAI 兼容线：入池 → 反代 → 回收
for (const id of OPENAI_IDS) {
  seen.length = 0;
  const imported = await api(`/api/admin/${id}/pool/import`, {
    method: "POST",
    headers: json,
    body: JSON.stringify({ email: `${id}@sim.local`, apiKey: id === "kilo" || id === "pollinations" ? "" : `sk-${id}-sim` }),
  });
  if (imported.status !== 201) {
    record(`${id} 入池`, false, `HTTP ${imported.status}`);
    continue;
  }
  const gatewayKey = imported.body.gatewayKey.plaintext;

  const relay = await fetch(`${base}/${id}/v1/models`, { headers: { Authorization: `Bearer ${gatewayKey}` } });
  const relayOk = relay.status === 200;
  const hit = seen[0];
  const pathOk = hit && !hit.path.includes("//") && hit.line === id;

  record(`${id} 反代`, relayOk && pathOk, relayOk ? (pathOk ? hit.path : `路径异常 ${hit?.path}`) : `HTTP ${relay.status}`);

  const status = await api(`/api/admin/${id}/status`);
  record(`${id} 统计`, (status.body?.pool?.requests ?? 0) >= 1, `requests=${status.body?.pool?.requests ?? 0}`);

  const exported = await api(`/api/admin/${id}/pool/export?format=jsonl`);
  record(`${id} 导出`, exported.status === 200 && Boolean(exported.body?.file), exported.body?.file ? "file ok" : `HTTP ${exported.status}`);

  const downloaded = await fetch(`${base}/api/admin/${id}/pool/export?format=keys&download=1`, { headers: admin });
  const downloadedText = await downloaded.text();
  // 匿名线本来就没有上游 Key，导出为空是正确结果，不是失败
  const anonymous = id === "kilo" || id === "pollinations";
  record(
    `${id} 下载`,
    downloaded.status === 200 && (downloadedText.length > 0 || anonymous),
    anonymous ? "匿名线无 Key（预期）" : `${downloadedText.length} 字节`,
  );

  const removed = await fetch(`${base}/api/admin/${id}/pool/${imported.body.account.id}`, { method: "DELETE", headers: admin });
  const after = await api(`/api/admin/${id}/pool`);
  record(`${id} 回收`, [200, 204].includes(removed.status) && after.body?.stats?.total === 0, `剩余 ${after.body?.stats?.total ?? "?"}`);
}

// ---------------------------------------------------------------- 3. 其余线的管理面
for (const id of EXTRA_IDS) {
  const [status, pool, keys, connect] = await Promise.all([
    api(`/api/admin/${id}/status`),
    api(`/api/admin/${id}/pool`),
    api(`/api/admin/${id}/keys`),
    api(`/api/admin/${id}/connect`),
  ]);
  const ok = [status, pool, keys, connect].every((res) => res.status === 200);
  record(`${id} 管理面`, ok, ok ? "status/pool/keys/connect 全 200" : `status=${status.status} pool=${pool.status} keys=${keys.status} connect=${connect.status}`);
}

// ---------------------------------------------------------------- 3.5 注册机线：入池 → 导出
for (const [id, payload] of [
  ["aws", { email: "sim@aws.local", password: "Sim-pass-1!", region: "us-east-1" }],
  ["apple", { email: "sim@apple.local", password: "Sim-pass-1!", totp_secret: "JBSWY3DPEHPK3PXP" }],
]) {
  const imported = await api(`/api/admin/registrars/${id}/pool/import`, {
    method: "POST",
    headers: json,
    body: JSON.stringify(payload),
  });
  record(`${id} 入池`, imported.status === 201, `HTTP ${imported.status}`);

  const pool = await api(`/api/admin/registrars/${id}/pool`);
  record(`${id} 池查询`, pool.status === 200 && pool.body?.stats?.accounts >= 1, `${pool.body?.stats?.accounts ?? 0} 个`);

  const exported = await api(`/api/admin/registrars/${id}/pool/export`);
  record(`${id} 导出`, exported.status === 200, `HTTP ${exported.status}`);
}

// ---------------------------------------------------------------- 4. 网关 Key 生命周期
{
  const created = await api("/api/admin/keys", { method: "POST", headers: json, body: JSON.stringify({ label: "sim" }) });
  record("Key 签发", created.status === 201 && created.body.key?.startsWith("sk-dcg-"), created.body?.key?.slice(0, 12) ?? "");

  const listed = await api("/api/admin/keys");
  record("Key 列表", listed.status === 200 && listed.body.keys.length >= 1, `${listed.body?.keys?.length ?? 0} 把`);

  const revoked = await api(`/api/admin/keys/${created.body.record.id}/revoke`, { method: "POST" });
  record("Key 吊销", revoked.status === 200, `HTTP ${revoked.status}`);
}

// ---------------------------------------------------------------- 5. 前置检查 / 运维
{
  const readiness = await api("/api/admin/register/readiness");
  record("注册前置报告", readiness.status === 200 && typeof readiness.body.ready === "number", `${readiness.body?.ready}/${readiness.body?.total} 就绪`);

  const readyz = await api("/readyz");
  record("就绪探针", [200, 503].includes(readyz.status), `HTTP ${readyz.status}`);

  const metrics = await fetch(`${base}/metrics`, { headers: admin });
  const text = await metrics.text();
  record("Prometheus 指标", metrics.status === 200 && text.includes("dcg_line_accounts"), `${text.split("\n").length} 行`);
}

// ---------------------------------------------------------------- 输出
await new Promise((resolve) => gateway.server.close(resolve));
store.flush?.();
await new Promise((resolve) => mock.close(resolve));

const width = Math.max(...rows.map((row) => row.name.length), 12);
console.log("");
console.log("=".repeat(width + 46));
console.log("全链路演练结果".padEnd(width + 30));
console.log("=".repeat(width + 46));
for (const row of rows) {
  console.log(`${row.ok ? "✓" : "✗"} ${row.name.padEnd(width)} ${row.note}`);
}
const failed = rows.filter((row) => !row.ok);
console.log("-".repeat(width + 46));
console.log(`${rows.length - failed.length}/${rows.length} 通过` + (failed.length ? `，${failed.length} 项失败` : "，链路闭合 ✓"));
console.log(`临时数据：${dir}${KEEP ? "" : "（已保留，可手动删）"}`);
console.log("");

process.exit(failed.length ? 1 : 0);
