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
import { appendFileSync, existsSync, mkdirSync, readdirSync, readFileSync, rmSync, statSync, unlinkSync, writeFileSync } from "node:fs";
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
// token 来源优先级：--token > 环境变量 > data/secrets/autopilot.token > userdata/admin-token
//
// 刻意不再从 data/autopilot.json 读：那份文件是配置（会被人看、会进备份），
// 明文口令不该混在里面。要落盘就放 data/secrets/，那个目录 0600 且被 gitignore。
function resolveToken() {
  const explicit = String(flag("--token", process.env.DEEPAI_GATEWAY_TOKEN || "")).trim();
  if (explicit) return explicit;

  for (const candidate of [
    join(dataDir, "secrets", "autopilot.token"),
    join(dataDir, "userdata", "admin-token"),
  ]) {
    try {
      if (!existsSync(candidate)) continue;
      const value = readFileSync(candidate, "utf8").trim();
      if (value) return value;
    } catch {
      /* 读不了就继续找下一个 */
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
  browserProfileCacheDays: 3, // 浏览器 profile 里缓存超过这个天数就清（不动 cookie/session）
  dataWarnMb: 2048,        // data/ 超过这个体积告警
  domainRenewDays: 30,     // 域名剩余天数低于这个就尝试续期
  probeKeys: false,        // 定时打每条线的 /v1/models 验证 Key 还有效（会消耗额度）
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
  // fetch 只认字符串/Buffer/URLSearchParams 作为 body；传对象会被**静默忽略**，
  // 于是 { dryRun: true } 这类开关根本没到服务端 —— 曾经因此在 --dry-run 里
  // 真的造了 20 个邮箱号。这里统一序列化并补 Content-Type。
  const init = { ...options };
  if (init.body && typeof init.body === "object" && !(init.body instanceof ArrayBuffer) && !ArrayBuffer.isView(init.body)) {
    init.body = JSON.stringify(init.body);
    init.headers = { "Content-Type": "application/json", ...(init.headers ?? {}) };
  }
  const res = await fetch(`${gateway}${path}`, {
    ...init,
    headers: { Authorization: `Bearer ${token}`, ...(init.headers ?? {}) },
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

/**
 * 邮箱池：低于阈值就补货，补不满就告警。
 *
 * 顺序上必须在「补池」之前：补池要去注册新号，而注册第一步就是领邮箱。
 * 池里没号时补池必然失败，白跑一轮。
 */
async function replenishMailPool(config, { dryRun = false } = {}) {
  const rule = config.mailPool ?? {};
  const target = Number(rule.target ?? 30);
  if (rule.enabled === false) return { skipped: true };

  // dry-run 不该有外部副作用：连补货请求都不发，只报缺口
  if (dryRun) {
    const peek = await api("/api/admin/mailhub/pool");
    const usable = Number(peek.body?.available ?? 0) + Number(peek.body?.leased ?? 0);
    const needed = Math.max(0, target - usable);
    log(`[dry] 邮箱池 ${usable}/${target}，本应补 ${needed} 个`);
    return { ok: true, dryRun: true, usable, added: 0, needed };
  }

  const check = await api("/api/admin/mailhub/pool");
  if (check.status !== 200) {
    log(`邮箱池不可用（HTTP ${check.status}）：${check.body?.error ?? ""}`, "warn");
    return { ok: false, status: check.status };
  }

  const usable = Number(check.body?.available ?? 0) + Number(check.body?.leased ?? 0);
  if (usable >= target) return { ok: true, usable, added: 0 };

  log(`邮箱池 ${usable}/${target}，开始补货（batch=${Number(rule.batch ?? 20)}）`);
  const result = await api("/api/admin/mailhub/pool/replenish", {
    method: "POST",
    body: { target, batch: Number(rule.batch ?? 20), dryRun },
  });

  const added = Number(result.body?.added ?? 0);
  if (result.status !== 200 || result.body?.ok === false) {
    await alert(config, "warn", "邮箱池补货失败", `${result.body?.code ?? result.status}：${result.body?.error ?? ""}`);
    return { ok: false, added: 0, status: result.status };
  }

  const after = Number(result.body?.stats?.available ?? 0) + Number(result.body?.stats?.leased ?? 0);
  if (after === 0 && target > 0) {
    // 补完还是空的：多数是没配 DUCKMAIL_API_KEY，光靠重试解决不了
    await alert(config, "warn", "邮箱池仍然是空", `目标 ${target}，补货新增 ${added} 个。检查 DUCKMAIL_API_KEY 与 provider 配置。`);
  }
  return { ok: true, added, usable: after };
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

/** 浏览器 profile 里这些目录是纯缓存，删了不影响登录态。 */
const PROFILE_CACHE_DIRS = [
  "cache2",
  "startupCache",
  "shader-cache",
  "gmp-widevinecdm",
  "gmp-gmpopenh264",
  "storage/default/cache",
  "storage/temporary",
  "storage/permanent/ce-cache",
  // 注意：storage/default 下那 34MB 是 moz-extension 的 IndexedDB，
  // 存的是扩展自己的状态（配置、已过的验证码）。删了扩展要重新配，所以不碰。
  "crashes",
  "minidumps",
];

/** 这些必须留着，删了会掉登录态。 */
const PROFILE_KEEP = new Set([
  "cookies.sqlite",
  "cookies.sqlite-wal",
  "logins.json",
  "key4.db",
  "cert9.db",
  "prefs.js",
  "sessionstore.jsonlz4",
]);

function dirSize(path) {
  let total = 0;
  let stack = [path];
  while (stack.length) {
    const current = stack.pop();
    let entries;
    try {
      entries = readdirSync(current, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const entry of entries) {
      const child = join(current, entry.name);
      if (entry.isDirectory()) stack.push(child);
      else {
        try {
          total += statSync(child).size;
        } catch {
          /* 单个文件读不到就跳过 */
        }
      }
    }
  }
  return total;
}

function rmTree(path) {
  try {
    rmSync(path, { recursive: true, force: true });
    return true;
  } catch {
    return false;
  }
}

/**
 * 清浏览器 profile 的缓存目录。
 *
 * data/aws/profile 有 115MB，其中 cache2 + storage + startupCache +
 * gmp-widevinecdm 占 100MB —— 全是 Firefox 的缓存和 DRM 模块。
 * 注册跑完后这些没有任何价值，但不清就一直堆。
 */
function cleanupBrowserProfiles(config) {
  const days = Number(config.browserProfileCacheDays ?? 0);
  const root = join(dataDir);
  if (!existsSync(root)) return { skipped: true, reason: "no-data" };

  let freed = 0;
  let removed = 0;
  const touched = [];

  for (const name of readdirSync(root)) {
    const profile = join(root, name, "profile");
    if (!existsSync(profile)) continue;

    for (const rel of PROFILE_CACHE_DIRS) {
      const target = join(profile, rel);
      if (!existsSync(target)) continue;
      const size = dirSize(target);
      if (size === 0) continue;

      // 按天算过期：缓存目录的 mtime 太老才清，避免正在跑的注册被打断
      if (days > 0) {
        try {
          const ageDays = (Date.now() - statSync(target).mtimeMs) / 86_400_000;
          if (ageDays < days) continue;
        } catch {
          continue;
        }
      }

      if (dryRun) {
        log(`[dry] 会清 ${name}/profile/${rel}（${(size / 1024 / 1024).toFixed(1)}MB）`);
        freed += size;
        removed += 1;
        continue;
      }
      if (rmTree(target)) {
        freed += size;
        removed += 1;
        touched.push(`${name}/${rel}`);
      }
    }
  }

  if (removed) log(`清理浏览器缓存 ${removed} 个目录，释放 ${(freed / 1024 / 1024).toFixed(1)}MB`);
  return { removed, freed, touched };
}

/** data/ 总体积。 */
function dataSize() {
  return dirSize(dataDir);
}

/**
 * 域名巡检。
 *
 * 两条硬规则：
 *   1. TransFur 域名注册后 7 天内必须有 DNS 记录，否则被删
 *   2. 到期前 90 天到到期后 30 天之间才能续期
 *
 * 所以这里做两件事：快到期就续，没有 DNS 记录就告警。
 */
async function checkDomains(config) {
  const poolPath = join(dataDir, "domains.json");
  if (!existsSync(poolPath)) return { skipped: true, reason: "no-pool" };

  let pool;
  try {
    pool = JSON.parse(readFileSync(poolPath, "utf8"));
  } catch {
    return { skipped: true, reason: "bad-pool" };
  }
  const domains = Array.isArray(pool.domains) ? pool.domains : [];
  if (!domains.length) return { total: 0 };

  const renewDays = Number(config.domainRenewDays ?? 0);
  const now = Date.now();
  const result = { total: domains.length, expiring: [], renewed: [], noDns: [], noMx: [] };

  for (const row of domains) {
    if (!row.mx) result.noMx.push(row.fqdn);

    // 7 天规则：从 syncedAt 算，没有 DNS 记录就提醒
    if (!row.mx && row.syncedAt) {
      const ageDays = (now - Date.parse(row.syncedAt)) / 86_400_000;
      if (ageDays > 6) result.noDns.push(row.fqdn);
    }

    if (!row.expiresAt || row.permanent) continue;
    const daysLeft = (Date.parse(row.expiresAt) - now) / 86_400_000;
    if (!(daysLeft < renewDays)) continue;

    result.expiring.push({ fqdn: row.fqdn, daysLeft: Math.round(daysLeft) });

    if (dryRun) {
      log(`[dry] ${row.fqdn} 还剩 ${Math.round(daysLeft)} 天，本应续期`);
      continue;
    }
    if (daysLeft < -30) {
      await alert(config, "warn", "域名已过期无法续期", `${row.fqdn} 过期 ${Math.abs(Math.round(daysLeft))} 天`);
      continue;
    }
    const renewed = await api(`/api/admin/domains/renew`, { method: "POST", body: { fqdn: row.fqdn } });
    if (renewed.status === 200) {
      result.renewed.push(row.fqdn);
      log(`域名 ${row.fqdn} 已续期`);
    } else {
      await alert(config, "warn", "域名续期失败", `${row.fqdn}：HTTP ${renewed.status}`);
    }
  }

  if (result.noDns.length) {
    await alert(config, "warn", "域名 7 天内没有 DNS 记录，会被删除", result.noDns.join(", "));
  }
  return result;
}

/**
 * Key 有效性探测。
 *
 * 只打 /v1/models（不消耗额度），拿 401/403 说明 Key 挂了。
 * 默认关闭：有些线的 /v1/models 也会计费。
 */
async function probeKeys(config) {
  if (config.probeKeys !== true) return { skipped: true };

  const snapshot = await api("/api/admin/lines");
  if (snapshot.status !== 200) return { skipped: true, reason: "no-lines" };

  const dead = [];
  for (const line of snapshot.body.lines) {
    const total = Number(line.stats?.total ?? 0);
    if (total === 0) continue;
    // relayPrefix 形如 "/agnes/v1/"，拼成 /agnes/v1/models 打一次
    const prefix = String(line.relayPrefix ?? `/${line.id}/v1/`).replace(/\/+$/, "");
    const probe = await api(`${prefix}/models`);
    if (probe.status === 401 || probe.status === 403) {
      dead.push({ line: line.id, status: probe.status });
    }
  }

  if (dead.length) {
    await alert(
      config,
      "warn",
      "Key 失效",
      dead.map((item) => `${item.line}(${item.status})`).join(", "),
    );
  }
  return { checked: snapshot.body.lines.length, dead };
}

/**
 * 灌入注册机写的代理使用报告。
 *
 * 顺序很重要：**先 ingest 再 export** —— 否则这一轮导出的清单里还带着
 * 刚刚被注册机证明坏掉的代理。
 */
async function ingestProxyReports(config) {
  const result = await api("/api/admin/proxies/pool/ingest", { method: "POST", body: {} });
  if (result.status !== 200) return { skipped: true, status: result.status };
  const processed = result.body?.processed ?? 0;
  if (processed) log(`代理报告：处理 ${processed} 条，失败 ${result.body?.failed ?? 0}`);
  return { processed, failed: result.body?.failed ?? 0 };
}

/**
 * 把代理池导出成注册机能直接读的 `data/proxies.txt`。
 *
 * 注册机是独立子进程，没有 HTTP 客户端，只能读文件或命令行参数。
 * 每轮刷一次，保证它拿到的是当前「健康」的那批，而不是三天前的快照。
 */
async function syncProxyList(config) {
  const result = await api("/api/admin/proxies/pool/export", { method: "POST", body: { count: Number(config.proxyExportLimit ?? 0) } });
  if (result.status !== 200) return { skipped: true, status: result.status };
  if (result.body?.count) log(`代理清单已刷新：${result.body.count} 条`);
  return { count: result.body?.count ?? 0, path: result.body?.path ?? "" };
}

/**
 * 自动恢复：探活隔离/下线的号，能通就放回池里。
 *
 * 和养号的区别：养号是「预防」（号还活着，保持活跃），
 * 恢复是「治疗」（号已被摘掉，试试还能不能回来）。
 */
async function recoverAccounts(config) {
  if (config.recovery === false) return { skipped: true };

  const preview = await api("/api/admin/recovery");
  if (preview.status !== 200) return { skipped: true };
  const outOfService = preview.body?.outOfService ?? 0;
  if (!outOfService) return { outOfService: 0, recovered: 0 };

  if (dryRun) {
    log(`[dry] ${outOfService} 个号离线，其中 ${preview.body?.due ?? 0} 个该探活`);
    return { outOfService, due: preview.body?.due ?? 0, dry: true };
  }

  const run = await api("/api/admin/recovery/run", { method: "POST", body: {} });
  if (run.status !== 200) {
    await alert(config, "warn", "自动恢复失败", `HTTP ${run.status}`);
    return { ok: false, status: run.status };
  }
  if (run.body?.recovered) log(`自动恢复：捞回 ${run.body.recovered} 个号`);
  return { outOfService, recovered: run.body?.recovered ?? 0, stillOut: run.body?.stillOut ?? 0 };
}

/**
 * 养号：让长期没动的号保持活跃，顺便提前发现失效的 key。
 *
 * 只调网关自己的接口 —— autopilot 是外部进程，不该知道各条线怎么调上游。
 */
async function warmAccounts(config) {
  if (config.warmup === false) return { skipped: true };
  if (dryRun) {
    const preview = await api("/api/admin/warmup");
    if (preview.status !== 200) return { skipped: true };
    log(`[dry] 待养号 ${preview.body?.due ?? 0}/${preview.body?.total ?? 0} 个`);
    return { due: preview.body?.due ?? 0, dry: true };
  }

  const run = await api("/api/admin/warmup/run", { method: "POST", body: {} });
  if (run.status !== 200) {
    await alert(config, "warn", "养号失败", `HTTP ${run.status}`);
    return { ok: false, status: run.status };
  }
  if (run.body?.ran) log(`养号：成功 ${run.body.ran} 个，失败 ${run.body.failed} 个`);

  // 连续失败的号要告警 —— 通常意味着 key 已失效
  const summary = await api("/api/admin/warmup");
  const suspicious = summary.body?.suspicious ?? 0;
  if (suspicious > 0) {
    await alert(config, "warn", "养号连续失败", `${suspicious} 个号连续失败，可能已失效，建议下线检查`);
  }
  return { ran: run.body?.ran ?? 0, failed: run.body?.failed ?? 0, suspicious };
}

/**
 * 令牌额度预警。
 *
 * 额度用尽后才 429 已经晚了 —— 用户那边是直接报错。这里在剩 10% 时先告警，
 * 让人有时间续额度。
 */
async function checkKeyBudgets(config) {
  const ratio = Number(config.keyBudgetWarnRatio ?? 0.1);
  if (!(ratio > 0)) return { skipped: true };

  const snapshot = await api("/api/admin/keys");
  if (snapshot.status !== 200 || !Array.isArray(snapshot.body?.keys)) {
    return { skipped: true, reason: `HTTP ${snapshot.status}` };
  }

  const warnings = [];
  for (const key of snapshot.body.keys) {
    if (key.revoked) continue;
    const label = key.label || key.prefix || key.id;

    if (typeof key.remainingUSD === "number" && key.limits?.budgetUSD > 0) {
      if (key.remainingUSD <= key.limits.budgetUSD * ratio) {
        warnings.push(`${label}: 预算剩 $${key.remainingUSD}/$${key.limits.budgetUSD}`);
      }
    }
    if (typeof key.remainingTokens === "number" && key.limits?.totalTokens > 0) {
      if (key.remainingTokens <= key.limits.totalTokens * ratio) {
        warnings.push(`${label}: token 剩 ${key.remainingTokens}/${key.limits.totalTokens}`);
      }
    }
    if (key.limits?.totalRequests > 0) {
      const remaining = key.limits.totalRequests - (key.requests ?? 0);
      if (remaining <= key.limits.totalRequests * ratio) {
        warnings.push(`${label}: 次数剩 ${remaining}/${key.limits.totalRequests}`);
      }
    }
  }

  if (warnings.length) {
    await alert(config, "warn", "令牌额度即将用尽", warnings.join("；"));
  }
  return { checked: snapshot.body.keys.length, warnings: warnings.length };
}

/**
 * Pigeonw 是付费备用通道：只关心两件事 —— 配额快用完没、通了没。
 * 没配令牌就直接跳过（大多数人不一定买）。
 */
async function checkPigeonw(config) {
  const threshold = Number(config.pigeonwLowBalance ?? 0);

  let mod;
  try {
    mod = await import("../src/pigeonw.mjs");
  } catch (error) {
    return { skipped: true, reason: error.message };
  }

  const state = await mod.status(repoRoot);
  if (!state.configured) return { configured: false };
  if (!state.enabled) return { configured: true, enabled: false };
  if (state.error) {
    await alert(config, "warn", "Pigeonw 不可用", state.error);
    return { configured: true, error: state.error };
  }

  // 余额字段随版本变，只做「能取到数字且低于阈值」的判断
  const balance = typeof state.balance === "number" ? state.balance : null;
  if (balance !== null && threshold > 0 && balance < threshold) {
    await alert(config, "warn", "Pigeonw 余额不足", `剩 ${balance}，阈值 ${threshold}`);
  }
  return { configured: true, balance };
}

/**
 * 打码服务是注册链路的硬依赖：它挂了，所有要验证码的线都注册不了。
 * 已经装好但没跑就自动拉起来；没装就不管（第一次安装是人工决定的事）。
 */
async function ensureOhmyCaptcha(config) {
  if (config.ohmyAutoStart === false) return { skipped: true };

  let mod;
  try {
    mod = await import("../src/ohmycaptcha.mjs");
  } catch (error) {
    return { skipped: true, reason: `模块加载失败：${error.message}` };
  }

  const state = await mod.status(repoRoot);
  if (state.running) return { running: true, port: state.port };
  if (!state.installed) return { running: false, reason: "未安装" };

  if (dryRun) {
    log(`[dry] OhMyCaptcha 没在跑，本应启动（端口 ${state.port}）`);
    return { running: false, started: false, dry: true };
  }

  try {
    mod.start(repoRoot, { log: (message) => log(`[ohmy] ${message}`) });
    // 给它 12 秒起来（Playwright 要启 4 个浏览器）
    await new Promise((resolve) => setTimeout(resolve, 12_000));
    const after = await mod.status(repoRoot);
    if (after.running) {
      log(`OhMyCaptcha 已自动拉起（端口 ${after.port}）`);
      return { running: true, started: true, port: after.port };
    }
    await alert(config, "warn", "OhMyCaptcha 启动失败", `端口 ${state.port} 仍不通，看 data/ohmycaptcha.log`);
    return { running: false, started: false };
  } catch (error) {
    await alert(config, "warn", "OhMyCaptcha 启动异常", error.message);
    return { running: false, error: error.message };
  }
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
  round.domains = await checkDomains(config);
  round.ohmy = await ensureOhmyCaptcha(config);
  round.pigeonw = await checkPigeonw(config);
  round.keyBudgets = await checkKeyBudgets(config);
  round.warmup = await warmAccounts(config);
  round.recovery = await recoverAccounts(config);
  round.proxyReport = await ingestProxyReports(config);
  round.proxies = await syncProxyList(config);
  // dryRun 是模块级 const（第 37 行），不在 config 上
  round.mailPool = await replenishMailPool(config, { dryRun });
  round.pools = await replenish(config);
  round.rotate = rotateLogs(config);
  round.exports = cleanupExports(config);
  round.profiles = cleanupBrowserProfiles(config);
  round.backup = maybeBackup(config, state);

  // data/ 体积告警：aws profile 曾经涨到 115MB，没上限会一直长
  const total = dataSize();
  round.dataMb = Math.round((total / 1024 / 1024) * 10) / 10;
  const warnMb = Number(config.dataWarnMb ?? 0);
  if (warnMb > 0 && round.dataMb > warnMb) {
    await alert(config, "warn", "data/ 体积超阈值", `${round.dataMb}MB > ${warnMb}MB`);
  }

  state.lastRound = round;
  state.rounds = (state.rounds ?? 0) + 1;
  writeState(state);
  log(
    `一轮结束：健康 ${round.health.filter((item) => item.ok).length}/${round.health.length}` +
      `，池异常 ${round.poolHealth.length}` +
      `，补池 ${round.pools.length}` +
      `，导出清理 ${round.exports.removed ?? 0}` +
      `，缓存清理 ${round.profiles.removed ?? 0}` +
      `，打码 ${round.ohmy?.running ? "OK" : "停"}` +
      `，养号 ${round.warmup?.ran ?? 0}` +
      `，捞回 ${round.recovery?.recovered ?? 0}` +
      `，代理 ${round.proxies?.count ?? 0}` +
      `，代理回写 ${round.proxyReport?.processed ?? 0}` +
      `，邮箱 +${round.mailPool?.added ?? 0}` +
      `，data ${round.dataMb}MB`,
  );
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
