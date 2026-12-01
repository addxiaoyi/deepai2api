// 自动巡检 + 自动补池。
//
//   node scripts/autopilot.mjs                 # 常驻，每 15 分钟一轮
//   node scripts/autopilot.mjs --once          # 只跑一轮（给计划任务用）
//   node scripts/autopilot.mjs --dry-run       # 只报告，不动手
//
// 每轮做四件事：
//   1. 探活：/healthz、/readyz 不通就告警
//   2. 补池：某条线账号数低于 min 且注册前置已就绪 → 自动起一轮注册
//   3. 日志轮转：out/*.log 超过阈值就切
//   4. 每日备份：每天一次 data/ 快照
//
// 配置：data/autopilot.json（没有就用默认值）
//   {
//     "intervalSec": 900,
//     "webhook": "https://…",            // 可选，出问题时 POST 一条 JSON
//     "pools": { "agnes": { "min": 3, "count": 2 } },
//     "backupHour": 4,
//     "logRotateMb": 10,
//     "backupKeep": 10
//   }
//
// 这是"把已经写好的脚本串起来定时跑"，不是新造一套逻辑：
// 补池调的是 /api/admin/<line>/register，备份调的是 scripts/pool-backup.py，
// 轮转调的是 scripts/log-rotate.py。

import { spawnSync } from "node:child_process";
import { appendFileSync, existsSync, mkdirSync, readdirSync, readFileSync, statSync, unlinkSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const repoRoot = resolve(here, "..");
const args = process.argv.slice(2);
const flag = (name, fallback) => (args.includes(name) ? args[args.indexOf(name) + 1] ?? fallback : fallback);
const once = args.includes("--once");
const dryRun = args.includes("--dry-run");

const dataDir = resolve(flag("--data", process.env.DEEPAI_GATEWAY_DATA || "data"));
const gateway = String(flag("--gateway", process.env.DEEPAI_GATEWAY_URL || "http://127.0.0.1:8787")).replace(/\/+$/, "");
// token 来源优先级：--token > 环境变量 > data/autopilot.json 的 token > userdata/admin-token
function resolveToken() {
  const explicit = String(flag("--token", process.env.DEEPAI_GATEWAY_TOKEN || "")).trim();
  if (explicit) return explicit;
  try {
    const config = JSON.parse(readFileSync(join(dataDir, "autopilot.json"), "utf8"));
    if (config.token) return String(config.token).trim();
  } catch {
    /* 没配就算了 */
  }
  for (const candidate of [join(dataDir, "userdata", "admin-token"), join(repoRoot, "data", "userdata", "admin-token")]) {
    if (existsSync(candidate)) {
      const value = readFileSync(candidate, "utf8").trim();
      if (value) return value;
    }
  }
  return "";
}

const token = resolveToken();

const CONFIG_PATH = join(dataDir, "autopilot.json");
const STATE_PATH = join(dataDir, "autopilot-state.json");
const LOG_PATH = join(dataDir, "autopilot.log");

const DEFAULTS = {
  intervalSec: 900,
  webhook: "",
  pools: {},
  backupHour: 4,
  logRotateMb: 10,
  backupKeep: 10,
  appCheck: true,          // Clever AI 的 App Check 过期后全线 403，自动续
  exportRetentionDays: 14, // data/exports 里超过这个天数的导出删掉
  unhealthyAlertRatio: 0.8,// 一条线超过这个比例不健康就告警
};

function loadConfig() {
  if (!existsSync(CONFIG_PATH)) return { ...DEFAULTS };
  try {
    return { ...DEFAULTS, ...JSON.parse(readFileSync(CONFIG_PATH, "utf8")) };
  } catch (error) {
    log(`配置读不了（${error.message}），用默认值`);
    return { ...DEFAULTS };
  }
}

function log(message) {
  const line = `${new Date().toISOString()} ${message}`;
  console.log(line);
  try {
    mkdirSync(dataDir, { recursive: true });
    appendFileSync(LOG_PATH, `${line}\n`);
  } catch {
    /* 日志写不进去不该让巡检崩 */
  }
}

async function api(path, options = {}) {
  const res = await fetch(`${gateway}${path}`, {
    ...options,
    headers: { Authorization: `Bearer ${token}`, ...(options.headers ?? {}) },
    signal: AbortSignal.timeout(30_000),
  });
  let body = null;
  try {
    body = await res.json();
  } catch {
    body = null;
  }
  return { status: res.status, body };
}

async function alert(config, level, title, detail) {
  const payload = { level, title, detail, at: new Date().toISOString() };
  log(`[告警/${level}] ${title} — ${detail}`);
  if (!config.webhook) return;
  try {
    await fetch(config.webhook, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: AbortSignal.timeout(10_000),
    });
  } catch (error) {
    log(`webhook 发送失败：${error.message}`);
  }
}

