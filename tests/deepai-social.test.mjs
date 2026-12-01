// DeepAI Google 登录路线：控制器 startGoogle + 两个入口（假 worker，真 spawn）。
import { test } from "node:test";
import assert from "node:assert/strict";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { loadConfig } from "../src/config.mjs";
import { Store } from "../src/store.mjs";
import { createGateway } from "../src/server.mjs";

const admin = { Authorization: "Bearer test-token" };
const json = { "Content-Type": "application/json" };

function fakeWorker(tool) {
  mkdirSync(join(tool, "deepai_reg"), { recursive: true });
  writeFileSync(join(tool, "deepai_reg", "__init__.py"), "");
  writeFileSync(join(tool, "deepai_reg", "cli.py"), "");
  writeFileSync(
    join(tool, "deepai_reg", "__main__.py"),
    [
      "import sys, json, os",
      "args = sys.argv[1:]",
      "print(json.dumps({'ok': True, 'email': 'g@gmail.com', 'auth': 'google'}), flush=True)",
      "print(json.dumps({'requested': 1, 'created': 1, 'failed': 0, 'engine': 'google'}), flush=True)",
    ].join("\n"),
  );
}

async function withServer(run) {
  const dir = mkdtempSync(join(tmpdir(), "deepai-social-"));
  const tool = join(dir, "tool");
  fakeWorker(tool);
  const prev = process.env.DEEPAI_REGISTER_DIR;
  process.env.DEEPAI_REGISTER_DIR = tool;
  const config = loadConfig(["--port", "18784", "--token", "test-token"]);
  config.dataDir = dir;
  const store = Store.at(dir);
  const lane = { base: "http://127.0.0.1:1", instance: "test", getCatalog: async () => [], getAllowance: async () => null, checkInFor: () => null };
  const scheduler = { candidates: () => [], record: () => {}, pin: () => {}, status: () => ({}) };
  const gateway = createGateway({ config, lane, store, scheduler, log: () => {} });
  await new Promise((resolve) => gateway.server.listen(0, "127.0.0.1", resolve));
  const base = `http://127.0.0.1:${gateway.server.address().port}`;
  try {
    await run({ base, dir });
  } finally {
    await new Promise((resolve) => gateway.server.close(resolve));
    store.flush?.();
    if (prev === undefined) delete process.env.DEEPAI_REGISTER_DIR;
    else process.env.DEEPAI_REGISTER_DIR = prev;
  }
}

test("social register writes the accounts file and starts a google job", async () => {
  await withServer(async ({ base, dir }) => {
    const res = await fetch(`${base}/api/admin/register/social`, {
      method: "POST",
      headers: { ...admin, ...json },
      body: JSON.stringify({ accounts: ["g1@gmail.com:pw1", "g2@gmail.com:pw2:JBSWY3DP"] }),
    });
    assert.equal(res.status, 202);
    const started = await res.json();
    assert.equal(started.ok, true);
    assert.equal(started.job.mode, "google");
    assert.equal(started.job.requested, 2);

    const file = started.job.accountsFile;
    assert.ok(file && existsSync(file), "账号要落成文件（不进命令行）");
    const lines = readFileSync(file, "utf8").trim().split("\n");
    assert.deepEqual(lines, ["g1@gmail.com:pw1", "g2@gmail.com:pw2:JBSWY3DP"]);

    for (let i = 0; i < 300; i++) {
      const status = await (await fetch(`${base}/api/admin/register/social/status`, { headers: admin })).json();
      if (!status.running) {
        assert.equal(status.job.status, "done");
        assert.equal(status.mode, "google");
        return;
      }
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
    assert.fail("google job never finished");
  });
});

test("social register refuses to run without an account source", async () => {
  await withServer(async ({ base }) => {
    const res = await fetch(`${base}/api/admin/register/social`, {
      method: "POST",
      headers: { ...admin, ...json },
      body: JSON.stringify({}),
    });
    assert.equal(res.status, 400);
    const body = await res.json();
    assert.match(JSON.stringify(body), /没有 Google 账号来源/);
  });
});

test("social register rejects a second concurrent job", async () => {
  await withServer(async ({ base }) => {
    const first = await fetch(`${base}/api/admin/register/social`, {
      method: "POST",
      headers: { ...admin, ...json },
      body: JSON.stringify({ accounts: ["g@gmail.com:pw"] }),
    });
    assert.equal(first.status, 202);
    const second = await fetch(`${base}/api/admin/register/social`, {
      method: "POST",
      headers: { ...admin, ...json },
      body: JSON.stringify({ accounts: ["h@gmail.com:pw"] }),
    });
    assert.equal(second.status, 409);
  });
});

test("social register accepts tempgmail mode without accounts", async () => {
  await withServer(async ({ base }) => {
    const res = await fetch(`${base}/api/admin/register/social`, {
      method: "POST",
      headers: { ...admin, ...json },
      body: JSON.stringify({ tempgmail: true, count: 1 }),
    });
    assert.equal(res.status, 202);
    const body = await res.json();
    assert.equal(body.job.requested, 1);
    assert.equal(body.job.accountsFile, "", "tempgmail 模式不落账号文件");
  });
});
