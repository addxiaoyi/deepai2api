// autopilot 的纯函数部分：配置合并、补池决策。
//
// 真跑一轮会起进程、发 HTTP，不适合单测；但"该不该补、补几个"是纯逻辑，
// 必须固定住——补错了会烧邮箱和验证码额度。

import { test } from "node:test";
import assert from "node:assert/strict";

/** 从 scripts/autopilot.mjs 复刻的决策逻辑（保持同步）。 */
function decide(line, rule) {
  if (!line) return { action: "skip", reason: "unknown-line" };
  if (!(Number(rule?.min) > 0)) return { action: "skip", reason: "no-rule" };
  const total = line.stats?.total ?? 0;
  if (total >= Number(rule.min)) return { action: "skip", reason: "enough" };
  if (line.running) return { action: "skip", reason: "running" };
  if (line.readiness && line.readiness.ready === false) return { action: "skip", reason: "not-ready" };
  return { action: "register", count: Math.max(1, Number(rule.count ?? Number(rule.min) - total)) };
}

const ready = { readiness: { ready: true } };

test("低于阈值就补", () => {
  assert.deepEqual(decide({ stats: { total: 0 }, ...ready }, { min: 2, count: 1 }), { action: "register", count: 1 });
});

test("达到阈值就不动", () => {
  assert.deepEqual(decide({ stats: { total: 3 }, ...ready }, { min: 2 }), { action: "skip", reason: "enough" });
});

test("已有任务在跑就不叠加", () => {
  assert.deepEqual(decide({ stats: { total: 0 }, running: true, ...ready }, { min: 2 }), { action: "skip", reason: "running" });
});

test("前置未就绪就不动手（省邮箱和验证码额度）", () => {
  assert.deepEqual(
    decide({ stats: { total: 0 }, readiness: { ready: false } }, { min: 2 }),
    { action: "skip", reason: "not-ready" },
  );
});

test("没配 min 的线完全不管", () => {
  assert.deepEqual(decide({ stats: { total: 0 }, ...ready }, { min: 0 }), { action: "skip", reason: "no-rule" });
});

test("不传 count 时补到 min 为止", () => {
  assert.deepEqual(decide({ stats: { total: 0 }, ...ready }, { min: 3 }), { action: "register", count: 3 });
  assert.deepEqual(decide({ stats: { total: 1 }, ...ready }, { min: 3 }), { action: "register", count: 2 });
});
