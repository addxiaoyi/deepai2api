// Croli 免费模型线：元数据 + 号池适配。
//
// 这条线和其它 *-pool.mjs 一样是薄壳：反代 / 号池的实现全在 src/openai-lines.mjs，
// 这里只声明 Croli 站点特有的事实，保证「一条线的全部行为由描述决定」。
//
// 为什么单独放一个 `line-croli.mjs` 而不是直接塞进 openai-lines.mjs：
//   · Croli 的 4 个设备签名头（x-croli-device-*）由 src/croli-proxy.mjs 负责注入，
//     线定义只描述「鉴权长什么样、上游在哪」，不耦合签名实现；
//   · 设备凭据缺失是模型级的 404/400，不该在调度和池逻辑里再判断一遍，
//     所以这里导出的是纯元数据，调用方拿到的对象不携带任何运行时副作用。
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";

import { defineLine } from "./openai-lines.mjs";

/** 上游站点（不含 /v1）。 */
export const CROLI_BASE = "https://ds.croli.net";

/** 上游 OpenAI 兼容基址。 */
export const CROLI_API_BASE = "https://ds.croli.net/v1";

/**
 * 号池 schema。
 * 带 @1 版本号：将来池子结构变了要升版本，而不是原地改字段 —— 否则旧版文件
 * 会被误读成新版结构，注册机回推和网关读出来的字段对不上。
 */
export const POOL_SCHEMA = "dcg.pool/croli@1";

/**
 * Croli 的 8 个模型（静态表）。
 *
 * `context` / `output` 目前只做文档与面板展示：真正发请求时代码只认 `id`，
 * 上游窗口变化不会把调用逻辑带偏。数值按 2026-11-30 的模型卡实测填写，
 * 上游未正式公布的窗口以后实测再订正，不要拿它做硬限制。
 */
export const CROLI_MODELS = Object.freeze([
  Object.freeze({ id: "DeepSeek-V4.1-Flash", name: "DeepSeek V4.1 Flash", context: 1_048_576, output: 384_000 }),
  Object.freeze({ id: "gpt-6-luna", name: "GPT-6 Luna", context: 1_050_000, output: 128_000 }),
  Object.freeze({ id: "gpt-6.1-sol", name: "GPT-6.1 Sol", context: 1_050_000, output: 128_000 }),
  Object.freeze({ id: "gpt-5.6-sol", name: "GPT-5.6 Sol", context: 1_000_000, output: 128_000 }),
  Object.freeze({ id: "gpt-5.6-luna", name: "GPT-5.6 Luna", context: 1_000_000, output: 128_000 }),
  Object.freeze({ id: "claude-opus-5.5", name: "Claude Opus 5.5", context: 1_000_000, output: 128_000 }),
  Object.freeze({ id: "claude-sonnet-5-5", name: "Claude Sonnet 5.5", context: 1_000_000, output: 128_000 }),
  Object.freeze({ id: "grok-4.6", name: "Grok 4.6", context: 500_000, output: 450_000 }),
]);

/**
 * 判活用核心模型。
 *
 * 为什么只留两条：反代判这条线是否可用，是拿一个稳定、上游长期会服务的模型去探。
 * 目录里任何单模型都可能被上游下架或临时 5xx（`grok-4.6`、`gpt-6-luna` 都出现过
 * 「不在目录」的实测记录），把全部 8 个都当判据，等于把线上线挂在最易变的名字上。
 * 这两个模型同时可用，才认为这条线在线。
 */
export const CROLI_CORE_MODELS = Object.freeze([
  "DeepSeek-V4.1-Flash",
  "claude-opus-5.5",
]);

/**
 * Croli 这条线的完整描述。
 *
 * 走 `defineLine()` 而不是手写对象：schema、relayPrefix 这些由线 id 推导的字段
 * 全部由引擎统一补齐，避免每条线各写一套、日后改默认值时漏掉 Croli。
 * `kind` 用 `openai-relay`（和 server 的线列表一致），`models` 直接挂对象表，
 * 让面板能看到上下文窗口，而调度代码仍然只取 `id`。
 */
export const CROLI_LINE = defineLine({
  id: "croli",
  name: "Croli 免费模型",
  kind: "openai-relay",
  baseUrl: CROLI_BASE,
  apiBase: CROLI_API_BASE,
  // Croli 的网关 Key 固定以 csk_ 开头，校验/展示都按这个前缀。
  keyPrefix: "csk_",
  freeSuffix: "",
  anonymous: false,
  anthropic: false,
  models: CROLI_MODELS,
  envPrefix: "CROLI_",
  schema: POOL_SCHEMA,
  docs: ["docs/CROLI.md"],
  // 注册机目录与 Python 模块名由任务约定：tools/croli + croli 包（不是别的线的 *-reg 命名）。
  pyModule: "croli",
  toolDir: "tools/croli",
  note: "上游要求 4 个设备签名头，由 src/croli-proxy.mjs 注入；本描述只提供元数据。",
});

