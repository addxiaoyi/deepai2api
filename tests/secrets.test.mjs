/**
 * tests/secrets.test.mjs
 *
 * 覆盖 SecretStore 的核心行为与 DPAPI 往返。
 * 运行：node --test tests/secrets.test.mjs
 */

import test from "node:test";
import assert from "node:assert/strict";
import { promises as fs } from "node:fs";
import os from "node:os";
import path from "node:path";

import {
  SecretStore,
  SecretStoreError,
  isDpapiAvailable,
  protectWithDpapi,
  unprotectWithDpapi,
} from "../src/secrets.mjs";

/** 建一个独立的临时目录，测试结束自动清理，避免污染工作区。 */
async function withTempDir(fn) {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), "dcg-secrets-"));
  try {
    return await fn(dir);
  } finally {
    await fs.rm(dir, { recursive: true, force: true });
  }
}

/** 在临时目录里建一个 vault 路径。 */
const vaultPath = (dir) => path.join(dir, "secrets.vault");

// ──────────────────────────────────────────────────────────────
// 基础读写往返
// ──────────────────────────────────────────────────────────────

test("set/get/has/delete/list 基本往返", async () => {
  await withTempDir(async (dir) => {
    const store = new SecretStore({ path: vaultPath(dir) });

    await store.set("api.key", "sk-abc123");
    await store.set("token:openai", "sk-xyz789");

    assert.equal(await store.get("api.key"), "sk-abc123");
    assert.equal(await store.get("token:openai"), "sk-xyz789");
    assert.equal(await store.has("api.key"), true);
    assert.equal(await store.has("nope"), false);

    // list 只返回 key 名，且按字母排序
    assert.deepEqual(await store.list(), ["api.key", "token:openai"]);

    // 删除后读不到，且从 list 消失
    assert.equal(await store.delete("api.key"), true);
    assert.equal(await store.get("api.key"), null);
    assert.deepEqual(await store.list(), ["token:openai"]);
  });
});

test("覆盖写：后写的值覆盖先写的值", async () => {
  await withTempDir(async (dir) => {
    const store = new SecretStore({ path: vaultPath(dir) });
    await store.set("k", "v1");
    await store.set("k", "v2");
    assert.equal(await store.get("k"), "v2");
    // 覆盖写后仍只有一个条目
    assert.deepEqual(await store.list(), ["k"]);
  });
});

test("delete 不存在的 key 返回 false", async () => {
  await withTempDir(async (dir) => {
    const store = new SecretStore({ path: vaultPath(dir) });
    await store.set("real", "1");
    assert.equal(await store.delete("ghost"), false);
    // 原条目不受影响
    assert.equal(await store.get("real"), "1");
  });
});

test("文件不存在时 list 返回空数组", async () => {
  await withTempDir(async (dir) => {
    const store = new SecretStore({ path: vaultPath(dir) });
    assert.deepEqual(await store.list(), []);
    assert.equal(await store.has("anything"), false);
  });
});

test("get 不存在的 key 返回 null", async () => {
  await withTempDir(async (dir) => {
    const store = new SecretStore({ path: vaultPath(dir) });
    await store.set("a", "1");
    assert.equal(await store.get("missing"), null);
  });
});

test("非法 key 抛 SecretStoreError 且 code 为 BAD_KEY", async () => {
  await withTempDir(async (dir) => {
    const store = new SecretStore({ path: vaultPath(dir) });
    const badKeys = ["", " 空格", "a/b", "a\\b", "中文", "x".repeat(65), "a*b"];
    for (const key of badKeys) {
      await assert.rejects(
        () => store.set(key, "v"),
        (err) => err instanceof SecretStoreError && err.code === "BAD_KEY",
      );
    }
  });
});

test("边界：合法长度与字符的 key 可正常写入", async () => {
  await withTempDir(async (dir) => {
    const store = new SecretStore({ path: vaultPath(dir) });
    const key = "a".repeat(64);
    await store.set(key, "v");
    assert.equal(await store.get(key), "v");
  });
});

// ──────────────────────────────────────────────────────────────
// 损坏文件
// ──────────────────────────────────────────────────────────────

test("坏 JSON 触发备份且不崩溃", async () => {
  await withTempDir(async (dir) => {
    const file = vaultPath(dir);
    // 写入一段非法 JSON
    await fs.writeFile(file, "{ this is not valid json ", "utf8");

    const store = new SecretStore({ path: file });
    // 不抛错，当作空 vault
    assert.deepEqual(await store.list(), []);

    // 备份文件存在，命名符合 .corrupt.<ts> 约定
    const entries = await fs.readdir(dir);
    const backup = entries.filter((n) => n.includes(".corrupt."));
    assert.equal(backup.length, 1, `应有且仅有一个备份文件，实际: ${entries.join(", ")}`);

    // 损坏后可以正常写入
    await store.set("k", "v");
    assert.equal(await store.get("k"), "v");
  });
});

