// HTTP surface of the gateway.
//
//   /                     admin WebUI (the OpenWebUI fork reaches it through /api/v1/deepai)
//   /api/admin/*          admin JSON API (admin token -> session cookie)
//   /auth-callback        DeepAI OAuth landings
//   /v1/*                 OpenAI-compatible surface for downstream tools
//   /v1/messages          Anthropic-compatible surface (Claude Code and friends)
import { createServer } from "node:http";
import { randomBytes, randomUUID, timingSafeEqual } from "node:crypto";
import { existsSync, mkdirSync, readFileSync, unlinkSync, writeFileSync } from "node:fs";
import { spawnSync } from "node:child_process";
import { dirname, join } from "node:path";
import { createLimiter } from "./concurrency.mjs";
import { createJevaiRoutes } from "./routes/jevai.mjs";
import { createCleveraiRoutes } from "./routes/cleverai.mjs";
import { createQuickworkRoutes } from "./routes/quickwork.mjs";
import { createPoeRoutes } from "./routes/poe.mjs";
import { createProxyRoutes } from "./routes/proxies.mjs";
import {
  install as ohmyInstall,
  waitUntilHealthy as ohmyWaitUntilHealthy,
  readConfig as readOhmyConfig,
  start as ohmyStart,
  status as ohmyStatus,
  stop as ohmyStop,
  writeConfig as writeOhmyConfig,
} from "./ohmycaptcha.mjs";
import { appendUsage, billUsage, exportRows, rotateUsageLog, summarizeUsage, tailUsage, toCsv } from "./usage-log.mjs";
import { costOf, readPricing, summarizePricing, writePricing } from "./pricing.mjs";
import { createSseUsageParser } from "./sse-usage.mjs";
import { UsageLedger } from "./usage-ledger.mjs";
import { createMailPool } from "./mail-pool.mjs";
import { explainRanking, rankRoutes } from "./route-score.mjs";
import { readWarmupConfig, policyForLine, summarizeWarmup, writeWarmupConfig } from "./warmup.mjs";
import { croliLine } from "./line-croli.mjs";
import { museLine } from "./line-muse.mjs";
import { builderidLine } from "./line-builderid.mjs";
import { CroliRelay } from "./croli-proxy.mjs";
import { MuseRelay } from "./muse-relay.mjs";
import { createCroliRoutes } from "./croli-admin.mjs";
import { readWarmupState, runWarmupRound } from "./warmup-runner.mjs";
import { summarizeRecovery } from "./recovery.mjs";
import { readRecoveryState, recoveredFields, runProbationRound, runRecoveryRound } from "./recovery-runner.mjs";
import { createBreaker } from "./circuit.mjs";
import {
  readPigeonwConfig,
  solveOnce as pigeonwSolveOnce,
  status as pigeonwStatus,
  writePigeonwConfig,
} from "./pigeonw.mjs";
import { escapeLabel, makeHistogram, observe, renderHistogram } from "./metrics.mjs";

import { chatToMessage, messagesToChat, streamAsAnthropic } from "./anthropic.mjs";
import { extractPresentedKey, hashKey, looksLikeGatewayKey, mintKey } from "./keys.mjs";
import { CALLBACK_PATH, SignInError, beginSignIn, exchangeCode, signInUrl, stateMatches } from "./oauth.mjs";
import { Registrations } from "./register.mjs";
import { AllmodelsPool, importAccount, maskAccount } from "./allmodels-pool.mjs";
import { AllmodelsRegistrations } from "./allmodels-register.mjs";
import { ToolError, createToolRegistry } from "./allmodels-tools.mjs";
import {
  CleveraiPool,
  importAccount as importCleveraiAccount,
  maskAccount as maskCleveraiAccount,
} from "./cleverai-pool.mjs";
import { CleveraiRegistrations } from "./cleverai-register.mjs";
import { CleveraiRelay, resolveEngine as resolveCleveraiEngine } from "./cleverai-relay.mjs";
import { GabaiPool, importAccount as importGabaiAccount, maskAccount as maskGabaiAccount } from "./gabai-pool.mjs";
import { GabaiRegistrations } from "./gabai-register.mjs";
import { GAB_PATHS, GabaiProxy } from "./gabai-proxy.mjs";
import {
  ProxyscrapePool,
  maskAccount as maskProxyscrapeAccount,
  maskProxy as maskProxyscrapeProxy,
} from "./proxyscrape-pool.mjs";
import { ProxyscrapeRegistrations } from "./proxyscrape-register.mjs";
import { applyProxies, proxyShareStatus, withSharedProxies } from "./proxy-share.mjs";
import {
  DEFAULT_FORMAT as DEFAULT_PROXY_FORMAT,
  FORMATS as PROXY_FORMATS,
  ShareStore as ProxyShareStore,
  exportFileName as proxyExportFileName,
  maskShare as maskProxyShare,
  renderProxies,
} from "./proxy-export.mjs";
import { probeProxies } from "./proxy-check.mjs";
import { solveTurnstile, solverStatus } from "./captcha.mjs";
import {
  JevaiPool,
  importAccount as importJevaiAccount,
  maskAccount as maskJevaiAccount,
} from "./jevai-pool.mjs";
import { JevaiRegistrations } from "./jevai-register.mjs";
import { LINE as AMD_LINE, instanceSummary as amdInstanceSummary } from "./amd-pool.mjs";
import { KILO_LINE } from "./kilo-pool.mjs";
import { ONEAI_LINE } from "./oneai-pool.mjs";
import { QUADCODE_LINE } from "./quadcode-pool.mjs";
import { LINE_DOCS, describeLine, docsOf } from "./line-docs.mjs";
import { readinessReport, readMailConfig, readCaptchaConfig } from "./register-readiness.mjs";
import { LINE_MAIL_POLICY, mailPolicySummary, mailFitsLine } from "./line-mail.mjs";
import { readSmsConfig, smsBalance, SMS_PROVIDERS, writeSmsChain } from "./smshub.mjs";
import {
  TransfurClient,
  TransfurError,
  mergeRemoteDomains,
  pointMxAt,
  readDomainPool,
  readTransfurKey,
  writeDomainPool,
  writeTransfurKey,
  SUFFIX_PRICES,
} from "./domainhub.mjs";
import {
  REGISTRAR_IDS,
  REGISTRAR_SPECS,
  maskRegistrarAccount,
  registrarPoolAt,
  registrarSummary,
} from "./registrar-pool.mjs";
import {
  LINE as QUICKWORK_LINE,
  at as quickworkPoolAt,
  forward as quickworkForward,
  probeSession as quickworkProbe,
  sessionSummary as quickworkSummary,
} from "./quickwork-pool.mjs";
import { JevaiRelay, explainUpstreamError } from "./jevai-relay.mjs";
import {
  LinePool,
  LineRegistrations,
  LineRelay,
  defineLine,
  explainModelError,
  importAccount as importLineAccount,
  maskAccount as maskLineAccount,
} from "./openai-lines.mjs";
import { PoePool } from "./poe-pool.mjs";
import { createProviderRuntime } from "./providers.mjs";
import { createProviderAdmin } from "./provider-admin.mjs";
import { publicAccount } from "./store.mjs";

const MAX_BODY = 32 * 1024 * 1024;
const SESSION_COOKIE = "dcg_admin";
const PENDING_TTL_MS = 10 * 60 * 1000;

const sendJson = (res, status, value, extraHeaders = {}) => {
  const body = Buffer.from(JSON.stringify(value));
  res.writeHead(status, {
    "Content-Type": "application/json",
    "Content-Length": String(body.length),
    "Cache-Control": "no-store",
    ...extraHeaders,
  });
  res.end(body);
};

const sendText = (res, status, body, contentType = "text/plain; charset=utf-8") => {
  const buf = Buffer.from(String(body));
  res.writeHead(status, {
    "Content-Type": contentType,
    "Content-Length": String(buf.length),
    "Cache-Control": "no-store",
  });
  res.end(buf);
};

const sendHtml = (res, status, html) => {
  const body = Buffer.from(html);
  res.writeHead(status, {
    "Content-Type": "text/html; charset=utf-8",
    "Content-Length": String(body.length),
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy":
      "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; connect-src 'self'; form-action 'self'",
  });
  res.end(body);
};

const errorBody = (message, type = "invalid_request_error", code = null) => ({
  error: { message, type, ...(code ? { code } : {}) },
});

const sameSecret = (a, b) => {
  const x = Buffer.from(String(a ?? ""));
  const y = Buffer.from(String(b ?? ""));
  return x.length === y.length && x.length > 0 && timingSafeEqual(x, y);
};

const corsHeaders = () => ({
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS",
  "Access-Control-Allow-Headers": "Authorization, Content-Type, X-API-Key, X-Session-Affinity",
  "Access-Control-Max-Age": "600",
});

function parseCookies(req) {
  const out = {};
  for (const part of String(req.headers.cookie ?? "").split(";")) {
    const index = part.indexOf("=");
    if (index === -1) continue;
    out[part.slice(0, index).trim()] = decodeURIComponent(part.slice(index + 1).trim());
  }
  return out;
}