function runPython(script, extra = []) {
  const result = spawnSync(process.env.PYTHON ?? "python", [join(repoRoot, "scripts", script), ...extra], {
    cwd: repoRoot,
    encoding: "utf8",
    timeout: 120_000,
  });
  return { ok: result.status === 0, out: String(result.stdout ?? "").trim(), err: String(result.stderr ?? "").trim() };
}

// ---------------------------------------------------------------- 四个步骤

async function checkHealth(config) {
  const results = [];
  for (const path of ["/healthz", "/readyz"]) {
    try {
      const res = await api(path);
      // readyz 允许 503（没配 Key），但要记下来
      results.push({ path, status: res.status, ok: path === "/readyz" ? res.status < 500 : res.status === 200 });
      if (path === "/readyz" && res.status === 503) {
        const failing = Object.entries(res.body?.checks ?? {})
          .filter(([, value]) => value && value.ok === false)
          .map(([key]) => key);
        log(`readyz 503：${failing.join(" / ") || "未知"} 未就绪`);
      }
    } catch (error) {
      results.push({ path, status: 0, ok: false });
      await alert(config, "error", "网关不可达", `${gateway}${path}：${error.message}`);
    }
  }
  return results;
}

async function replenish(config) {
  const entries = Object.entries(config.pools ?? {}).filter(([, rule]) => Number(rule?.min) > 0);
  if (!entries.length) return [];

  const snapshot = await api("/api/admin/lines");
  if (snapshot.status !== 200) {
    log("拉线列表失败，跳过补池");
    return [];
  }
  const byId = new Map(snapshot.body.lines.map((line) => [line.id, line]));
  const actions = [];

  for (const [id, rule] of entries) {
    const line = byId.get(id);
    if (!line) {
      log(`补池：未知的线 ${id}`);
      continue;
    }
    const total = line.stats?.total ?? 0;
    if (total >= Number(rule.min)) continue;
    if (line.running) {
      log(`补池：${id} 已有任务在跑，跳过`);
      continue;
    }
    if (line.readiness && line.readiness.ready === false) {
      log(`补池：${id} 前置未就绪（${(line.readiness.blockers ?? []).join("；")}）`);
      continue;
    }

    const count = Math.max(1, Number(rule.count ?? Number(rule.min) - total));
    if (dryRun) {
      log(`[dry] 补池：${id} 现有 ${total} < ${rule.min}，本应注册 ${count} 个`);
      actions.push({ id, action: "would-register", count });
      continue;
    }

    try {
      const started = await api(`/api/admin/${id}/register`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ count, concurrency: Number(rule.concurrency ?? 1) }),
      });
      if (started.status === 202) {
        log(`补池：${id} 启动注册 ${count} 个`);
        actions.push({ id, action: "registered", count });
      } else {
        log(`补池：${id} 启动失败 HTTP ${started.status} ${started.body?.error?.message ?? ""}`);
        actions.push({ id, action: "failed", status: started.status });
      }
    } catch (error) {
      await alert(config, "warn", `补池失败：${id}`, error.message);
    }
  }
  return actions;
}

function rotateLogs(config) {
  if (dryRun) return { ok: true, out: "[dry] 跳过日志轮转" };
  return runPython("log-rotate.py", ["--max-mb", String(config.logRotateMb), "--keep", "5"]);
}

function maybeBackup(config, state) {
  const now = new Date();
  if (now.getHours() !== Number(config.backupHour)) return null;
  const today = now.toISOString().slice(0, 10);
  if (state.lastBackupDay === today) return null;

  if (dryRun) {
    log("[dry] 今天该做备份了");
    return { ok: true, out: "[dry]" };
  }
  const result = runPython("pool-backup.py", ["create", "--label", "auto"]);
  if (result.ok) {
    runPython("pool-backup.py", ["prune", "--keep", String(config.backupKeep)]);
    state.lastBackupDay = today;
    log(`备份完成：${result.out.split("\n")[0]}`);
  } else {
    log(`备份失败：${result.err || result.out}`);
  }
  return result;
}

