import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { waitUntilHealthy, writeConfig } from "../src/ohmycaptcha.mjs";

test("端口没人听时 waitUntilHealthy 会超时返回 false", async () => {
  const root = mkdtempSync(join(tmpdir(), "wait-"));
  // 选一个几乎肯定没人听的端口
  writeConfig(root, { port: 9, host: "127.0.0.1" });
  const started = Date.now();
  const result = await waitUntilHealthy(root, { timeoutMs: 1200, intervalMs: 200 });
  const elapsed = Date.now() - started;
  assert.equal(result.ok, false);
  assert.ok(elapsed >= 1000, `应该等满超时，实际 ${elapsed}ms`);
  assert.ok(elapsed < 5000, "不该超出太多");
});
