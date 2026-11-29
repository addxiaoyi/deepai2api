// 注册机管理面（/api/admin/registrars/*）：账号池、脱敏、探针、导出。
import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { loadConfig } from "../src/config.mjs";
import { Store } from "../src/store.mjs";
import { createGateway } from "../src/server.mjs";
import { REGISTRAR_IDS, REGISTRAR_SPECS, registrarSummary } from "../src/registrar-pool.mjs";

const admin = { Authorization: "Bearer test-token" };
const json = { "Content-Type": "application/json" };

async function withServer(run) {
  const dir = mkdtempSync(join(tmpdir(), "registrar-"));
  const config = loadConfig(["--port", "18793", "--token", "test-token"]);
  config.dataDir = dir;
  const store = Store.at(dir);
  const lane = {
    base: "http://127.0.0.1:1",
    instance: "test",
    getCatalog: async () => [],
    getAllowance: async () => null,
    checkInFor: () => null,
  };
  const scheduler = { candidates: () => [], record: () => {}, pin: () => {}, status: () => ({}) };
  const gateway = createGateway({ config, lane, store, scheduler, log: () => {} });
  await new Promise((resolve) => gateway.server.listen(0, "127.0.0.1", resolve));
  const base = `http://127.0.0.1:${gateway.server.address().port}`;
  try {
    await run({ base, dir });
  } finally {
    await new Promise((resolve) => gateway.server.close(resolve));
  }
}

test("registrar specs cover aws and apple with independent schemas", () => {
  assert.deepEqual(REGISTRAR_IDS, ["aws", "apple"]);
  assert.equal(REGISTRAR_SPECS.aws.schema, "dcg.registrar/aws@1");
  assert.equal(REGISTRAR_SPECS.apple.schema, "dcg.registrar/apple@1");
  assert.equal(REGISTRAR_SPECS.aws.kind, "registrar");
  assert.ok(REGISTRAR_SPECS.aws.docs.length > 0);
});

test("status reports worker presence and empty pool", async () => {
  await withServer(async ({ base }) => {
    for (const id of REGISTRAR_IDS) {
      const body = await (await fetch(`${base}/api/admin/registrars/${id}/status`, { headers: admin })).json();
      assert.equal(body.ok, true, `${id} ok`);
      assert.equal(body.line, id);
      assert.equal(body.kind, "registrar");
      assert.equal(body.schema, REGISTRAR_SPECS[id].schema);
      assert.equal(body.worker.present, true, `${id} 要能找到 worker`);
      assert.equal(body.stats.accounts, 0);
      assert.ok(Array.isArray(body.docs));
    }
  });
});

test("import stores an account and never echoes the password", async () => {
  await withServer(async ({ base }) => {
    const res = await fetch(`${base}/api/admin/registrars/aws/pool/import`, {
      method: "POST",
      headers: { ...admin, ...json },
      body: JSON.stringify({
        email: "alex.chen@example.com",
        password: "Xk9#mQ2vLp7!aB",
        totp: "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP",
        phone: "+8613800000000",
        metadata1: "fp-blob",
      }),
    });
    assert.equal(res.status, 201);
    const body = await res.json();
    assert.equal(body.created, true);
    assert.equal(body.account.email.startsWith("ale***"), true, "邮箱要打码");
    assert.equal(body.account.hasPassword, true);
    assert.equal(body.account.hasTotp, true);
    assert.equal(body.account.hasPhone, true);
    assert.equal(body.account.hasMetadata, true);
    const serialized = JSON.stringify(body);
    assert.ok(!serialized.includes("Xk9#mQ2vLp7!aB"), "不能回显密码");
    assert.ok(!serialized.includes("JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"), "不能回显 TOTP secret");

    const pool = await (await fetch(`${base}/api/admin/registrars/aws/pool`, { headers: admin })).json();
    assert.equal(pool.stats.accounts, 1);
    assert.ok(!JSON.stringify(pool).includes("Xk9#mQ2vLp7!aB"));
  });
});

test("import rejects a bad email", async () => {
  await withServer(async ({ base }) => {
    const res = await fetch(`${base}/api/admin/registrars/apple/pool/import`, {
      method: "POST",
      headers: { ...admin, ...json },
      body: JSON.stringify({ email: "not-an-email" }),
    });
    assert.equal(res.status, 400);
  });
});

test("export writes a file and reports rows", async () => {
  await withServer(async ({ base }) => {
    await fetch(`${base}/api/admin/registrars/apple/pool/import`, {
      method: "POST",
      headers: { ...admin, ...json },
      body: JSON.stringify({ email: "a@icloud.com", password: "pw", totp: "SECRETSECRETSECRET" }),
    });
    const res = await fetch(`${base}/api/admin/registrars/apple/pool/export?format=jsonl`, {
      method: "POST",
      headers: admin,
    });
    assert.equal(res.status, 200);
    const body = await res.json();
    assert.equal(body.rows, 1);
    assert.ok(body.file.endsWith(".jsonl"));
  });
});

test("probe lists what each registrar still needs", async () => {
  await withServer(async ({ base }) => {
    const aws = await (await fetch(`${base}/api/admin/registrars/aws/probe`, { method: "POST", headers: admin })).json();
    assert.equal(aws.workerPresent, true);
    assert.ok(aws.capability.some((item) => item.includes("OTP")));
    assert.ok(aws.capability.some((item) => item.includes("captcha")));

    const apple = await (await fetch(`${base}/api/admin/registrars/apple/probe`, { method: "POST", headers: admin })).json();
    assert.ok(apple.capability.some((item) => item.includes("TOTP")));
  });
});

test("unknown registrar path returns 404", async () => {
  await withServer(async ({ base }) => {
    const res = await fetch(`${base}/api/admin/registrars/aws/nope`, { method: "GET", headers: admin });
    assert.equal(res.status, 404);
  });
});

test("/api/admin/lines exposes registrar kind with real stats", async () => {
  await withServer(async ({ base }) => {
    const body = await (await fetch(`${base}/api/admin/lines`, { headers: admin })).json();
    const aws = body.lines.find((line) => line.id === "aws");
    assert.equal(aws.kind, "registrar");
    assert.equal(aws.adminPath, "/api/admin/registrars/aws");
    assert.equal(typeof aws.stats.accounts, "number");
    const apple = body.lines.find((line) => line.id === "apple");
    assert.equal(apple.kind, "registrar");
  });
});

test("registrarSummary counts keys and failures", () => {
  const summary = registrarSummary({
    accounts: [
      { email: "a@x.com", apiKey: "k1", healthy: true },
      { email: "b@x.com", apiKey: "", healthy: false },
    ],
  });
  assert.deepEqual(summary, { accounts: 2, withKey: 1, healthy: 1, failed: 1 });
});