const parseAliases = (raw) => {
  if (!raw) return {};
  try {
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch {
    return {};
  }
};

/**
 * Provider 端点覆盖：`config.providerEndpoints` 优先，其次
 * `DCG_PROVIDER_ENDPOINTS`（形如 {"moonai":{"apiBase":"http://…"}}）。
 * 只用于测试 / 自建反代，正常运行留空。
 */
const providerEndpointOverrides = (config) => {
  const fromConfig = config?.providerEndpoints;
  if (fromConfig && typeof fromConfig === "object") return fromConfig;
  return parseAliases(process.env.DCG_PROVIDER_ENDPOINTS);
};

/**
 * 跑一段 Python 脚本，拿它的 stdout。
 *
 * 为什么用 spawnSync 而不是异步：注册机 CLI 都是「跑几十秒然后退一行 JSON」，
 * 同步反而简单 —— 反正网关是单进程事件循环，这几十秒里 CPU 是闲的。
 * 真怕卡的话把 timeout 设小一点，让它在超时后被杀掉。
 */
function runPython(scriptPath, args = [], { cwd = process.cwd(), timeoutMs = 180_000, env = process.env } = {}) {
  const python = env.PYTHON || env.PYTHON_BIN || "python";
  const result = spawnSync(python, [scriptPath, ...args], {
    cwd,
    encoding: "utf8",
    timeout: timeoutMs,
    windowsHide: true,
    env: { ...env, PYTHONIOENCODING: "utf-8", PYTHONPATH: [cwd, env.PYTHONPATH].filter(Boolean).join(";") },
  });
  return {
    code: result.status ?? -1,
    stdout: String(result.stdout ?? "").trim(),
    stderr: String(result.stderr ?? "").trim(),
    error: result.error ? String(result.error.message ?? result.error) : null,
  };
}

export function createGateway({ config, lane, store, scheduler, log = () => {} }) {
  const adminToken = ensureAdminToken(config, log);
  const aliases = parseAliases(process.env.DEEPAI_MODEL_ALIASES);
  const stats = { requests: 0, streams: 0, byModel: new Map(), startedAt: Date.now() };
  // 请求延迟分布：按「全部请求」和「每条线」各记一份
  const latency = {
    all: makeHistogram(),
    byLine: new Map(),
  };

  /**
   * 背压：上游慢的时候不排队。
   *
   * 排队只会让每个请求都超时，还占着内存。直接 429 让客户端自己退避。
   * 实现抽到 concurrency.mjs，那边才有真测试。
   */
  const limiter = createLimiter({
    maxConcurrent: Number(config.maxConcurrent ?? 64),
    maxConcurrentPerLine: Number(config.maxConcurrentPerLine ?? 16),
  });
  const inflight = limiter.state;

  // OhMyCaptcha 安装是几分钟的活，只能后台跑；这里存进度给面板轮询
  const ohmyJob = { running: false, ok: null, steps: [], startedAt: null, finishedAt: null, error: null };

  // ---------------------------------------------------------------- 自动恢复
  /** 把字段写回账号（store 或 pool）。 */
  const applyAccountFields = (account, fields) => {
    if (account.line === "deepai") {
      const raw = (store.accounts ?? []).find((row) => row.id === account.id);
      if (raw) {
        Object.assign(raw, fields);
        store.save?.();
      }
      return;
    }
    const pool = linePools.get(account.line);
    if (!pool) return;
    const rawId = String(account.id).includes(":") ? String(account.id).split(":").slice(1).join(":") : account.id;
    const row = pool.getAccount?.(rawId);
    if (row) {
      Object.assign(row, fields);
      pool.save?.();
    }
  };

  /** 把恢复成功的号放回池里（清零 strikes、解除隔离）。 */
  const reviveAccount = (compositeId, account) => {
    const warmConfig = readWarmupConfig(process.cwd());
    const fields = recoveredFields({ probation: warmConfig.probation ?? {} });
    if (account.line === "deepai") {
      const raw = (store.accounts ?? []).find((row) => row.id === account.id);
      if (raw) {
        Object.assign(raw, fields);
        store.save?.();
        log("info", `账号 ${raw.label ?? raw.id} 已自动恢复`);
      }
      return;
    }
    const pool = linePools.get(account.line);
    if (!pool) return;
    const rawId = String(compositeId).includes(":") ? String(compositeId).split(":").slice(1).join(":") : account.id;
    const row = pool.getAccount?.(rawId);
    if (row) {
      Object.assign(row, fields);
      pool.save?.();
      log("info", `账号 ${account.line}/${row.label ?? rawId} 已自动恢复`);
    }
  };

  // 用量小时账本：进程启动时加载一次，之后每次写审计也顺手记一笔。
  // 它比 usage.jsonl 更耐久（日志会轮转），面板的 7/30 天趋势靠它。
  const usageLedger = new UsageLedger({
    path: join(config.dataDir ?? join(process.cwd(), "data"), "usage-hourly.json"),
    log: (level, message) => log(level, message),
  }).load();

  // 邮箱池桥：读池/补货都走 `python -m mailhub`，不把 Python 塞进网关进程。
  const mailPool = createMailPool({
    repoRoot: process.cwd(),
    log: (level, message) => log(level, message),
  });

  // ---------------------------------------------------------------- 养号 / 保号
  /**
   * 把所有线的账号摊平成一份列表。
   *
   * 为什么不在 store 里存：号分散在两条路径上 —— DeepAI 走 store.accounts，
   * 其他线走各自的 LinePool。养号只关心「有哪些号、多久没动」，不关心存在哪。
   */
  const collectWarmAccounts = () => {
    const rows = [];
    for (const account of store.accounts ?? []) {
      rows.push({
        id: account.id,
        label: account.label ?? account.username ?? account.id,
        line: "deepai",
        linkedAt: account.linkedAt ?? null,
        lastUsedAt: account.lastUsedAt ?? null,
        healthy: account.healthy !== false,
        // 健康阶梯的字段必须带上 —— 不然恢复逻辑看到的永远是 healthy
        state: account.state ?? (account.healthy === false ? "quarantined" : "healthy"),
        strikes: account.strikes ?? 0,
        cooldownUntil: account.cooldownUntil ?? 0,
        // 观察期进度也要带上，否则每轮都从 0 开始，永远转不了正
        probationStartedAt: account.probationStartedAt ?? null,
        probationSuccesses: account.probationSuccesses ?? 0,
        probationFailures: account.probationFailures ?? 0,
        probationBudget: account.probationBudget ?? null,
        apiKey: account.apiKey ?? "",
      });
    }
    for (const line of OPENAI_LINES) {
      const pool = linePools.get(line.id);
      if (!pool) continue;
      for (const record of pool.records()) {
        rows.push({
          id: `${line.id}:${record.id}`,
          rawId: record.id,
          label: record.label ?? record.email ?? record.id,
          line: line.id,
          linkedAt: record.createdAt ?? record.linkedAt ?? null,
          lastUsedAt: record.lastUsedAt ?? null,
          healthy: record.healthy !== false && record.status !== "invalid" && record.status !== "retired",
          state:
            record.state ??
            (record.status === "retired" ? "retired" : record.healthy === false ? "quarantined" : "healthy"),
          strikes: record.strikes ?? record.failures ?? 0,
          cooldownUntil: record.cooldownUntil ?? 0,
          probationStartedAt: record.probationStartedAt ?? null,
          probationSuccesses: record.probationSuccesses ?? 0,
          probationFailures: record.probationFailures ?? 0,
          probationBudget: record.probationBudget ?? null,
          apiKey: record.apiKey ?? record.key ?? "",
        });
      }
    }
    return rows;
  };

  // 养号用哪个模型：优先 flash（便宜快），否则第一个。
  // 缓存 10 分钟 —— 别每个号都拉一次目录。
  let warmModelCache = { at: 0, model: "" };
  const warmModel = async () => {
    if (warmModelCache.model && Date.now() - warmModelCache.at < 600_000) return warmModelCache.model;
    try {
      const catalog = await lane.getCatalog();
      const pick = catalog.find((row) => /flash/i.test(String(row.id))) ?? catalog[0];
      warmModelCache = { at: Date.now(), model: pick?.id ?? "" };
      return warmModelCache.model;
    } catch {
      return "";
    }
  };

  /**
   * 养号的实际动作。
   *
   * probe：只拉一次模型列表，最便宜；能 200 就说明 key 还有效
   * chat：发一条 1 token 的消息，让上游看到真实调用
   */
  const warmOne = async (account, mode) => {
    if (mode === "none") return { ok: true, detail: "skipped" };

    if (account.line === "deepai") {
      const raw = store.findAccountById?.(account.id) ?? (store.accounts ?? []).find((row) => row.id === account.id);
      if (!raw) return { ok: false, error: "账号已不在 store 里" };
      const model = await warmModel();
      if (!model) return { ok: false, error: "拿不到可用模型列表" };
      try {
        await lane.call(
          "/chat/completions",
          Buffer.from(
            JSON.stringify({ model, messages: [{ role: "user", content: "ping" }], max_tokens: 1, stream: false }),
          ),
          { account: raw },
        );
        return { ok: true, detail: "chat" };
      } catch (cause) {
        return { ok: false, error: `${cause?.code ?? cause?.status ?? ""} ${cause?.message ?? cause}`.trim() };
      }
    }

    const line = OPENAI_LINES.find((item) => item.id === account.line);
    if (!line) return { ok: false, error: `未知线路 ${account.line}` };
    if (!account.apiKey) return { ok: false, error: "没有 key" };

    try {
      const response = await fetch(`${String(line.apiBase).replace(/\/+$/, "")}/models`, {
        headers: { Authorization: `Bearer ${account.apiKey}`, Accept: "application/json" },
        signal: AbortSignal.timeout(20_000),
      });
      if (response.status === 401 || response.status === 403) {
        return { ok: false, error: `HTTP ${response.status}` };
      }
      // 404/405 说明这个上游没有 /models，但 key 没被拒 —— 仍算活着
      return { ok: true, detail: `HTTP ${response.status}` };
    } catch (cause) {
      return { ok: false, error: cause?.message ?? String(cause) };
    }
  };

  // 每条线一个熔断器：整条线上游挂了的时候，别让每个请求都等超时
  const breaker = createBreaker({
    failureThreshold: Number(config.breakerThreshold ?? 5),
    openMs: Number(config.breakerOpenMs ?? 60_000),
  });
  const latencyFor = (lineId) => {
    if (!latency.byLine.has(lineId)) latency.byLine.set(lineId, makeHistogram());
    return latency.byLine.get(lineId);
  };
  const pending = new Map(); // oauth state -> { verifier, challenge, startedAt }

  /**
   * Bulk signup: the Python worker in tools/deepai-reg creates the account and
   * POSTs it back here, so the pool, the scheduler and the catalog all refresh
   * exactly like a manual OAuth link does.
   */
  const registrations = new Registrations({
    dataDir: config.dataDir,
    port: config.port,
    token: adminToken,
    log: (level, message) => log(level === "warn" ? "warn" : "info", message),
    onAccount: (account) => {
      const saved = store.upsertAccount({
        apiKey: account.apiKey,
        username: account.username,
        isPro: account.isPro === true,
        label: account.label,
        connect: null,
      });
      lane.resetCatalog?.();
      log("info", `注册入池 ${account.email || account.username}（账号池 ${store.accounts.length}）`);
      return saved;
    },
  });

  /**
   * Allmodels 号池：accounts registered on dash.allmodels.io, each with the
   * dashboard API key it produced and a gateway key minted for it. The pool file
   * is the shared protocol (`docs/ALLMODELS-POOL.md`); the controller below is
   * the only writer while a batch is running.
   */
  const allmodelsPool = AllmodelsPool.at(config.dataDir, {
    baseUrl: process.env.ALLMODELS_BASE_URL || "https://dash.allmodels.io",
    apiBase: process.env.ALLMODELS_API_BASE || "https://api.allmodels.io/v1",
    log: (level, message) => log(level === "warn" ? "warn" : "info", message),
  });

  const allmodels = new AllmodelsRegistrations({
    dataDir: config.dataDir,
    port: config.port,
    token: adminToken,
    pool: allmodelsPool,
    store,
    log: (level, message) => log(level === "warn" ? "warn" : "info", message),
    onAccount: ({ account, gatewayKey }) => {
      log(
        "info",
        `allmodels 入池 ${account.email}（号池 ${allmodelsPool.size}，网关 Key ${gatewayKey?.prefix ?? "-"}）`,
      );
    },
  });

  // 工具层：MCP（src/allmodels-mcp.mjs）与 HTTP 桥共用同一份 schema + handler。
  const allmodelsTools = createToolRegistry({
    pool: allmodelsPool,
    store,
    registrations: allmodels,
    config,
    log,
  });

  /**
   * Poe 号池：和 DeepAI 池并行但完全独立 —— 凭据是 p-b cookie，不是 api key，
   * 生命周期也不同（email_verified → phone_required → active）。写入口有两处：
   * worker 注册完自己 POST /api/poe/accounts，或操作者手动补登。
   */
  const poePool = new PoePool(config.dataDir);
  const poe = new Registrations({
    dataDir: config.dataDir,
    port: config.port,
    token: adminToken,
    spec: {
      name: "poe",
      module: "poe_reg",
      jobFile: "poe-register-job.json",
      retryFlag: false,
      smsFlag: true,
      mapAccount: null,
    },
    log: (level, message) => log(level === "warn" ? "warn" : "info", message),
    onAccount: () => {},
  });

  /**
   * Provider 运行时（wavespeed / novita / moonai …）：
   * 每个 provider 一份号池 + 一份注册控制器 + 共用反代层。
   * 路由命名空间独立：`/p/<provider>/v1/*` 与 `/api/admin/providers/*`，
   * 与上面的 DeepAI `/v1/*`、`/api/admin/allmodels/*`、`/api/poe/*` 完全不重叠。
   * 环境变量 `DCG_PROVIDERS` 可限定只装哪几个（逗号分隔）。
   */
  const providerRuntime = createProviderRuntime({
    dataDir: config.dataDir,
    port: config.port,
    token: adminToken,
    store,
    config,
    enabled: String(process.env.DCG_PROVIDERS ?? "")
      .split(",")
      .map((id) => id.trim())
      .filter(Boolean),
    // 端点覆盖：配置对象里显式给，或由 DCG_PROVIDER_ENDPOINTS 传 JSON。
    // 测试与自建反代用它把上游指到本地，不污染全局环境变量。
    endpointOverrides: providerEndpointOverrides(config),
    log: (level, message) => log(level === "warn" ? "warn" : "info", message),
  });
  const providerAdmin = createProviderAdmin({ runtime: providerRuntime, store, log });

  /**
   * Clever AI Hub 号池：独立于 DeepAI / Allmodels / provider 运行时。
   *
   * 凭据是 Firebase refreshToken（长期）+ App Check JWT（3600s，转发层自动续），
   * 不是面板 api key。命名空间也独立：`/cleverai/v1/*` 与 `/api/admin/cleverai/*`，
   * 与其它反代面零重叠（docs/CLEVERAI-POOL.md）。
   */
  const cleveraiPool = CleveraiPool.at(config.dataDir, {
    baseUrl: process.env.CLEVERAI_BASE_URL || "https://cleverai.app",
    apiBase: process.env.CLEVERAI_API_BASE || "https://api.cleverai.app",
    engine: process.env.CLEVERAI_CHAT_ENGINE || "openai-gpt-6-luna",
    log: (level, message) => log(level === "warn" ? "warn" : "info", message),
  });

  const cleverai = new CleveraiRegistrations({
    dataDir: config.dataDir,
    port: config.port,
    token: adminToken,
    pool: cleveraiPool,
    store,
    log: (level, message) => log(level === "warn" ? "warn" : "info", message),
    onAccount: ({ account, gatewayKey }) => {
      log(
        "info",
        `cleverai 入池 ${account.email}（号池 ${cleveraiPool.size}，网关 Key ${gatewayKey?.prefix ?? "-"}）`,
      );
    },
  });

  const cleveraiRelay = new CleveraiRelay({
    pool: cleveraiPool,
    store,
    dataDir: config.dataDir,
    engine: cleveraiPool.engine,
    log: (level, message) => log(level === "warn" ? "warn" : "info", message),
  });

  /**
   * gab.ai 号池：凭据是面板签发的 `gab_…` key，上游本身就说 OpenAI / Anthropic，
   * 所以反代层只做换 Authorization + 轮询 + 故障切换，不需要形状翻译。
   * 命名空间 `/gab/v1/*`、`/api/admin/gabai/*`，与其它线零重叠。
   */
  const gabaiPool = GabaiPool.at(config.dataDir, {
    baseUrl: process.env.GABAI_BASE_URL || "https://gab.ai",
    apiBase: process.env.GABAI_API_BASE || "https://gab.ai/v1",
    log: (level, message) => log(level === "warn" ? "warn" : "info", message),
  });

  const gabai = new GabaiRegistrations({
    dataDir: config.dataDir,
    port: config.port,
    token: adminToken,
    pool: gabaiPool,
    store,
    log: (level, message) => log(level === "warn" ? "warn" : "info", message),
    onAccount: ({ account, gatewayKey }) => {
      log("info", `gabai 入池 ${account.email}（号池 ${gabaiPool.size}，网关 Key ${gatewayKey?.prefix ?? "-"}）`);
    },
  });

  const gabaiProxy = new GabaiProxy({
    pool: gabaiPool,
    log: (level, message) => log(level === "warn" ? "warn" : "info", message),
    upstreamBase: process.env.GABAI_UPSTREAM || "https://gab.ai",
  });

  /**
   * proxyscrape.com 号池：唯一一条**产物是代理**的线。
   *
   * 账号领 premium 试用 → 试用给出 `host:port:user:pass` → 写进 `proxies[]` →
   * 任务结束自动 `applyProxies()` 分发成 `data/proxies/<line>.txt`，
   * 其它注册机在没显式传 `--proxy` 时自动吃这些出口。
   */
  const proxyscrapePool = ProxyscrapePool.at(config.dataDir, {
    baseUrl: process.env.PROXYSCRAPE_BASE_URL || "https://dashboard.proxyscrape.com",
    log: (level, message) => log(level === "warn" ? "warn" : "info", message),
  });

  const proxyscrape = new ProxyscrapeRegistrations({
    dataDir: config.dataDir,
    port: config.port,
    token: adminToken,
    pool: proxyscrapePool,
    log: (level, message) => log(level === "warn" ? "warn" : "info", message),
    onAccount: ({ account, proxies }) => {
      log("info", `proxyscrape 入池 ${account.email}（+${proxies} 条代理，池内 ${safeStats(proxyscrapePool).proxies}）`);
    },
  });

  /**
   * jev-ai.org 号池：产物是 `sk-glm5-…` Key（基址 https://jev-ai.org/api/v1）。
   * 任务结束自动写 `data/keys/jevai.{txt,json}`，其它工具直接接入；
   * 网关自己则通过 `/jevai/v1/*` 把这批 Key 包成一个 OpenAI 兼容面。
   */
  const jevaiPool = JevaiPool.at(config.dataDir, {
    baseUrl: process.env.JEVAIS_BASE_URL || "https://jev-ai.org",
    apiBase: process.env.JEVAIS_API_BASE || "https://jev-ai.org/api/v1",
    log: (level, message) => log(level === "warn" ? "warn" : "info", message),
  });

  const jevai = new JevaiRegistrations({
    dataDir: config.dataDir,
    port: config.port,
    token: adminToken,
    pool: jevaiPool,
    store,
    log: (level, message) => log(level === "warn" ? "warn" : "info", message),
    onAccount: ({ account, gatewayKey }) => {
      log("info", `jevai 入池 ${account.email}（号池 ${jevaiPool.size}，网关 Key ${gatewayKey?.prefix ?? "-"}）`);
    },
  });

  const jevaiRelay = new JevaiRelay({
    pool: jevaiPool,
    log: (level, message) => log(level === "warn" ? "warn" : "info", message),
    upstreamBase: process.env.JEVAIS_UPSTREAM || "https://jev-ai.org",
  });

  /**
   * 六条 OpenAI 兼容线（agnes / cerebras / opencode-zen / requesty / unorouter / pollinations）。
   * 站点差异全在描述里，代码只有一份（src/openai-lines.mjs）。
   */
  const OPENAI_LINES = [
    defineLine({
      id: "agnes",
      name: "Agnes AI",
      baseUrl: "https://api.agnes-ai.cn",
      apiBase: "https://api.agnes-ai.cn/v1",
      keyPrefix: "sk-",
      models: ["agnes-3.0-flash", "agnes-2.5-flash"],
      envPrefix: "AGNES_",
      note: "无限期免费、不限 token、约 20 RPM",
    }),
    KILO_LINE,
    ONEAI_LINE,
    QUADCODE_LINE,
    defineLine({
      id: "cerebras",
      name: "Cerebras",
      baseUrl: "https://cloud.cerebras.ai",
      apiBase: "https://api.cerebras.ai/v1",
      keyPrefix: "csk-",
      models: ["llama-3.3-70b", "qwen-3-235b-a22b"],
      envPrefix: "CEREBRAS_",
    }),
    defineLine({
      id: "opencode-zen",
      name: "OpenCode Zen",
      baseUrl: "https://opencode.ai",
      apiBase: "https://opencode.ai/zen/v1",
      keyPrefix: "sk-",
      freeSuffix: "-free",
      models: ["mimo-v2.5-free", "nemotron-3-ultra-free"],
      envPrefix: "OPENCODE_ZEN_",
    }),
    defineLine({
      id: "requesty",
      name: "Requesty",
      baseUrl: "https://app.requesty.ai",
      apiBase: "https://router.requesty.ai/v1",
      keyPrefix: "sk-",
      models: ["nvidia/nemotron-3-ultra", "gemma-4-31b"],
      envPrefix: "REQUESTY_",
    }),
    defineLine({
      id: "unorouter",
      name: "UnoRouter",
      baseUrl: "https://unorouter.com",
      apiBase: "https://api.unorouter.com/v1",
      keyPrefix: "sk-",
      freeSuffix: ":free",
      anthropic: true,
      models: ["deepseek-v4-flash:free", "glm-5.2:free"],
      envPrefix: "UNOROUTER_",
    }),
    defineLine({
      id: "giteeai",
      name: "Gitee AI",
      baseUrl: "https://ai.gitee.com",
      apiBase: process.env.GITEEAI_UPSTREAM || "https://ai.gitee.com/v1",
      keyPrefix: "",
      imagesOnly: true,
      models: ["z-image-turbo", "Qwen-Image-Edit"],
      envPrefix: "GITEEAI_",
      note: "文生图（OpenAI Images 形状）；令牌来自 gitee.com，没有机器注册接口",
    }),
    defineLine({
      id: "pollinations",
      name: "Pollinations",
      baseUrl: "https://gen.pollinations.ai",
      apiBase: "https://gen.pollinations.ai/v1",
      keyPrefix: "",
      anonymous: true,
      models: ["openai", "openai-large", "gemini"],
      envPrefix: "POLLINATIONS_",
    }),
    // Croli：免费模型池，但要设备签名（4 个 x-croli-* 头），
    // 所以走自己的 relay（CroliRelay），不是通用 LineRelay。
    croliLine(),
    // Muse：协议网关，注册后还要「租工作区」才可用；聊天 + 生图 + 生视频。
    museLine(),
  ];

  // 审计脚本按**字面量**核对这张表（scripts/check-loop.mjs），改动时保持同步。
  // 注册机管理面（字面量：scripts/check-loop.mjs 按字符串核对，改路由时保持同步）
  const REGISTRAR_ROUTE_LITERALS = {
    aws: [
      "/api/admin/registrars/aws/status",
      "/api/admin/registrars/aws/pool",
      "/api/admin/registrars/aws/pool/import",
      "/api/admin/registrars/aws/pool/export",
      "/api/admin/registrars/aws/probe",
    ],
    apple: [
      "/api/admin/registrars/apple/status",
      "/api/admin/registrars/apple/pool",
      "/api/admin/registrars/apple/pool/import",
      "/api/admin/registrars/apple/pool/export",
      "/api/admin/registrars/apple/probe",
    ],
  };
  const LINE_ROUTE_LITERALS = {
    quadcode: {
      relay: "/quadcode/v1/",
      admin: ["/api/admin/quadcode/status", "/api/admin/quadcode/pool/import", "/api/admin/quadcode/pool/export"],
    },
    oneai: {
      relay: "/oneai/v1/",
      admin: ["/api/admin/oneai/status", "/api/admin/oneai/pool/import", "/api/admin/oneai/pool/export"],
    },
    kilo: {
      relay: "/kilo/v1/",
      admin: ["/api/admin/kilo/status", "/api/admin/kilo/pool/import", "/api/admin/kilo/pool/export"],
    },
    agnes: {
      relay: "/agnes/v1/",
      admin: ["/api/admin/agnes/status", "/api/admin/agnes/pool/import", "/api/admin/agnes/pool/export"],
    },
    cerebras: {
      relay: "/cerebras/v1/",
      admin: ["/api/admin/cerebras/status", "/api/admin/cerebras/pool/import", "/api/admin/cerebras/pool/export"],
    },
    "opencode-zen": {
      relay: "/opencode-zen/v1/",
      admin: [
        "/api/admin/opencode-zen/status",
        "/api/admin/opencode-zen/pool/import",
        "/api/admin/opencode-zen/pool/export",
      ],
    },
    requesty: {
      relay: "/requesty/v1/",
      admin: ["/api/admin/requesty/status", "/api/admin/requesty/pool/import", "/api/admin/requesty/pool/export"],
    },
    unorouter: {
      relay: "/unorouter/v1/",
      admin: ["/api/admin/unorouter/status", "/api/admin/unorouter/pool/import", "/api/admin/unorouter/pool/export"],
    },
    giteeai: {
      relay: "/giteeai/v1/",
      admin: ["/api/admin/giteeai/status", "/api/admin/giteeai/pool/import", "/api/admin/giteeai/pool/export"],
    },
    pollinations: {
      relay: "/pollinations/v1/",
      admin: [
        "/api/admin/pollinations/status",
        "/api/admin/pollinations/pool/import",
        "/api/admin/pollinations/pool/export",
      ],
    },
  };

  const linePools = new Map();
  const lineRegs = new Map();
  const lineRelays = new Map();
  for (const line of OPENAI_LINES) {
    const pool = LinePool.at(line, config.dataDir, {
      log: (level, message) => log(level === "warn" ? "warn" : "info", message),
    });
    linePools.set(line.id, pool);
    lineRegs.set(
      line.id,
      new LineRegistrations({
        line,
        dataDir: config.dataDir,
        pool,
        store,
        log: (level, message) => log(level === "warn" ? "warn" : "info", message),
        onAccount: ({ account, gatewayKey }) => {
          log("info", `${line.id} 入池 ${account.email}（号池 ${pool.size}，网关 Key ${gatewayKey?.prefix ?? "-"}）`);
        },
      }),
    );
    lineRelays.set(
        line.id,
        line.id === "croli"
          ? new CroliRelay({ line, pool, log: (level, message) => log(level === "warn" ? "warn" : "info", message) })
          : line.id === "muse"
            ? new MuseRelay({ line, pool, log: (level, message) => log(level === "warn" ? "warn" : "info", message) })
            : new LineRelay({ line, pool, log: (level, message) => log(level === "warn" ? "warn" : "info", message) }),
      );
  }

  /**
   * 只有注册、没有反代面的线。
   *
   * 为什么不放进 OPENAI_LINES：那张表的语义是「每条线都有 relayPrefix」，
   * 混进去会破坏一堆「每条线都要有反代」的断言（试过一次，8 个测试当场挂）。
   * 但它们仍然需要池 —— 否则面板的号池中心看不到它，人就没法管这些号。
   */
  const EXTRA_LINES = [builderidLine()];
  for (const line of EXTRA_LINES) {
    linePools.set(
      line.id,
      LinePool.at(line, config.dataDir, {
        log: (level, message) => log(level === "warn" ? "warn" : "info", message),
      }),
    );
  }

  const lineById = (id) => OPENAI_LINES.find((line) => line.id === id) ?? null;

  /**
   * AMD 开发者云（GPU）：产物是"能起 MI300X 实验实例的账号 cookie"。
   * 它不是 OpenAI 兼容面（没有 /v1），所以只接管理面，不接反代。
   */
  const amdPool = LinePool.at(AMD_LINE, config.dataDir, {
    log: (level, message) => log(level === "warn" ? "warn" : "info", message),
  });
  const amdRegistrations = new LineRegistrations({
    line: AMD_LINE,
    dataDir: config.dataDir,
    pool: amdPool,
    store,
    log: (level, message) => log(level === "warn" ? "warn" : "info", message),
    onAccount: ({ account }) => {
      log("info", `amd 入池 ${account.email}（池内 ${amdPool.size}，积分 ${account.credits?.points ?? "?"}）`);
    },
  });

  /**
   * AWS Quick：SSO 专属、无注册入口，池化的是"已登录会话"（instance token + 本地 outpost）。
   * 逆向与结论见 docs/QUICKWORK-REVERSE.md。
   */
  const quickworkPool = quickworkPoolAt(config.dataDir, {
    log: (level, message) => log(level === "warn" ? "warn" : "info", message),
  });

  /**
   * 注册机账号池：aws / apple（后续可加 chatgpt、grok）。
   * 存的是"注册出来的账号"，不是可直接调用的 Key —— 所以 schema 独立。
   */
  const registrarPools = new Map();
  for (const id of REGISTRAR_IDS) {
    registrarPools.set(
      id,
      registrarPoolAt(id, config.dataDir, {
        log: (level, message) => log(level === "warn" ? "warn" : "info", message),
      }),
    );
  }

  // 代理订阅：给手机/路由器这类"不方便填管理口令"的设备用的只读链接
  const publicBase = String(config.publicBase ?? "").replace(/\/+$/, "");
  const shareUrlFor = (token) => `${publicBase}/proxy/${token}`;
  const proxyShares = new ProxyShareStore(config.dataDir);




  const bump = (model) => {
    stats.requests++;
    stats.byModel.set(model, (stats.byModel.get(model) ?? 0) + 1);
  };
  /* ---------------------------------------------------------------- sessions */

  const sessionOf = (req) => {
    const token = parseCookies(req)[SESSION_COOKIE];
    return token ? store.touchSession(token) : null;
  };
  const isAdmin = (req) => sessionOf(req) !== null;

  /**
   * The admin token presented as `Authorization: Bearer …` or `X-Admin-Token`.
   * Used by the Open WebUI fork, which calls this API server-to-server.
   */
  const presentedAdminToken = (req) => {
    const header = req.headers.authorization ?? "";
    const bearer = header.startsWith("Bearer ") ? header.slice(7).trim() : "";
    const explicit = req.headers["x-admin-token"];
    if (sameSecret(bearer, adminToken) || sameSecret(bearer, config.token)) return true;
    if (typeof explicit === "string" && sameSecret(explicit, adminToken)) return true;
    // 浏览器直连看页面：/pools?token=… 只对这一个只读页放行，
    // 其它管理接口仍然必须带 header/会话，避免口令出现在日志里还能干别的。
    try {
      const url = new URL(req.url ?? "/", "http://127.0.0.1");
      // 只对这一个只读页面放行；其它管理接口仍然必须带 header/会话
      if (url.pathname === "/pools" || url.pathname === "/pools/") {
        const query = url.searchParams.get("token");
        if (query && (sameSecret(query, adminToken) || sameSecret(query, config.token))) return true;
      }
    } catch {
      /* ignore */
    }
    return false;
  };

  const startSession = (res) => {
    const token = randomBytes(32).toString("base64url");
    store.addSession(token);
    res.setHeader("Set-Cookie", `${SESSION_COOKIE}=${token}; Path=/; HttpOnly; SameSite=Lax; Max-Age=${30 * 24 * 3600}`);
    return token;
  };

  const endSession = (req, res) => {
    const token = parseCookies(req)[SESSION_COOKIE];
    if (token) store.dropSession(token);
    res.setHeader("Set-Cookie", `${SESSION_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0`);
  };

  /* ------------------------------------------------------------------- auth */

  /**
   * An explicitly presented credential always decides on its own: a bad key is
   * never rescued by a browser session that happens to travel with it.
   */
  const authorizeApi = (req, url) => {
    const presented = extractPresentedKey(req, url);
    if (presented) {
      if (sameSecret(presented, adminToken) || sameSecret(presented, config.token)) return { ok: true, kind: "admin" };
      if (!looksLikeGatewayKey(presented)) return { ok: false, reason: "format" };
      const hash = hashKey(presented);
      let key = store.findByHash(hash);
      if (!key) {
        // A key minted by the MCP server / CLI lands in the same state file;
        // pick it up before calling this credential unknown.
        store.reloadFromDisk();
        key = store.findByHash(hash);
      }
      if (!key) return { ok: false, reason: "unknown" };
      return { ok: true, kind: "key", keyId: key.id };
    }
    if (isAdmin(req)) return { ok: true, kind: "session" };
    return { ok: false, reason: "missing" };
  };

  /** Count the request against the key's limits; returns null when allowed. */
  const enforceKeyLimits = (auth, req = null) => {
    if (auth.kind !== "key") return null;
    // 审计日志要知道是哪个 key，挂到 req 上
    if (req) req.authKeyId = auth.keyId;
    const verdict = store.touchKey(auth.keyId);
    if (verdict.allowed) return null;
    const reason =
      verdict.reason === "rate_limit"
        ? "该 Key 触发每分钟调用上限。"
        : verdict.reason === "expired"
          ? `该 Key 已于 ${verdict.expiresAt} 过期。`
          : verdict.reason === "budget_exhausted"
            ? `该 Key 预算已用尽（$${verdict.used}/$${verdict.limit}）。`
          : verdict.reason === "quota_exhausted"
            ? `该 Key 额度已用尽（${verdict.used}/${verdict.limit}）。`
            : verdict.reason === "model_not_allowed"
              ? `该 Key 不允许调用模型 ${verdict.model}。`
              : verdict.reason === "line_not_allowed"
                ? `该 Key 不允许走线路 ${verdict.line}。`
                : "该 Key 已用完当日调用额度。";
    const status = verdict.reason === "model_not_allowed" || verdict.reason === "line_not_allowed" ? 403 : 429;
    const type = status === 403 ? "permission_error" : "rate_limit_error";
    return {
      status,
      body: errorBody(reason, type, verdict.reason),
      headers: verdict.retryAfterMs ? { "Retry-After": String(Math.ceil(verdict.retryAfterMs / 1000)) } : {},
    };
  };

  const requireAdmin = (req, res) => {
    if (isAdmin(req)) return true;
    // Server-to-server callers (the Open WebUI fork in a container) have no
    // browser session, so the admin token itself is accepted as a bearer.
    if (presentedAdminToken(req)) return true;
    sendJson(res, 401, errorBody("管理台登录已失效，请重新输入管理口令。", "authentication_error", "admin_required"));
    return false;
  };

  /* ------------------------------------------------------------------ bodies */

  const readBody = (req) =>
    new Promise((resolve, reject) => {
      const chunks = [];
      let size = 0;
      req.on("data", (chunk) => {
        size += chunk.length;
        if (size > MAX_BODY) {
          reject(Object.assign(new Error("Request body too large."), { status: 413 }));
          req.destroy();
          return;
        }
        chunks.push(chunk);
      });
      req.on("end", () => resolve(Buffer.concat(chunks)));
      req.on("error", reject);
    });

  const readJson = async (req) => {
    let payload;
    try {
      payload = JSON.parse((await readBody(req)).toString("utf8"));
    } catch (cause) {
      if (cause?.status === 413) throw cause;
      throw Object.assign(new Error("Request body is not valid JSON."), { status: 400 });
    }
    if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
      throw Object.assign(new Error("Request body must be a JSON object."), { status: 400 });
    }
    return payload;
  };

  const fail = (res, cause, fallback = "Gateway failure.") =>
    sendJson(
      res,
      cause?.status ?? 502,
      errorBody(cause?.message ?? fallback, cause?.status && cause.status < 500 ? "invalid_request_error" : "upstream_error", cause?.code ?? null),
      // 带上账号 id，排查时能直接定位是哪个号被上游拒了
      cause?.accountId ? { "X-Line-Account": String(cause.accountId) } : {},
    );

  /* ----------------------------------------------------------------- models */

  const openAiModel = (m) => ({
    id: m.id,
    object: "model",
    created: Math.floor(stats.startedAt / 1000),
    owned_by: "deepai",
    name: m.name ?? m.id,
    context_window: m.contextWindow,
    max_tokens: m.maxTokens,
    reasoning: m.reasoning === true,
    input: Array.isArray(m.input) ? m.input : ["text"],
    premier: m.premier === true,
    theos_per_request: m.theosPerRequest ?? null,
    ...(m.api ? { api: m.api } : {}),
  });

  async function resolveModel(requested) {
    const catalog = await lane.getCatalog().catch(() => []);
    const ids = new Set(catalog.map((m) => m.id));
    const cleaned = typeof requested === "string" ? requested.replace(/^deepai\//, "").trim() : "";
    if (cleaned && ids.has(cleaned)) return { model: cleaned, fallback: false };
    const aliased = aliases[cleaned];
    if (aliased && ids.has(aliased)) return { model: aliased, fallback: false };
    if (ids.has(config.defaultModel)) return { model: config.defaultModel, fallback: true };
    return { model: cleaned || config.defaultModel, fallback: true };
  }

  /* ------------------------------------------------------------------ relay */

  async function relay(res, upstream, extraHeaders = {}, onUsage = null) {
    const contentType = upstream.headers.get("content-type") ?? "application/json";

    // 非流式 JSON：先读下来，把 usage 抠出来（用于计费），再原样发回去。
    // 流式不这么做 —— 会把 SSE 缓冲住，等于把流式变成非流式。
    if (onUsage && contentType.includes("application/json") && upstream.body) {
      const text = await upstream.text();
      let parsed = null;
      try {
        parsed = JSON.parse(text);
      } catch {
        parsed = null;
      }
      if (parsed?.usage) onUsage(parsed.usage);
      const headers = {
        "Content-Type": contentType,
        "Cache-Control": "no-store",
        "Content-Length": String(Buffer.byteLength(text)),
        ...extraHeaders,
      };
      res.writeHead(upstream.status, headers);
      res.end(text);
      return;
    }
    const headers = {
      "Content-Type": contentType,
      "Cache-Control": "no-store",
      "X-Accel-Buffering": "no",
      ...extraHeaders,
      ...(upstream.headers.has("retry-after") ? { "Retry-After": upstream.headers.get("retry-after") } : {}),
    };
    if (!upstream.body) {
      res.writeHead(upstream.status, headers);
      res.end();
      return;
    }
    res.writeHead(upstream.status, headers);

    // 流式也要能算 token：用增量解析器从 SSE 帧里抠 usage，
    // 不缓冲整个流（只维护一个 256KB 上限的滑动缓冲）。
    const usageParser = onUsage ? createSseUsageParser() : null;
    let streamedUsage = null;

    try {
      for await (const chunk of upstream.body) {
        if (res.writableEnded) break;
        if (usageParser) {
          const found = usageParser.push(chunk);
          if (found) streamedUsage = found;
        }
        if (!res.write(chunk)) {
          await new Promise((resolve) => {
            res.once("drain", resolve);
            res.once("close", resolve);
          });
        }
      }
    } catch (cause) {
      if (!res.writableEnded) {
        log("error", `stream failed: ${cause?.message ?? cause}`);
        res.destroy();
        return;
      }
    }
    if (!res.writableEnded) res.end();

    if (usageParser) {
      const tail = usageParser.flush();
      if (tail) streamedUsage = tail;
      if (streamedUsage) onUsage(streamedUsage);
    }
  }

  /**
   * Take up to three candidate accounts and fail over between them. A refusal
   * before the response body starts is retryable; once bytes flow, it is not.
   */
  async function callWithFailover({ path, payloadBuffer, model, keyId, signal, affinity }) {
    const candidates = scheduler.candidates({ keyId, model });
    if (!candidates.length) {
      const error = new Error("没有可用的 DeepAI 账号（未连接、冷却中或已失效）。");
      error.status = 503;
      error.code = "no_account";
      throw error;
    }

    let lastError;
    for (const account of candidates) {
      try {
        const upstream = await lane.call(path, payloadBuffer, { account, model, signal, affinity });
        scheduler.pin({ keyId, model, accountId: account.id });
        scheduler.record({ accountId: account.id, ok: true });
        return { upstream, account };
      } catch (cause) {
        if (signal?.aborted) throw cause;
        scheduler.record({ accountId: account.id, ok: false, error: cause });
        lastError = cause;
        log("warn", `account ${account.label ?? account.id} failed (${cause?.code ?? cause?.status}): ${cause?.message}`);
        // Only account-level refusals are worth trying elsewhere.
        const retryable = [401, 403, 429, 502, 503, 504].includes(Number(cause?.status)) || cause?.code === "auth_required";
        if (!retryable) throw cause;
      }
    }

    // Every candidate refused: that is a gateway-side account problem, not the
    // caller's key, so say 503 instead of echoing a 401 from upstream.
    const exhausted = new Error(
      `所有 DeepAI 账号都拒绝了这次请求（${candidates.length} 个，最后一个：${lastError?.code ?? lastError?.status ?? "unknown"}）。`,
    );
    exhausted.status = 503;
    exhausted.code = "all_accounts_failed";
    exhausted.cause = lastError;
    throw exhausted;
  }

  async function forward(res, req, { path, payload, model, auth }) {
    if (!store.accounts.length) {
      return sendJson(res, 401, errorBody("网关还没有连接 DeepAI 账号，请先在管理台登录。", "authentication_error", "no_account"));
    }
    const resolved = await resolveModel(model);
    payload.model = resolved.model;
    req.modelName = resolved.model;
    req.wasStream = payload.stream === true;
    bump(resolved.model);
    if (resolved.fallback) log("warn", `model ${model ? JSON.stringify(model) : "(missing)"} -> ${resolved.model} (fallback)`);

    const controller = new AbortController();
    res.on("close", () => controller.abort());
    const affinity = typeof req.headers["x-session-affinity"] === "string" ? req.headers["x-session-affinity"] : undefined;

    let result;
    try {
      result = await callWithFailover({
        path,
        payloadBuffer: Buffer.from(JSON.stringify(payload)),
        model: resolved.model,
        keyId: auth.keyId,
        signal: controller.signal,
        affinity: path === "/chat/completions" ? affinity : undefined,
      });
    } catch (cause) {
      if (controller.signal.aborted) return;
      return fail(res, cause);
    }

    const contentType = result.upstream.headers.get("content-type") ?? "application/json";
    const streaming = payload.stream === true || contentType.includes("text/event-stream");
    if (streaming) stats.streams++;
    req.wasStream = streaming;

    await relay(
      res,
      result.upstream,
      {
        ...(resolved.fallback ? { "X-Gateway-Model-Fallback": resolved.model } : {}),
        "X-Gateway-Account": String(result.account.id),
      },
      (usage) => {
        // 上游给了 usage 才有得算；流式一般没有，记 0
        const promptTokens = Number(usage?.prompt_tokens ?? 0);
        const completionTokens = Number(usage?.completion_tokens ?? 0);
        if (!promptTokens && !completionTokens) return;
        const costUSD = costOf(readPricing(process.cwd()), {
          model: resolved.model,
          promptTokens,
          completionTokens,
        });
        req.usageTokens = { promptTokens, completionTokens, costUSD };
        if (auth.kind === "key" && auth.keyId) {
          store.recordKeyUsage(auth.keyId, { promptTokens, completionTokens, costUSD });
        }
      },
    );
  }

  /* ------------------------------------------------------------- completion */

  async function handleChatCompletions(req, res, auth) {
    let payload;
    try {
      payload = await readJson(req);
    } catch (cause) {
      return fail(res, cause);
    }
    if (payload.stream !== true) payload.stream = false;
    const affinity = req.headers["x-session-affinity"];
    if (payload.prompt_cache_key === undefined && typeof affinity === "string" && /^[A-Za-z0-9._:-]{1,64}$/.test(affinity)) {
      payload.prompt_cache_key = affinity;
    }
    return forward(res, req, { path: "/chat/completions", payload, model: payload.model, auth });
  }

  async function handleResponses(req, res, auth) {
    let payload;
    try {
      payload = await readJson(req);
    } catch (cause) {
      return fail(res, cause);
    }
    return forward(res, req, { path: "/responses", payload, model: payload.model, auth });
  }

  async function handleLegacyCompletions(req, res, auth) {
    let source;
    try {
      source = await readJson(req);
    } catch (cause) {
      return fail(res, cause);
    }
    const prompt = Array.isArray(source.prompt) ? source.prompt.join("\n") : String(source.prompt ?? "");
    const payload = {
      messages: [{ role: "user", content: prompt }],
      stream: source.stream === true,
      ...(source.max_tokens ? { max_tokens: source.max_tokens } : {}),
      ...(source.temperature !== undefined ? { temperature: source.temperature } : {}),
      ...(source.top_p !== undefined ? { top_p: source.top_p } : {}),
      ...(source.stop !== undefined ? { stop: source.stop } : {}),
    };
    return forward(res, req, { path: "/chat/completions", payload, model: source.model, auth });
  }

  /** Anthropic /v1/messages: translate in, translate out (JSON and SSE). */
  async function handleMessages(req, res, auth) {
    let body;
    try {
      body = await readJson(req);
    } catch (cause) {
      return fail(res, cause);
    }
    const resolved = await resolveModel(body.model);
    bump(resolved.model);
    const chat = messagesToChat(body, { model: resolved.model });

    const controller = new AbortController();
    res.on("close", () => controller.abort());

    let result;
    try {
      result = await callWithFailover({
        path: "/chat/completions",
        payloadBuffer: Buffer.from(JSON.stringify(chat)),
        model: resolved.model,
        keyId: auth.keyId,
        signal: controller.signal,
      });
    } catch (cause) {
      if (controller.signal.aborted) return;
      return fail(res, cause);
    }

    const contentType = result.upstream.headers.get("content-type") ?? "application/json";
    const requestId = `msg_${randomBytes(12).toString("hex")}`;

    if (chat.stream === true || contentType.includes("text/event-stream")) {
      stats.streams++;
      res.writeHead(200, {
        "Content-Type": "text/event-stream",
        "Cache-Control": "no-store",
        "X-Accel-Buffering": "no",
      });
      try {
        for await (const chunk of streamAsAnthropic(result.upstream.body, { model: resolved.model, requestId })) {
          if (res.writableEnded) break;
          if (!res.write(chunk)) {
            await new Promise((resolve) => {
              res.once("drain", resolve);
              res.once("close", resolve);
            });
          }
        }
      } catch (cause) {
        log("error", `anthropic stream failed: ${cause?.message ?? cause}`);
        res.destroy();
        return;
      }
      if (!res.writableEnded) res.end();
      return;
    }

    const completion = await result.upstream.json().catch(() => null);
    if (!completion) return sendJson(res, 502, errorBody("Upstream returned an unreadable completion.", "upstream_error"));
    sendJson(res, 200, chatToMessage(completion, { model: resolved.model, requestId }));
  }

  /* ------------------------------------------------- cleverai 反代出 Key */

  /**
   * `/cleverai/v1/*`：把号池账号包成 OpenAI 兼容面，给编程工具用。
   *
   * 与 `/v1/*`（DeepAI lane）和 `/p/<provider>/v1/*`（provider 运行时）是三条
   * 完全独立的路：鉴权都用 sk-dcg- Key，但落到不同的上游与不同的号池。
   * function calling 在 relay 里做了双向翻译，所以 Cline / Continue / Roo
   * 这类工具可以直接把它当 OpenAI 端点用。
   */

  async function handleSearch(req, res, path) {
    let payload;
    try {
      payload = await readJson(req);
    } catch (cause) {
      return fail(res, cause);
    }
    try {
      const candidates = scheduler.candidates({});
      if (!candidates.length) {
        return sendJson(res, 503, errorBody("没有可用的 DeepAI 账号。", "upstream_error", "no_account"));
      }
      const result = await lane.json(path, payload, { account: candidates[0] });
      sendJson(res, 200, result);
    } catch (cause) {
      fail(res, cause, "Search failed.");
    }
  }

  /* ------------------------------------------------------------- oauth flow */

  async function startSignIn(res) {
    const attempt = beginSignIn();
    pending.set(attempt.state, attempt);
    for (const [state, value] of pending) {
      if (Date.now() - value.startedAt > PENDING_TTL_MS) pending.delete(state);
    }
    const url = signInUrl({
      state: attempt.state,
      challenge: attempt.challenge,
      port: config.port,
      origin: config.signInOrigin,
    });
    sendJson(res, 200, { url, callback: `http://127.0.0.1:${config.port}${CALLBACK_PATH}` });
  }

  async function completeSignIn({ code, state }) {
    const attempt = state ? pending.get(state) : lastPending();
    if (!attempt) throw new SignInError("没有进行中的登录（或已超时）。请重新发起登录。");
    pending.delete(attempt.state);

    const credentials = await exchangeCode({
      code,
      verifier: attempt.verifier,
      origin: config.apiOrigin,
      appVersion: config.appVersion,
      fetchImpl: (url, init) => lane.fetch(url, init),
    });
    const account = store.upsertAccount({ ...credentials, source: "oauth" });
    log("info", `linked DeepAI account ${credentials.username || "(unknown)"}`);
    lane.resetCatalog();
    return account;
  }

  const lastPending = () => {
    const entries = [...pending.values()].sort((a, b) => b.startedAt - a.startedAt);
    return entries[0] ?? null;
  };

  /* ------------------------------------------------------------- admin state */

  async function adminState() {
    // 号池 / Key 可能被 MCP server 或 CLI 改过，面板要看到最新的一份。
    store.reloadFromDisk();
    allmodelsPool.reload();
    const models = await lane.getCatalog().catch(() => []);
    const primary = store.account;
    const usage = primary ? await lane.getAllowance(primary).catch(() => null) : null;
    return {
      ok: true,
      account: publicAccount(primary),
      accounts: store.accounts.map(publicAccount),
      keys: store.listKeys(),
      models: models.map(openAiModel),
      usage,
      lane: lane.base.replace(/\/deepai_code$/, ""),
      scheduler: scheduler.status(),
      allmodels: {
        pool: safeStats(allmodelsPool),
        running: allmodels.job?.status === "running",
        job: allmodels.job
          ? {
              id: allmodels.job.id,
              status: allmodels.job.status,
              requested: allmodels.job.requested,
              created: allmodels.job.created ?? 0,
              failed: allmodels.job.failed ?? 0,
              startedAt: allmodels.job.startedAt,
              finishedAt: allmodels.job.finishedAt ?? null,
            }
          : null,
      },
      amd: {
        pool: safeStats(amdPool),
        instances: amdInstanceSummary(amdPool),
        running: amdRegistrations.job?.status === "running",
        apiBase: AMD_LINE.apiBase,
        job: amdRegistrations.job
          ? {
              id: amdRegistrations.job.id,
              status: amdRegistrations.job.status,
              created: amdRegistrations.job.created ?? 0,
              failed: amdRegistrations.job.failed ?? 0,
            }
          : null,
      },
      lines: Object.fromEntries(
        OPENAI_LINES.map((line) => {
          const pool = linePools.get(line.id);
          const registrations = lineRegs.get(line.id);
          return [
            line.id,
            {
              name: line.name,
              apiBase: line.apiBase,
              schema: line.schema,
              relayPrefix: line.relayPrefix,
              anonymous: line.anonymous === true,
              pool: pool.stats(),
              running: registrations.job?.status === "running",
              job: registrations.job
                ? {
                    id: registrations.job.id,
                    status: registrations.job.status,
                    requested: registrations.job.requested,
                    created: registrations.job.created ?? 0,
                    failed: registrations.job.failed ?? 0,
                    keys: registrations.job.keys ?? 0,
                    startedAt: registrations.job.startedAt,
                    finishedAt: registrations.job.finishedAt ?? null,
                  }
                : null,
            },
          ];
        }),
      ),
      jevai: {
        pool: safeStats(jevaiPool),
        running: jevai.job?.status === "running",
        apiBase: jevaiPool.apiBase,
        job: jevai.job
          ? {
              id: jevai.job.id,
              status: jevai.job.status,
              requested: jevai.job.requested,
              created: jevai.job.created ?? 0,
              failed: jevai.job.failed ?? 0,
              keys: jevai.job.keys ?? 0,
              startedAt: jevai.job.startedAt,
              finishedAt: jevai.job.finishedAt ?? null,
            }
          : null,
      },
      proxyscrape: {
        pool: safeStats(proxyscrapePool),
        running: proxyscrape.job?.status === "running",
        share: proxyShareStatus(config.dataDir),
        job: proxyscrape.job
          ? {
              id: proxyscrape.job.id,
              status: proxyscrape.job.status,
              requested: proxyscrape.job.requested,
              created: proxyscrape.job.created ?? 0,
              proxies: proxyscrape.job.proxies ?? 0,
              failed: proxyscrape.job.failed ?? 0,
              startedAt: proxyscrape.job.startedAt,
              finishedAt: proxyscrape.job.finishedAt ?? null,
            }
          : null,
      },
      // 面板读 /api/admin/state 时就能看到这两条线，不用额外请求。
      gabai: {
        pool: safeStats(gabaiPool),
        running: gabai.job?.status === "running",
        job: gabai.job
          ? {
              id: gabai.job.id,
              status: gabai.job.status,
              requested: gabai.job.requested,
              created: gabai.job.created ?? 0,
              failed: gabai.job.failed ?? 0,
              startedAt: gabai.job.startedAt,
              finishedAt: gabai.job.finishedAt ?? null,
            }
          : null,
      },
      cleverai: {
        pool: safeStats(cleveraiPool),
        running: cleverai.job?.status === "running",
        engine: cleveraiPool.engine,
        appCheck: cleveraiRelay.status().appCheck,
        job: cleverai.job
          ? {
              id: cleverai.job.id,
              status: cleverai.job.status,
              requested: cleverai.job.requested,
              created: cleverai.job.created ?? 0,
              failed: cleverai.job.failed ?? 0,
              appcheck: cleverai.job.appcheck ?? null,
              startedAt: cleverai.job.startedAt,
              finishedAt: cleverai.job.finishedAt ?? null,
            }
          : null,
      },
      stats: {
        requests: stats.requests,
        streams: stats.streams,
        by_model: Object.fromEntries(stats.byModel),
        slot: lane.slot,
      },
    };
  }

  async function handleAdmin(req, res, path) {
    const params = new URL(req.url ?? "/", `http://${req.headers.host ?? "127.0.0.1"}`).searchParams;
    if (path === "/api/admin/login" && req.method === "POST") {
      let body;
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      if (!sameSecret(String(body.token ?? "").trim(), adminToken)) {
        return sendJson(res, 401, errorBody("管理口令不正确。", "authentication_error"));
      }
      startSession(res);
      return sendJson(res, 200, { ok: true });
    }

    if (path === "/api/admin/logout" && req.method === "POST") {
      endSession(req, res);
      return sendJson(res, 200, { ok: true });
    }

    if (!requireAdmin(req, res)) return;

    // Croli 管理面（状态 / 导入 / 账号启停 / 配置）—— 必须放在鉴权之后
    if (await handleCroliRoutes(req, res, path)) return;

    if (path === "/api/admin/state" && req.method === "GET") return sendJson(res, 200, await adminState());
    if (path === "/api/admin/login-start" && req.method === "POST") return startSignIn(res);

    /* ------------------------------------------------------------- bulk signup */

    // Accepts an account created anywhere (the WebUI panel, the CLI, a script).
    // Idempotent on apiKey, so a worker retrying a push is harmless.
    if (path === "/api/admin/accounts" && req.method === "POST") {
      let body;
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      const apiKey = typeof body.apiKey === "string" ? body.apiKey.trim() : "";
      if (!apiKey || apiKey.length < 16 || /[\r\n]/.test(apiKey)) {
        return sendJson(res, 400, errorBody("apiKey 不合法。", "invalid_request_error"));
      }
      const saved = store.upsertAccount({
        apiKey,
        username: typeof body.username === "string" ? body.username : "",
        isPro: body.isPro === true,
        label: typeof body.label === "string" && body.label ? body.label : body.email,
        connect: null,
      });
      lane.resetCatalog();
      log("info", `账号入池 ${saved.username || saved.id}（账号池 ${store.accounts.length}）`);
      return sendJson(res, 201, { ok: true, account: publicAccount(saved), accounts: store.accounts.length });
    }

    if (path === "/api/admin/register" && req.method === "GET") {
      return sendJson(res, 200, { ok: true, ...registrations.status() });
    }

    // Filtered log tail for the panel; `download=1` streams it as a .log file.
    if (path === "/api/admin/register/log" && req.method === "GET") {
      const params = new URL(req.url ?? "/", "http://127.0.0.1").searchParams;
      const level = ["debug", "info", "warn", "error"].includes(params.get("level"))
        ? params.get("level")
        : "";
      if (params.get("download") === "1") {
        const body = Buffer.from(registrations.logText({ level }), "utf8");
        res.writeHead(200, {
          "Content-Type": "text/plain; charset=utf-8",
          "Content-Length": String(body.length),
          "Content-Disposition": `attachment; filename="deepai-register-${level || "all"}.log"`,
          "Cache-Control": "no-store",
        });
        res.end(body);
        return;
      }
      const limit = Number(params.get("limit") ?? 120);
      return sendJson(res, 200, {
        ok: true,
        level: level || "all",
        lines: registrations.logSlice({ level, limit }),
      });
    }

    if (path === "/api/admin/register/domains" && req.method === "GET") {
      const params = new URL(req.url ?? "/", "http://127.0.0.1").searchParams;
      return sendJson(res, 200, registrations.domains({ force: params.get("force") === "1" }));
    }

    if (path === "/api/admin/register" && req.method === "POST") {
      let body = {};
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      try {
        const snapshot = registrations.start(body);
        return sendJson(res, 202, { ok: true, ...snapshot });
      } catch (cause) {
        return sendJson(res, cause.status ?? 400, errorBody(cause.message, "invalid_request_error", "register_error"));
      }
    }

    /* --------------------------------------- DeepAI Google 登录路线（社交号） */
    // DeepAI 只对 Google/Apple 登录账号开放：邮箱号会 social_login_required。
    if (path === "/api/admin/register/social" && req.method === "POST") {
      let body = {};
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      const provider = String(body.provider ?? "google").toLowerCase() === "apple" ? "apple" : "google";
      try {
        return sendJson(res, 202, { ok: true, provider, ...registrations.startSocial(provider, body) });
      } catch (cause) {
        return fail(res, cause);
      }
    }

    if (path === "/api/admin/register/social/status" && req.method === "GET") {
      const status = registrations.status();
      return sendJson(res, 200, { ok: true, mode: status.job?.mode ?? "", ...status });
    }

    if (path === "/api/admin/register/stop" && req.method === "POST") {
      return sendJson(res, 200, { ok: true, ...registrations.stop() });
    }

    /* --------------------------------------------------- allmodels 号池协议 */

    // Everything below speaks the pool protocol in docs/ALLMODELS-POOL.md:
    // register a batch, import an account the worker created elsewhere, inspect
    // or mask the pool, and export accounts + keys in one file.

    if (path === "/api/admin/allmodels/status" && req.method === "GET") {
      return sendJson(res, 200, { ok: true, ...allmodels.status() });
    }

    // 给"编程工具 / 插件 / 工作流"的 HTTP 入口：列工具、按名字调用。
    if (path === "/api/admin/allmodels/tools" && req.method === "GET") {
      return sendJson(res, 200, { ok: true, tools: allmodelsTools.list(), openai: allmodelsTools.openai() });
    }

    const toolCall = /^\/api\/admin\/allmodels\/tools\/([A-Za-z0-9_]+)$/.exec(path);
    if (toolCall && req.method === "POST") {
      let body = {};
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      const args =
        body && typeof body === "object" && body.arguments && typeof body.arguments === "object"
          ? body.arguments
          : (body ?? {});
      try {
        const result = await allmodelsTools.call(toolCall[1], args);
        return sendJson(res, 200, { ok: true, tool: toolCall[1], result });
      } catch (cause) {
        return sendJson(
          res,
          cause instanceof ToolError ? 400 : 502,
          errorBody(cause.message, "invalid_request_error", cause.code ?? "tool_failed"),
        );
      }
    }

    if (path === "/api/admin/allmodels/register" && req.method === "POST") {
      let body = {};
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      try {
        return sendJson(res, 202, { ok: true, ...allmodels.start(body) });
      } catch (cause) {
        return sendJson(res, cause.status ?? 400, errorBody(cause.message, "invalid_request_error", "register_error"));
      }
    }

    if (path === "/api/admin/allmodels/register/stop" && req.method === "POST") {
      return sendJson(res, 200, { ok: true, ...allmodels.stop() });
    }

    if (path === "/api/admin/allmodels/pool" && req.method === "GET") {
      allmodelsPool.reload();
      const limit = Math.min(500, Math.max(1, Number(params.get("limit") ?? 200)));
      const rows = allmodelsPool.accounts.slice(-limit).map(maskAccount);
      return sendJson(res, 200, {
        ok: true,
        schema: allmodelsPool.toJSON().schema,
        baseUrl: allmodelsPool.baseUrl,
        apiBase: allmodelsPool.apiBase,
        updatedAt: allmodelsPool.toJSON().updatedAt,
        stats: safeStats(allmodelsPool),
        accounts: rows,
      });
    }

    // The worker's push target, and the manual import path. Idempotent on apiKey.
    if (path === "/api/admin/allmodels/pool/import" && req.method === "POST") {
      let body;
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      const apiKey = typeof body.apiKey === "string" ? body.apiKey.trim() : "";
      const email = typeof body.email === "string" ? body.email.trim().toLowerCase() : "";
      if (!apiKey || apiKey.length < 16 || /[\r\n]/.test(apiKey)) {
        return sendJson(res, 400, errorBody("apiKey 不合法。", "invalid_request_error", "bad_api_key"));
      }
      if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
        return sendJson(res, 400, errorBody("email 不合法。", "invalid_request_error", "bad_email"));
      }
      const result = importAccount({
        pool: allmodelsPool,
        store,
        record: { ...body, apiKey, email },
        mintKey: body.mintKey !== false,
      });
      log("info", `allmodels 入池 ${email}（号池 ${allmodelsPool.size}）`);
      return sendJson(res, 201, {
        ok: true,
        created: result.created,
        account: maskAccount(result.account),
        gatewayKey: result.gatewayKey
          ? { id: result.gatewayKey.id, prefix: result.gatewayKey.prefix, label: result.gatewayKey.label }
          : null,
        pool: safeStats(allmodelsPool),
      });
    }

    if (path === "/api/admin/allmodels/pool/export" && (req.method === "POST" || req.method === "GET")) {
      const format = ["jsonl", "csv", "pool"].includes(params.get("format"))
        ? params.get("format")
        : "jsonl";
      const download = params.get("download") === "1";
      const result = allmodels.export({ format });
      if (download) {
        const body = readFileSync(result.file);
        const name = result.file.split(/[\\/]/).pop() ?? "allmodels-pool.jsonl";
        res.writeHead(200, {
          "Content-Type": format === "csv" ? "text/csv; charset=utf-8" : "application/json; charset=utf-8",
          "Content-Length": String(body.length),
          "Content-Disposition": `attachment; filename="${name}"`,
          "Cache-Control": "no-store",
        });
        res.end(body);
        return;
      }
      return sendJson(res, 200, { ok: true, ...result });
    }

    const poolHealth = /^\/api\/admin\/allmodels\/pool\/([^/]+)\/health$/.exec(path);
    if (poolHealth && req.method === "POST") {
      let body = {};
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      const updated = allmodelsPool.recordResult(poolHealth[1], {
        ok: body.ok !== false,
        error: body.error ?? null,
        cooldownMs: Number(body.cooldownMs ?? 0),
      });
      if (!updated) return sendJson(res, 404, errorBody("号池里没有这个账号。", "invalid_request_error", "not_found"));
      return sendJson(res, 200, { ok: true, account: maskAccount(updated), pool: safeStats(allmodelsPool) });
    }

    const poolDelete = /^\/api\/admin\/allmodels\/pool\/([^/]+)$/.exec(path);
    if (poolDelete && req.method === "DELETE") {
      if (!allmodelsPool.remove(poolDelete[1])) {
        return sendJson(res, 404, errorBody("号池里没有这个账号。", "invalid_request_error", "not_found"));
      }
      return sendJson(res, 200, { ok: true, pool: safeStats(allmodelsPool) });
    }

    if (path === "/api/admin/allmodels/keys" && req.method === "GET") {
      allmodelsPool.reload();
      return sendJson(res, 200, {
        ok: true,
        keys: allmodelsPool.accounts.map((account) => ({
          email: account.email,
          keyPrefix: account.keyPrefix,
          keyLast4: account.keyLast4,
          keySource: account.keySource,
          status: account.status,
          gatewayKey: account.gatewayKey
            ? { id: account.gatewayKey.id, label: account.gatewayKey.label, prefix: account.gatewayKey.prefix }
            : null,
        })),
      });
    }


    /* ------------------------------------------------ cleverai 号池协议 */
    // 全部挂在 /api/admin/cleverai/* 下，与 allmodels / poe / providers 不重叠。
    // 协议见 docs/CLEVERAI-POOL.md（`dcg.pool/cleverai@1`）。
    if (path === "/api/admin/cleverai/status" && req.method === "GET") {
      return sendJson(res, 200, { ok: true, ...cleverai.status(), relay: cleveraiRelay.status() });
    }

    if (path === "/api/admin/cleverai/register" && req.method === "POST") {
      let body = {};
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      const shared = withSharedProxies({ dataDir: config.dataDir, line: "cleverai", proxies: body.proxies });
      try {
        return sendJson(res, 202, {
          ok: true,
          proxiesSource: shared.source,
          ...cleverai.start({ ...body, proxies: shared.proxies }),
        });
      } catch (cause) {
        return fail(res, cause);
      }
    }

    if (path === "/api/admin/cleverai/register/stop" && req.method === "POST") {
      return sendJson(res, 200, { ok: true, ...cleverai.stop() });
    }

    if (path === "/api/admin/cleverai/pool" && req.method === "GET") {
      const limit = Math.min(500, Math.max(1, Number(params.get("limit") ?? 200)));
      return sendJson(res, 200, {
        ok: true,
        schema: cleveraiPool.toJSON().schema,
        baseUrl: cleveraiPool.baseUrl,
        apiBase: cleveraiPool.apiBase,
        engine: cleveraiPool.engine,
        updatedAt: cleveraiPool.toJSON().updatedAt,
        stats: safeStats(cleveraiPool),
        accounts: cleveraiPool.accounts.slice(-limit).map(maskCleveraiAccount),
      });
    }

    if (path === "/api/admin/cleverai/pool/import" && req.method === "POST") {
      let body;
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      const email = String(body.email ?? "").trim();
      if (!email || !(body.refreshToken ?? body.refresh_token)) {
        return sendJson(res, 400, errorBody("需要 email 与 refreshToken。", "invalid_request_error", "bad_request"));
      }
      const { account, created, gatewayKey } = importCleveraiAccount({
        pool: cleveraiPool,
        store,
        record: body,
        mintKey: body.mintKey !== false,
      });
      log("info", `cleverai 入池 ${email}（号池 ${cleveraiPool.size}）`);
      return sendJson(res, created ? 201 : 200, {
        ok: true,
        created,
        account: maskCleveraiAccount(account),
        gatewayKey: gatewayKey ? { id: gatewayKey.id, label: gatewayKey.label, prefix: gatewayKey.prefix, plaintext: gatewayKey.plaintext } : null,
        pool: safeStats(cleveraiPool),
      });
    }

    if (path === "/api/admin/cleverai/pool/export" && (req.method === "POST" || req.method === "GET")) {
      const format = ["jsonl", "csv", "pool"].includes(String(params.get("format") ?? ""))
        ? String(params.get("format"))
        : "jsonl";
      let result;
      try {
        result = cleverai.export({ format });
      } catch (cause) {
        return fail(res, cause);
      }
      if (params.get("download") === "1") {
        const body = readFileSync(result.file);
        const name = result.file.split(/[\\/]/).pop() ?? "cleverai-pool.jsonl";
        res.writeHead(200, {
          "Content-Type": format === "csv" ? "text/csv; charset=utf-8" : "application/json",
          "Content-Length": String(body.length),
          "Content-Disposition": `attachment; filename="${name}"`,
          "Cache-Control": "no-store",
        });
        return res.end(body);
      }
      return sendJson(res, 200, { ok: true, ...result });
    }

    const cleveraiHealth = /^\/api\/admin\/cleverai\/pool\/([^/]+)\/health$/.exec(path);
    if (cleveraiHealth && req.method === "POST") {
      let body = {};
      try {
        body = await readJson(req);
      } catch {
        body = {};
      }
      const updated = cleveraiPool.recordResult(cleveraiHealth[1], {
        ok: body.ok !== false,
        error: body.error ?? null,
        cooldownMs: Number(body.cooldownMs ?? 0),
      });
      if (!updated) return sendJson(res, 404, errorBody("号池里没有这个账号。", "invalid_request_error", "not_found"));
      return sendJson(res, 200, { ok: true, account: maskCleveraiAccount(updated), pool: safeStats(cleveraiPool) });
    }

    const cleveraiDelete = /^\/api\/admin\/cleverai\/pool\/([^/]+)$/.exec(path);
    if (cleveraiDelete && req.method === "DELETE") {
      if (!cleveraiPool.remove(cleveraiDelete[1])) {
        return sendJson(res, 404, errorBody("号池里没有这个账号。", "invalid_request_error", "not_found"));
      }
      return sendJson(res, 200, { ok: true, pool: safeStats(cleveraiPool) });
    }

    if (path === "/api/admin/cleverai/keys" && req.method === "GET") {
      return sendJson(res, 200, {
        ok: true,
        keys: cleveraiPool.accounts.map((account) => ({
          email: account.email,
          uid: account.uid,
          engine: account.engine,
          status: account.status,
          wallet: account.wallet ?? {},
          gatewayKey: account.gatewayKey
            ? { id: account.gatewayKey.id, label: account.gatewayKey.label, prefix: account.gatewayKey.prefix }
            : null,
        })),
      });
    }

    if (path === "/api/admin/cleverai/appcheck" && req.method === "POST") {
      try {
        const token = await cleveraiRelay.vault.get({ force: true });
        return sendJson(res, 200, { ok: true, token, relay: cleveraiRelay.status() });
      } catch (cause) {
        return fail(res, cause);
      }
    }

    /* ------------------------------------------------------ gabai 号池协议 */
    // 全部挂在 /api/admin/gabai/* 与 /gab/v1/* 下，与其它线不重叠。
    if (path === "/api/admin/gabai/status" && req.method === "GET") {
      return sendJson(res, 200, { ok: true, ...gabai.status() });
    }

    if (path === "/api/admin/gabai/register" && req.method === "POST") {
      let body = {};
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      const shared = withSharedProxies({ dataDir: config.dataDir, line: "gabai", proxies: body.proxies });
      try {
        return sendJson(res, 202, {
          ok: true,
          proxiesSource: shared.source,
          ...gabai.start({ ...body, proxies: shared.proxies }),
        });
      } catch (cause) {
        return fail(res, cause);
      }
    }

    if (path === "/api/admin/gabai/register/stop" && req.method === "POST") {
      return sendJson(res, 200, { ok: true, ...gabai.stop() });
    }

    if (path === "/api/admin/gabai/pool" && req.method === "GET") {
      const limit = Math.min(500, Math.max(1, Number(params.get("limit") ?? 200)));
      return sendJson(res, 200, {
        ok: true,
        schema: gabaiPool.toJSON().schema,
        baseUrl: gabaiPool.baseUrl,
        apiBase: gabaiPool.apiBase,
        stats: safeStats(gabaiPool),
        accounts: gabaiPool.accounts.slice(-limit).map(maskGabaiAccount),
      });
    }

    if (path === "/api/admin/gabai/pool/import" && req.method === "POST") {
      let body;
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      const email = String(body.email ?? "").trim();
      const apiKey = String(body.apiKey ?? body.api_key ?? "").trim();
      if (!email || !apiKey) {
        return sendJson(res, 400, errorBody("需要 email 与 apiKey。", "invalid_request_error", "bad_request"));
      }
      const { account, created, gatewayKey } = importGabaiAccount({
        pool: gabaiPool,
        store,
        record: body,
        mintKey: body.mintKey !== false,
      });
      log("info", `gabai 入池 ${email}（号池 ${gabaiPool.size}）`);
      return sendJson(res, created ? 201 : 200, {
        ok: true,
        created,
        account: maskGabaiAccount(account),
        gatewayKey: gatewayKey
          ? { id: gatewayKey.id, label: gatewayKey.label, prefix: gatewayKey.prefix, plaintext: gatewayKey.plaintext }
          : null,
        pool: safeStats(gabaiPool),
      });
    }

    if (path === "/api/admin/gabai/pool/export" && (req.method === "POST" || req.method === "GET")) {
      const format = ["jsonl", "csv", "pool"].includes(String(params.get("format") ?? ""))
        ? String(params.get("format"))
        : "jsonl";
      let result;
      try {
        result = gabai.export({ format });
      } catch (cause) {
        return fail(res, cause);
      }
      if (params.get("download") === "1") {
        const payload = readFileSync(result.file);
        const name = result.file.split(/[\\/]/).pop() ?? "gabai-pool.jsonl";
        res.writeHead(200, {
          "Content-Type": format === "csv" ? "text/csv; charset=utf-8" : "application/json",
          "Content-Length": String(payload.length),
          "Content-Disposition": `attachment; filename="${name}"`,
          "Cache-Control": "no-store",
        });
        return res.end(payload);
      }
      return sendJson(res, 200, { ok: true, ...result });
    }

    const gabaiMint = /^\/api\/admin\/gabai\/pool\/([^/]+)\/mint$/.exec(path);
    if (gabaiMint && req.method === "POST") {
      const account = gabaiPool.getAccount(gabaiMint[1]);
      if (!account) return sendJson(res, 404, errorBody("号池里没有这个账号。", "invalid_request_error", "not_found"));
      try {
        const result = await gabaiProxy.mintApiKey(account, { name: `dcg-${new Date().toISOString().slice(0, 10)}` });
        return sendJson(res, 200, { ok: true, ...result, account: maskGabaiAccount(gabaiPool.getAccount(account.id)) });
      } catch (cause) {
        return fail(res, cause);
      }
    }

    const gabaiDelete = /^\/api\/admin\/gabai\/pool\/([^/]+)$/.exec(path);
    if (gabaiDelete && req.method === "DELETE") {
      if (!gabaiPool.remove(gabaiDelete[1])) {
        return sendJson(res, 404, errorBody("号池里没有这个账号。", "invalid_request_error", "not_found"));
      }
      return sendJson(res, 200, { ok: true, pool: safeStats(gabaiPool) });
    }

    /* ------------------------------------------------ proxyscrape 号池 + 出口分发 */
    // 这条线的产物是代理：账号池 + 代理池，外加"把代理分发给别的注册机"。
    if (path === "/api/admin/proxyscrape/status" && req.method === "GET") {
      return sendJson(res, 200, { ok: true, ...proxyscrape.status(), share: proxyShareStatus(config.dataDir) });
    }

    if (path === "/api/admin/proxyscrape/register" && req.method === "POST") {
      let body = {};
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      const shared = withSharedProxies({ dataDir: config.dataDir, line: "proxyscrape", proxies: body.proxies });
      try {
        return sendJson(res, 202, {
          ok: true,
          proxiesSource: shared.source,
          ...proxyscrape.start({ ...body, proxies: shared.proxies }),
        });
      } catch (cause) {
        return fail(res, cause);
      }
    }

    if (path === "/api/admin/proxyscrape/register/stop" && req.method === "POST") {
      return sendJson(res, 200, { ok: true, ...proxyscrape.stop() });
    }

    if (path === "/api/admin/proxyscrape/pool" && req.method === "GET") {
      const limit = Math.min(500, Math.max(1, Number(params.get("limit") ?? 200)));
      return sendJson(res, 200, {
        ok: true,
        schema: proxyscrapePool.toJSON().schema,
        baseUrl: proxyscrapePool.baseUrl,
        stats: safeStats(proxyscrapePool),
        accounts: proxyscrapePool.accounts.slice(-limit).map(maskProxyscrapeAccount),
        proxies: proxyscrapePool.proxies.slice(-limit).map(maskProxyscrapeProxy),
      });
    }

    if (path === "/api/admin/proxyscrape/pool/import" && req.method === "POST") {
      let body;
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      const email = String(body.email ?? "").trim();
      if (!email) {
        return sendJson(res, 400, errorBody("需要 email。", "invalid_request_error", "bad_request"));
      }
      const result = proxyscrapePool.add(body);
      const share = applyProxies({ pool: proxyscrapePool, dataDir: config.dataDir });
      log("info", `proxyscrape 入池 ${email}（+${result.proxies} 条代理，池内 ${safeStats(proxyscrapePool).proxies}）`);
      return sendJson(res, result.created ? 201 : 200, {
        ok: true,
        created: result.created,
        proxies: result.proxies,
        account: maskProxyscrapeAccount(result.account),
        share,
        pool: safeStats(proxyscrapePool),
      });
    }

    if (path === "/api/admin/proxyscrape/pool/export" && (req.method === "POST" || req.method === "GET")) {
      const format = ["proxies", "jsonl", "csv", "pool"].includes(String(params.get("format") ?? ""))
        ? String(params.get("format"))
        : "proxies";
      let result;
      try {
        result = proxyscrape.export({ format });
      } catch (cause) {
        return fail(res, cause);
      }
      if (params.get("download") === "1") {
        const payload = readFileSync(result.file);
        const name = result.file.split(/[\\/]/).pop() ?? "proxyscrape.txt";
        res.writeHead(200, {
          "Content-Type": format === "csv" ? "text/csv; charset=utf-8" : "text/plain; charset=utf-8",
          "Content-Length": String(payload.length),
          "Content-Disposition": `attachment; filename="${name}"`,
          "Cache-Control": "no-store",
        });
        return res.end(payload);
      }
      return sendJson(res, 200, { ok: true, ...result });
    }

    if (path === "/api/admin/proxyscrape/proxies" && req.method === "GET") {
      return sendJson(res, 200, {
        ok: true,
        stats: safeStats(proxyscrapePool),
        proxies: proxyscrapePool.proxies.map(maskProxyscrapeProxy),
      });
    }

    const proxyscrapeProxyDelete = /^\/api\/admin\/proxyscrape\/proxies\/(.+)$/.exec(path);
    if (proxyscrapeProxyDelete && req.method === "DELETE") {
      const endpoint = decodeURIComponent(proxyscrapeProxyDelete[1]);
      if (!proxyscrapePool.removeProxy(endpoint)) {
        return sendJson(res, 404, errorBody("代理池里没有这条。", "invalid_request_error", "not_found"));
      }
      applyProxies({ pool: proxyscrapePool, dataDir: config.dataDir });
      return sendJson(res, 200, { ok: true, pool: safeStats(proxyscrapePool) });
    }

    const proxyscrapeAccountDelete = /^\/api\/admin\/proxyscrape\/pool\/([^/]+)$/.exec(path);
    if (proxyscrapeAccountDelete && req.method === "DELETE") {
      if (!proxyscrapePool.removeAccount(proxyscrapeAccountDelete[1])) {
        return sendJson(res, 404, errorBody("号池里没有这个账号。", "invalid_request_error", "not_found"));
      }
      return sendJson(res, 200, { ok: true, pool: safeStats(proxyscrapePool) });
    }

    // 出口分发：把代理写进 data/proxies/<line>.txt，其它注册机自动吃
    if (await handleProxiesRoutes(req, res, path)) return;


    /* --------------------------------------------------------- jevai 号池 */
    if (await handleJevaiRoutes(req, res, path, params)) return;


    /* ------------------------------------------- 六条 OpenAI 兼容线的管理面 */
    // 一条代码路径服务六条线：/api/admin/<line>/{status,register,register/stop,pool,pool/import,pool/export,keys,apply,connect}
    const lineAdminPrefix = Object.keys(LINE_ROUTE_LITERALS).find((id) => path.startsWith(`/api/admin/${id}/`));
    if (lineAdminPrefix) {
      const line = lineById(lineAdminPrefix);
      const pool = linePools.get(lineAdminPrefix);
      const registrations = lineRegs.get(lineAdminPrefix);
      const relay = lineRelays.get(lineAdminPrefix);
      const rest = path.slice(`/api/admin/${lineAdminPrefix}/`.length);

      if (rest === "status" && req.method === "GET") {
        return sendJson(res, 200, { ok: true, ...registrations.status(), relay: relay.status() });
      }
      if (rest === "register" && req.method === "POST") {
        let body = {};
        try {
          body = await readJson(req);
        } catch (cause) {
          return fail(res, cause);
        }
        try {
          return sendJson(res, 202, { ok: true, ...registrations.start(body) });
        } catch (cause) {
          return fail(res, cause);
        }
      }
      if (rest === "register/stop" && req.method === "POST") {
        return sendJson(res, 200, { ok: true, ...registrations.stop() });
      }
      if (rest === "pool" && req.method === "GET") {
        const limit = Math.min(500, Math.max(1, Number(params.get("limit") ?? 200)));
        return sendJson(res, 200, {
          ok: true,
          line: line.id,
          schema: line.schema,
          apiBase: line.apiBase,
          anonymous: line.anonymous === true,
          freeSuffix: line.freeSuffix || null,
          stats: pool.stats(),
          accounts: pool.accounts.slice(-limit).map(maskLineAccount),
        });
      }
      if (rest === "pool/import" && req.method === "POST") {
        let body;
        try {
          body = await readJson(req);
        } catch (cause) {
          return fail(res, cause);
        }
        const email = String(body.email ?? "").trim();
        const apiKey = String(body.apiKey ?? body.api_key ?? "").trim();
        if (!email || (!apiKey && line.anonymous !== true)) {
          return sendJson(res, 400, errorBody("需要 email 与 apiKey。", "invalid_request_error", "bad_request"));
        }
        const { account, created, gatewayKey } = importLineAccount({
          line,
          pool,
          store,
          record: body,
          mintKey: body.mintKey !== false,
        });
        const applied = registrations.apply();
        return sendJson(res, created ? 201 : 200, {
          ok: true,
          line: line.id,
          created,
          account: maskLineAccount(account),
          gatewayKey: gatewayKey
            ? { id: gatewayKey.id, label: gatewayKey.label, prefix: gatewayKey.prefix, plaintext: gatewayKey.plaintext }
            : null,
          apply: applied,
          pool: pool.stats(),
        });
      }
      if (rest === "pool/export" && (req.method === "POST" || req.method === "GET")) {
        const format = ["keys", "jsonl", "csv", "pool"].includes(String(params.get("format") ?? ""))
          ? String(params.get("format"))
          : "keys";
        let result;
        try {
          result = registrations.export({ format });
        } catch (cause) {
          return fail(res, cause);
        }
        if (params.get("download") === "1") {
          const payload = readFileSync(result.file);
          const name = result.file.split(/[\\/]/).pop() ?? `${line.id}-keys.txt`;
          res.writeHead(200, {
            "Content-Type": format === "csv" ? "text/csv; charset=utf-8" : "text/plain; charset=utf-8",
            "Content-Length": String(payload.length),
            "Content-Disposition": `attachment; filename="${name}"`,
            "Cache-Control": "no-store",
          });
          return res.end(payload);
        }
        return sendJson(res, 200, { ok: true, line: line.id, ...result });
      }
      if (rest === "keys" && req.method === "GET") {
        return sendJson(res, 200, {
          ok: true,
          line: line.id,
          apiBase: line.apiBase,
          keyPrefix: line.keyPrefix,
          keys: pool.accounts.map((account) => ({
            email: account.email,
            apiKeyPreview: account.apiKey ? `${account.apiKey.slice(0, 10)}…` : "",
            emailVerified: account.emailVerified,
            gatewayKey: account.gatewayKey
              ? { id: account.gatewayKey.id, label: account.gatewayKey.label, prefix: account.gatewayKey.prefix }
              : null,
          })),
        });
      }
      if (rest === "apply" && req.method === "POST") {
        try {
          const applied = registrations.apply();
          return sendJson(res, 200, { ok: true, line: line.id, ...applied, connect: relay.status(), pool: pool.stats() });
        } catch (cause) {
          return fail(res, cause);
        }
      }
      if (rest === "connect" && req.method === "GET") {
        const base = String(config.publicBase ?? "").replace(/\/+$/, "");
        const usable = store.listKeys().filter((key) => !key.revoked);
        return sendJson(res, 200, {
          ok: true,
          line: line.id,
          gatewayBase: `${base}${line.relayPrefix}`,
          upstreamBase: line.apiBase,
          keyPrefix: line.keyPrefix,
          anonymous: line.anonymous === true,
          gatewayKeyPrefix: usable[0]?.prefix ?? "",
          keys: pool.keys().length,
        });
      }
      const accountDelete = /^pool\/([^/]+)$/.exec(rest);
      if (accountDelete && req.method === "DELETE") {
        if (!pool.remove(accountDelete[1])) {
          return sendJson(res, 404, errorBody("号池里没有这个账号。", "invalid_request_error", "not_found"));
        }
        return sendJson(res, 200, { ok: true, line: line.id, pool: pool.stats() });
      }
      return sendJson(res, 404, errorBody(`No ${line.id} admin route for ${rest}.`, "invalid_request_error", "not_found"));
    }

    // 六条线的总览（面板侧边栏用）
    // 注册前置检查：把 line-docs 里的 registrar.type 喂给 readiness
    // 邮箱/验证码配置在 21 条线的循环里各读一次就是 42 次文件读，纯浪费。
    // 这里按 mtime 做 5 秒缓存：面板连着刷新也不会反复读盘，改了配置最多 5 秒后生效。
    let readinessCache = { at: 0, mail: null, captcha: null };
    const readinessConfigs = () => {
      const now = Date.now();
      if (now - readinessCache.at < 5_000 && readinessCache.mail) return readinessCache;
      readinessCache = {
        at: now,
        mail: readMailConfig(process.cwd()),
        captcha: readCaptchaConfig(process.cwd()),
      };
      return readinessCache;
    };

    const readinessFor = (row) => {
      const doc = LINE_DOCS[row.id] ?? {};
      const type = doc.registrar?.type ?? "protocol";
      const line = { id: row.id, envPrefix: row.envPrefix ?? `${String(row.id).toUpperCase().replace(/-/g, "_")}_`, pyModule: row.pyModule };
      const { mail, captcha } = readinessConfigs();
      const result = readinessReport(process.cwd(), [{ ...line, name: row.name, registrarType: type }]).lines[0];

      // 邮箱配了，但类型和这条线不匹配（比如 allmodels 拒 Gmail），也算没就绪
      if (mail.configured && result?.ready) {
        const fit = mailFitsLine(row.id, mail.provider);
        if (!fit.fits) {
          result.ready = false;
          result.blockers = [...(result.blockers ?? []), fit.reason];
        }
      }
      return result;
    };

    if (path === "/api/admin/lines" && req.method === "GET") {
      return sendJson(res, 200, {
        ok: true,
        lines: [...OPENAI_LINES.map((line) => {
          const pool = linePools.get(line.id);
          const registrations = lineRegs.get(line.id);
          return describeLine(line.id, {
            id: line.id,
            name: line.name,
            kind: "openai-relay",
            schema: line.schema,
            apiBase: line.apiBase,
            relayPrefix: line.relayPrefix,
            keyPrefix: line.keyPrefix,
            freeSuffix: line.freeSuffix || null,
            anonymous: line.anonymous === true,
            anthropic: line.anthropic === true,
            models: line.models,
            stats: pool.stats(),
            running: registrations.job?.status === "running",
            job: registrations.job
              ? {
                  id: registrations.job.id,
                  status: registrations.job.status,
                  requested: registrations.job.requested,
                  created: registrations.job.created ?? 0,
                  failed: registrations.job.failed ?? 0,
                  keys: registrations.job.keys ?? 0,
                  startedAt: registrations.job.startedAt,
                  finishedAt: registrations.job.finishedAt ?? null,
                }
              : null,
          });
        }),
          // ---- 非 OpenAI 兼容线：也在侧边栏独立成页，不挤在 DeepAI 里 ----
          // ---- 协议线：注册机/池在各自的路由下，但必须出现在同一份线列表里 ----
          {
            id: "cleverai",
            name: "Clever AI",
            kind: "openai-relay",
            schema: "dcg.pool/cleverai@1",
            apiBase: "https://api.cleverai.app",
            relayPrefix: "/cleverai/v1/",
            keyPrefix: "sk-",
            models: [],
            adminPath: "/api/admin/cleverai",
            stats: safeStats(cleveraiPool),
            running: false,
            job: null,
          },
          {
            id: "gabai",
            name: "Gab AI",
            kind: "openai-relay",
            schema: "dcg.pool/gabai@1",
            apiBase: "https://gab.ai/v1",
            relayPrefix: "/gabai/v1/",
            keyPrefix: "sk-",
            models: [],
            adminPath: "/api/admin/gabai",
            stats: safeStats(gabaiPool),
            running: false,
            job: null,
          },
          {
            id: "jevai",
            name: "JEV AI",
            kind: "openai-relay",
            schema: "dcg.pool/jevai@1",
            apiBase: "https://jev-ai.org/api/v1",
            relayPrefix: "/jevai/v1/",
            keyPrefix: "sk-",
            models: [],
            adminPath: "/api/admin/jevai",
            stats: safeStats(jevaiPool),
            running: false,
            job: null,
          },
          {
            id: "allmodels",
            name: "AllModels MCP",
            kind: "openai-relay",
            schema: "dcg.pool/allmodels@1",
            apiBase: "https://api.allmodels.io/v1",
            relayPrefix: "/allmodels/v1/",
            keyPrefix: "sk-",
            models: [],
            adminPath: "/api/admin/allmodels",
            stats: safeStats(allmodelsPool),
            running: false,
            job: null,
          },
          {
            id: "poe",
            name: "Poe",
            kind: "openai-relay",
            schema: "dcg.pool/poe@1",
            apiBase: "https://api.poe.com",
            relayPrefix: "/poe/v1/",
            keyPrefix: "sk-",
            models: [],
            adminPath: "/api/admin/poe",
            stats: safeStats(poePool),
            running: false,
            job: null,
          },
          {
            id: "proxyscrape",
            name: "ProxyScrape 代理池",
            kind: "gpu-pool",
            schema: "dcg.pool/proxyscrape@1",
            apiBase: "https://api.proxyscrape.com",
            relayPrefix: "",
            keyPrefix: "",
            models: [],
            adminPath: "/api/admin/proxyscrape",
            stats: safeStats(proxyscrapePool),
            running: false,
            job: null,
          },
          {
            id: "deepai",
            name: "DeepAI Code",
            kind: "openai-relay",
            schema: "（state 内）",
            apiBase: "https://api.deepai.org/deepai_code",
            relayPrefix: "/v1/",
            keyPrefix: "sk-dcg-",
            models: [],
            adminPath: "/api/admin",
            stats: deepaiStats(store),
            running: false,
            job: null,
          },
          {
            id: "amd",
            name: "AMD 开发者云",
            kind: "gpu-pool",
            schema: AMD_LINE.schema,
            relayPrefix: "",
            keyPrefix: "",
            models: [],
            adminPath: "/api/admin/amd",
            stats: safeStats(amdPool),
            running: amdRegistrations.job?.status === "running",
            job: amdRegistrations.job ?? null,
          },
          {
            id: "quickwork",
            name: "AWS Quick（会话中继）",
            kind: "session-pool",
            schema: QUICKWORK_LINE.schema,
            relayPrefix: "/quickwork/v1/",
            keyPrefix: "",
            models: [],
            adminPath: "/api/admin/quickwork",
            stats: safeStats(quickworkPool),
            running: false,
            job: null,
          },
          {
            id: "aws",
            name: "AWS 账号注册机",
            kind: "registrar",
            schema: "",
            relayPrefix: "",
            keyPrefix: "",
            models: [],
            adminPath: "/api/admin/registrars/aws",
            stats: registrarPools.get("aws") ? registrarSummary(registrarPools.get("aws")) : { accounts: 0, withKey: 0 },
            running: false,
            job: null,
          },
          {
            id: "apple",
            name: "Apple ID / iCloud",
            kind: "registrar",
            schema: "",
            relayPrefix: "",
            keyPrefix: "",
            models: [],
            adminPath: "/api/admin/registrars/apple",
            stats: registrarPools.get("apple") ? registrarSummary(registrarPools.get("apple")) : { accounts: 0, withKey: 0 },
            running: false,
            job: null,
          },
        // 只有注册面、没有反代的线（EXTRA_LINES）：仍然要出现在号池中心，
          // 否则人看不到池里有多少号，也没法从这里触发补号。
          ...EXTRA_LINES.map((line) => ({
            id: line.id,
            name: line.name,
            kind: line.kind,
            schema: line.schema,
            apiBase: line.apiBase ?? "",
            relayPrefix: line.relayPrefix,
            keyPrefix: line.keyPrefix,
            models: line.models ?? [],
            adminPath: `/api/admin/${line.id}`,
            stats: safeStats(linePools.get(line.id)),
            running: false,
            job: null,
            steps: line.steps ?? [],
            regions: line.regions ?? [],
            registrarOnly: true,
          })),
        ]
          .filter(Boolean)
          // 统计字段归一化：aws/apple/proxyscrape 的历史命名不同，前端只认 total/keys/active
          .map((row) => ({ ...row, stats: normalizeStats(row.stats) }))
          // 每条线都带上「名字 / 使用方法 / 注意事项 / 注册机↔号池」说明
          .map((row) => describeLine(row.id, row))
          // 注册前置：缺邮箱 / 缺验证码 / 注册机没装，面板上直接说清楚
          .map((row) => {
            const readiness = readinessFor(row);
            return { ...row, readiness, mailPolicy: LINE_MAIL_POLICY[row.id] ?? null };
          }),
      });
    }

    /* ------------------------------------------------------ 价格表 pricing */
    if (path === "/api/admin/pricing" && req.method === "GET") {
      const pricing = readPricing(process.cwd());
      return sendJson(res, 200, { ok: true, ...summarizePricing(pricing), raw: pricing.models });
    }

    if (path === "/api/admin/pricing" && req.method === "POST") {
      let body;
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      // 只接受 { models: { pattern: {input, output} } }
      if (!body || typeof body.models !== "object" || Array.isArray(body.models)) {
        return sendJson(res, 400, errorBody("要 { models: { \"gpt-\": {input, output} } }。", "invalid_request_error", "bad_pricing"));
      }
      const clean = {};
      for (const [pattern, price] of Object.entries(body.models)) {
        if (!pattern || typeof price !== "object" || price === null) continue;
        clean[String(pattern)] = {
          input: Math.max(0, Number(price.input) || 0),
          output: Math.max(0, Number(price.output) || 0),
        };
      }
      const saved = writePricing(process.cwd(), { models: clean });
      return sendJson(res, 200, { ok: true, ...summarizePricing(saved) });
    }

    if (path === "/api/admin/pricing/quote" && req.method === "POST") {
      let body;
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      const cost = costOf(readPricing(process.cwd()), {
        model: String(body.model ?? ""),
        promptTokens: Number(body.promptTokens ?? 0),
        completionTokens: Number(body.completionTokens ?? 0),
      });
      return sendJson(res, 200, { ok: true, costUSD: cost });
    }

    /* --------------------------------------------- 用量审计 / 熔断（闭环） */    /* --------------------------------------------- 用量审计 / 熔断（闭环） */
    if (path === "/api/admin/usage" && req.method === "GET") {
      const limit = Math.min(2000, Math.max(1, Number(params.get("limit") ?? 200)));
      return sendJson(res, 200, { ok: true, entries: tailUsage(process.cwd(), { limit }) });
    }

    if (path === "/api/admin/usage/summary" && req.method === "GET") {
      const days = Math.min(90, Math.max(1, Number(params.get("days") ?? 7)));
      return sendJson(res, 200, { ok: true, ...summarizeUsage(process.cwd(), { days }) });
    }

    if (path === "/api/admin/usage/bill" && req.method === "GET") {
      const days = Math.min(365, Math.max(1, Number(params.get("days") ?? 30)));
      return sendJson(res, 200, { ok: true, ...billUsage(process.cwd(), { days }) });
    }

    if (path === "/api/admin/usage/export" && req.method === "GET") {
      const days = Math.min(365, Math.max(1, Number(params.get("days") ?? 30)));
      const keyName = String(params.get("key") ?? "").trim();
      const format = String(params.get("format") ?? "csv").toLowerCase();
      const rows = exportRows(process.cwd(), { days, key: keyName });

      if (format === "jsonl") {
        const body = rows.map((row) => JSON.stringify(row)).join("\n") + (rows.length ? "\n" : "");
        res.writeHead(200, {
          "Content-Type": "application/x-ndjson; charset=utf-8",
          "Content-Length": String(Buffer.byteLength(body)),
          "Content-Disposition": `attachment; filename="usage-${days}d.jsonl"`,
          "Cache-Control": "no-store",
        });
        return res.end(body);
      }

      const body = toCsv(rows);
      res.writeHead(200, {
        "Content-Type": "text/csv; charset=utf-8",
        // BOM：Excel 打开中文不乱码
        "Content-Length": String(Buffer.byteLength(`\uFEFF${body}`)),
        "Content-Disposition": `attachment; filename="usage-${days}d.csv"`,
        "Cache-Control": "no-store",
      });
      return res.end(`\uFEFF${body}`);
    }

    if (path === "/api/admin/usage/rotate" && req.method === "POST") {
      const result = rotateUsageLog(process.cwd(), { maxMb: Number(config.usageLogMaxMb ?? 64) });
      return sendJson(res, 200, { ok: true, ...result });
    }

    if (path === "/api/admin/circuit" && req.method === "GET") {
      return sendJson(res, 200, { ok: true, lines: breaker.snapshot() });
    }

    if (path === "/api/admin/circuit/reset" && req.method === "POST") {
      let body = {};
      try {
        body = await readJson(req);
      } catch {
        body = {};
      }
      breaker.reset(String(body.line ?? "").trim() || undefined);
      return sendJson(res, 200, { ok: true, lines: breaker.snapshot() });
    }

    /* ------------------------------------------------- OhMyCaptcha 本地打码 */
    if (path === "/api/admin/captcha/ohmy" && req.method === "GET") {
      try {
        return sendJson(res, 200, { ok: true, ...(await ohmyStatus(process.cwd())), job: ohmyJob });
      } catch (cause) {
        return fail(res, cause);
      }
    }

    if (path === "/api/admin/captcha/ohmy/config" && req.method === "GET") {
      const config = readOhmyConfig(process.cwd());
      return sendJson(res, 200, {
        ok: true,
        config: { ...config, cloudApiKey: config.cloudApiKey ? "***" : "" },
      });
    }

    if (path === "/api/admin/captcha/ohmy/config" && req.method === "POST") {
      let body;
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      // 只接受已知字段，别让人往配置里塞任意键
      const allowed = [
        "port",
        "host",
        "clientKey",
        "captchaRetries",
        "captchaTimeout",
        "browserHeadless",
        "browserTimeout",
        "localBaseUrl",
        "localApiKey",
        "localModel",
        "cloudBaseUrl",
        "cloudApiKey",
        "cloudModel",
      ];
      const patch = {};
      for (const key of allowed) {
        if (key in body) patch[key] = body[key];
      }
      const saved = writeOhmyConfig(process.cwd(), patch);
      return sendJson(res, 200, {
        ok: true,
        config: { ...saved, cloudApiKey: saved.cloudApiKey ? "***" : "" },
        note: "改完要重启服务才生效。",
      });
    }

    if (path === "/api/admin/captcha/ohmy/install" && req.method === "POST") {
      // 装依赖要几分钟，不能同步等着把请求挂死：起后台跑，状态靠 GET 轮询
      if (ohmyJob.running) {
        return sendJson(res, 409, errorBody("已经在装了。", "invalid_request_error", "busy"));
      }
      ohmyJob.running = true;
      ohmyJob.startedAt = new Date().toISOString();
      ohmyJob.steps = [];
      const note = (message) => {
        ohmyJob.steps.push({ at: new Date().toISOString(), message });
        log("info", `[ohmy] ${message}`);
        if (ohmyJob.steps.length > 80) ohmyJob.steps.shift();
      };
      setImmediate(() => {
        try {
          ohmyInstall(process.cwd(), { log: note });
          ohmyJob.ok = true;
        } catch (error) {
          ohmyJob.ok = false;
          ohmyJob.error = error.message;
          note(`失败：${error.message}`);
        } finally {
          ohmyJob.running = false;
          ohmyJob.finishedAt = new Date().toISOString();
        }
      });
      return sendJson(res, 202, { ok: true, accepted: true, note: "安装已开始，轮询 GET 看进度。" });
    }

    if (path === "/api/admin/captcha/ohmy/start" && req.method === "POST") {
      try {
        const result = ohmyStart(process.cwd(), { log: (message) => log("info", `[ohmy] ${message}`) });
        // 轮询而不是固定 sleep：模型端点不可达时启动会拖到 100 秒
        const waited = await ohmyWaitUntilHealthy(process.cwd(), { timeoutMs: 150_000 });
        const probe = await ohmyStatus(process.cwd());
        return sendJson(res, 200, { ok: probe.running, ...result, waitedMs: waited.waitedMs, status: probe });
      } catch (cause) {
        return fail(res, cause);
      }
    }

    if (path === "/api/admin/captcha/ohmy/stop" && req.method === "POST") {
      try {
        const result = ohmyStop(process.cwd());
        await new Promise((resolve) => setTimeout(resolve, 800));
        const probe = await ohmyStatus(process.cwd());
        return sendJson(res, 200, { ok: true, stop: result, status: probe });
      } catch (cause) {
        return fail(res, cause);
      }
    }

    if (path === "/api/admin/captcha/ohmy/solve" && req.method === "POST") {
      let body;
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      const config = readOhmyConfig(process.cwd());
      const base = `http://${config.host === "0.0.0.0" ? "127.0.0.1" : config.host}:${config.port}`;
      try {
        const created = await fetch(`${base}/createTask`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ clientKey: config.clientKey, task: body.task ?? body }),
          signal: AbortSignal.timeout(20_000),
        });
        const createdBody = await created.json().catch(() => ({}));
        if (!createdBody.taskId) {
          return sendJson(res, 200, { ok: false, stage: "createTask", status: created.status, response: createdBody });
        }
        const deadline = Date.now() + Math.min(120_000, Number(body.timeout ?? 60) * 1000);
        while (Date.now() < deadline) {
          await new Promise((resolve) => setTimeout(resolve, 1500));
          const polled = await fetch(`${base}/getTaskResult`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ clientKey: config.clientKey, taskId: createdBody.taskId }),
            signal: AbortSignal.timeout(20_000),
          });
          const data = await polled.json().catch(() => ({}));
          if (String(data.status).toLowerCase() === "ready" || data.errorId) {
            return sendJson(res, 200, { ok: !data.errorId, taskId: createdBody.taskId, response: data });
          }
        }
        return sendJson(res, 200, { ok: false, stage: "timeout", taskId: createdBody.taskId });
      } catch (cause) {
        return fail(res, cause);
      }
    }

    /* ------------------------------------------------- Pigeonw 备用打码 */
    if (path === "/api/admin/captcha/pigeonw" && req.method === "GET") {
      try {
        return sendJson(res, 200, { ok: true, ...(await pigeonwStatus(process.cwd())) });
      } catch (cause) {
        return fail(res, cause);
      }
    }

    if (path === "/api/admin/captcha/pigeonw/key" && req.method === "POST") {
      let body;
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      const key = String(body.key ?? "").trim();
      // 允许清空（key 传空串 = 停用）
      if (key && (key.length < 8 || /\s/.test(key))) {
        return sendJson(res, 400, errorBody("令牌看起来不对（太短或含空格）。", "invalid_request_error", "bad_key"));
      }
      const saved = writePigeonwConfig(process.cwd(), { key });
      return sendJson(res, 200, {
        ok: true,
        configured: Boolean(saved.key),
        keyPreview: saved.key ? `${saved.key.slice(0, 6)}…` : "",
      });
    }

    if (path === "/api/admin/captcha/pigeonw/toggle" && req.method === "POST") {
      let body;
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      const saved = writePigeonwConfig(process.cwd(), { enabled: body.enabled !== false });
      return sendJson(res, 200, { ok: true, enabled: saved.enabled });
    }

    if (path === "/api/admin/captcha/pigeonw/solve" && req.method === "POST") {
      let body;
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      try {
        const result = await pigeonwSolveOnce(process.cwd(), {
          kind: String(body.kind ?? "turnstile"),
          url: String(body.url ?? ""),
          sitekey: String(body.sitekey ?? ""),
          action: String(body.action ?? ""),
          proxy: String(body.proxy ?? ""),
          timeout: Number(body.timeout ?? 90),
        });
        return sendJson(res, 200, result);
      } catch (cause) {
        return fail(res, cause);
      }
    }

    /* --------------------------------------------------- Turnstile 求解器 */
    // 本地 captcha-solver（tools/captcha-solver）：注册页有人机验证的线都靠它
    if (path === "/api/admin/captcha/status" && req.method === "GET") {
      const status = await solverStatus({ solverUrl: String(params.get("url") ?? "") });
      return sendJson(res, 200, { ok: status.ok, solverUrl: status.url, status });
    }

    if (path === "/api/admin/captcha/solve" && req.method === "POST") {
      let body;
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      try {
        const solved = await solveTurnstile({
          url: String(body.url ?? ""),
          sitekey: String(body.sitekey ?? ""),
          action: String(body.action ?? ""),
          cdata: String(body.cdata ?? ""),
          solverUrl: String(body.solverUrl ?? ""),
          timeoutMs: Math.min(600_000, Math.max(5_000, Number(body.timeoutMs ?? 180_000))),
        });
        return sendJson(res, 200, { ok: true, ...solved });
      } catch (cause) {
        return fail(res, cause);
      }
    }

    /* --------------------------------------------- AMD 开发者云（GPU 实例） */
    if (path === "/api/admin/amd/status" && req.method === "GET") {
      return sendJson(res, 200, {
        ok: true,
        ...amdRegistrations.status(),
        instances: amdInstanceSummary(amdPool),
        apiBase: AMD_LINE.apiBase,
      });
    }

    if (path === "/api/admin/amd/register" && req.method === "POST") {
      let body = {};
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      try {
        return sendJson(res, 202, { ok: true, ...amdRegistrations.start(body) });
      } catch (cause) {
        return fail(res, cause);
      }
    }

    if (path === "/api/admin/amd/register/stop" && req.method === "POST") {
      return sendJson(res, 200, { ok: true, ...amdRegistrations.stop() });
    }

    if (path === "/api/admin/amd/pool" && req.method === "GET") {
      const limit = Math.min(500, Math.max(1, Number(params.get("limit") ?? 200)));
      return sendJson(res, 200, {
        ok: true,
        line: "amd",
        schema: AMD_LINE.schema,
        apiBase: AMD_LINE.apiBase,
        stats: safeStats(amdPool),
        instances: amdInstanceSummary(amdPool),
        accounts: amdPool.accounts.slice(-limit).map(maskLineAccount),
      });
    }

    if (path === "/api/admin/amd/pool/import" && req.method === "POST") {
      let body;
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      const email = String(body.email ?? "").trim();
      const cookie = String(body.apiKey ?? body.cookie ?? "").trim();
      if (!email || !cookie) {
        return sendJson(res, 400, errorBody("需要 email 与 cookie（apiKey 字段）。", "invalid_request_error", "bad_request"));
      }
      const { account, created, gatewayKey } = importLineAccount({
        line: AMD_LINE,
        pool: amdPool,
        store,
        record: { ...body, apiKey: cookie },
        mintKey: body.mintKey !== false,
      });
      const applied = amdRegistrations.apply();
      return sendJson(res, created ? 201 : 200, {
        ok: true,
        line: "amd",
        created,
        account: maskLineAccount(account),
        gatewayKey: gatewayKey
          ? { id: gatewayKey.id, label: gatewayKey.label, prefix: gatewayKey.prefix, plaintext: gatewayKey.plaintext }
          : null,
        apply: applied,
        instances: amdInstanceSummary(amdPool),
      });
    }

    if (path === "/api/admin/amd/pool/export" && (req.method === "POST" || req.method === "GET")) {
      const format = ["keys", "jsonl", "csv", "pool"].includes(String(params.get("format") ?? ""))
        ? String(params.get("format"))
        : "keys";
      let result;
      try {
        result = amdRegistrations.export({ format });
      } catch (cause) {
        return fail(res, cause);
      }
      if (params.get("download") === "1") {
        const payload = readFileSync(result.file);
        const name = result.file.split(/[\\/]/).pop() ?? "amd-cookies.txt";
        res.writeHead(200, {
          "Content-Type": "text/plain; charset=utf-8",
          "Content-Length": String(payload.length),
          "Content-Disposition": `attachment; filename="${name}"`,
          "Cache-Control": "no-store",
        });
        return res.end(payload);
      }
      return sendJson(res, 200, { ok: true, line: "amd", ...result });
    }

    // 自动刷课：拿 Devpoints → 换 GPU 小时（AMD 的"通过审核"主要靠学院课程 + 活动）
    if (path === "/api/admin/amd/study" && req.method === "POST") {
      let body = {};
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      const email = String(body.email ?? "").trim();
      const account = email ? amdPool.byEmail(email) : amdPool.accounts[0];
      if (!account) {
        return sendJson(res, 400, errorBody("池里没有账号：先导入 cookie。", "invalid_request_error", "no_account"));
      }
      const args = ["--cookie", String(account.apiKey ?? ""), "--email", account.email];
      const num = (value, fallback) => (Number.isFinite(Number(value)) ? String(Number(value)) : String(fallback));
      args.push("--step", num(body.step, 30), "--target", num(body.target, 3600));
      args.push("--pause", num(body.pause, 1), "--max-calls", num(body.maxCalls, 400));
      if (body.course) args.push("--course", String(body.course));
      if (body.limit) args.push("--limit", num(body.limit, 0));
      if (body.force) args.push("--force");
      try {
        return sendJson(res, 202, { ok: true, email: account.email, ...amdRegistrations.runSubcommand("study", { args, requested: 1, mode: "study" }) });
      } catch (cause) {
        return fail(res, cause);
      }
    }

    // 考试：取题 / 交卷 / 自动答题（挂后台任务，日志走 job.lines）
    if (path === "/api/admin/amd/exam" && req.method === "POST") {
      let body = {};
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      const email = String(body.email ?? "").trim();
      const account = email ? amdPool.byEmail(email) : amdPool.accounts[0];
      if (!account) {
        return sendJson(res, 400, errorBody("池里没有账号：先导入 cookie。", "invalid_request_error", "no_account"));
      }
      const courseId = String(body.course ?? "").trim();
      if (!courseId) {
        return sendJson(res, 400, errorBody("需要 course（课程 id）。", "invalid_request_error", "bad_request"));
      }
      const args = ["--course", courseId, "--cookie", String(account.apiKey ?? ""), "--email", account.email];
      if (body.child) args.push("--child", String(body.child));
      if (body.auto !== false) args.push("--auto", "--strategy", String(body.strategy ?? "first"));
      args.push("--rounds", String(Number(body.rounds ?? 3)));
      if (body.submit === true) args.push("--submit");
      try {
        return sendJson(res, 202, {
          ok: true,
          email: account.email,
          course: courseId,
          ...amdRegistrations.runSubcommand("exam", { args, requested: 1, mode: "exam" }),
        });
      } catch (cause) {
        return fail(res, cause);
      }
    }

    // 算力券：汇总（vouchers）/ 兑换（exchange）/ 免费模型（models）/ 累加到主号（consolidate）
    for (const [route, sub, mode] of [
      ["vouchers", "vouchers", "vouchers"],
      ["exchange", "exchange", "exchange"],
      ["models", "models", "models"],
      ["consolidate", "consolidate", "consolidate"],
    ]) {
      if (path !== `/api/admin/amd/${route}` || req.method !== "POST") continue;
      let body = {};
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      const args = [];
      const email = String(body.email ?? "").trim();
      if (email) args.push("--email", email);
      if (body.master) args.push("--master", String(body.master));
      if (body.redeem === true) args.push("--redeem");
      if (body.dryRun === true) args.push("--dry-run");
      if (body.amount) args.push("--amount", String(Number(body.amount)));
      if (body.extra) args.push("--extra", JSON.stringify(body.extra));
      try {
        return sendJson(res, 202, {
          ok: true,
          route,
          ...amdRegistrations.runSubcommand(sub, { args, requested: 1, mode }),
        });
      } catch (cause) {
        return fail(res, cause);
      }
    }

    if (path === "/api/admin/amd/courses" && req.method === "GET") {
      const email = String(params.get("email") ?? "").trim();
      const account = email ? amdPool.byEmail(email) : amdPool.accounts[0];
      if (!account) {
        return sendJson(res, 400, errorBody("池里没有账号：先导入 cookie。", "invalid_request_error", "no_account"));
      }
      const run = spawnSync(
        amdRegistrations.python,
        ["-m", AMD_LINE.pyModule, "courses", "--json", "--cookie", String(account.apiKey ?? ""), "--email", account.email],
        { cwd: amdRegistrations.toolDir, encoding: "utf8", timeout: 60_000, windowsHide: true },
      );
      if (run.status !== 0) {
        return sendJson(res, 502, errorBody((run.stderr || run.stdout || "courses 调用失败").slice(0, 300), "upstream_error", "courses_failed"));
      }
      let parsed = null;
      try {
        parsed = JSON.parse(run.stdout);
      } catch {
        parsed = { raw: (run.stdout || "").slice(0, 400) };
      }
      return sendJson(res, 200, { ok: true, email: account.email, courses: parsed });
    }

    if (path === "/api/admin/amd/apply" && req.method === "POST") {
      try {
        const applied = amdRegistrations.apply();
        return sendJson(res, 200, { ok: true, line: "amd", ...applied, instances: amdInstanceSummary(amdPool) });
      } catch (cause) {
        return fail(res, cause);
      }
    }

    /* ------------------------------------------- 注册机（aws / apple / …） */
    const registrarMatch = /^\/api\/admin\/registrars\/([a-z0-9_-]+)(\/.*)?$/.exec(path);
    if (registrarMatch && REGISTRAR_SPECS[registrarMatch[1]]) {
      const id = registrarMatch[1];
      const rest = registrarMatch[2] ?? "";
      const spec = REGISTRAR_SPECS[id];
      const pool = registrarPools.get(id);
      const workerDir = join(process.cwd(), spec.toolDir);
      const workerPresent = existsSync(join(workerDir, spec.pyModule, "cli.py"));

      if (rest === "" || rest === "/status") {
        return sendJson(res, 200, {
          ok: true,
          line: id,
          kind: "registrar",
          schema: spec.schema,
          name: spec.name,
          note: spec.note,
          docs: spec.docs,
          worker: { dir: spec.toolDir, module: spec.pyModule, present: workerPresent },
          stats: registrarSummary(pool),
          pool: pool.stats(),
        });
      }

      if (rest === "/pool" && req.method === "GET") {
        const limit = Math.min(500, Math.max(1, Number(params.get("limit") ?? 200)));
        return sendJson(res, 200, {
          ok: true,
          schema: spec.schema,
          stats: registrarSummary(pool),
          accounts: pool.accounts.slice(-limit).map(maskRegistrarAccount),
        });
      }

      if (rest === "/pool/import" && req.method === "POST") {
        let body;
        try {
          body = await readJson(req);
        } catch (cause) {
          return fail(res, cause);
        }
        const email = String(body.email ?? "").trim();
        if (!email || !email.includes("@")) {
          return sendJson(res, 400, errorBody("需要 email。", "invalid_request_error", "bad_request"));
        }
        const { account, created } = pool.add({
          email,
          name: String(body.label ?? email).trim(),
          password: String(body.password ?? ""),
          totp_secret: String(body.totp ?? body.totpSecret ?? ""),
          phone: String(body.phone ?? ""),
          metadata1: String(body.metadata1 ?? ""),
          apiKey: String(body.apiKey ?? ""),
          region: String(body.region ?? ""),
          status: String(body.status ?? "active"),
          engine: "registrar-import",
        });
        return sendJson(res, created ? 201 : 200, {
          ok: true,
          created,
          account: maskRegistrarAccount(account),
          stats: registrarSummary(pool),
        });
      }

      if (rest === "/pool/export" && (req.method === "POST" || req.method === "GET")) {
        const format = String(params.get("format") ?? "jsonl");
        const stamp = new Date().toISOString().replace(/[:.]/g, "-");
        const file = join(config.dataDir, "exports", `registrar-${id}-${stamp}.${format === "keys" ? "txt" : "jsonl"}`);
        const result = pool.exportTo(file, { format: format === "keys" ? "keys" : "jsonl" });
        return sendJson(res, 200, { ok: true, ...result, format });
      }

      if (rest === "/probe" && req.method === "POST") {
        // 能力探针：不下网络请求，只报"这条线现在缺什么"
        const capability = [];
        if (!workerPresent) capability.push(`缺少 worker：${spec.toolDir}`);
        if (id === "aws") {
          capability.push("需要邮箱 OTP 通道（--mail / --imap-*）");
          capability.push("需要 AMS captcha token（浏览器向导产生）");
          capability.push("需要手机号（--phone）");
        }
        if (id === "apple") capability.push("需要 TOTP secret 过 2FA（账号已带）");
        return sendJson(res, 200, { ok: true, line: id, workerPresent, capability, docs: spec.docs });
      }

      return sendJson(res, 404, errorBody(`未知注册机路径：${rest}`, "invalid_request_error", "not_found"));
    }

    /* ------------------------------------------ AWS Quick（会话中继，无注册） */
    if (await handleQuickworkRoutes(req, res, path)) return;


    /* ------------------------------------------- 上游漂移 / 自动逆向（只读） */
    // 定时任务（scripts/rev-watch.mjs）把快照 / diff / overlay 写进 <data>/introspect/，
    // 这里只做只读展示：面板与外部监控不用登机器就能看到"上游改没改、反代要不要跟"。
    if (path === "/api/admin/introspect" && req.method === "GET") {
      const dir = join(config.dataDir, "introspect");
      const readJson = (name) => {
        try {
          const file = join(dir, name);
          if (!existsSync(file)) return null;
          return JSON.parse(readFileSync(file, "utf8"));
        } catch {
          return null;
        }
      };
      const wanted = String(params.get("line") ?? "").trim();
      const known = ["jevai", "agnes", "amd", "cleverai", "gabai", "opencode", "requesty", "unorouter", "proxyscrape"];
      const rows = (wanted ? [wanted] : known).map((id) => {
        const snap = readJson(`${id}.json`);
        const drift = readJson(`${id}-drift.json`);
        const overlay = readJson(`${id}-overlay.json`);
        return {
          line: id,
          snapshotAt: snap?.at ?? null,
          counts: snap?.counts ?? null,
          changed: Boolean(drift?.diff?.changed),
          actions: (drift?.actions ?? []).map((a) => ({ kind: a.kind, auto: a.auto, reason: a.reason })),
          applied: drift?.applied ?? null,
          candidates: overlay?.candidates ?? [],
        };
      });
      return sendJson(res, 200, {
        ok: true,
        dir,
        lines: rows,
        drifted: rows.filter((row) => row.changed).map((row) => row.line),
      });
    }

    if (path === "/api/admin/exchange" && req.method === "POST") {
      let body;
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      try {
        await completeSignIn({ code: String(body.code ?? "").trim(), state: body.state });
      } catch (cause) {
        return sendJson(res, cause instanceof SignInError ? 400 : 502, errorBody(cause.message, "authentication_error"));
      }
      return sendJson(res, 200, { ok: true, state: await adminState() });
    }

    if (path === "/api/admin/unlink" && req.method === "POST") {
      store.clearAccount();
      lane.resetCatalog();
      return sendJson(res, 200, { ok: true, state: await adminState() });
    }

    const accountDelete = /^\/api\/admin\/accounts\/([^/]+)$/.exec(path);
    if (accountDelete && req.method === "DELETE") {
      if (!store.removeAccount(accountDelete[1])) return sendJson(res, 404, errorBody("账号不存在。", "invalid_request_error"));
      lane.resetCatalog();
      return sendJson(res, 200, await adminState());
    }

    if (path === "/api/admin/keys" && req.method === "POST") {
      let body;
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      const minted = mintKey();
      const key = store.addKey({ label: body.label, hash: minted.hash, prefix: minted.prefix, limits: body.limits });
      log("info", `minted key ${key.prefix}… (${key.label})`);
      return sendJson(res, 201, { ok: true, key: minted.plaintext, record: key, state: await adminState() });
    }

    const keyLimitsMatch = /^\/api\/admin\/keys\/([^/]+)\/limits$/.exec(path);
    if (keyLimitsMatch && (req.method === "POST" || req.method === "PATCH")) {
      let body;
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      const updated = store.updateKeyLimits(keyLimitsMatch[1], body.limits ?? body);
      if (!updated) return sendJson(res, 404, errorBody("没有这个 Key。", "invalid_request_error", "not_found"));
      return sendJson(res, 200, { ok: true, key: updated });
    }

    if (path === "/api/admin/keys" && req.method === "GET") {
      return sendJson(res, 200, { ok: true, keys: store.listKeys() });
    }

    const revoke = /^\/api\/admin\/keys\/([^/]+)\/revoke$/.exec(path);
    if (revoke && req.method === "POST") {
      if (!store.revokeKey(revoke[1])) return sendJson(res, 404, errorBody("Key 不存在。", "invalid_request_error"));
      return sendJson(res, 200, await adminState());
    }

    const remove = /^\/api\/admin\/keys\/([^/]+)\/delete$/.exec(path);
    if (remove && req.method === "POST") {
      if (!store.deleteKey(remove[1])) return sendJson(res, 404, errorBody("Key 不存在。", "invalid_request_error"));
      return sendJson(res, 200, await adminState());
    }

    /* --------------------------------------------------------------- poe 号池 */

    if (await handlePoeRoutes(req, res, path)) return;


    /* ------------------------------------------- per-line 兜底（放在最后） */
    // 侧边栏会为**每一条线**都调 status/pool/keys/connect。
    // 专属路由在上面已经处理过；走到这里说明这条线还没实现对应动作，
    // 统一返回 200 + 空数据，避免控制台一片 404（有池的会给真实计数）。
    const FALLBACK_POOLS = {
      cleverai: () => cleveraiPool,
      gabai: () => gabaiPool,
      jevai: () => jevaiPool,
      allmodels: () => allmodelsPool,
      poe: () => poePool,
      proxyscrape: () => proxyscrapePool,
      amd: () => amdPool,
      quickwork: () => quickworkPool,
      aws: () => registrarPools.get("aws"),
      apple: () => registrarPools.get("apple"),
      deepai: () => null,
    };
    const fallbackMatch = /^\/api\/admin\/([a-z0-9-]+)\/(status|pool|keys|connect)$/.exec(path);
    // linePools 里的线（含新接的 muse）也走这条路：白名单只为兼容老的特殊池，
    // 新线不该每加一条就要改一次这张表。
    if (fallbackMatch && (FALLBACK_POOLS[fallbackMatch[1]] || linePools.has(fallbackMatch[1]))) {
      const lineId = fallbackMatch[1];
      const action = fallbackMatch[2];
      const pool = FALLBACK_POOLS[lineId] ? FALLBACK_POOLS[lineId]() : linePools.get(lineId);
      const stats = safeStats(pool);
      if (action === "status" && req.method === "GET") {
        return sendJson(res, 200, { ok: true, line: lineId, stats, fallback: true });
      }
      if (action === "pool" && req.method === "GET") {
        let accounts = [];
        try {
          if (typeof pool?.list === "function") accounts = pool.list(200);
          else if (Array.isArray(pool?.accounts)) accounts = pool.accounts.slice(-200);
        } catch {
          accounts = [];
        }
        return sendJson(res, 200, {
          ok: true,
          line: lineId,
          stats,
          fallback: true,
          accounts: accounts.map((account) => ({
            email: account?.email ?? "",
            apiKeyPreview: account?.apiKey ? `${String(account.apiKey).slice(0, 10)}…` : "",
            status: account?.status ?? "",
          })),
        });
      }
      if (action === "keys" && req.method === "GET") {
        return sendJson(res, 200, { ok: true, line: lineId, keys: [], fallback: true });
      }
      if (action === "connect" && req.method === "GET") {
        return sendJson(res, 200, {
          ok: true,
          line: lineId,
          connected: false,
          fallback: true,
          note: "这条线没有 OAuth/设备码连接流程；有 Key 就能走反代。",
        });
      }
    }

    return sendJson(res, 404, errorBody(`No admin route for ${req.method} ${path}.`, "invalid_request_error", "not_found"));
  }

  /* ------------------------------------------------------------------ routes */

  async function route(req, res) {
    const url = new URL(req.url ?? "/", `http://${req.headers.host ?? "127.0.0.1"}`);
    const path = url.pathname.replace(/\/+$/, "") || "/";

    if (req.method === "OPTIONS") {
      res.writeHead(204, corsHeaders());
      res.end();
      return;
    }
    for (const [k, v] of Object.entries(corsHeaders())) res.setHeader(k, v);

    // The gateway has no UI of its own: Open WebUI (the fork) is the UI, and it
    // reaches the admin API through /api/v1/deepai.
    if (path === "/") {
      const target = config.webuiUrl;
      if (target) {
        res.writeHead(302, { Location: target, "Cache-Control": "no-store" });
        res.end();
        return;
      }
      // 本地跑起来时，/ 直接给一张"按种类分组"的号池总览，不用先开 Open WebUI
      // 每个池的 API 不完全一致（有的没 stats()），所以统一走 safeStats 兜底
      const safeStats = (pool) => {
        try {
          if (typeof pool?.stats === "function") return pool.stats();
          const rows = Array.isArray(pool?.accounts) ? pool.accounts.length : Array.isArray(pool?.records) ? pool.records.length : 0;
          return { total: rows, keys: 0 };
        } catch {
          return { total: 0, keys: 0 };
        }
      };
      const hubLines = [
        ...OPENAI_LINES.map((line) => ({
          id: line.id,
          name: line.name,
          kind: "openai-relay",
          stats: safeStats(linePools.get(line.id)),
        })),
        { id: "cleverai", name: "Clever AI", kind: "openai-relay", stats: safeStats(cleveraiPool) },
        { id: "gabai", name: "Gab AI", kind: "openai-relay", stats: safeStats(gabaiPool) },
        { id: "jevai", name: "JEV AI", kind: "openai-relay", stats: safeStats(jevaiPool) },
        { id: "proxyscrape", name: "ProxyScrape 代理池", kind: "gpu-pool", stats: safeStats(proxyscrapePool) },
        { id: "deepai", name: "DeepAI Code", kind: "openai-relay", stats: deepaiStats(store) },
        { id: "allmodels", name: "AllModels MCP", kind: "openai-relay", stats: safeStats(allmodelsPool) },
        { id: "poe", name: "Poe", kind: "openai-relay", stats: safeStats(poePool) },
        { id: "amd", name: "AMD 开发者云", kind: "gpu-pool", stats: safeStats(amdPool) },
        { id: "quickwork", name: "AWS Quick（会话）", kind: "session-pool", stats: safeStats(quickworkPool) },
        { id: "aws", name: "AWS 账号注册机", kind: "registrar", stats: safeStats(registrarPools.get("aws")) },
        { id: "apple", name: "Apple ID / iCloud", kind: "registrar", stats: safeStats(registrarPools.get("apple")) },
      ];
      return sendHtml(res, 200, renderLandingPage(config, hubLines));
    }

    if (path === CALLBACK_PATH && req.method === "GET") {
      const code = url.searchParams.get("code") ?? "";
      const state = url.searchParams.get("state") ?? "";
      const attempt = pending.get(state);
      if (!attempt || !stateMatches(attempt.state, state)) {
        return sendHtml(res, 400, renderCallbackPage({ ok: false, title: "登录校验失败", message: "回调的 state 不匹配，或这次登录已超时。请在 Open WebUI 里重新发起登录。" }));
      }
      if (!code) {
        return sendHtml(res, 400, renderCallbackPage({ ok: false, title: "登录回调缺少 code", message: "DeepAI 授权页没有带回 code，请重新发起登录。" }));
      }
      try {
        const account = await completeSignIn({ code, state });
        return sendHtml(res, 200, renderCallbackPage({ ok: true, title: "登录成功", message: `已连接 DeepAI 账号 ${account.username || ""}，可以关闭这个标签页了，模型现在可用。` }));
      } catch (cause) {
        return sendHtml(res, 400, renderCallbackPage({ ok: false, title: "登录未完成", message: cause?.message ?? "请重新发起登录。" }));
      }
    }

    if ((path === "/pools" || path === "/pools/") && (req.method === "GET" || req.method === "HEAD")) {
      // 只允许本机回环查看（这条页不带密钥，但会暴露有哪些线在跑）
      const remote = req.socket?.remoteAddress ?? "";
      const loopback = remote === "127.0.0.1" || remote === "::1" || remote === "::ffff:127.0.0.1";
      if (!loopback && !presentedAdminToken(req)) {
        return sendJson(res, 403, errorBody("号池总览只允许本机访问。", "permission_error", "loopback_only"));
      }
      return sendHtml(res, 200, renderHubPage(collectHubLines({ openaiLines: OPENAI_LINES, linePools, registrarPools, store, cleveraiPool, gabaiPool, jevaiPool, proxyscrapePool, allmodelsPool, poePool, amdPool, quickworkPool })));
    }

    // ---------------------------------------------------------- 自动巡检
    if (path === "/api/admin/autopilot" && req.method === "GET") {
      const statePath = join(config.dataDir, "autopilot-state.json");
      const configPath = join(config.dataDir, "autopilot.json");
      let state = null;
      let autopilot = null;
      try {
        if (existsSync(statePath)) state = JSON.parse(readFileSync(statePath, "utf8"));
      } catch {
        state = null;
      }
      try {
        if (existsSync(configPath)) autopilot = JSON.parse(readFileSync(configPath, "utf8"));
      } catch {
        autopilot = null;
      }
      return sendJson(res, 200, {
        ok: true,
        configured: Boolean(autopilot),
        intervalSec: autopilot?.intervalSec ?? null,
        pools: autopilot?.pools ?? {},
        webhook: Boolean(autopilot?.webhook),
        lastRound: state?.lastRound ?? null,
        rounds: state?.rounds ?? 0,
      });
    }

    // ---------------------------------------------------- 邮箱策略（哪条线能用什么）
    if (path === "/api/admin/mailhub/policy" && req.method === "GET") {
      return sendJson(res, 200, { ok: true, ...mailPolicySummary() });
    }

    // ---------------------------------------------------------- 域名池 domains
    if (path === "/api/admin/domains" && req.method === "GET") {
      const pool = readDomainPool(process.cwd());
      const key = readTransfurKey(process.cwd());
      return sendJson(res, 200, {
        ok: true,
        hasKey: Boolean(key.key),
        keySource: key.source,
        suffixes: SUFFIX_PRICES,
        updatedAt: pool.updatedAt,
        domains: pool.domains,
        stats: {
          total: pool.domains.length,
          withMx: pool.domains.filter((row) => row.mx).length,
          assigned: pool.domains.filter((row) => (row.assigned ?? []).length > 0).length,
          bySuffix: pool.domains.reduce((acc, row) => {
            const key2 = row.suffix ?? "other";
            acc[key2] = (acc[key2] ?? 0) + 1;
            return acc;
          }, {}),
        },
      });
    }

    if (path === "/api/admin/domains/key" && req.method === "POST") {
      let body;
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      const value = String(body.key ?? "").trim();
      if (value.length < 8) {
        return sendJson(res, 400, errorBody("key 看起来不对（太短）。", "invalid_request_error", "bad_key"));
      }
      const saved = writeTransfurKey(process.cwd(), value);
      return sendJson(res, 200, { ok: true, path: saved });
    }

    if (path === "/api/admin/domains/transfur" && req.method === "GET") {
      const { key, source } = readTransfurKey(process.cwd());
      if (!key) return sendJson(res, 200, { ok: false, configured: false, error: "还没配 TransFur API key" });
      try {
        const client = new TransfurClient({ key });
        const me = await client.me();
        return sendJson(res, 200, {
          ok: true,
          configured: true,
          keySource: source,
          userId: me.user_id ?? null,
          balance: me.wallet?.balance ?? null,
          domains: me.domains ?? null,
        });
      } catch (cause) {
        return sendJson(res, 200, {
          ok: false,
          configured: true,
          error: cause instanceof TransfurError ? `${cause.code}: ${cause.message}` : cause.message,
        });
      }
    }

    if (path === "/api/admin/domains/sync" && req.method === "POST") {
      const { key } = readTransfurKey(process.cwd());
      if (!key) return sendJson(res, 400, errorBody("先配 TransFur API key。", "invalid_request_error", "no_key"));
      try {
        const client = new TransfurClient({ key });
        const remote = await client.listDomains();
        const merged = mergeRemoteDomains(readDomainPool(process.cwd()), remote);
        const saved = writeDomainPool(process.cwd(), merged);
        return sendJson(res, 200, {
          ok: true,
          fetched: remote.length,
          total: saved.domains.length,
          domains: saved.domains,
        });
      } catch (cause) {
        return fail(res, cause);
      }
    }

    if (path === "/api/admin/domains/mx" && req.method === "POST") {
      let body;
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      const fqdn = String(body.fqdn ?? "").trim().toLowerCase();
      const mxHost = String(body.mxHost ?? "").trim();
      if (!fqdn || !mxHost) {
        return sendJson(res, 400, errorBody("要 fqdn 和 mxHost。", "invalid_request_error", "missing_field"));
      }
      const { key } = readTransfurKey(process.cwd());
      if (!key) return sendJson(res, 400, errorBody("先配 TransFur API key。", "invalid_request_error", "no_key"));
      try {
        const client = new TransfurClient({ key });
        const result = await pointMxAt(client, fqdn, {
          mxHost,
          priority: Number(body.priority ?? 10),
          spf: String(body.spf ?? ""),
          replace: body.replace !== false,
        });
        // 记到本地池
        const pool = readDomainPool(process.cwd());
        const row = pool.domains.find((item) => item.fqdn === fqdn);
        if (row) {
          row.mx = { host: result.mxHost, priority: result.priority, at: new Date().toISOString() };
          writeDomainPool(process.cwd(), pool);
        }
        return sendJson(res, 200, { ok: true, ...result });
      } catch (cause) {
        return fail(res, cause);
      }
    }

    if (path === "/api/admin/domains/renew" && req.method === "POST") {
      let body;
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      const fqdn = String(body.fqdn ?? "").trim().toLowerCase();
      const permanent = body.permanent === true;
      if (!fqdn) return sendJson(res, 400, errorBody("要 fqdn。", "invalid_request_error", "missing_field"));

      const { key } = readTransfurKey(process.cwd());
      if (!key) return sendJson(res, 400, errorBody("先配 TransFur API key。", "invalid_request_error", "no_key"));
      try {
        const client = new TransfurClient({ key });
        const result = permanent ? await client.makePermanent(fqdn) : await client.renew(fqdn);
        // 续完立刻拉一次，把新的 expiresAt 落到本地池
        try {
          const fresh = await client.getDomain(fqdn);
          const pool = readDomainPool(process.cwd());
          const row = pool.domains.find((item) => item.fqdn === fqdn);
          if (row) {
            row.expiresAt = fresh.expires_at ?? row.expiresAt;
            row.permanent = fresh.is_permanent === true;
            row.renewedAt = new Date().toISOString();
            writeDomainPool(process.cwd(), pool);
          }
        } catch {
          /* 刷新失败不影响续期结果 */
        }
        return sendJson(res, 200, { ok: true, fqdn, permanent, result });
      } catch (cause) {
        return fail(res, cause);
      }
    }

    if (path === "/api/admin/domains/assign" && req.method === "POST") {
      let body;
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      const fqdn = String(body.fqdn ?? "").trim().toLowerCase();
      const line = String(body.line ?? "").trim();
      if (!fqdn || !line) {
        return sendJson(res, 400, errorBody("要 fqdn 和 line。", "invalid_request_error", "missing_field"));
      }
      const pool = readDomainPool(process.cwd());
      const row = pool.domains.find((item) => item.fqdn === fqdn);
      if (!row) return sendJson(res, 404, errorBody(`池里没有 ${fqdn}。`, "invalid_request_error", "not_found"));
      row.assigned = Array.from(new Set([...(row.assigned ?? []), line]));
      writeDomainPool(process.cwd(), pool);
      return sendJson(res, 200, { ok: true, fqdn, assigned: row.assigned });
    }

    // ------------------------------------------------------ 用量小时账本
    if (path === "/api/admin/usage/hourly" && req.method === "GET") {
      // 这里不在 handleAdmin 作用域里，`params` 不存在，自己解析
      const query = new URL(req.url, "http://127.0.0.1").searchParams;
      const hours = Math.min(24 * 90, Math.max(1, Number(query.get("hours") ?? 24)));
      const line = String(query.get("line") ?? "");
      const model = String(query.get("model") ?? "");
      return sendJson(res, 200, {
        ok: true,
        hours,
        totals: usageLedger.totals({ hours }),
        rank: usageLedger.rank({ hours, limit: 10 }),
        rows: usageLedger.query({ hours, line, model }),
      });
    }

    if (path === "/api/admin/usage/backfill" && req.method === "POST") {
      const result = usageLedger.backfill(join(process.cwd(), "data", "usage.jsonl"));
      log("info", `用量账本回填：处理 ${result.processed} 条，跳过 ${result.skipped} 条`);
      return sendJson(res, 200, { ok: true, ...result });
    }

    if (path === "/api/admin/usage/hourly.csv" && req.method === "GET") {
      const csvQuery = new URL(req.url, "http://127.0.0.1").searchParams;
      const hours = Math.min(24 * 90, Math.max(1, Number(csvQuery.get("hours") ?? 168)));
      const body = usageLedger.exportCsv(usageLedger.query({ hours }));
      res.writeHead(200, {
        "Content-Type": "text/csv; charset=utf-8",
        "Content-Length": String(Buffer.byteLength(body)),
        "Content-Disposition": `attachment; filename="usage-hourly-${hours}h.csv"`,
        "Cache-Control": "no-store",
      });
      return res.end(body);
    }

    // ------------------------------------------------------------ 邮箱池
    if (path === "/api/admin/mailhub/pool" && req.method === "GET") {
      const query = new URL(req.url, "http://127.0.0.1").searchParams;
      const stats = mailPool.stats({ fresh: query.get("fresh") === "1" });
      return sendJson(res, stats.ok === false ? 503 : 200, { ...stats, line: "mailhub" });
    }

    if (path === "/api/admin/mailhub/pool/replenish" && req.method === "POST") {
      let body = {};
      try {
        body = await readJson(req);
      } catch {
        body = {};
      }
      const target = Math.min(5000, Math.max(1, Number(body.target ?? 30) || 30));
      const batch = Math.min(500, Math.max(1, Number(body.batch ?? 20) || 20));
      const result = mailPool.replenish({ target, batch, dryRun: body.dryRun === true });
      log("info", `邮箱池补货：需要 ${result.needed ?? 0}，新增 ${result.added ?? 0}`);
      return sendJson(res, result.ok === false ? 502 : 200, result);
    }

    // ------------------------------------------------ 号池健康总览（面板用）
    // 一次请求给面板全部需要的数字，省得它打 4 个接口再自己算。
    if (path === "/api/admin/health" && req.method === "GET") {
      const accounts = collectWarmAccounts();
      const warmConfig = readWarmupConfig(process.cwd());
      const warmState = readWarmupState(process.cwd());
      const recState = readRecoveryState(process.cwd());
      const probationSummary = summarizeRecovery({ accounts, policy: warmConfig.recovery ?? {}, state: recState });

      const count = (state) => accounts.filter((row) => row.state === state).length;
      const rows = accounts.map((account) => ({
        id: account.id,
        label: account.label,
        line: account.line,
        state: account.state ?? "healthy",
        strikes: account.strikes ?? 0,
        healthy: account.healthy !== false,
        lastError: account.lastError ?? null,
        lastUsedAt: account.lastUsedAt ?? null,
        cooldownUntil: account.cooldownUntil ?? 0,
        probation:
          account.state === "probation"
            ? {
                successes: account.probationSuccesses ?? 0,
                failures: account.probationFailures ?? 0,
                budget: account.probationBudget ?? 0,
              }
            : null,
      }));

      return sendJson(res, 200, {
        ok: true,
        summary: {
          total: accounts.length,
          healthy: count("healthy"),
          degraded: count("degraded"),
          probation: count("probation"),
          quarantined: count("quarantined"),
          retired: count("retired"),
          outOfService: probationSummary.outOfService,
          dueRecovery: probationSummary.due,
        },
        warmup: summarizeWarmup({ accounts, policy: warmConfig.policy, state: warmState }),
        accounts: rows,
      });
    }

    // ---------------------------------------------------------- 自动恢复
    if (path === "/api/admin/recovery" && req.method === "GET") {
      const config = readWarmupConfig(process.cwd());
      const state = readRecoveryState(process.cwd());
      const accounts = collectWarmAccounts();
      return sendJson(res, 200, {
        ok: true,
        ...summarizeRecovery({ accounts, policy: config.recovery ?? {}, state }),
      });
    }

    if (path === "/api/admin/recovery/run" && req.method === "POST") {
      let body = {};
      try {
        body = await readJson(req);
      } catch {
        body = {};
      }
      const config = readWarmupConfig(process.cwd());
      const dryRun = body.dryRun === true;
      const result = await runRecoveryRound({
        repoRoot: process.cwd(),
        accounts: collectWarmAccounts(),
        policy: { ...(config.recovery ?? {}), ...(body.policy ?? {}) },
        probe: (account) => warmOne(account, "probe"),
        onRecovered: reviveAccount,
        dryRun,
      });
      // 观察期推进：主动探活，达标转正
      const probation = await runProbationRound({
        repoRoot: process.cwd(),
        accounts: collectWarmAccounts(),
        policy: (readWarmupConfig(process.cwd()).probation ?? {}),
        probe: (account) => warmOne(account, "probe"),
        onAdvanced: (_id, account, fields) => applyAccountFields(account, fields),
        dryRun,
      });

      log(
        "info",
        `自动恢复：探活 ${result.probed}，捞回 ${result.recovered}，仍离线 ${result.stillOut}` +
          `；观察期 ${probation.probed} 个（转正 ${probation.passed}，打回 ${probation.failed}）${dryRun ? "（演练）" : ""}`,
      );
      return sendJson(res, 200, { ok: true, dryRun, ...result, probation, state: undefined });
    }

    // ---------------------------------------------------------- 养号 / 保号
    if (path === "/api/admin/warmup" && req.method === "GET") {
      const config = readWarmupConfig(process.cwd());
      const state = readWarmupState(process.cwd());
      const accounts = collectWarmAccounts();
      return sendJson(res, 200, {
        ok: true,
        ...summarizeWarmup({ accounts, policy: config.policy, state }),
      });
    }

    if (path === "/api/admin/warmup/policy" && req.method === "POST") {
      let body;
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      const saved = writeWarmupConfig(process.cwd(), body ?? {});
      log("info", `养号策略已更新：阈值 ${saved.policy.idleDays} 天，每轮 ${saved.policy.maxPerRound} 个`);
      return sendJson(res, 200, { ok: true, ...saved });
    }

    if (path === "/api/admin/warmup/run" && req.method === "POST") {
      let body = {};
      try {
        body = await readJson(req);
      } catch {
        body = {};
      }
      const config = readWarmupConfig(process.cwd());
      const dryRun = body.dryRun === true;
      const result = await runWarmupRound({
        repoRoot: process.cwd(),
        accounts: collectWarmAccounts(),
        policy: { ...config.policy, ...(body.policy ?? {}) },
        probe: warmOne,
        dryRun,
      });
      log("info", `养号一轮：计划 ${result.planned}，成功 ${result.ran}，失败 ${result.failed}${dryRun ? "（演练）" : ""}`);
      return sendJson(res, 200, { ok: true, dryRun, ...result, state: undefined });
    }

    // ------------------------------------------- 线路比价（按每次成功成本排）
    // 库里大但成功率低的线路其实更贵。这里按「单价 ÷ 成功率」排，直接给结论。
    if (path === "/api/admin/smshub/routes" && req.method === "GET") {
      // 这里没有 `params`（那是 handleAdmin 的局部变量），自己解析
      const query = new URL(req.url, "http://127.0.0.1").searchParams;
      const service = String(query.get("service") ?? "apple").trim();
      const country = String(query.get("country") ?? "usa").trim();
      const assumedRate = Number(query.get("assumedRate") ?? 0.3);
      try {
        const upstream = await fetch(
          `https://1024sms.com/api/member/sms/routes?product=${encodeURIComponent(service)}&country=${encodeURIComponent(country)}`,
          { headers: { Accept: "application/json", "User-Agent": "dcg-gateway/1.0" }, signal: AbortSignal.timeout(20_000) },
        );
        if (!upstream.ok) {
          return sendJson(res, 502, errorBody(`1024SMS 线路查询失败：HTTP ${upstream.status}`, "server_error", "upstream_error"));
        }
        const data = await upstream.json().catch(() => ({}));
        const rows = rankRoutes(data?.routes ?? [], { assumedRate });
        return sendJson(res, 200, {
          ok: true,
          service,
          country,
          ranked: rows,
          best: rows.find((row) => row.inStock) ?? null,
          hint: explainRanking(rows),
        });
      } catch (cause) {
        return sendJson(res, 502, errorBody(`1024SMS 线路查询失败：${cause?.message ?? cause}`, "server_error", "upstream_error"));
      }
    }

    // ------------------------------------------------------ 短信通道链（主备）
    if (path === "/api/admin/smshub/chain" && req.method === "GET") {
      const sms = readSmsConfig(process.cwd());
      return sendJson(res, 200, {
        ok: true,
        configured: sms.configured,
        chainLength: sms.chainLength,
        usableCount: sms.usableCount,
        providers: sms.providers,
        // 可选的全部平台，面板下拉用
        catalog: Object.entries(SMS_PROVIDERS).map(([id, meta]) => ({
          id,
          label: meta.label,
          fields: meta.fields ?? [],
          presets: meta.presets ?? null,
        })),
      });
    }

    if (path === "/api/admin/smshub/chain" && (req.method === "PUT" || req.method === "POST")) {
      let body;
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      const rows = Array.isArray(body?.providers) ? body.providers : [];
      if (!rows.length) {
        return sendJson(res, 400, errorBody("至少要有一个通道。", "invalid_request_error", "empty_chain"));
      }
      const saved = writeSmsChain(process.cwd(), rows);
      const sms = readSmsConfig(process.cwd());
      log("info", `短信通道链已更新：${sms.providers.map((row) => row.provider).join(" → ") || "(空)"}`);
      return sendJson(res, 200, {
        ok: true,
        saved: saved.providers.length,
        configured: sms.configured,
        providers: sms.providers,
      });
    }

    // ------------------------------------------------- 短信通道覆盖度（智能化）
    // 「哪些线要手机号、现在的短信通道能不能覆盖」——这本来要靠人记，现在算出来。
    if (path === "/api/admin/smshub/coverage" && req.method === "GET") {
      const sms = readSmsConfig(process.cwd());
      // 1024SMS 的服务名映射（和 tools/sms1024/provider.py 的 DEFAULT_SERVICES 对齐）
      const SERVICE_MAP = {
        apple: "apple",
        icloud: "apple",
        poe: "poe",
        aws: "amazon",
        amd: "microsoft",
        deepai: "",
        giteeai: "google",
      };
      const rows = Object.entries(LINE_MAIL_POLICY)
        .filter(([, policy]) => policy.needsPhone === true)
        .map(([lineId, policy]) => {
          const service = SERVICE_MAP[lineId] ?? "";
          return {
            line: lineId,
            name: LINE_DOCS[lineId]?.name ?? lineId,
            service,
            supported: Boolean(service),
            note: policy.note ?? "",
          };
        });
      return sendJson(res, 200, {
        ok: true,
        provider: sms.provider,
        configured: sms.configured,
        // 一句话结论，面板直接显示
        hint: sms.configured
          ? `短信通道 ${sms.provider} 已配置，需要手机号的 ${rows.length} 条线可以自动接码。`
          : `有 ${rows.length} 条线需要手机号，但短信通道未配置。到「设置 → 短信通道」选 1024sms，或选「SMS-Activate 兼容平台」填 grizzlysms / tiger-sms 的 base 和 key。`,
        needingPhone: rows,
      });
    }

    // ---------------------------------------------------------- 短信通道 smshub
    if (path === "/api/admin/smshub/config" && req.method === "GET") {
      const sms = readSmsConfig(process.cwd());
      return sendJson(res, 200, {
        ok: true,
        path: sms.path,
        present: sms.present,
        provider: sms.provider,
        known: sms.known,
        configured: sms.configured,
        detail: sms.detail,
        providers: Object.entries(SMS_PROVIDERS).map(([id, value]) => ({ id, label: value.label, fields: value.fields })),
      });
    }

    if (path === "/api/admin/smshub/config" && req.method === "POST") {
      let body;
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      const provider = String(body.provider ?? "").trim();
      if (!SMS_PROVIDERS[provider]) {
        return sendJson(res, 400, errorBody(`provider 必须是 ${Object.keys(SMS_PROVIDERS).join(" / ")} 之一。`, "invalid_request_error", "bad_provider"));
      }
      const target = join(config.dataDir, "smshub.json");
      let existing = {};
      if (existsSync(target)) {
        try {
          existing = JSON.parse(readFileSync(target, "utf8"));
        } catch {
          existing = {};
        }
      }
      const next = { ...existing, provider };
      for (const key of ["api_key", "country", "operator", "phone"]) {
        if (body[key] !== undefined && body[key] !== "") next[key] = String(body[key]);
      }
      mkdirSync(dirname(target), { recursive: true });
      writeFileSync(target, JSON.stringify(next, null, 2), { mode: 0o600 });
      const sms = readSmsConfig(process.cwd());
      return sendJson(res, 200, { ok: true, provider: sms.provider, configured: sms.configured });
    }

    if (path === "/api/admin/smshub/balance" && req.method === "GET") {
      return sendJson(res, 200, { ok: true, ...(await smsBalance(process.cwd())) });
    }

    // ---------------------------------------------------------- 邮箱层 mailhub
    if (path === "/api/admin/mailhub/config" && req.method === "GET") {
      const mail = readMailConfig(process.cwd());
      return sendJson(res, 200, {
        ok: true,
        path: mail.path,
        present: mail.present,
        provider: mail.provider,
        domain: mail.domain,
        configured: mail.configured,
        detail: mail.detail,
      });
    }

    if (path === "/api/admin/mailhub/config" && req.method === "POST") {
      let body;
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      const allowed = ["imap", "outlook", "cloudflare", "duckmail", "manual"];
      const provider = String(body.provider ?? "").trim();
      if (!allowed.includes(provider)) {
        return sendJson(res, 400, errorBody(`provider 必须是 ${allowed.join(" / ")} 之一。`, "invalid_request_error", "bad_provider"));
      }
      const current = readMailConfig(process.cwd());
      let existing = {};
      if (existsSync(current.path)) {
        try {
          existing = JSON.parse(readFileSync(current.path, "utf8"));
        } catch {
          existing = {};
        }
      }
      const next = { ...existing, provider };
      // 空密码 = 保持原值，避免前端回填时把密码洗掉
      for (const key of ["host", "user", "domain", "base", "admin_auth", "api_key", "accounts_file"]) {
        if (body[key] !== undefined && body[key] !== "") next[key] = String(body[key]);
      }
      if (body.password) next.password = String(body.password);
      if (body.imap_host) next.host = String(body.imap_host);
      if (body.imap_user) next.user = String(body.imap_user);
      if (body.imap_password) next.password = String(body.imap_password);

      mkdirSync(dirname(current.path), { recursive: true });
      writeFileSync(current.path, JSON.stringify(next, null, 2), { mode: 0o600 });
      const mail = readMailConfig(process.cwd());
      return sendJson(res, 200, { ok: true, provider: mail.provider, configured: mail.configured, path: mail.path });
    }

    if (path === "/api/admin/mailhub/probe" && req.method === "POST") {
      const mail = readMailConfig(process.cwd());
      if (!mail.configured) {
        return sendJson(res, 400, errorBody("邮箱还没配好，先填 data/mailhub.json。", "invalid_request_error", "mail_not_configured"));
      }
      const args = ["-m", "mailhub", "probe", "--provider", String(mail.provider)];
      if (mail.provider === "imap") {
        args.push("--host", String(mail.detail.host ?? ""), "--user", String(mail.detail.user ?? ""));
        // 密码不回显，直接让 CLI 从环境变量读
        args.push("--password", String(process.env.MAILHUB_PROBE_PASSWORD ?? ""));
      }
      const result = spawnSync(process.env.PYTHON ?? "python", args, {
        cwd: join(process.cwd(), "tools", "mailhub"),
        encoding: "utf8",
        timeout: 60_000,
        env: { ...process.env, PYTHONPATH: join(process.cwd(), "tools", "mailhub") },
      });
      let parsed = null;
      try {
        parsed = JSON.parse(String(result.stdout ?? "").trim());
      } catch {
        parsed = null;
      }
      return sendJson(res, result.status === 0 ? 200 : 502, {
        ok: result.status === 0 && parsed?.ok !== false,
        exitCode: result.status,
        report: parsed,
        stderr: String(result.stderr ?? "").slice(0, 400),
      });
    }

    // ---------------------------------------------------- 注册前置检查
    if (path === "/api/admin/register/readiness" && req.method === "GET") {
      const all = [...OPENAI_LINES.map((line) => ({ id: line.id, name: line.name }))];
      const extra = [
        ["cleverai", "Clever AI"], ["gabai", "Gab AI"], ["jevai", "JEV AI"],
        ["allmodels", "AllModels MCP"], ["poe", "Poe"], ["proxyscrape", "ProxyScrape 代理池"],
        ["deepai", "DeepAI Code"], ["amd", "AMD 开发者云"], ["quickwork", "AWS Quick（会话）"],
        ["aws", "AWS 账号注册机"], ["apple", "Apple ID / iCloud"],
      ];
      for (const [id, name] of extra) all.push({ id, name });
      const withType = all.map((row) => {
        const doc = LINE_DOCS[row.id] ?? {};
        return {
          id: row.id,
          name: row.name,
          envPrefix: `${String(row.id).toUpperCase().replace(/-/g, "_")}_`,
          registrarType: doc.registrar?.type ?? "protocol",
        };
      });
      const report = readinessReport(process.cwd(), withType);

      // 邮箱类型和线不匹配时也算没就绪（比如 allmodels 拒 Gmail、deepai 只认社交）
      const mail = readMailConfig(process.cwd());
      if (mail.configured) {
        for (const row of report.lines) {
          if (!row.ready) continue;
          const fit = mailFitsLine(row.id, mail.provider);
          if (!fit.fits) {
            row.ready = false;
            row.blockers = [...(row.blockers ?? []), fit.reason];
          }
        }
        report.ready = report.lines.filter((row) => row.ready).length;
      }

      return sendJson(res, 200, { ok: true, ...report });
    }

    // ---------------------------------------------------------- 就绪探针
    //
    // /health 只说明进程活着；/readyz 说明"能接流量"。
    // 区别很重要：进程活着但数据目录不可写时，接流量只会一直报错。
    if (path === "/readyz") {
      const checks = {};
      let ready = true;

      try {
        const probe = join(config.dataDir, ".readyz");
        writeFileSync(probe, String(Date.now()));
        unlinkSync(probe);
        checks.dataDir = { ok: true };
      } catch (error) {
        checks.dataDir = { ok: false, error: error.message };
        ready = false;
      }

      const accounts = store.accounts.length;
      checks.accounts = { ok: accounts > 0, count: accounts };
      // 没有账号不算"未就绪"——匿名线（kilo / pollinations）不需要账号也能服务
      if (accounts === 0) checks.accounts.note = "没有账号；只有匿名线可用";

      const keys = store.listKeys().filter((item) => !item.revoked).length;
      checks.keys = { ok: keys > 0, count: keys };
      if (keys === 0) ready = false;

      const healthy = scheduler.candidates({}).length;
      checks.scheduler = { ok: true, healthy };

      return sendJson(res, ready ? 200 : 503, { ok: ready, checks, at: new Date().toISOString() });
    }

    // ---------------------------------------------------------- Prometheus
    if (path === "/metrics" && req.method === "GET") {
      // 指标会暴露有哪些线在跑、账号数量——按管理面处理，不要裸奔。
      if (!isAdmin(req) && !presentedAdminToken(req)) {
        return sendJson(res, 401, errorBody("指标需要管理口令。", "authentication_error", "admin_required"));
      }
      const lines = [];


      lines.push("# HELP dcg_inflight 当前并发中的上游请求数");
      lines.push("# TYPE dcg_inflight gauge");
      lines.push(`dcg_inflight ${inflight.total}`);
      lines.push("# HELP dcg_inflight_peak 启动以来并发峰值");
      lines.push("# TYPE dcg_inflight_peak gauge");
      lines.push(`dcg_inflight_peak ${inflight.peak}`);
      lines.push("# HELP dcg_inflight_rejections_total 因并发满被拒的请求数");
      lines.push("# TYPE dcg_inflight_rejections_total counter");
      lines.push(`dcg_inflight_rejections_total ${inflight.rejections}`);
      for (const [lineId, count] of inflight.byLine) {
        lines.push(`dcg_line_inflight{line="${escapeLabel(lineId)}"} ${count}`);
      }

      lines.push(...renderHistogram(
        "dcg_request_duration_seconds",
        "上游请求耗时分布（不含管理面轮询）",
        latency.all,
      ));
      for (const [lineId, histogram] of latency.byLine) {
        lines.push(
          ...renderHistogram(
            "dcg_line_duration_seconds",
            "每条线的请求耗时分布",
            histogram,
            `line="${escapeLabel(lineId)}"`,
          ),
        );
      }

      lines.push("# HELP dcg_line_accounts 每条线的账号总数");
      lines.push("# TYPE dcg_line_accounts gauge");
      for (const line of OPENAI_LINES) {
        const stats = safeStats(linePools.get(line.id)) ?? {};
        lines.push(`dcg_line_accounts{line="${escapeLabel(line.id)}"} ${Number(stats.total ?? 0)}`);
      }

      lines.push("# HELP dcg_line_keys 每条线可用的 Key 数");
      lines.push("# TYPE dcg_line_keys gauge");
      for (const line of OPENAI_LINES) {
        const stats = safeStats(linePools.get(line.id)) ?? {};
        lines.push(`dcg_line_keys{line="${escapeLabel(line.id)}"} ${Number(stats.keys ?? 0)}`);
      }

      lines.push("# HELP dcg_line_requests_total 每条线的累计请求数");
      lines.push("# TYPE dcg_line_requests_total counter");
      for (const line of OPENAI_LINES) {
        const stats = safeStats(linePools.get(line.id)) ?? {};
        lines.push(`dcg_line_requests_total{line="${escapeLabel(line.id)}"} ${Number(stats.requests ?? 0)}`);
      }

      lines.push("# HELP dcg_line_failures_total 每条线的累计失败数");
      lines.push("# TYPE dcg_line_failures_total counter");
      for (const line of OPENAI_LINES) {
        const stats = safeStats(linePools.get(line.id)) ?? {};
        lines.push(`dcg_line_failures_total{line="${escapeLabel(line.id)}"} ${Number(stats.failures ?? 0)}`);
      }

      lines.push("# HELP dcg_gateway_keys 网关发出的未吊销 Key 数");
      lines.push("# TYPE dcg_gateway_keys gauge");
      lines.push(`dcg_gateway_keys ${store.listKeys().filter((item) => !item.revoked).length}`);

      lines.push("# HELP dcg_gateway_accounts 网关主账号数");
      lines.push("# TYPE dcg_gateway_accounts gauge");
      lines.push(`dcg_gateway_accounts ${store.accounts.length}`);

      lines.push("# HELP dcg_scheduler_healthy 调度器可用账号数");
      lines.push("# TYPE dcg_scheduler_healthy gauge");
      lines.push(`dcg_scheduler_healthy ${scheduler.candidates({}).length}`);

      return sendText(res, 200, `${lines.join("\n")}\n`, "text/plain; version=0.0.4; charset=utf-8");
    }

    if (path === "/health" || path === "/healthz") {
      const primary = store.account;
      return sendJson(res, 200, {
        ok: true,
        account: primary ? { username: primary.username, isPro: primary.isPro } : null,
        accounts: store.accounts.length,
        healthy_accounts: scheduler.candidates({}).length,
        keys: store.listKeys().filter((k) => !k.revoked).length,
        poe: { total: poePool.accounts.length, ...poePool.counts() },
        lane: lane.base,
        instance: lane.instance,
        check_in: primary ? lane.checkInFor(primary.id) : null,
        allmodels: {
          accounts: allmodelsPool.size,
          healthy: allmodelsPool.healthy().length,
          keys: allmodelsPool.accounts.filter((a) => a.gatewayKey).length,
        },
        providers: providerRuntime.stats(),
        cleverai: {
          accounts: cleveraiPool.size,
          healthy: cleveraiPool.healthy().length,
          keys: cleveraiPool.accounts.filter((a) => a.gatewayKey).length,
          appCheck: cleveraiRelay.vault.valid(),
          credits: safeStats(cleveraiPool).credits,
        },
        gabai: {
          accounts: gabaiPool.size,
          healthy: gabaiPool.healthy().length,
          keys: gabaiPool.keyed().length,
        },
        proxyscrape: {
          accounts: proxyscrapePool.size,
          proxies: safeStats(proxyscrapePool).proxies,
          activeProxies: safeStats(proxyscrapePool).activeProxies,
        },
        amd: {
          accounts: amdPool.size,
          instances: amdInstanceSummary(amdPool).withInstance,
          points: amdInstanceSummary(amdPool).totalPoints,
        },
        jevai: {
          accounts: jevaiPool.size,
          healthy: jevaiPool.healthy().length,
          keys: jevaiPool.keys().length,
        },
        ...Object.fromEntries(
          OPENAI_LINES.map((line) => {
            const pool = linePools.get(line.id);
            return [
              line.id,
              {
                accounts: pool.size,
                healthy: pool.healthy().length,
                keys: pool.keys().length,
                anonymous: line.anonymous === true,
              },
            ];
          }),
        ),
        requests: stats.requests,
        streams: stats.streams,
        uptime_s: Math.round((Date.now() - stats.startedAt) / 1000),
      });
    }

    if (path.startsWith("/api/admin/") || path.startsWith("/api/poe/")) {
      // Provider 管理面：独立前缀，先于 allmodels / poe 的分支处理
      if (path === "/api/admin/providers" || path.startsWith("/api/admin/providers/")) {
        // 口令或会话都行；worker 回推用的是 Bearer 管理口令，也走这条路。
        if (!requireAdmin(req, res)) return;
        return providerAdmin.handle(req, res, path, url);
      }
      return handleAdmin(req, res, path);
    }

    // Provider 反代面：`/p/<provider>/v1/*`（自带网关 Key 鉴权，见 provider-relay）
    if (path.startsWith("/p/")) {
      const handled = await providerRuntime.relay.handle(req, res, url, { auth: authorizeApi(req, url) });
      if (handled) return;
    }

    // 代理订阅（公开面，用令牌鉴权）：手机/路由器/别的电脑直接拉这个 URL。
    // 令牌只能读到代理，读不到账号、Key 或其它管理数据；可随时撤销。
    const proxyShareMatch = /^\/proxy\/([A-Za-z0-9_-]{8,})$/.exec(path);
    if (proxyShareMatch && (req.method === "GET" || req.method === "HEAD")) {
      const token = proxyShareMatch[1];
      const share = proxyShares.find(token);
      if (!share || share.revoked) {
        return sendJson(res, 404, errorBody("订阅不存在或已撤销。", "invalid_request_error", "not_found"));
      }
      const requested = String(url.searchParams.get("format") ?? "");
      const format = PROXY_FORMATS[requested] ? requested : share.format;
      const rows = proxyscrapePool.usable().map((proxy) => ({
        scheme: proxy.scheme,
        host: proxy.host,
        port: proxy.port,
        username: proxy.username,
        password: proxy.password,
        status: proxy.status,
        cooldownUntil: proxy.cooldownUntil ?? 0,
      }));
      const body = renderProxies(rows, format, { name: share.name });
      proxyShares.touch(token, { format });
      const download = ["1", "true"].includes(String(url.searchParams.get("download") ?? "").toLowerCase());
      res.writeHead(200, {
        "Content-Type": PROXY_FORMATS[format].contentType,
        "Content-Length": String(Buffer.byteLength(body)),
        "Cache-Control": "no-store",
        // 订阅客户端（Clash / sing-box）用这个决定多久回拉一次
        "Profile-Update-Interval": "6",
        "X-Proxy-Count": String(rows.length),
        ...(download ? { "Content-Disposition": `attachment; filename="${proxyExportFileName(format)}"` } : {}),
      });
      return res.end(req.method === "HEAD" ? "" : body);
    }

    // ---- authenticated surfaces ----
    const auth = authorizeApi(req, url);
    if (!auth.ok) {
      const message =
        auth.reason === "missing"
          ? "缺少 API Key。用管理台创建的 sk-dcg-… 作为 Bearer Token。"
          : auth.reason === "format"
            ? "API Key 格式不对，应形如 sk-dcg-…。"
            : "API Key 无效或已撤销。";
      return sendJson(res, 401, errorBody(message, "authentication_error", "invalid_api_key"), { "WWW-Authenticate": "Bearer" });
    }

    if (path === "/v1/models" && req.method === "GET") {
      try {
        const catalog = await lane.getCatalog();
        return sendJson(res, 200, { object: "list", data: catalog.map(openAiModel) });
      } catch (cause) {
        return fail(res, cause, "Catalog unavailable.");
      }
    }

    const modelMatch = /^\/v1\/models\/(.+)$/.exec(path);
    if (modelMatch && req.method === "GET") {
      const id = decodeURIComponent(modelMatch[1]);
      try {
        const catalog = await lane.getCatalog();
        const found = catalog.find((m) => m.id === id || m.id === id.replace(/^deepai\//, ""));
        if (!found) return sendJson(res, 404, errorBody(`Unknown model ${id}.`, "invalid_request_error", "model_not_found"));
        return sendJson(res, 200, openAiModel(found));
      } catch (cause) {
        return fail(res, cause, "Catalog unavailable.");
      }
    }

    const limited = enforceKeyLimits(auth, req);
    if (limited) return sendJson(res, limited.status, limited.body, limited.headers);

    // AWS Quick 会话中继：/quickwork/v1/* → 该会话自己的本地 outpost
    if (await handleQuickworkRoutes(req, res, path)) return;

    // 六条 OpenAI 兼容线的反代面：/<line>/v1/*（鉴权在上面的 auth 里做过）
    // Muse 反代前缀：/muse/v1/（媒体走 /muse/media/）
    // Muse 媒体代取：上游签名地址会过期，也可能暴露账号，
    // 所以对外只给 /muse/media/<hash>，由网关拿 token 再取一次。
    if (path.startsWith("/muse/media/")) {
      const key = path.slice("/muse/media/".length).split("?")[0];
      const relay = lineRelays.get("muse");
      const target = relay?.resolveMedia?.(key);
      if (!target) return sendJson(res, 404, errorBody("媒体已过期或不存在。", "invalid_request_error", "media_not_found"));
      const account = relay.acquire();
      const upstream = await fetch(target, { headers: { authorization: `Bearer ${account.token}` } });
      if (!upstream.ok) return sendJson(res, 502, errorBody(`媒体上游 ${upstream.status}。`, "upstream_error", "media_upstream"));
      res.writeHead(200, {
        "Content-Type": upstream.headers.get("content-type") ?? "application/octet-stream",
        "Cache-Control": "private, max-age=600",
      });
      return res.end(Buffer.from(await upstream.arrayBuffer()));
    }

    const relayLine = OPENAI_LINES.find((line) => path.startsWith(line.relayPrefix));
    if (relayLine && path.startsWith(relayLine.relayPrefix)) {
      // 让请求级统计知道这是哪条线的流量
      req.relayLine = relayLine;

      // 背压：拿不到并发位就直接 429，不排队
      const release = limiter.acquire(relayLine.id);
      if (!release) {
        limiter.reject();
        log("warn", `[${req.requestId}] 并发已满，拒绝 ${relayLine.id}（总 ${inflight.total}）`);
        res.setHeader("Retry-After", "2");
        return sendJson(
          res,
          429,
          errorBody(
            `网关并发已满（${inflight.total}），稍后重试。`,
            "rate_limit_error",
            "gateway_overloaded",
          ),
        );
      }
      // 熔断：整条线上游挂了的时候，别让每个请求都等超时
      const gate = breaker.allow(relayLine.id);
      if (!gate.allowed) {
        release();
        res.setHeader("Retry-After", String(Math.max(1, Math.ceil((gate.retryAfterMs ?? 1000) / 1000))));
        return sendJson(
          res,
          503,
          errorBody(
            `线路 ${relayLine.id} 正在熔断（连续失败过多），${Math.ceil((gate.retryAfterMs ?? 0) / 1000)} 秒后重试。`,
            "server_error",
            "circuit_open",
          ),
        );
      }

      // 释放挂事件而不是 try/finally：下面有十几个 return，
      // 漏一个就永久占着并发位，最后全线 429
      res.once("close", release);
      res.once("finish", () => {
        release();
        // 5xx 算线路故障；4xx 是调用方的问题，不该拖累熔断
        if (res.statusCode >= 500) breaker.failure(relayLine.id, `HTTP ${res.statusCode}`);
        else breaker.success(relayLine.id);
      });

      // relayPrefix 自带结尾斜杠，slice 出来的就已经带前导斜杠。
      // 以前这里又拼了一个 "/"，得到 "//models" —— 大多数上游能忍，
      // Pollinations 直接 404，kilo 靠 308 重定向兜住。多这一个斜杠没有意义。
      const upstreamPath = path.slice(relayLine.relayPrefix.length - 1); // "/v1/chat/completions"
      const relay = lineRelays.get(relayLine.id);
      let body = null;
      if (req.method !== "GET" && req.method !== "HEAD") {
        try {
          body = Buffer.from(await readBody(req));
        } catch (cause) {
          return fail(res, cause);
        }
      }
      stats.requests++;
      let result;
      try {
        const controller = new AbortController();
        res.on("close", () => controller.abort());
        result = await relay.forward(req, upstreamPath, { body, headers: req.headers, signal: controller.signal });
      } catch (cause) {
        return fail(res, cause);
      }
      const { response, account } = result;
      if (!response.ok) {
        const text = await response.text().catch(() => "");
        const explained = explainModelError(relayLine, response.status, text);
        if (explained) {
          return sendJson(res, response.status, explained, { "X-Line-Account": String(account.id) });
        }
        return sendJson(
          res,
          response.status,
          errorBody(text.slice(0, 400) || `上游 HTTP ${response.status}`, "upstream_error"),
          { "X-Line-Account": String(account.id) },
        );
      }
      const contentType = response.headers.get("content-type") ?? "application/json";
      if (contentType.includes("text/event-stream")) stats.streams++;
      res.writeHead(200, {
        "Content-Type": contentType,
        "Cache-Control": "no-store",
        "X-Accel-Buffering": "no",
        "X-Line": relayLine.id,
        "X-Line-Account": String(account.id),
      });
      if (!response.body) return res.end();
      try {
        for await (const chunk of response.body) {
          if (res.writableEnded) break;
          if (!res.write(chunk)) {
            await new Promise((resolve) => {
              res.once("drain", resolve);
              res.once("close", resolve);
            });
          }
        }
      } catch (cause) {
        log("error", `${relayLine.id} stream failed: ${cause?.message ?? cause}`);
        if (!res.writableEnded) res.destroy();
        return;
      }
      if (!res.writableEnded) res.end();
      return;
    }

    // jev-ai.org 反代面：/jevai/v1/*。上游说 OpenAI 形状（models / systemone …），
    // 所以只换 Authorization + 轮询 + 故障切换；未知端点会翻成人话。
    if (await handleJevaiRoutes(req, res, path, url.searchParams)) return;


    // gab.ai 反代面：/gab/v1/*。上游本来就是 OpenAI / Anthropic 形状，直通，
    // 只把 Authorization 换成号池里的 `gab_…` key，并做轮询 + 故障切换。
    if (path === "/gab/v1/models" || path.startsWith("/gab/v1/")) {
      const gabPath = path.slice("/gab".length);
      if (!GAB_PATHS.has(gabPath)) {
        return sendJson(res, 404, errorBody(`No gab route for ${path}.`, "invalid_request_error", "not_found"));
      }
      let body = null;
      if (req.method !== "GET" && req.method !== "HEAD") {
        try {
          body = await GabaiProxy.readBody(req);
        } catch (cause) {
          return fail(res, cause);
        }
      }
      stats.requests++;
      return gabaiProxy.forward(req, res, gabPath, { body, headers: req.headers });
    }

    // Clever AI Hub 面：/cleverai/v1/*（与 /v1/* 和 /p/* 互不重叠）
    if (path === "/cleverai" || path.startsWith("/cleverai/")) {
      return handleCleverai(req, res, path, url, auth);
    }


    if (path === "/v1/chat/completions" && req.method === "POST") return handleChatCompletions(req, res, auth);
    if (path === "/v1/completions" && req.method === "POST") return handleLegacyCompletions(req, res, auth);
    if (path === "/v1/responses" && req.method === "POST") return handleResponses(req, res, auth);
    if (path === "/v1/messages" && req.method === "POST") return handleMessages(req, res, auth);
    if ((path === "/v1/web-search" || path === "/v1/web_search" || path === "/v1/search") && req.method === "POST") {
      return handleSearch(req, res, "/web_search");
    }
    if (path === "/v1/find-service" && req.method === "POST") return handleSearch(req, res, "/find_service");

    if ((path === "/v1/usage" || path === "/theos") && req.method === "GET") {
      try {
        const account = store.account;
        if (!account) return sendJson(res, 401, errorBody("未连接账号。", "authentication_error", "no_account"));
        return sendJson(res, 200, await lane.getAllowance(account));
      } catch (cause) {
        return fail(res, cause, "Allowance unavailable.");
      }
    }

    // sub2api-style billing view for one key.
    if ((path === "/v1/billing" || path === "/v1/sub2api/billing") && req.method === "GET") {
      const keyId = auth.keyId ?? url.searchParams.get("key_id");
      const key = keyId ? store.findKeyById(keyId) : null;
      return sendJson(res, 200, {
        object: "billing",
        key: key ? { id: key.id, label: key.label, prefix: key.prefix, limits: key.limits } : null,
        usage: {
          requests: key?.requests ?? 0,
          prompt_tokens: key?.promptTokens ?? 0,
          completion_tokens: key?.completionTokens ?? 0,
        },
        account: store.account ? { username: store.account.username, isPro: store.account.isPro } : null,
      });
    }

    if (path === "/v1/stats" && req.method === "GET") {
      return sendJson(res, 200, {
        requests: stats.requests,
        streams: stats.streams,
        by_model: Object.fromEntries(stats.byModel),
        slot: lane.slot,
        accounts: scheduler.status(),
      });
    }

    if (path === "/v1/embeddings") {
      return sendJson(res, 501, errorBody("The DeepAI Code lane exposes no embeddings endpoint.", "not_implemented"));
    }

    return sendJson(res, 404, errorBody(`No route for ${req.method} ${path}.`, "invalid_request_error", "not_found"));
  }

  const server = createServer((req, res) => {
    const started = Date.now();
    // 客户端带了就复用（链路追踪要串起来），没带就自己生成
    const incoming = String(req.headers["x-request-id"] ?? "").trim();
    const requestId = /^[A-Za-z0-9._-]{6,64}$/.test(incoming) ? incoming : randomUUID().slice(0, 16);
    req.requestId = requestId;
    res.setHeader("X-Request-Id", requestId);

    route(req, res)
      .catch((cause) => {
        log("error", `[${requestId}] ${req.method} ${req.url} failed: ${cause?.stack ?? cause}`);
        if (!res.headersSent) sendJson(res, cause?.status ?? 500, errorBody(cause?.message ?? "Gateway failure.", "server_error"));
        else res.destroy();
      })
      .finally(() => {
        const elapsed = Date.now() - started;
        // 管理面端点（轮询频繁、不代表上游质量）不进直方图
        const isAdminPath = req.url?.startsWith("/api/admin/") || req.url === "/metrics" || req.url === "/healthz" || req.url === "/readyz";
        if (!isAdminPath) {
          observe(latency.all, elapsed);
          const lineId = req.relayLine?.id;
          if (lineId) observe(latencyFor(lineId), elapsed);
        }
        // 审计日志：只记 API 面，不记管理面轮询（否则日志全是 /api/admin/lines）
        if (!isAdminPath) {
          const lineId = req.relayLine?.id ?? "";
          let keyLabel = "";
          if (req.authKeyId) {
            try {
              keyLabel = store.findKeyById(req.authKeyId)?.label ?? "";
            } catch {
              keyLabel = "";
            }
          }
          const auditEntry = {
            ts: new Date().toISOString(),
            requestId,
            keyId: req.authKeyId ?? "",
            keyLabel,
            line: lineId,
            model: req.modelName ?? "",
            method: req.method,
            path: String(req.url ?? "").split("?")[0],
            status: res.statusCode,
            ms: elapsed,
            stream: req.wasStream === true,
            promptTokens: req.usageTokens?.promptTokens ?? 0,
            completionTokens: req.usageTokens?.completionTokens ?? 0,
            costUSD: req.usageTokens?.costUSD ?? 0,
          };
          appendUsage(process.cwd(), auditEntry);
          // 顺手折进小时账本。失败不该影响请求本身。
          try {
            usageLedger.record(auditEntry);
          } catch {
            // 账本写失败只丢统计，不影响转发
          }
          // 超过阈值顺手轮转，别让单个文件无限长
          if (Math.random() < 0.01) rotateUsageLog(process.cwd(), { maxMb: Number(config.usageLogMaxMb ?? 64) });
        }

        if (config.log === "debug") {
          log("debug", `[${requestId}] ${req.method} ${req.url} ${res.statusCode} ${elapsed}ms`);
        }
      });
  });

  // 合并写有 100ms 窗口，退出前必须把它们刷掉，否则最后几个请求的计数会丢
  const handleProxiesRoutes = createProxyRoutes({
    sendJson,
    errorBody,
    fail,
    readJson,
    log,
    safeStats,
    config,
    proxyscrapePool,
    proxyscrape,
    proxyShares,
    maskProxyShare,
    shareUrlFor,
    proxyShareStatus,
    renderProxies,
    proxyExportFileName,
    probeProxies,
    applyProxies,
    DEFAULT_PROXY_FORMAT,
    PROXY_FORMATS,
    publicBase,
  });

  const handlePoeRoutes = createPoeRoutes({
    sendJson,
    errorBody,
    fail,
    readJson,
    log,
    poePool,
    poe,
    PoePool,
  });

  const handleQuickworkRoutes = createQuickworkRoutes({
    sendJson,
    errorBody,
    fail,
    readJson,
    readBody,
    readFileSync,
    log,
    safeStats,
    authorizeApi,
    quickworkPool,
    quickworkForward,
    quickworkSummary,
    maskQuickworkSession,
    QUICKWORK_LINE,
    join,
    config,
    stats,
  });

  // Croli 管理面：注册机（账号接入）+ 号池 + 配置。
  // 路由字面量（scripts/check-loop.mjs 按字符串核对）：
  //   /api/admin/croli/status      /api/admin/croli/accounts
  //   /api/admin/croli/import      /api/admin/croli/config
  // 反代前缀：/croli/v1/
  const handleCroliRoutes = createCroliRoutes({
    sendJson,
    errorBody,
    fail,
    readJson,
    log,
    repoRoot: process.cwd(),
    pool: linePools.get("croli"),
    runPython,
  });

  const handleCleverai = createCleveraiRoutes({
    sendJson,
    errorBody,
    fail,
    readJson,
    log,
    stats,
    randomBytes,
    cleveraiPool,
    cleveraiRelay,
    resolveCleveraiEngine,
    bump,
    safeStats,
    messagesToChat,
    chatToMessage,
    streamAsAnthropic,
  });

  // 路由模块：依赖全部注入，模块自己不 import 业务代码
  const handleJevaiRoutes = createJevaiRoutes({
    sendJson,
    errorBody,
    fail,
    readJson,
    readBody,
    readFileSync,
    log,
    safeStats,
    maskJevaiAccount,
    importJevaiAccount,
    explainUpstreamError,
    store,
    jevaiPool,
    jevai,
    jevaiRelay,
    config,
    stats,
  });

  const flushPools = () => {
    let flushed = 0;
    for (const pool of linePools.values()) {
      try {
        if (pool.flush()) flushed++;
      } catch (error) {
        log("warn", `pool flush failed (${pool.line?.id}): ${error.message}`);
      }
    }
    return flushed;
  };

  return {
    server,
    adminToken,
    allmodels,
    allmodelsPool,
    providers: providerRuntime,
    cleverai,
    cleveraiPool,
    cleveraiRelay,
    linePools,
    flushPools,
  };
}

/**
 * OAuth landing page. Deliberately tiny: the gateway has no UI of its own —
 * Open WebUI is the interface, and it drives account linking from its settings.
 */
export function renderCallbackPage({ ok, title, message }) {
  const color = ok ? "#22d3a6" : "#f0495a";
  return `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>${escapeHtml(title)}</title>
<style>
  body { margin:0; min-height:100vh; display:grid; place-items:center; background:#0b0d12;
         color:#e6e8ee; font:14px/1.7 system-ui,-apple-system,"Segoe UI","Noto Sans SC",sans-serif; }
  main { max-width:460px; padding:32px; text-align:center; }
  h1 { font-size:19px; margin:0 0 10px; color:${color}; }
  p { color:#8b93a7; margin:0 0 8px; }
  code { color:#7c5cff; font-size:12px; }
</style></head><body><main>
  <h1>${escapeHtml(title)}</h1>
  <p>${escapeHtml(message)}</p>
  <p><code>DeepAI Code Gateway</code></p>
</main></body></html>`;
}

/** Shown at "/" when no Open WebUI URL is configured: an operator card, not a UI. */
function renderLandingPage(config, hubLines = []) {
  const token = config.token ? "" : "（见网关启动日志，或 node src/index.mjs --show-admin-token）";
  return `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>DeepAI Code Gateway</title>
<style>
  body { margin:0; min-height:100vh; display:grid; place-items:center; background:#0b0d12;
         color:#e6e8ee; font:14px/1.8 system-ui,-apple-system,"Segoe UI","Noto Sans SC",sans-serif; }
  main { max-width:560px; padding:32px; }
  h1 { font-size:20px; margin:0 0 6px; }
  p  { color:#8b93a7; margin:0 0 14px; }
  ul { color:#c7cbdb; padding-left:18px; margin:0 0 14px; }
  code { color:#22d3a6; font-size:12.5px; }
  a { color:#7c5cff; }
  .box { background:#141821; border:1px solid #262c38; border-radius:12px; padding:16px 18px; }
</style></head><body><main>
  <h1>DeepAI Code Gateway</h1>
  <p>OpenAI 兼容反代 · 界面在 Open WebUI，本服务只提供 API。</p>
  <div class="box">
    <ul>
      <li>OpenAI 兼容：<code>${escapeHtml(config.publicBase ?? "")}/v1</code></li>
      <li>Anthropic 兼容：<code>${escapeHtml(config.publicBase ?? "")}/v1/messages</code></li>
      <li>管理接口：<code>/api/admin/*</code>（被 Open WebUI 的 DeepAI 设置页调用）</li>
      <li>健康检查：<a href="/health">/health</a></li>
      <li>管理口令：${escapeHtml(token)}</li>
    </ul>
    <p style="margin:0">把 <code>DEEPAI_WEBUI_URL</code> 指向 Open WebUI（例如
    <code>http://127.0.0.1:3000</code>），这个地址就会直接跳转到界面。</p>
  </div>
  ${hubLines.length ? renderHub(hubLines) : ""}
</main></body></html>`;
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[ch]);
}

