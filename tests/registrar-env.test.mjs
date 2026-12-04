// 注册机环境注入：PYTHONPATH 去重、报告路径保留调用方值。

import { test } from "node:test";
import assert from "node:assert/strict";
import { delimiter } from "node:path";

import { installProxyHook, proxyHookEnv, proxyHookDir, proxyReportFile } from "../src/registrar-env.mjs";

test("proxyHookDir 指向 tools/proxy-hook", () => {
  assert.match(proxyHookDir("/repo"), /tools[\\/]proxy-hook$/);
});

test("proxyReportFile 指向 data/proxy-report.jsonl", () => {
  assert.match(proxyReportFile("/repo"), /data[\\/]proxy-report\.jsonl$/);
});

test("空 PYTHONPATH 时只加钩子目录", () => {
  const env = proxyHookEnv("/repo", { PYTHONPATH: "" });
  assert.equal(env.PYTHONPATH, proxyHookDir("/repo"));
});

test("已有 PYTHONPATH 时前置且保留原值", () => {
  const env = proxyHookEnv("/repo", { PYTHONPATH: "/other" });
  assert.deepEqual(env.PYTHONPATH.split(delimiter), [proxyHookDir("/repo"), "/other"]);
});

test("重复调用不会重复插入", () => {
  const first = proxyHookEnv("/repo", { PYTHONPATH: "" });
  const second = proxyHookEnv("/repo", { PYTHONPATH: first.PYTHONPATH });
  assert.equal(second.PYTHONPATH, first.PYTHONPATH);
  assert.equal(second.PYTHONPATH.split(delimiter).length, 1);
});

test("已存在的 PROXY_REPORT_FILE 被保留", () => {
  const env = proxyHookEnv("/repo", { PROXY_REPORT_FILE: "/custom/r.jsonl" });
  assert.equal(env.PROXY_REPORT_FILE, "/custom/r.jsonl");
});

test("没有 PROXY_REPORT_FILE 时给默认值", () => {
  const env = proxyHookEnv("/repo", {});
  assert.equal(env.PROXY_REPORT_FILE, proxyReportFile("/repo"));
});

test("空白 PROXY_REPORT_FILE 视为未设置", () => {
  const env = proxyHookEnv("/repo", { PROXY_REPORT_FILE: "   " });
  assert.equal(env.PROXY_REPORT_FILE, proxyReportFile("/repo"));
});

test("installProxyHook 写进传入的 env 对象", () => {
  const env = {};
  const applied = installProxyHook("/repo", env);
  assert.equal(env.PYTHONPATH, applied.PYTHONPATH);
  assert.equal(env.PROXY_REPORT_FILE, applied.PROXY_REPORT_FILE);
});

test("installProxyHook 幂等", () => {
  const env = {};
  installProxyHook("/repo", env);
  const once = env.PYTHONPATH;
  installProxyHook("/repo", env);
  assert.equal(env.PYTHONPATH, once);
});