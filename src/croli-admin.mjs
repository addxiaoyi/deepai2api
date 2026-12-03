// Croli 管理面：`/api/admin/croli/*`。
//
// 为什么单独一个模块：
//   · Croli 是「账号接入」线，管理动作除了号池读写，还要维护一份面板配置
//     （data/croli.json），和别的线的纯号池接口不同；
//   · 路由依赖全部由 ctx 注入，模块本身不 import 业务代码 —— 这样 server
//     在启动时怎么组装号池、用哪个 dataDir，都不需要改这里；
//   · 入池动作必须复用 tools/croli/import_cli.py：relay 选 Key、设备私钥校验、
//     核心模型判断都在 Python 侧，Node 再实现一遍只会产生两套行为。
//
// 约定：createCroliRoutes(ctx) 返回 (req, res, path) => Promise<true | undefined>，
// 命中返回 true，未命中返回 undefined，主链继续往下走。

import {
  existsSync,
  mkdirSync,
  readFileSync,
  renameSync,
  unlinkSync,
  writeFileSync,
} from "node:fs";
import { dirname, join, resolve } from "node:path";

const LINE_ID = "croli";
const DEFAULT_MODEL = "DeepSeek-V4.1-Flash";
const DEFAULT_LIMIT = 50;
const MAX_LIMIT = 500;

/** 数字字段统一转整数：池文件是别的进程写的，脏数据不能让面板整页 500。 */
const toCount = (value) => {
  const number = Number(value);
  return Number.isFinite(number) ? Math.max(0, Math.trunc(number)) : 0;
};

/**
 * 生成 Key 掩码。
 *
 * 只允许前 8 + 后 4，且任何情况下都不能把完整 Key 还给前端：
 * `csk_` Key 通常远超 12 位；短于 12 位时只给前 8 位，避免「掩了个寂寞」。
 */
function previewKey(value) {
  const text = String(value ?? "").trim();
  if (!text) return "";
  if (text.length <= 8) return "…";
  if (text.length <= 12) return `${text.slice(0, 8)}…`;
  return `${text.slice(0, 8)}…${text.slice(-4)}`;
}

/** 没有显式 state 的池（通用 LinePool）按健康字段推导一个，别让面板显示空。 */
function stateOf(account) {
  if (account.state) return String(account.state);
  if (account.status === "retired") return "retired";
  if (account.healthy === false) return "quarantined";
  return "healthy";
}

/** 账号对外视图：字段白名单，绝不 spread 原对象（原对象带完整 apiKey/私钥）。 */
function maskCroliAccount(account = {}) {
  return {
    id: String(account.id ?? ""),
    label: String(account.label ?? "").trim() || String(account.name ?? account.email ?? "").trim(),
    uid: String(account.uid ?? account.userId ?? ""),
    status: String(account.status ?? "active"),
    healthy: account.healthy !== false,
    state: stateOf(account),
    strikes: toCount(account.strikes ?? account.failures),
    requests: toCount(account.requests),
    lastUsedAt: account.lastUsedAt ?? null,
    lastError: account.lastError ?? null,
    keyPreview: previewKey(account.apiKey ?? account.key ?? account.csk),
  };
}

/** 模型可能是字符串数组，也可能是 {id,name,context,output} 对象数组。 */
function modelIdOf(model) {
  if (typeof model === "string") return model.trim();
  return String(model?.id ?? "").trim();
}

/** 依次尝试几个模型来源；任何 getter 抛错都只是换下一个来源。 */
function firstModelList(...sources) {
  for (const source of sources) {
    try {
      const value = typeof source === "function" ? source() : source;
      if (Array.isArray(value) && value.length) return [...value];
    } catch {
      // 模型列表只是展示信息，读不到就继续找下一个来源。
    }
  }
  return [];
}

