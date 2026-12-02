// Poe 管理面：/api/poe/*。
//
// Poe 没有反代面 —— 号池只用来做 poe.com 上的账号维护，所以这里全是管理接口。
// 写入入口有两个：注册 worker 的 `--push-url`，以及 WebUI 的手动添加。

export function createPoeRoutes(ctx) {
  const {
    sendJson: rawSendJson,
    errorBody,
    fail: rawFail,
    readJson,
    log,
    poePool,
    poe,
    PoePool,
  } = ctx;

  // 原版 sendJson/fail 没有返回值，判断不了「有没有命中」
  const sendJson = (res, status, value, headers) => {
    rawSendJson(res, status, value, headers);
    return true;
  };
  const fail = (res, cause, fallback) => {
    rawFail(res, cause, fallback);
    return true;
  };

  return async function handlePoe(req, res, path) {
    if (path === "/api/poe/accounts" && req.method === "GET") {
      return sendJson(res, 200, {
        ok: true,
        accounts: poePool.list(Number(new URL(req.url ?? "/", "http://127.0.0.1").searchParams.get("limit") ?? 100)),
        counts: poePool.counts(),
      });
    }

    // Write entry used by the worker's `--push-url`, and by the WebUI's manual add.
    if (path === "/api/poe/accounts" && req.method === "POST") {
      let body;
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      try {
        const { created, account } = poePool.upsert(body);
        poePool.flush();
        log("info", `poe 入池 ${account.email}（${account.status}，号池 ${poePool.accounts.length}）`);
        return sendJson(res, created ? 201 : 200, {
          ok: true,
          created,
          account: PoePool.public(account),
          counts: poePool.counts(),
        });
      } catch (cause) {
        return sendJson(res, 400, errorBody(cause.message, "invalid_request_error"));
      }
    }

    const poeAccount = /^\/api\/poe\/accounts\/([^/]+)$/.exec(path);
    if (poeAccount && req.method === "DELETE") {
      if (!poePool.remove(poeAccount[1])) return sendJson(res, 404, errorBody("账号不存在。", "invalid_request_error"));
      poePool.flush();
      return sendJson(res, 200, { ok: true, counts: poePool.counts() });
    }

    if (path === "/api/poe/accounts/status" && req.method === "POST") {
      let body;
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      if (!poePool.mark(body.email, body.status)) {
        return sendJson(res, 404, errorBody("账号不存在或状态非法。", "invalid_request_error"));
      }
      poePool.flush();
      return sendJson(res, 200, { ok: true, counts: poePool.counts() });
    }

    if (path === "/api/poe/health" && req.method === "GET") {
      return sendJson(res, 200, { ok: true, counts: poePool.counts(), total: poePool.accounts.length });
    }

    if (path === "/api/poe/register" && req.method === "GET") {
      return sendJson(res, 200, { ok: true, ...poe.status() });
    }

    if (path === "/api/poe/register" && req.method === "POST") {
      let body = {};
      try {
        body = await readJson(req);
      } catch (cause) {
        return fail(res, cause);
      }
      try {
        return sendJson(res, 202, { ok: true, ...poe.start(body) });
      } catch (cause) {
        return sendJson(res, cause.status ?? 400, errorBody(cause.message, "invalid_request_error", "register_error"));
      }
    }

    if (path === "/api/poe/register/stop" && req.method === "POST") {
      return sendJson(res, 200, { ok: true, ...poe.stop() });
    }

    if (path === "/api/poe/register/log" && req.method === "GET") {
      const params = new URL(req.url ?? "/", "http://127.0.0.1").searchParams;
      const level = ["debug", "info", "warn", "error"].includes(params.get("level"))
        ? params.get("level")
        : "";
      if (params.get("download") === "1") {
        const body = Buffer.from(poe.logText({ level }), "utf8");
        res.writeHead(200, {
          "Content-Type": "text/plain; charset=utf-8",
          "Content-Length": String(body.length),
          "Content-Disposition": `attachment; filename="poe-register-${level || "all"}.log"`,
          "Cache-Control": "no-store",
        });
        res.end(body);
        return true;
      }
      return sendJson(res, 200, {
        ok: true,
        level: level || "all",
        lines: poe.logSlice({ level, limit: Number(params.get("limit") ?? 120) }),
      });
    }
    return undefined;
  };
}