async function probePools(config) {
  const snapshot = await api("/api/admin/lines");
  if (snapshot.status !== 200) return [];
  const problems = [];

  for (const line of snapshot.body.lines) {
    const stats = line.stats ?? {};
    const total = Number(stats.total ?? 0);
    if (total === 0) continue; // 空池不算故障，补池逻辑负责

    const unhealthy = Number(stats.unhealthy ?? 0);
    const cooling = Number(stats.cooling ?? 0);
    const bad = unhealthy + cooling;
    if (bad / total >= Number(config.unhealthyAlertRatio)) {
      const message = `${line.id}：${bad}/${total} 个号不健康（unhealthy=${unhealthy} cooling=${cooling}）`;
      await alert(config, "warn", "号池大面积失效", message);
      problems.push({ id: line.id, bad, total });
    }
  }
  return problems;
}

async function renewAppCheck(config) {
  if (config.appCheck === false) return { skipped: true };
  const status = await api("/api/admin/cleverai/status");
  if (status.status !== 200) return { skipped: true };

  const valid = status.body?.appCheck?.valid ?? status.body?.relay?.appCheck?.valid;
  if (valid !== false) return { valid: true };

  if (dryRun) {
    log("[dry] Clever AI App Check 已过期，本应续期");
    return { renewed: false, dry: true };
  }
  const renewed = await api("/api/admin/cleverai/appcheck", { method: "POST" });
  if (renewed.status === 200) {
    log("Clever AI App Check 已自动续期");
    return { renewed: true };
  }
  await alert(config, "warn", "App Check 续期失败", `HTTP ${renewed.status}`);
  return { renewed: false, status: renewed.status };
}

function cleanupExports(config) {
  const days = Number(config.exportRetentionDays ?? 0);
  if (!(days > 0)) return { skipped: true };
  const dir = join(dataDir, "exports");
  if (!existsSync(dir)) return { skipped: true, reason: "no-dir" };

  const cutoff = Date.now() - days * 24 * 3600 * 1000;
  let removed = 0;
  let freed = 0;
  for (const name of readdirSync(dir)) {
    const path = join(dir, name);
    try {
      const info = statSync(path);
      if (!info.isFile()) continue;
      if (info.mtimeMs >= cutoff) continue;
      if (dryRun) {
        log(`[dry] 会删导出 ${name}`);
        continue;
      }
      unlinkSync(path);
      removed += 1;
      freed += info.size;
    } catch {
      /* 单个文件失败不影响其它 */
    }
  }
  if (removed) log(`清理导出 ${removed} 个，释放 ${(freed / 1024 / 1024).toFixed(1)}MB`);
  return { removed, freed };
}

// ---------------------------------------------------------------- 主循环

function readState() {
  if (!existsSync(STATE_PATH)) return {};
  try {
    return JSON.parse(readFileSync(STATE_PATH, "utf8"));
  } catch {
    return {};
  }
}

function writeState(state) {
  try {
    mkdirSync(dataDir, { recursive: true });
    writeFileSync(STATE_PATH, JSON.stringify(state, null, 2));
  } catch {
    /* ignore */
  }
}

async function tick() {
  const config = loadConfig();
  const state = readState();
  const round = { at: new Date().toISOString(), health: [], pools: [], backup: null, rotate: null };

  round.health = await checkHealth(config);
  round.poolHealth = await probePools(config);
  round.appCheck = await renewAppCheck(config);
  round.pools = await replenish(config);
  round.rotate = rotateLogs(config);
  round.exports = cleanupExports(config);
  round.backup = maybeBackup(config, state);

  state.lastRound = round;
  state.rounds = (state.rounds ?? 0) + 1;
  writeState(state);
  log(`一轮结束：健康 ${round.health.filter((item) => item.ok).length}/${round.health.length}，池异常 ${round.poolHealth.length}，补池动作 ${round.pools.length}，导出清理 ${round.exports.removed ?? 0}`);
  return round;
}

if (once) {
  await tick();
  process.exit(0);
}

const config = loadConfig();
log(`autopilot 启动：每 ${config.intervalSec}s 一轮，网关 ${gateway}，补池规则 ${Object.keys(config.pools ?? {}).length} 条`);
await tick();
setInterval(() => {
  tick().catch((error) => log(`轮次异常：${error.message}`));
}, Math.max(60, Number(config.intervalSec)) * 1000);