/** 从 runPython 的返回值里抽 stdout/stderr/exit code；兼容直接返回已解析对象。 */
function normalizeRunResult(result) {
  // 测试或其它调用方可能直接给一个已解析的 CLI JSON，不包 stdout。
  if (
    result &&
    typeof result === "object" &&
    !Buffer.isBuffer(result) &&
    !("stdout" in result) &&
    !("output" in result) &&
    !("code" in result) &&
    !("exitCode" in result)
  ) {
    return { code: 0, stdout: "", stderr: "", payload: result };
  }

  let stdout = "";
  let stderr = "";
  let code = 0;

  if (typeof result === "string") {
    stdout = result;
  } else if (Buffer.isBuffer(result)) {
    stdout = result.toString("utf8");
  } else if (result && typeof result === "object") {
    stdout = String(result.stdout ?? result.output ?? "");
    stderr = String(
      result.stderr || (typeof result.error === "string" ? result.error : result.error?.message) || "",
    );
    const numeric = Number(result.code ?? result.exitCode ?? result.status);
    if (Number.isFinite(numeric)) code = numeric;
    if (result.ok === false && code === 0) code = 1;
    // spawnSync 在进程根本没起来时给 error + status:-1：不能当成功处理。
    if (result.error && !stdout && code === 0) code = 1;
  }

  return { code, stdout, stderr, payload: parseCliJson(stdout) };
}

/** CLI 约定 stdout 只有一行 JSON；日志走 stderr，所以只解析 stdout。 */
function parseCliJson(text) {
  const trimmed = String(text ?? "").trim();
  if (!trimmed) return null;

  // 从后往前找第一行可解析的 JSON：避免前面混进无关输出时整体解析失败。
  const lines = trimmed.split(/\r?\n/).filter((line) => line.trim());
  for (let index = lines.length - 1; index >= 0; index -= 1) {
    try {
      const value = JSON.parse(lines[index]);
      if (value && typeof value === "object") return value;
    } catch {
      // 不是 JSON 的日志行，继续往前找。
    }
  }

  try {
    return JSON.parse(trimmed);
  } catch {
    return null;
  }
}

/** 删除 CLI 返回里可能存在的完整密钥，只留下掩码。 */
function sanitizeImportPayload(payload) {
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) return {};
  const copy = { ...payload };
  delete copy.apiKey;
  delete copy.privateKey;
  delete copy.privateKeyPkcs8B64;

  if (copy.account && typeof copy.account === "object" && !Array.isArray(copy.account)) {
    const account = copy.account;
    const rawKey = account.apiKey ?? account.key ?? account.csk ?? "";
    const clean = { ...account };
    delete clean.apiKey;
    delete clean.key;
    delete clean.csk;
    delete clean.privateKey;
    delete clean.privateKeyPkcs8B64;
    clean.keyPreview = previewKey(rawKey);
    copy.account = clean;
  }
  return copy;
}