/**
 * 给 server 的 OPENAI_LINES 用：返回一份可直接塞进数组的对象。
 *
 * 直接返回冻结的 `CROLI_LINE`：它已经是无副作用的纯元数据，
 * 共享同一实例不会引入隐藏状态，也让「模块级定义」和「运行期使用」严格一致。
 */
export function croliLine() {
  return CROLI_LINE;
}

const CROLI_MODEL_IDS = new Set(CROLI_MODELS.map((model) => model.id));

/**
 * 去掉调用方可能加的 `croli/` 前缀。
 *
 * 网关里模型名有时带线名前缀（`croli/gpt-6-luna`），有时直接用上游 id。
 * 这里统一按 `^croli/` 剥一次，保留大小写原样 —— 模型 id 本身大小写敏感，
 * 不能顺手小写化，否则 `GPT-6-LUNA` 会被错误地当成 `gpt-6-luna`。
 */
export function stripCroliPrefix(model) {
  return String(model ?? "").trim().replace(/^croli\//i, "");
}

/**
 * 判断一个模型名是否属于 Croli 这条线。
 * 先剥前缀再查静态表，两种写法（`croli/gpt-6-luna` 与 `gpt-6-luna`）都算 Croli 模型。
 */
export function isCroliModel(model) {
  return CROLI_MODEL_IDS.has(stripCroliPrefix(model));
}

/**
 * 默认池文件路径：`<repoRoot>/data/croli-pool.json`。
 *
 * 用 `join` 而不是字符串拼接，保证在 Windows / POSIX 下分隔符都由 node:path 处理，
 * 调用方传相对或绝对 repoRoot 都能得到同一份规范路径。
 */
export function defaultPoolPath(repoRoot = process.cwd()) {
  return join(String(repoRoot ?? process.cwd()), "data", "croli-pool.json");
}

/** 空池结构：读不到、读坏了、文件还没生成时都返回它，保证调用方拿到的形状恒定。 */
function emptyCroliPool() {
  return {
    schema: POOL_SCHEMA,
    version: 1,
    provider: CROLI_LINE.id,
    apiBase: CROLI_API_BASE,
    accounts: [],
    updatedAt: null,
  };
}

/**
 * 读 Croli 号池。
 *
 * 坏文件不抛：池文件可能被注册机写到一半（进程被杀 / 磁盘异常），
 * 网关在启动和巡检时只想知道「现在能用的号」，不该因为一个损坏文件整个起不来。
 * 这种情况下返回空池，上层会去要求重新导入。
 *
 * @param {string} repoRoot 仓库根目录；缺省用 process.cwd()
 */
export function loadCroliPool(repoRoot = process.cwd()) {
  const path = defaultPoolPath(repoRoot);
  if (!existsSync(path)) return emptyCroliPool();

  try {
    const parsed = JSON.parse(readFileSync(path, "utf8"));
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return emptyCroliPool();
    // 字段缺失时回落到线定义的默认值：老版池文件没有 version/updatedAt 也照样能读。
    return {
      schema: parsed.schema || POOL_SCHEMA,
      version: parsed.version ?? 1,
      provider: parsed.provider || CROLI_LINE.id,
      apiBase: parsed.apiBase || CROLI_API_BASE,
      updatedAt: parsed.updatedAt ?? null,
      accounts: Array.isArray(parsed.accounts) ? parsed.accounts : [],
    };
  } catch {
    return emptyCroliPool();
  }
}

/**
 * 号池五态计数：`{ total, healthy, cooling, unhealthy, retired }`。
 *
 * 为什么是互斥分桶而不是像 LinePool.stats() 那样重叠计数：
 *   · 面板要的是「现在有多少个能用、多少个在冷却、多少个已经坏了」，重叠计数会让人看不懂；
 *   · 判断顺序固定为 retired → unhealthy → cooling → healthy，保证四类加起来等于 total。
 *   `degraded` / `probation` 仍可接流量，因此归入 healthy；只有 `healthy === false`、
 *   隔离态或非 active 的明确失活状态才算 unhealthy。
 *
 * @param {object|Array} pool LinePool 实例、`{ accounts }` 池对象，或 accounts 数组本身
 * @param {number} now 时间基准（毫秒），测试可注入固定时间
 */
export function poolStats(pool, now = Date.now()) {
  const rows = Array.isArray(pool) ? pool : Array.isArray(pool?.accounts) ? pool.accounts : [];
  const stats = { total: rows.length, healthy: 0, cooling: 0, unhealthy: 0, retired: 0 };

  for (const account of rows) {
    // 下线优先级最高：已经判定失效的号不再参与后面的可用性判断。
    if (account?.status === "retired" || account?.state === "retired") {
      stats.retired++;
      continue;
    }

    const state = String(account?.state ?? "").toLowerCase();
    if (account?.healthy === false || state === "quarantined" || (account?.status && account.status !== "active")) {
      stats.unhealthy++;
      continue;
    }

    // 短期避让：状态本身没坏，但在冷却窗口内，不计入 healthy。
    if (Number(account?.cooldownUntil ?? 0) > now) {
      stats.cooling++;
      continue;
    }

    stats.healthy++;
  }

  return stats;
}
