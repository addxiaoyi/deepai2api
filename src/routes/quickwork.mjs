// quickwork 线：管理面 + 反代面。
//
// 和 routes/jevai.mjs 同一个模式：createQuickworkRoutes(ctx) 返回
// (req, res, path, params) => Promise<true | undefined>，命中返回 true。
//
// quickwork 没有账号体系，靠导入的 instance token 转发；所以反代面要自己做
// 一次 authorizeApi 鉴权（其它线的鉴权在 route 入口统一做了）。

export function createQuickworkRoutes(ctx) {
  const {
    sendJson: rawSendJson,
    errorBody,
    fail: rawFail,
    readJson,
    readBody,
    readFileSync,
    log,
    safeStats,
    authorizeApi,
    quickworkPool,
    quickworkSummary,
    maskQuickworkSession,
    QUICKWORK_LINE,
    join,
    quickworkForward,
    config,
    stats,
  } = ctx;

  // 原版 sendJson/fail 没有返回值，判断不了「有没有命中」；影子化后返回 true
  const sendJson = (res, status, value, headers) => {
    rawSendJson(res, status, value, headers);
    return true;
  };
  const fail = (res, cause, fallback) => {
    rawFail(res, cause, fallback);
    return true;
  };

  return async function handleQuickwork(req, res, path) {
    // 两个调用点（handleAdmin / route）都能只传 (req, res, path)，
    // url 和 params 在这里自己算，省得两个作用域各传一套。
    const url = new URL(req.url ?? "/", `http://${req.headers.host ?? "127.0.0.1"}`);
    const params = url.searchParams;

    if (path === "/api/admin/quickwork/status" && req.method === "GET") {
      return sendJson(res, 200, {
        ok: true,
        line: QUICKWORK_LINE.id,
        kind: QUICKWORK_LINE.kind,
        signupAvailable: false,
        outpostDefault: QUICKWORK_LINE.apiBase,
        pool: safeStats(quickworkPool),
        sessions: quickworkSummary(quickworkPool),
        note: "quick.aws.com 是 ServiceNow SSO 入口，没有注册出口；只能复用已登录会话",
      });
    }

    if (path === "/api/admin/quickwork/pool" && req.method === "GET") {
      const limit = Math.min(500, Math.max(1, Number(params.get("limit") ?? 200)));
      return sendJson(res, 200, {
        ok: true,
        schema: QUICKWORK_LINE.schema,
        stats: safeStats(quickworkPool),
        sessions: quickworkSummary(quickworkPool),
        accounts: quickworkPool.accounts.slice(-limit).map(maskQuickworkSession),
      });
    }

    if (path === "/api/admin/quickwork/pool/import" && req.method === "POST") {
      let body;
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      const token = String(body.apiKey ?? body.token ?? "").trim();
      const outpost = String(body.outpost ?? QUICKWORK_LINE.apiBase).trim() || QUICKWORK_LINE.apiBase;
      if (!token) {
        return sendJson(res, 400, errorBody("需要 token（Quick 的 instance token）。", "invalid_request_error", "bad_request"));
      }
      const { account, created } = quickworkPool.add({
        email: String(body.email ?? body.label ?? "quick-session").trim(),
        name: String(body.label ?? body.email ?? "quick-session").trim(),
        apiKey: token,
        outpost,
        engine: "session-import",
      });
      return sendJson(res, created ? 201 : 200, {
        ok: true,
        created,
        session: maskQuickworkSession(account),
        pool: safeStats(quickworkPool),
      });
    }

    if (path === "/api/admin/quickwork/pool/export" && (req.method === "POST" || req.method === "GET")) {
      const format = String(params.get("format") ?? "tokens");
      const stamp = new Date().toISOString().replace(/[:.]/g, "-");
      const file = join(config.dataDir, "exports", `quickwork-${stamp}.${format === "json" ? "jsonl" : "txt"}`);
      const result = quickworkPool.exportTo(file, { format: format === "json" ? "jsonl" : "keys" });
      return sendJson(res, 200, { ok: true, ...result, format });
    }

    if (path === "/api/admin/quickwork/test" && req.method === "POST") {
      let body = {};
      try {
        body = await readJson(req);
      } catch {
        body = {};
      }
      const label = String(body.label ?? "").trim();
      const targets = label ? quickworkPool.accounts.filter((a) => a.name === label || a.email === label) : quickworkPool.accounts;
      if (!targets.length) {
        return sendJson(res, 400, errorBody("池里没有匹配的会话。", "invalid_request_error", "no_session"));
      }
      const results = [];
      for (const account of targets) {
        const info = await quickworkProbe(account);
        quickworkPool.recordResult(account.id, { ok: info.ok, error: info.ok ? null : "outpost/token 不可用" });
        results.push({ label: account.name, ...info });
      }
      return sendJson(res, 200, { ok: results.some((r) => r.ok), results, pool: safeStats(quickworkPool) });
    }

    if (path.startsWith("/quickwork/v1/")) {
      const gate = authorizeApi(req, url);
      if (!gate.ok) {
        return sendJson(
          res,
          401,
          errorBody("缺少 API Key。用管理台创建的 sk-dcg-… 作为 Bearer Token。", "invalid_request_error", "invalid_api_key"),
        );
      }
      const account = quickworkPool.pick();
      if (!account) {
        return sendJson(res, 503, errorBody("没有可用的 Quick 会话：先导入 instance token。", "upstream_error", "no_session"));
      }
      let body = null;
      if (req.method !== "GET" && req.method !== "HEAD") {
        try {
          body = Buffer.from(await readBody(req));
        } catch (cause) {
          return fail(res, cause);
        }
      }
      let response;
      try {
        response = await quickworkForward({
          account,
          req,
          path: `/${path.slice("/quickwork/v1/".length)}`,
          body,
          headers: req.headers,
        });
      } catch (cause) {
        quickworkPool.recordResult(account.id, { ok: false, error: `transport: ${cause.message}` });
        return fail(res, cause);
      }
      const blamed = [401, 403].includes(response.status) || response.status >= 500;
      quickworkPool.recordResult(account.id, { ok: !blamed });
      const text = await response.text().catch(() => "");
      res.writeHead(response.status, {
        "Content-Type": response.headers.get("content-type") ?? "application/json",
        "Cache-Control": "no-store",
        "X-Quick-Session": String(account.id),
      });
      return res.end(text);
    }
    return undefined;
  };
}