// ──────────────────────────────────────────────────────────────
// rotate
// ──────────────────────────────────────────────────────────────

test("rotate 后旧值仍可读且 rotated 数量正确", async () => {
  await withTempDir(async (dir) => {
    const store = new SecretStore({ path: vaultPath(dir) });
    await store.set("k1", "v1");
    await store.set("k2", "v2");

    const res = await store.rotate();
    assert.deepEqual(res, { rotated: 2 });

    // rotate 是重新加密重写，值必须保持可读
    assert.equal(await store.get("k1"), "v1");
    assert.equal(await store.get("k2"), "v2");
    assert.deepEqual(await store.list(), ["k1", "k2"]);
  });
});

test("空 vault 的 rotate 返回 rotated 为 0", async () => {
  await withTempDir(async (dir) => {
    const store = new SecretStore({ path: vaultPath(dir) });
    const res = await store.rotate();
    assert.deepEqual(res, { rotated: 0 });
  });
});

// ──────────────────────────────────────────────────────────────
// 并发与降级
// ──────────────────────────────────────────────────────────────

test("并发 10 个 set 不丢数据", async () => {
  await withTempDir(async (dir) => {
    const store = new SecretStore({ path: vaultPath(dir) });
    const tasks = [];
    for (let i = 0; i < 10; i++) {
      tasks.push(store.set(`key-${i}`, `value-${i}`));
    }
    await Promise.all(tasks);

    // 10 个 key 全部存在且值正确，验证互斥锁没有丢更新
    assert.deepEqual(await store.list(), Array.from({ length: 10 }, (_, i) => `key-${i}`).sort());
    for (let i = 0; i < 10; i++) {
      assert.equal(await store.get(`key-${i}`), `value-${i}`);
    }
  });
});

test("degraded 在非 Windows 平台为 true", async () => {
  await withTempDir(async (dir) => {
    // 注入 platform 强制模拟非 Windows，验证降级标记
    const store = new SecretStore({ path: vaultPath(dir), platform: "linux" });
    assert.equal(store.degraded, true);

    await store.set("k", "v");
    // 非 Windows 走明文存储，值仍可读
    assert.equal(await store.get("k"), "v");
    // list 之后 degraded 依旧可读，便于调用方判断
    assert.equal(store.degraded, true);
  });
});

test("Windows 上 degraded 与实际 DPAPI 可用性一致", async () => {
  await withTempDir(async (dir) => {
    const store = new SecretStore({ path: vaultPath(dir), platform: process.platform });
    assert.equal(store.degraded, !isDpapiAvailable());
  });
});

// ──────────────────────────────────────────────────────────────
// DPAPI 相关（不可用则跳过）
// ──────────────────────────────────────────────────────────────

test("DPAPI: protect/unprotect 往返一致", (t) => {
  if (!isDpapiAvailable()) {
    return t.skip("当前环境 DPAPI 不可用，跳过");
  }
  const plain = Buffer.from("hello-dpapi-秘密-123", "utf8");
  const enc = protectWithDpapi(plain);
  assert.ok(enc instanceof Buffer && enc.length > 0);
  // 密文不等于明文
  assert.notDeepEqual(enc, plain);

  const dec = unprotectWithDpapi(enc);
  assert.ok(dec instanceof Buffer);
  assert.equal(dec.toString("utf8"), plain.toString("utf8"));
});

test("DPAPI: 不可用时 protect 返回 null 且不抛", (t) => {
  // 在非 Windows 环境直接断言；win32 上若可用则不适用
  if (process.platform === "win32" && isDpapiAvailable()) {
    return t.skip("当前环境 DPAPI 可用，跳过“不可用”用例");
  }
  assert.equal(protectWithDpapi(Buffer.from("x")), null);
  assert.equal(unprotectWithDpapi(Buffer.from("x")), null);
});

test("DPAPI: store 在可用时以 dpapi 存储且可往返", async (t) => {
  if (!isDpapiAvailable()) {
    return t.skip("当前环境 DPAPI 不可用，跳过");
  }
  await withTempDir(async (dir) => {
    const store = new SecretStore({ path: vaultPath(dir), platform: "win32" });
    await store.set("secret", "top-secret-value");

    // 直接读文件，确认条目是 dpapi 而非 plain
    const raw = JSON.parse(await fs.readFile(vaultPath(dir), "utf8"));
    assert.equal(raw.entries.secret.v, "dpapi");

    assert.equal(await store.get("secret"), "top-secret-value");
  });
});
