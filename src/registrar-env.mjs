// 注册机子进程的环境注入。
//
// 为什么在网关进程里改 process.env：
//   二十多个注册机模块各自 spawn Python，逐个改它们的 env 太容易漏。
//   Node 的 spawn 默认继承 process.env，所以在网关启动时设一次，
//   所有子进程自动带上 —— 这是唯一「只改一处、覆盖全部」的位置。
//
// 只注入两样东西：
//   PYTHONPATH        让 `sitecustomize` 能被自动 import（代理上报钩子）
//   PROXY_REPORT_FILE 钩子写哪个文件（和 src/proxy-report.mjs 读的是同一个）
//
// 不改别的：LD_PRELOAD / NODE_OPTIONS 这类改动影响面太大，不值得。

import { delimiter, join } from "node:path";

export const REPORT_FILENAME = "proxy-report.jsonl";

export function proxyHookDir(repoRoot) {
  return join(repoRoot, "tools", "proxy-hook");
}

export function proxyReportFile(repoRoot) {
  return join(repoRoot, "data", REPORT_FILENAME);
}

/**
 * 计算要注入的环境变量。
 *
 * 幂等：重复调用不会把同一个目录加进 PYTHONPATH 十次
 * （真实场景是网关重启，但测试里会连着调好几次）。
 */
export function proxyHookEnv(repoRoot, env = process.env) {
  const hook = proxyHookDir(repoRoot);
  const report = proxyReportFile(repoRoot);

  const current = String(env.PYTHONPATH ?? "");
  const parts = current.split(delimiter).filter(Boolean);
  if (!parts.includes(hook)) parts.unshift(hook);

  return {
    PYTHONPATH: parts.join(delimiter),
    PROXY_REPORT_FILE: String(env.PROXY_REPORT_FILE ?? "").trim() || report,
  };
}

/**
 * 把注入写进 `env`（默认 process.env）。返回实际生效的值，方便日志确认。
 *
 * `PROXY_REPORT_FILE` 已存在时保留调用方的值：有人可能想把报告指到别处。
 */
export function installProxyHook(repoRoot, env = process.env) {
  const next = proxyHookEnv(repoRoot, env);
  env.PYTHONPATH = next.PYTHONPATH;
  env.PROXY_REPORT_FILE = next.PROXY_REPORT_FILE;
  return next;
}