function ensureAdminToken(config, log) {
  if (config.token) return config.token;
  const path = join(config.home, "userdata", "admin-token");
  try {
    mkdirSync(dirname(path), { recursive: true });
    if (existsSync(path)) {
      const existing = readFileSync(path, "utf8").trim();
      if (existing) return existing;
    }
    const token = randomBytes(24).toString("base64url");
    writeFileSync(path, token, { mode: 0o600 });
    return token;
  } catch (error) {
    log("warn", `could not persist admin token: ${error.message}`);
    return randomBytes(24).toString("base64url");
  }
}

/** Quick 会话的脱敏视图：token 只给预览。 */
function maskQuickworkSession(account) {
  const token = String(account.apiKey ?? "");
  return {
    id: account.id,
    label: account.name || account.email,
    email: account.email,
    outpost: account.outpost || "http://localhost:8780",
    tokenPreview: token ? `${token.slice(0, 8)}…${token.slice(-4)}` : "",
    healthy: account.healthy !== false,
    status: account.status,
    lastError: account.lastError ?? null,
    requests: account.requests ?? 0,
    createdAt: account.createdAt,
  };
}


/**
 * 把各池的 stats 归一化成面板能读的 { total, keys, active }。
 *
 * 各池历史命名不同，实测至少三种：
 *   标准线      { total, keys, active, ... }
 *   aws / apple { accounts, withKey, healthy, failed }
 *   proxyscrape { total, proxies, activeProxies }
 * poe / deepai 只有 { total, keys }，没有 active。
 *
 * 前端读 total/keys/active，对不上的字段会被静默当成 0——
 * 面板显示 "0 号 / 0 Key / 健康 0"，看起来像空池，其实可能是有数据的。
 */
