// 性能基线：防止号池写盘再退化回「每次请求同步写」。
//
//   node scripts/bench-pool.mjs
//   node scripts/bench-pool.mjs --gateway http://127.0.0.1:8787 --token <口令>
//
// 只读本地临时目录，不碰 data/。

import { mkdtempSync, statSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { LinePool, defineLine } from "../src/openai-lines.mjs";

const args = process.argv.slice(2);
const flag = (name, fallback) => (args.includes(name) ? args[args.indexOf(name) + 1] ?? fallback : fallback);

const line = defineLine({ id: "bench", name: "Bench" });

function benchWrites() {
  console.log("号池写盘（recordResult）");
  console.log("  账号数   总耗时      每次      折算上限");
  for (const count of [10, 50, 200, 500]) {
    const dir = mkdtempSync(join(tmpdir(), "bench-pool-"));
    const pool = new LinePool(line, join(dir, "pool.json"));
    for (let i = 0; i < count; i++) pool.add({ email: `u${i}@x.c`, apiKey: `sk-${i}` });
    const id = pool.accounts[0].id;

    const N = 500;
    const started = process.hrtime.bigint();
    for (let i = 0; i < N; i++) pool.recordResult(id, { ok: true });
    const ms = Number(process.hrtime.bigint() - started) / 1e6;
    pool.flush();

    const per = ms / N;
    const ceiling = per > 0 ? Math.round(1000 / per) : Infinity;
    console.log(
      `  ${String(count).padStart(5)}   ${ms.toFixed(1).padStart(8)}ms  ${per.toFixed(3).padStart(7)}ms  ${String(ceiling).padStart(8)} req/s`,
    );
    console.log(`          池文件 ${(statSync(join(dir, "pool.json")).size / 1024).toFixed(1)}KB`);
  }
}

function benchFlush() {
  console.log("");
  console.log("flush 单次成本（含文件锁 + 合并检查）");
  const dir = mkdtempSync(join(tmpdir(), "bench-flush-"));
  const pool = new LinePool(line, join(dir, "pool.json"), { flushDelayMs: 0 });
  for (let i = 0; i < 100; i++) pool.add({ email: `u${i}@x.c`, apiKey: `sk-${i}` });

  const N = 50;
  const started = process.hrtime.bigint();
  for (let i = 0; i < N; i++) {
    pool.state.updatedAt = new Date().toISOString();
    pool.dirty = true;
    pool.flush();
  }
  const ms = Number(process.hrtime.bigint() - started) / 1e6;
  console.log(`  100 号池 ${N} 次 flush: ${ms.toFixed(1)}ms（每次 ${(ms / N).toFixed(2)}ms）`);
}

async function benchGateway() {
  const base = String(flag("--gateway", "")).replace(/\/+$/, "");
  const token = String(flag("--token", "")).trim();
  if (!base) return;
  console.log("");
  console.log(`网关端点（${base}）`);
  for (const path of ["/healthz", "/api/admin/lines", "/api/admin/register/readiness"]) {
    const started = Date.now();
    try {
      const res = await fetch(`${base}${path}`, {
        headers: token ? { Authorization: `Bearer ${token}` } : {},
        signal: AbortSignal.timeout(20_000),
      });
      await res.text();
      console.log(`  ${path.padEnd(34)} ${String(Date.now() - started).padStart(5)}ms  ${res.status}`);
    } catch (error) {
      console.log(`  ${path.padEnd(34)} 失败：${error.message}`);
    }
  }
}

benchWrites();
benchFlush();
await benchGateway();
