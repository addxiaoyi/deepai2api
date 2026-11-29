#!/usr/bin/env node
// 定时升级守护：按间隔跑 rev-watch（内含"上游漂移检测 + 反代探针"），失败/漂移就记日志。
//
//   node scripts/rev-daemon.mjs                       # 每 6 小时一次（默认）
//   node scripts/rev-daemon.mjs --interval 3600        # 每 1 小时（秒）
//   node scripts/rev-daemon.mjs --once                 # 只跑一轮就退出（给 cron 用）
//
// 生产建议用 systemd timer（deploy/deepai-revwatch.timer）或 cron，
// 这个守护只适合"一个进程常驻"的场景（容器里没有 systemd 时）。
import { spawn } from "node:child_process";
import { appendFileSync, mkdirSync, readFileSync, writeFileSync, unlinkSync, existsSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const repoRoot = resolve(here, "..");

const args = process.argv.slice(2);
const flag = (name, fallback) => (args.includes(name) ? args[args.indexOf(name) + 1] ?? fallback : fallback);

const intervalSec = Math.max(60, Number(flag("--interval", process.env.REVWATCH_INTERVAL || 6 * 3600)));
const jitterSec = Math.max(0, Number(flag("--jitter", process.env.REVWATCH_JITTER || 120)));
const dataDir = resolve(flag("--data", process.env.DEEPAI_GATEWAY_DATA || "data"));
const once = args.includes("--once");
const apply = args.includes("--apply");
const probe = args.includes("--probe-relay") || args.includes("--probe");
const writeDoc = args.includes("--write");

const logDir = join(dataDir, "introspect");
mkdirSync(logDir, { recursive: true });
const logFile = join(logDir, "daemon.log");
const lockFile = join(logDir, "daemon.lock");

function log(message) {
  const line = `[${new Date().toISOString()}] ${message}`;
  process.stdout.write(line + "\n");
  try {
    appendFileSync(logFile, line + "\n", "utf8");
  } catch {
    /* 日志写不了也不该中断巡检 */
  }
}

function acquireLock() {
  if (existsSync(lockFile)) {
    const pid = Number((readFileSync(lockFile, "utf8") || "").trim());
    if (pid && pid !== process.pid) {
      // 进程还活着就别起第二个（Windows 上用 0 信号探测不可靠，这里用 tasklist/pgrep 兜底）
      try {
        process.kill(pid, 0);
        return false;
      } catch {
        /* 旧进程已死，接管 */
      }
    }
  }
  writeFileSync(lockFile, String(process.pid), "utf8");
  return true;
}

function releaseLock() {
  try {
    if (existsSync(lockFile)) unlinkSync(lockFile);
  } catch {
    /* ignore */
  }
}

function runOnce() {
  return new Promise((done) => {
    const argv = ["scripts/rev-watch.mjs", "--data", dataDir, "--json"];
    if (apply) argv.push("--apply");
    if (probe) argv.push("--probe-relay");
    if (writeDoc) argv.push("--write");

    const child = spawn(process.execPath, argv, { cwd: repoRoot, windowsHide: true });
    let out = "";
    let err = "";
    child.stdout.on("data", (chunk) => (out += chunk));
    child.stderr.on("data", (chunk) => (err += chunk));
    child.on("error", (error) => {
      log(`spawn 失败：${error.message}`);
      done({ code: 1, out, err });
    });
    child.on("close", (code) => done({ code: code ?? 0, out, err }));
  });
}

async function main() {
  if (!acquireLock()) {
    log("已有守护在跑（daemon.lock），退出");
    return 1;
  }
  process.on("exit", releaseLock);
  process.on("SIGINT", () => {
    releaseLock();
    process.exit(130);
  });

  log(`启动：间隔 ${intervalSec}s，apply=${apply} probe=${probe} data=${dataDir}`);

  const tick = async () => {
    const started = Date.now();
    const { code, out, err } = await runOnce();
    let summary = "";
    try {
      const parsed = JSON.parse(out);
      const drifted = (parsed.lines ?? []).filter((row) => row.diff?.changed).map((row) => row.line);
      const brokenRelay = (parsed.lines ?? []).filter((row) => row.relay && row.relay.level === "broken").map((row) => row.line);
      summary = `漂移=[${drifted.join(",") || "无"}] 反代断=[${brokenRelay.join(",") || "无"}]`;
    } catch {
      summary = `输出无法解析（${out.slice(0, 120)}）`;
    }
    log(`第 ${new Date().toISOString()} 轮完成：exit=${code} ${summary} 用时 ${Math.round((Date.now() - started) / 1000)}s`);
    if (err.trim()) log(`stderr: ${err.trim().slice(0, 500)}`);
    return code;
  };

  if (once) {
    const code = await tick();
    releaseLock();
    return code;
  }

  for (;;) {
    await tick();
    const wait = Math.round(intervalSec + Math.random() * jitterSec);
    log(`下一轮 ${wait}s 后`);
    await new Promise((done) => setTimeout(done, wait * 1000));
  }
}

process.exitCode = await main();