/**
 * DeepAI 主线的统计：账号和 Key 都在 store 里，不在 pool 里。
 * 以前这里写死 { total: 0, keys: 0 }，面板上永远显示 "0 号 / 0 Key"，
 * 明明 `/health` 里已经有 2 个账号 4 把 Key —— 对不上。
 */
function deepaiStats(store) {
  const accounts = store?.accounts ?? [];
  const keys = (store?.listKeys?.() ?? []).filter((item) => !item.revoked);
  const healthy = accounts.filter((account) => account.disabled !== true).length;
  return {
    total: accounts.length,
    keys: keys.length,
    active: healthy,
    healthy,
    requests: 0,
    failures: 0,
  };
}

function normalizeStats(stats) {
  const src = stats && typeof stats === "object" ? stats : {};
  const pick = (...names) => {
    for (const name of names) {
      const value = src[name];
      if (typeof value === "number" && Number.isFinite(value)) return value;
    }
    return 0;
  };
  return {
    ...src,
    total: pick("total", "accounts", "proxies"),
    keys: pick("keys", "withKey", "activeProxies"),
    active: pick("active", "healthy", "activeProxies"),
  };
}

/** 统一取池子统计：不是每个池都实现 stats()（poe 就没有），不能直接点。 */
function safeStats(pool) {
  try {
    if (typeof pool?.stats === "function") return pool.stats();
    const accounts = Array.isArray(pool?.accounts) ? pool.accounts.length : 0;
    return { total: accounts, keys: 0 };
  } catch {
    return { total: 0, keys: 0 };
  }
}

