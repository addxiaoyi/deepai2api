// jevai 线的路由：管理面 + 反代面。
//
// 从 server.mjs 抽出来的第一组，用来验证拆分模式是否成立。
//
// 约定：
//   · createJevaiRoutes(ctx) 返回 (req, res, path, params) => Promise<true | undefined>
//   · 命中返回 true，没命中返回 undefined，主链继续往下走
//   · 依赖全部从 ctx 注入，模块本身不 import 任何业务模块
//
// 这里把 sendJson / fail 影子化：原版没有返回值，判断不了「有没有命中」。
// 影子版本发完返回 true，控制流就自然了。

export function createJevaiRoutes(ctx) {
  const {
    sendJson: rawSendJson,
    errorBody,
    fail: rawFail,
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
  } = ctx;

  const sendJson = (res, status, value, headers) => {
    rawSendJson(res, status, value, headers);
    return true;
  };
  const fail = (res, cause, fallback) => {
    rawFail(res, cause, fallback);
    return true;
  };

  return async function handleJevai(req, res, path, params) {
    if (path === "/api/admin/jevai/status" && req.method === "GET") {
      return sendJson(res, 200, { ok: true, ...jevai.status(), relay: jevaiRelay.status() });
    }

    if (path === "/api/admin/jevai/register" && req.method === "POST") {
      let body = {};
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      try {
        return sendJson(res, 202, { ok: true, ...jevai.start(body) });
      } catch (cause) {
        return fail(res, cause);
      }
    }

    // 每日签到：jev 的免费额度主要靠这个积累（号越多，日额度越高）
    if (path === "/api/admin/jevai/checkin" && req.method === "POST") {
      let body = {};
      try {
        body = await readJson(req);
      } catch {
        body = {};
      }
      try {
        return sendJson(res, 202, { ok: true, ...jevai.checkin(body) });
      } catch (cause) {
        return fail(res, cause);
      }
    }

    if (path === "/api/admin/jevai/register/stop" && req.method === "POST") {
      return sendJson(res, 200, { ok: true, ...jevai.stop() });
    }

    if (path === "/api/admin/jevai/pool" && req.method === "GET") {
      const limit = Math.min(500, Math.max(1, Number(params.get("limit") ?? 200)));
      return sendJson(res, 200, {
        ok: true,
        schema: jevaiPool.toJSON().schema,
        baseUrl: jevaiPool.baseUrl,
        apiBase: jevaiPool.apiBase,
        stats: safeStats(jevaiPool),
        accounts: jevaiPool.accounts.slice(-limit).map(maskJevaiAccount),
      });
    }

    if (path === "/api/admin/jevai/pool/import" && req.method === "POST") {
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
      const { account, created, gatewayKey } = importJevaiAccount({
        pool: jevaiPool,
        store,
        record: body,
        mintKey: body.mintKey !== false,
      });
      const applied = jevai.apply();
      log("info", `jevai 入池 ${email}（号池 ${jevaiPool.size}，Key ${jevaiPool.keys().length}）`);
      return sendJson(res, created ? 201 : 200, {
        ok: true,
        created,
        account: maskJevaiAccount(account),
        gatewayKey: gatewayKey
          ? { id: gatewayKey.id, label: gatewayKey.label, prefix: gatewayKey.prefix, plaintext: gatewayKey.plaintext }
          : null,
        apply: applied,
        pool: safeStats(jevaiPool),
      });
    }

    if (path === "/api/admin/jevai/pool/export" && (req.method === "POST" || req.method === "GET")) {
      const format = ["keys", "jsonl", "csv", "pool"].includes(String(params.get("format") ?? ""))
        ? String(params.get("format"))
        : "keys";
      let result;
      try {
        result = jevai.export({ format });
      } catch (cause) {
        return fail(res, cause);
      }
      if (params.get("download") === "1") {
        const payload = readFileSync(result.file);
        const name = result.file.split(/[\\/]/).pop() ?? "jevai-keys.txt";
        res.writeHead(200, {
          "Content-Type": format === "csv" ? "text/csv; charset=utf-8" : "text/plain; charset=utf-8",
          "Content-Length": String(payload.length),
          "Content-Disposition": `attachment; filename="${name}"`,
          "Cache-Control": "no-store",
        });
        res.end(payload);
        return true;
      }
      return sendJson(res, 200, { ok: true, ...result });
    }

    if (path === "/api/admin/jevai/keys" && req.method === "GET") {
      return sendJson(res, 200, {
        ok: true,
        apiBase: jevaiPool.apiBase,
        keys: jevaiPool.accounts.map((account) => ({
          email: account.email,
          apiKeyPreview: account.apiKey ? `${account.apiKey.slice(0, 12)}…` : "",
          emailVerified: account.emailVerified,
          gatewayKey: account.gatewayKey
            ? { id: account.gatewayKey.id, label: account.gatewayKey.label, prefix: account.gatewayKey.prefix }
            : null,
        })),
      });
    }

    // 自动接入其它工具：写 data/keys/jevai.{txt,json}，并回接入信息
    if (path === "/api/admin/jevai/apply" && req.method === "POST") {
      try {
        const applied = jevai.apply();
        return sendJson(res, 200, {
          ok: true,
          ...applied,
          connect: jevaiRelay.connection(),
          pool: safeStats(jevaiPool),
        });
      } catch (cause) {
        return fail(res, cause);
      }
    }

    if (path === "/api/admin/jevai/connect" && req.method === "GET") {
      const base = String(config.publicBase ?? "").replace(/\/+$/, "");
      const usable = store.listKeys().filter((key) => !key.revoked);
      return sendJson(res, 200, {
        ok: true,
        ...jevaiRelay.connection(),
        gatewayBase: `${base}/jevai/v1`,
        upstreamBase: jevaiPool.apiBase,
        gatewayKeyPrefix: usable[0]?.prefix ?? "",
        gatewayKeys: usable.length,
      });
    }

    const jevaiDelete = /^\/api\/admin\/jevai\/pool\/([^/]+)$/.exec(path);
    if (jevaiDelete && req.method === "DELETE") {
      if (!jevaiPool.remove(jevaiDelete[1])) {
        return sendJson(res, 404, errorBody("号池里没有这个账号。", "invalid_request_error", "not_found"));
      }
      return sendJson(res, 200, { ok: true, pool: safeStats(jevaiPool) });
    }

    if (path === "/jevai" || path.startsWith("/jevai/")) {
      const upstreamPath = path.slice("/jevai".length) || "/v1/models";
      if (!upstreamPath.startsWith("/v1/")) {
        return sendJson(res, 404, errorBody(`No jevai route for ${path}.`, "invalid_request_error", "not_found"));
      }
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
        result = await jevaiRelay.forward(req, upstreamPath, {
          body,
          headers: req.headers,
          signal: (() => {
            const controller = new AbortController();
            res.on("close", () => controller.abort());
            return controller.signal;
          })(),
        });
      } catch (cause) {
        return fail(res, cause);
      }
      const { response, account } = result;
      if (!response.ok) {
        const text = await response.text().catch(() => "");
        const explained = explainUpstreamError(response.status, text);
        if (explained) {
          return sendJson(res, response.status, explained, { "X-Jevai-Account": String(account.id) });
        }
        return sendJson(res, response.status, errorBody(text.slice(0, 400) || `上游 HTTP ${response.status}`, "upstream_error"), {
          "X-Jevai-Account": String(account.id),
        });
      }
      const contentType = response.headers.get("content-type") ?? "application/json";
      if (contentType.includes("text/event-stream")) stats.streams++;
      res.writeHead(200, {
        "Content-Type": contentType,
        "Cache-Control": "no-store",
        "X-Accel-Buffering": "no",
        "X-Jevai-Account": String(account.id),
      });
      if (!response.body) {
        res.end();
        return true;
      }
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
        log("error", `jevai stream failed: ${cause?.message ?? cause}`);
        if (!res.writableEnded) res.destroy();
        return true;
      }
      if (!res.writableEnded) res.end();
      return true;
    }
    return undefined;
  };
}
