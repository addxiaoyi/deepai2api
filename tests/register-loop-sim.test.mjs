// 注册流程仿真：假 worker → 事件流 → 自动入池 → 出 Key → 导出
//
// 这里不碰真实上游。用一个假 Python worker 按真实协议打印 JSON 事件，
// 验证网关这一侧的接收、入池、签发、导出是否闭合。
//
// 真实 worker 输出的事件格式（见 src/openai-lines.mjs _event）：
//   {"type":"start","count":2,"concurrency":1}
//   {"type":"attempt","email":"a@x"}
//   {"type":"account","account":{"email":"a@x","apiKey":"sk-...","apiBase":"..."}}
//   {"type":"done","created":2}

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
  mkdirSync(join(tool, "agnes_reg"), { recursive: true });
  writeFileSync(join(tool, "agnes_reg", "__init__.py"), "");
  writeFileSync(join(tool, "agnes_reg", "cli.py"), "");
  writeFileSync(
    join(tool, "agnes_reg", "__main__.py"),
    [
      "import sys, json",
      "args = sys.argv[1:]",
      "count = 2",
      "if '-n' in args:",
      "    count = int(args[args.index('-n') + 1])",
      "print(json.dumps({'type': 'start', 'count': count, 'concurrency': 1}), flush=True)",
      "for i in range(count):",
      "    email = f'sim{i}@mock.local'",
      "    print(json.dumps({'type': 'attempt', 'email': email}), flush=True)",
      "    print(json.dumps({'type': 'account', 'account': {'email': email, 'apiKey': f'sk-sim-{i}', 'apiBase': 'https://api.agnes-ai.cn/v1'}}), flush=True)",
      "print(json.dumps({'type': 'done', 'created': count}), flush=True)",
    ].join("\n"),
  );
}

async function withServer(run) {
  const dir = mkdtempSync(join(tmpdir(), "register-loop-"));
  const tool = join(dir, "tool");
  fakeWorker(tool);
  const previous = process.env.AGNES_REGISTER_DIR;
  process.env.AGNES_REGISTER_DIR = tool;

  const config = loadConfig(["--port", "18802", "--token", "test-token"]);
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
    await run({ base, dir, store });
  } finally {
    await new Promise((resolve) => gateway.server.close(resolve));
    store.flush?.();
    if (previous === undefined) delete process.env.AGNES_REGISTER_DIR;
    else process.env.AGNES_REGISTER_DIR = previous;
  }
}

async function waitForJob(base, { tries = 300, every = 100 } = {}) {
  for (let i = 0; i < tries; i++) {
    const status = await (await fetch(`${base}/api/admin/agnes/status`, { headers: admin })).json();
    if (!status.running) return status;
    await new Promise((resolve) => setTimeout(resolve, every));
  }
  throw new Error("注册任务一直没结束");
}

test("注册任务：事件流 → 自动入池 → 出 Key → 日志可读", async () => {
  await withServer(async ({ base }) => {
    const started = await fetch(`${base}/api/admin/agnes/register`, {
      method: "POST",
      headers: { ...admin, ...json },
      body: JSON.stringify({ count: 2, concurrency: 1, mailProvider: "imap" }),
    });
    assert.equal(started.status, 202, "注册任务应 202");
    const body = await started.json();
    assert.equal(body.job.status, "running");

    const status = await waitForJob(base);
    assert.equal(status.job.status, "done", `任务应 done，实际 ${status.job.status}`);
    assert.equal(status.job.created, 2, "应创建 2 个账号");
    assert.equal(status.pool.total, 2, "池里应有 2 个号");
    assert.equal(status.pool.keys, 2, "应有 2 把 Key");

    const text = status.job.lines.map((line) => line.text).join(" ");
    assert.match(text, /worker 启动/, "日志里应有 worker 启动");
    assert.match(text, /\+ sim0@mock\.local/, "日志里应能看到入池的邮箱");
    assert.doesNotMatch(text, /sk-sim-/, "日志不能打印上游 Key 明文");
  });
});

test("注册任务产出的号能直接用于反代", async () => {
  await withServer(async ({ base }) => {
    await fetch(`${base}/api/admin/agnes/register`, {
      method: "POST",
      headers: { ...admin, ...json },
      body: JSON.stringify({ count: 1, concurrency: 1, mailProvider: "imap" }),
    });
    const status = await waitForJob(base);
    assert.equal(status.job.created, 1);

    const keys = await (await fetch(`${base}/api/admin/agnes/keys`, { headers: admin })).json();
    assert.equal(keys.keys.length, 1, "应有 1 把可用 Key");
  });
});

test("重复启动会被拒绝（409）", async () => {
  await withServer(async ({ base }) => {
    const first = await fetch(`${base}/api/admin/agnes/register`, {
      method: "POST",
      headers: { ...admin, ...json },
      body: JSON.stringify({ count: 5, concurrency: 1 }),
    });
    assert.equal(first.status, 202);

    const second = await fetch(`${base}/api/admin/agnes/register`, {
      method: "POST",
      headers: { ...admin, ...json },
      body: JSON.stringify({ count: 1 }),
    });
    assert.equal(second.status, 409, "同一时间只允许一个任务");

    await fetch(`${base}/api/admin/agnes/register/stop`, { method: "POST", headers: admin });
  });
});

test("worker 不在时给出可读的 400，而不是 500", async () => {
  const dir = mkdtempSync(join(tmpdir(), "register-missing-"));
  const config = loadConfig(["--port", "18803", "--token", "test-token"]);
  config.dataDir = dir;
  const store = Store.at(dir);
  const lane = { base: "http://127.0.0.1:1", instance: "t", getCatalog: async () => [], getAllowance: async () => null, checkInFor: () => null };
  const scheduler = { candidates: () => [], record: () => {}, pin: () => {}, status: () => ({}) };
  const previous = process.env.AGNES_REGISTER_DIR;
  process.env.AGNES_REGISTER_DIR = join(dir, "nope");
  const gateway = createGateway({ config, lane, store, scheduler, log: () => {} });
  await new Promise((resolve) => gateway.server.listen(0, "127.0.0.1", resolve));
  const base = `http://127.0.0.1:${gateway.server.address().port}`;
  try {
    const res = await fetch(`${base}/api/admin/agnes/register`, {
      method: "POST",
      headers: { ...admin, ...json },
      body: JSON.stringify({ count: 1 }),
    });
    assert.equal(res.status, 400);
    const body = await res.json();
    assert.match(body.error.message, /找不到注册工具/);
  } finally {
    await new Promise((resolve) => gateway.server.close(resolve));
    if (previous === undefined) delete process.env.AGNES_REGISTER_DIR;
    else process.env.AGNES_REGISTER_DIR = previous;
  }
});