/** 汇总所有线的 stats。依赖显式传入——模块级函数拿不到 createGateway 的闭包。 */
function collectHubLines(deps) {
  const { openaiLines = [], linePools, registrarPools, store, ...rest } = deps;
  const lines = openaiLines.map((line) => ({
    id: line.id,
    name: line.name,
    kind: "openai-relay",
    stats: normalizeStats(safeStats(linePools?.get?.(line.id))),
  }));
  const extra = [
    ["cleverai", "Clever AI", "openai-relay"],
    ["gabai", "Gab AI", "openai-relay"],
    ["jevai", "JEV AI", "openai-relay"],
    ["allmodels", "AllModels MCP", "openai-relay"],
    ["poe", "Poe", "openai-relay"],
    ["proxyscrape", "ProxyScrape 代理池", "gpu-pool"],
    ["amd", "AMD 开发者云", "gpu-pool"],
    ["quickwork", "AWS Quick（会话）", "session-pool"],
  ];
  for (const [id, name, kind] of extra) {
    lines.push({ id, name, kind, stats: normalizeStats(safeStats(rest[`${id}Pool`])) });
  }
  lines.push({ id: "aws", name: "AWS 账号注册机", kind: "registrar", stats: normalizeStats(safeStats(registrarPools?.get?.("aws"))) });
  lines.push({ id: "apple", name: "Apple ID / iCloud", kind: "registrar", stats: normalizeStats(safeStats(registrarPools?.get?.("apple"))) });
  lines.push({ id: "deepai", name: "DeepAI Code", kind: "openai-relay", stats: deepaiStats(store) });
  return lines;
}

