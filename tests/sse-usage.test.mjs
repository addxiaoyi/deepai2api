// SSE usage 抽取：chunk 边界、半截 JSON、超长行、[DONE]。

import { test } from "node:test";
import assert from "node:assert/strict";

import { createSseUsageParser } from "../src/sse-usage.mjs";

function feed(parser, ...chunks) {
  let last = null;
  for (const chunk of chunks) {
    const found = parser.push(chunk);
    if (found) last = found;
  }
  return last;
}

test("单个完整 usage 帧", () => {
  const parser = createSseUsageParser();
  const usage = feed(parser, 'data: {"id":"x","usage":{"prompt_tokens":12,"completion_tokens":34}}\n\n');
  assert.deepEqual(usage, { promptTokens: 12, completionTokens: 34, totalTokens: 0 });
});

test("普通 token 帧不返回 usage", () => {
  const parser = createSseUsageParser();
  const usage = feed(parser, 'data: {"choices":[{"delta":{"content":"hi"}}]}\n\n');
  assert.equal(usage, null);
});

test("[DONE] 被忽略", () => {
  const parser = createSseUsageParser();
  assert.equal(feed(parser, "data: [DONE]\n\n"), null);
});

test("chunk 边界把 JSON 切成两半也能解析", () => {
  const parser = createSseUsageParser();
  const head = 'data: {"id":"x","usage":{"prompt_tok';
  const tail = 'ens":5,"completion_tokens":7}}\n\n';
  const first = parser.push(head);
  assert.equal(first, null);
  const second = parser.push(tail);
  assert.deepEqual(second, { promptTokens: 5, completionTokens: 7, totalTokens: 0 });
});

test("多个帧里取最后一个 usage", () => {
  const parser = createSseUsageParser();
  const usage = feed(
    parser,
    'data: {"usage":{"prompt_tokens":1,"completion_tokens":2}}\n\n',
    'data: {"usage":{"prompt_tokens":3,"completion_tokens":4}}\n\n',
  );
  assert.deepEqual(usage, { promptTokens: 3, completionTokens: 4, totalTokens: 0 });
});

test("Buffer 也能喂", () => {
  const parser = createSseUsageParser();
  const usage = parser.push(Buffer.from('data: {"usage":{"prompt_tokens":9,"completion_tokens":8}}\n\n'));
  assert.equal(usage.promptTokens, 9);
});

test("只有 total_tokens 也算", () => {
  const parser = createSseUsageParser();
  const usage = feed(parser, 'data: {"usage":{"total_tokens":100}}\n\n');
  assert.equal(usage.totalTokens, 100);
});

test("没有换行结尾的最后一帧靠 flush 捞出来", () => {
  const parser = createSseUsageParser();
  assert.equal(parser.push('data: {"usage":{"prompt_tokens":2,"completion_tokens":3}}'), null);
  const tail = parser.flush();
  assert.deepEqual(tail, { promptTokens: 2, completionTokens: 3, totalTokens: 0 });
});

test("flush 之后缓冲清空", () => {
  const parser = createSseUsageParser();
  parser.push("data: {\"usage\":{\"prompt_tokens\":1}}");
  parser.flush();
  assert.equal(parser.flush(), null);
});

test("超长行被跳过，不会卡住", () => {
  const parser = createSseUsageParser();
  const huge = `data: ${"x".repeat(70_000)}\n`;
  assert.equal(feed(parser, huge), null);
  // 后面的正常帧仍然能解析
  const usage = feed(parser, 'data: {"usage":{"prompt_tokens":4,"completion_tokens":5}}\n');
  assert.equal(usage.promptTokens, 4);
});

test("缓冲区不会无限增长", () => {
  const parser = createSseUsageParser();
  // 一直喂没有换行的数据
  for (let i = 0; i < 10; i++) parser.push("y".repeat(100_000));
  // 还能正常工作（不 OOM 就行；这里断言后续帧仍可解析）
  const usage = feed(parser, '\ndata: {"usage":{"prompt_tokens":1,"completion_tokens":1}}\n');
  assert.equal(usage.promptTokens, 1);
});

test("非 JSON 的 data 行不抛异常", () => {
  const parser = createSseUsageParser();
  assert.equal(feed(parser, "data: not json usage\n"), null);
});

test("空行和注释行被忽略", () => {
  const parser = createSseUsageParser();
  assert.equal(feed(parser, ": ping\n\n"), null);
});