export function createCroliRoutes(ctx = {}) {
  const {
    sendJson: rawSendJson,
    errorBody,
    readJson,
    log = () => {},
    repoRoot: rawRepoRoot,
    pool,
    runPython,
  } = ctx;

  // 原版 sendJson 没有返回值；影子化后返回 true，控制流才能「发完即命中」。
  const sendJson = (res, status, value, headers) => {
    rawSendJson(res, status, value, headers);
    return true;
  };

  const repoRoot = resolve(String(rawRepoRoot ?? process.cwd()));

  /** 号池文件路径：以运行中的池实例为准，配置里的 poolPath 只作展示/预置。 */
  function activePoolPath() {
    const candidate = pool?.path ?? pool?.poolPath ?? pool?.file ?? ctx.poolPath ?? "";
    return candidate ? resolve(repoRoot, String(candidate)) : resolve(repoRoot, "data", "croli-pool.json");
  }

  // 配置跟号池放同一个 data 目录：生产默认就是 <repoRoot>/data，
  // 测试/多实例把 config.dataDir 指到临时目录时也不会串到别的池。
  const configPath = join(dirname(activePoolPath()), "croli.json");

  /** 账号数组兼容属性与方法两种写法（Node 池通常是 getter，Python 是 accounts()）。 */
  function listAccounts() {
    try {
      const value = typeof pool?.accounts === "function" ? pool.accounts() : pool?.accounts;
      return Array.isArray(value) ? value : [];
    } catch (cause) {
      log("warn", `croli: 读取号池失败（${cause?.message ?? cause}）`);
      return [];
    }
  }

  /** stats() 抛错不应把状态接口打挂；返回空对象让面板显示 0。 */
  function poolStats() {
    try {
      const value = typeof pool?.stats === "function" ? pool.stats() : null;
      return value && typeof value === "object" ? value : {};
    } catch (cause) {
      log("warn", `croli: stats 失败（${cause?.message ?? cause}）`);
      return {};
    }
  }

  function poolModels() {
    return firstModelList(
      pool?.models,
      pool?.line?.models,
      ctx?.models,
      ctx?.croliModels,
      ctx?.CROLI_MODELS,
      ctx?.line?.models,
    );
  }

  /**
   * 让内存号池看到磁盘上的变化。
   *
   * 正常路径是池自己的 reload()；通用 LinePool 没有这个方法，但它有 add()，
   * 所以兜底只把「内存里还没有的账号」补进来（导入后也可以只补新账号）。
   * 不覆盖已有账号：避免把进程内已经累计的 requests/strikes 清零。
   */
  async function reloadPool(explicitId = "") {
    if (typeof pool?.reload === "function") {
      try {
        await pool.reload();
      } catch (cause) {
        log("warn", `croli: 重载号池失败（${cause?.message ?? cause}）`);
      }
      return;
    }
    if (typeof pool?.add !== "function") return;

    try {
      const poolFile = activePoolPath();
      if (!existsSync(poolFile)) return;
      const parsed = JSON.parse(readFileSync(poolFile, "utf8"));
      const rows = Array.isArray(parsed?.accounts) ? parsed.accounts : [];
      const live = Array.isArray(pool?.accounts) ? pool.accounts : null;
      const sameAccount = (left, right) => {
        const leftId = String(left?.id ?? "");
        const rightId = String(right?.id ?? "");
        if (leftId && rightId && leftId === rightId) return true;
        const leftKey = String(left?.apiKey ?? "");
        const rightKey = String(right?.apiKey ?? "");
        if (leftKey && rightKey && leftKey === rightKey) return true;
        const leftEmail = String(left?.email ?? "").toLowerCase();
        const rightEmail = String(right?.email ?? "").toLowerCase();
        return Boolean(leftEmail && rightEmail && leftEmail === rightEmail);
      };
      /** 补全通用 LinePool 读盘时丢掉的字段，但保留进程内已累计的运行态。 */
      const mergeRow = (current, row) => {
        const keep = {};
        for (const key of [
          "status",
          "healthy",
          "state",
          "strikes",
          "requests",
          "failures",
          "cooldownUntil",
          "lastUsedAt",
          "lastError",
        ]) {
          if (current[key] !== undefined) keep[key] = current[key];
        }
        Object.assign(current, row, keep);
      };

      for (const row of rows) {
        if (!row || typeof row !== "object" || Array.isArray(row)) continue;
        const id = String(row.id ?? "");
        if (explicitId && id !== explicitId) continue;

        // 有可写的 accounts 数组时直接合并原对象：保留 uid/state/privateKey 等
        // 通用 normalize 不认识的字段；只有方法型账号接口才退回 add()。
        if (live) {
          const current = live.find((item) => sameAccount(item, row));
          if (current) mergeRow(current, row);
          else live.push(row);
        } else if (typeof pool?.add === "function") {
          pool.add(row);
        }
      }
    } catch (cause) {
      log("warn", `croli: 从磁盘补号失败（${cause?.message ?? cause}）`);
    }
  }

  async function savePool() {
    if (typeof pool?.save !== "function") return;
    await pool.save();
  }

  /** 按 id 找，找不到再按 label 找：面板显示 label，脚本里常传 id。 */
  function findAccount(id) {
    const rows = listAccounts();
    return (
      rows.find((row) => String(row?.id ?? "") === id) ??
      rows.find((row) => String(row?.label ?? "") === id) ??
      null
    );
  }

  /** 改 status 优先走池自己的写入方法；没有方法时直接改内存对象再 save。 */
  function setAccountStatus(id, status) {
    const account = findAccount(id);
    if (!account) return null;

    if (typeof pool?.setStatus === "function") {
      const updated = pool.setStatus(account.id ?? id, status);
      if (updated && typeof updated === "object") return updated;
    }
    if (typeof pool?.update === "function") {
      const updated = pool.update(account.id ?? id, { status });
      if (updated && typeof updated === "object") return updated;
    }

    account.status = status;
    return account;
  }

  /** 读取 data/croli.json；不存在、损坏、类型不对都回落到默认值。 */
  function readConfig() {
    const models = poolModels();
    const fallback = {
      poolPath: activePoolPath(),
      defaultModel:
        String(pool?.defaultModel ?? "").trim() || modelIdOf(models[0]) || DEFAULT_MODEL,
      autoImport: pool?.autoImport === true,
    };

    if (!existsSync(configPath)) return fallback;

    try {
      const parsed = JSON.parse(readFileSync(configPath, "utf8"));
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return fallback;
      return {
        poolPath:
          typeof parsed.poolPath === "string" && parsed.poolPath.trim()
            ? parsed.poolPath.trim()
            : fallback.poolPath,
        defaultModel:
          typeof parsed.defaultModel === "string" && parsed.defaultModel.trim()
            ? parsed.defaultModel.trim()
            : fallback.defaultModel,
        autoImport: parsed.autoImport === true,
      };
    } catch (cause) {
      log("warn", `croli: 配置读不出来（${cause?.message ?? cause}），按默认值处理`);
      return fallback;
    }
  }

  /** 原子写配置：先写同目录临时文件再 rename，避免半个 JSON 把面板卡死。 */
  function writeConfig(config) {
    mkdirSync(dirname(configPath), { recursive: true });
    const temp = `${configPath}.${process.pid}.${Date.now()}.tmp`;
    try {
      writeFileSync(temp, `${JSON.stringify(config, null, 2)}\n`, { mode: 0o600 });
      renameSync(temp, configPath);
    } catch (cause) {
      try {
        if (existsSync(temp)) unlinkSync(temp);
      } catch {
        // 临时文件清不掉不影响主错误。
      }
      throw cause;
    }
  }

  /** 请求体不是合法 JSON 时统一回 400，别把它当成服务端故障。 */
  async function readBodyOrNull(req, res) {
    try {
      return await readJson(req);
    } catch (cause) {
      const status = Number(cause?.status) >= 400 && Number(cause?.status) < 500 ? Number(cause.status) : 400;
      sendJson(
        res,
        status,
        errorBody(cause?.message ?? "请求体不是合法 JSON。", "invalid_request_error", "bad_request"),
      );
      return null;
    }
  }

  return async function handleCroli(req, res, path) {
    // route(req, res) 没有 params；统一在这里自己解析，两个调用点都省心。
    const url = new URL(req.url ?? "/", "http://127.0.0.1");
    const params = url.searchParams;
    const pathname = String(path ?? url.pathname).replace(/\/+$/, "") || "/";
    const method = req.method ?? "GET";

    /* ------------------------------------------------ 通用四件套（侧边栏用） */
    // 侧边栏对每条线都打 status/pool/keys/connect 四个接口，少一个就红一片。
    // croli 没有「按线发 key」的概念（key 就是 csk_），所以 keys 返回账号的掩码视图。
    if (pathname === "/api/admin/croli/pool" && method === "GET") {
      await reloadPool();
      const limit = Math.min(500, Math.max(1, Number(params.get("limit") ?? 200)));
      const accounts = listAccounts().slice(-limit).map((row) => ({
        id: row.id,
        label: row.label,
        uid: row.uid,
        status: row.status ?? "active",
        healthy: row.healthy !== false,
        state: row.state ?? "healthy",
        strikes: row.strikes ?? 0,
        requests: row.requests ?? 0,
        lastUsedAt: row.lastUsedAt ?? null,
        lastError: row.lastError ?? null,
        keyPreview: previewKey(row.apiKey ?? ""),
      }));
      return sendJson(res, 200, { ok: true, schema: "dcg.pool/croli@1", stats: poolStats(), accounts });
    }

    if (pathname === "/api/admin/croli/keys" && method === "GET") {
      await reloadPool();
      const keys = listAccounts()
        .filter((row) => row.apiKey)
        .map((row) => ({
          id: row.id,
          label: row.label,
          preview: previewKey(row.apiKey),
          status: row.status ?? "active",
          createdAt: row.createdAt ?? null,
        }));
      return sendJson(res, 200, { ok: true, keys });
    }

    if (pathname === "/api/admin/croli/connect" && method === "GET") {
      const models = poolModels();
      const model = models[0]?.id ?? models[0] ?? "DeepSeek-V4.1-Flash";
      return sendJson(res, 200, {
        ok: true,
        base: "http://127.0.0.1:8787/croli/v1",
        relayPrefix: "/croli/v1/",
        models: models.map((row) => row?.id ?? row),
        example: {
          method: "POST",
          url: "http://127.0.0.1:8787/croli/v1/chat/completions",
          headers: { Authorization: "Bearer sk-dcg-...", "Content-Type": "application/json" },
          body: { model, messages: [{ role: "user", content: "hi" }], stream: false },
        },
      });
    }

    /* ---------------------------------------------------------------- 状态 */
    if (pathname === "/api/admin/croli/status" && method === "GET") {
      await reloadPool();
      const stats = poolStats();
      const accounts = listAccounts();
      const configured =
        typeof pool?.configured === "boolean"
          ? pool.configured
          : Number(stats.total ?? accounts.length) > 0;

      return sendJson(res, 200, {
        ok: true,
        line: LINE_ID,
        configured,
        stats,
        models: poolModels(),
        poolPath: activePoolPath(),
      });
    }

    /* ---------------------------------------------------------------- 号池 */
    if (pathname === "/api/admin/croli/accounts" && method === "GET") {
      await reloadPool();
      const requested = Number(params.get("limit") ?? DEFAULT_LIMIT);
      const limit = Number.isFinite(requested)
        ? Math.min(MAX_LIMIT, Math.max(1, Math.trunc(requested)))
        : DEFAULT_LIMIT;
      const rows = listAccounts();

      return sendJson(res, 200, {
        ok: true,
        accounts: rows.slice(-limit).map(maskCroliAccount),
      });
    }

    const accountAction = /^\/api\/admin\/croli\/accounts\/([^/]+)\/(disable|enable)$/.exec(pathname);
    if (accountAction && method === "POST") {
      // 先补一次磁盘字段：通用 LinePool 启动读盘时可能没有把 id 带进内存。
      await reloadPool();
      let accountId = accountAction[1];
      try {
        accountId = decodeURIComponent(accountId);
      } catch {
        // 保留原值：id 里本来就有 % 的情况交给 findAccount 精确匹配。
      }
      const status = accountAction[2] === "disable" ? "disabled" : "active";
      const account = setAccountStatus(accountId, status);
      if (!account) {
        return sendJson(res, 404, errorBody("号池里没有这个账号。", "invalid_request_error", "not_found"));
      }

      try {
        await savePool();
      } catch (cause) {
        log("warn", `croli: 保存号池失败（${cause?.message ?? cause}）`);
        return sendJson(res, 500, errorBody("号池保存失败。", "server_error", "pool_save_failed"));
      }

      log("info", `croli 管理：${status === "disabled" ? "停用" : "启用"}账号 ${account.id ?? accountId}`);
      return sendJson(res, 200, {
        ok: true,
        account: maskCroliAccount(account),
        stats: poolStats(),
      });
    }

    /* ---------------------------------------------------------------- 导入 */
    if (pathname === "/api/admin/croli/import" && method === "POST") {
      const body = await readBodyOrNull(req, res);
      if (body === null) return true;

      if (typeof runPython !== "function") {
        return sendJson(
          res,
          503,
          errorBody(
            "导入工具不可用：ctx.runPython 未注入，无法调用 tools/croli/import_cli.py。",
            "server_error",
            "import_unavailable",
          ),
        );
      }

      const authFile = String(body?.authFile ?? "").trim();
      const label = String(body?.label ?? "").trim();
      const args = ["add", "--pool", activePoolPath()];
      if (authFile) args.push("--auth-file", authFile);
      if (label) args.push("--label", label);

      let result;
      try {
        result = await runPython("tools/croli/import_cli.py", args, { cwd: repoRoot });
      } catch (cause) {
        log("warn", `croli: 导入进程启动失败（${cause?.message ?? cause}）`);
        return sendJson(
          res,
          502,
          errorBody(cause?.message ?? "导入进程启动失败。", "upstream_error", "import_failed"),
        );
      }

      const normalized = normalizeRunResult(result);
      const payload = normalized.payload ?? {};
      if (normalized.code !== 0 || payload.ok === false) {
        // CLI 用 exit 2 表示「账号/登录态类错误」，其它退出码按工具故障处理。
        const status = normalized.code === 2 ? 400 : 502;
        const message =
          payload.error ||
          normalized.stderr.trim() ||
          `导入失败（退出码 ${normalized.code}）。`;
        return sendJson(
          res,
          status,
          errorBody(message, status === 400 ? "invalid_request_error" : "upstream_error", payload.code ?? "import_failed"),
        );
      }

      // Python 直接改池文件，内存里的快照要重新读一次，面板才能立刻看到新号。
      await reloadPool(String(payload.account?.id ?? ""));
      log("info", `croli 管理：导入完成（池内 ${listAccounts().length} 个账号）`);
      return sendJson(res, 200, {
        ok: true,
        ...sanitizeImportPayload(payload),
        stats: poolStats(),
      });
    }

    /* ---------------------------------------------------------------- 配置 */
    if (pathname === "/api/admin/croli/config" && method === "GET") {
      return sendJson(res, 200, { ok: true, ...readConfig() });
    }

    if (pathname === "/api/admin/croli/config" && method === "POST") {
      const body = await readBodyOrNull(req, res);
      if (body === null) return true;

      const current = readConfig();
      const next = { ...current };

      if (body.poolPath !== undefined) {
        const value = typeof body.poolPath === "string" ? body.poolPath.trim() : "";
        if (!value) {
          return sendJson(res, 400, errorBody("poolPath 不能为空。", "invalid_request_error", "bad_request"));
        }
        next.poolPath = value;
      }

      if (body.defaultModel !== undefined) {
        const value = typeof body.defaultModel === "string" ? body.defaultModel.trim() : "";
        if (!value) {
          return sendJson(res, 400, errorBody("defaultModel 不能为空。", "invalid_request_error", "bad_request"));
        }
        next.defaultModel = value;
      }

      if (body.autoImport !== undefined) {
        if (typeof body.autoImport !== "boolean") {
          return sendJson(res, 400, errorBody("autoImport 必须是布尔值。", "invalid_request_error", "bad_request"));
        }
        next.autoImport = body.autoImport;
      }

      try {
        writeConfig(next);
      } catch (cause) {
        log("warn", `croli: 配置写入失败（${cause?.message ?? cause}）`);
        return sendJson(res, 500, errorBody("配置写入失败。", "server_error", "config_write_failed"));
      }

      log("info", `croli 管理：配置已更新（poolPath=${next.poolPath}）`);
      return sendJson(res, 200, { ok: true, ...next });
    }

    return undefined;
  };
}