/** 独立的号池总览页（/pools），不依赖 Open WebUI。 */
function renderHubPage(lines = []) {
  const registrars = lines.filter((line) => line.kind === "registrar").length;
  return `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>号池中心 · DeepAI Code</title>
<style>
  :root { color-scheme: dark }
  body { margin:0; padding:32px; background:#0b0d12; color:#e6e8ee; font:14px/1.6 ui-sans-serif, system-ui, "Segoe UI", sans-serif }
  h1 { font-size:20px; margin:0 0 4px }
  .sub { color:#8b93a7; font-size:12px; margin-bottom:24px }
  section { margin-bottom:20px; border:1px solid #1d2230; border-radius:10px; overflow:hidden }
  h2 { margin:0; padding:10px 14px; font-size:13px; background:#12161f; border-bottom:1px solid #1d2230; display:flex; justify-content:space-between }
  h2 .count { color:#6b7488; font-weight:400 }
  table { width:100%; border-collapse:collapse }
  td { padding:8px 14px; border-top:1px solid #151a24; font-size:12.5px }
  tr:first-child td { border-top:none }
  code { color:#8ab4ff }
  .n { text-align:right; color:#9aa3b8; font-variant-numeric:tabular-nums }
</style></head><body>
<h1>号池中心</h1>
<div class="sub">共 ${lines.length} 条线 · 注册机 ${registrars} 条 · 本地直连，不需要 Open WebUI</div>
${renderHub(lines)}
</body></html>`;
}

/** 把线按 kind 分组渲染成一张表（本地 / 页面用，不依赖 Open WebUI）。 */
function renderHub(lines = []) {
  const ORDER = [
    ["registrar", "注册机"],
    ["openai-relay", "反代线"],
    ["gpu-pool", "GPU / 代理池"],
    ["session-pool", "会话池"],
    ["router", "路由线"],
  ];
  const escape = (value) => String(value ?? "").replace(/[&<>"]/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[ch]);
  const rows = ORDER.map(([kind, label]) => {
    const group = lines.filter((line) => (line.kind || "openai-relay") === kind);
    if (!group.length) return "";
    const items = group
      .map((line) => {
        const total = line.stats?.total ?? line.stats?.accounts ?? 0;
        const keys = line.stats?.keys ?? line.stats?.withKey ?? 0;
        return `<tr><td><code>${escape(line.id)}</code></td><td>${escape(line.name)}</td><td class="n">${total}</td><td class="n">${keys}</td></tr>`;
      })
      .join("");
    return `<section><h2>${label} <span class="count">${group.length}</span></h2><table><tbody>${items}</tbody></table></section>`;
  }).join("");
  return `<div class="hub">${rows || '<p class="muted">还没有登记的线。</p>'}</div>`;
}
