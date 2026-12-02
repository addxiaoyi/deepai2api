// 日志格式：JSON lines 必须一条一行、字段可解析。
//
// 这条链路挂了不会报错，只会让 Loki / jq 静默解析失败，
// 排障时才发现日志是废的。

import { test } from "node:test";
import assert from "node:assert/strict";

import { makeLogger, LEVELS } from "../src/log.mjs";

function capture(options) {
  const chunks = [];
  const log = makeLogger({ ...options, write: (chunk) => chunks.push(chunk) });
  return { log, chunks, text: () => chunks.join("") };
}

test("文本格式带 level 前缀", () => {
  const { log, text } = capture({ level: "info" });
  log("info", "hello");
  assert.equal(text(), "[info] hello\n");
});

test("低于阈值的不输出", () => {
  const { log, chunks } = capture({ level: "warn" });
  log("debug", "no");
  log("info", "no");
  log("warn", "yes");
  log("error", "yes");
  assert.equal(chunks.length, 2);
});

test("silent 什么都不输出", () => {
  const { log, chunks } = capture({ level: "silent" });
  log("error", "boom");
  assert.equal(chunks.length, 0);
});

test("未知 level 按最宽松处理（不吞 error）", () => {
  const { log, chunks } = capture({ level: "debug" });
  log("nonsense", "x");
  log("error", "boom");
  assert.equal(chunks.length, 2);
});

test("JSON 格式一行一条", () => {
  const { log, chunks } = capture({ level: "info", format: "json" });
  log("info", "hello");
  log("warn", "two");
  assert.equal(chunks.length, 2);
  for (const chunk of chunks) {
    assert.ok(chunk.endsWith("\n"), "每条必须以换行结尾");
    assert.equal(chunk.trimEnd().includes("\n"), false, "一条里不能有裸换行");
  }
});

test("JSON 字段可解析", () => {
  const { log, chunks } = capture({ level: "info", format: "json" });
  log("info", "listening on http://127.0.0.1:8787");
  const record = JSON.parse(chunks[0]);
  assert.equal(record.level, "info");
  assert.equal(record.msg, "listening on http://127.0.0.1:8787");
  assert.ok(record.ts, "要带时间戳");
  assert.equal(record.requestId, undefined, "没有前缀就不该有 requestId 字段");
});

test("requestId 前缀拆成字段", () => {
  const { log, chunks } = capture({ level: "debug", format: "json" });
  log("debug", "[abc123def456] GET /v1/models 200 12ms");
  const record = JSON.parse(chunks[0]);
  assert.equal(record.requestId, "abc123def456");
  assert.equal(record.msg, "GET /v1/models 200 12ms");
});

test("太短的前缀不当 requestId", () => {
  const { log, chunks } = capture({ level: "debug", format: "json" });
  log("debug", "[ab] not an id");
  const record = JSON.parse(chunks[0]);
  assert.equal(record.requestId, undefined, "2 位不可能是 requestId");
  assert.equal(record.msg, "[ab] not an id");
});

test("消息里的双引号和换行不破坏 JSON", () => {
  const { log, chunks } = capture({ level: "error", format: "json" });
  log("error", 'unexpected "quoted" token\nsecond line');
  const record = JSON.parse(chunks[0]);
  assert.equal(record.msg, 'unexpected "quoted" token\nsecond line');
  assert.equal(chunks.length, 1, "换行必须被转义，不能切成两条");
});

test("消息里的对象不会被误当字段", () => {
  const { log, chunks } = capture({ level: "info", format: "json" });
  log("info", '{"level":"error","msg":"fake"}');
  const record = JSON.parse(chunks[0]);
  assert.equal(record.level, "info", "外部字符串不能覆盖真实 level");
  assert.equal(record.msg, '{"level":"error","msg":"fake"}');
});

test("LEVELS 顺序正确", () => {
  assert.ok(LEVELS.silent < LEVELS.error);
  assert.ok(LEVELS.error < LEVELS.warn);
  assert.ok(LEVELS.warn < LEVELS.info);
  assert.ok(LEVELS.info < LEVELS.debug);
});