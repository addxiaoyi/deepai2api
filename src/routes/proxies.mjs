// 代理管理面：/api/admin/proxies/*。
//
// 六条线的出口 IP 全靠这里：导入代理 → 探测存活 → 分发给各条线 →
// 生成订阅链接给别的设备用。
//
// 订阅（share）单独一套：mint 时用固定格式快照导出结果，之后
// 面板只拿得到打码令牌，撤销/删除靠 name 或 token。

import { scoreBatch, scoreIp } from "../ip-score.mjs";
import { exportProxyList, pickForRegistrar } from "../proxy-bridge.mjs";
import { ingestProxyReport } from "../proxy-report.mjs";

export function createProxyRoutes(ctx) {
  const {
    sendJson: rawSendJson,
    errorBody,
    fail: rawFail,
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
  } = ctx;

  const sendJson = (res, status, value, headers) => {
    rawSendJson(res, status, value, headers);
    return true;
  };
  const fail = (res, cause, fallback) => {
    rawFail(res, cause, fallback);
    return true;
  };

  return async function handleProxies(req, res, path) {
    // params 只在 handleAdmin 里有，createGateway 作用域没有 —— 自己算
    const params = new URL(req.url ?? "/", `http://${req.headers.host ?? "127.0.0.1"}`).searchParams;

    if (path === "/api/admin/proxies" && req.method === "GET") {
      return sendJson(res, 200, {
        ok: true,
        pool: safeStats(proxyscrapePool),
        share: proxyShareStatus(config.dataDir),
      });
    }

    if (path === "/api/admin/proxies/apply" && req.method === "POST") {
      let body = {};
      try {
        body = await readJson(req);
      } catch {
        body = {};
      }
      const lines = Array.isArray(body.lines) && body.lines.length ? body.lines.map(String) : undefined;
      const share = applyProxies({
        pool: proxyscrapePool,
        dataDir: config.dataDir,
        ...(lines ? { lines } : {}),
        limitPerLine: Number(body.limitPerLine ?? 0) || 0,
      });
      log("info", `proxies: 已分发 ${share.total} 条代理到 ${share.lines.length} 条线`);
      return sendJson(res, 200, { ok: true, ...share });
    }

    /* ------------------------------------------- 代理导出 / 订阅（给别的设备） */

    if (path === "/api/admin/proxies/formats" && req.method === "GET") {
      return sendJson(res, 200, {
        ok: true,
        defaultFormat: DEFAULT_PROXY_FORMAT,
        formats: Object.entries(PROXY_FORMATS).map(([id, meta]) => ({ id, ...meta })),
      });
    }

    if ((path === "/api/admin/proxies/export" || path === "/api/admin/proxies/download") && (req.method === "GET" || req.method === "POST")) {
      const format = PROXY_FORMATS[String(params.get("format") ?? "")]
        ? String(params.get("format"))
        : DEFAULT_PROXY_FORMAT;
      const aliveOnly = ["1", "true", "yes"].includes(String(params.get("alive") ?? "").toLowerCase());
      const limit = Math.max(0, Number(params.get("limit") ?? 0) || 0);
      let rows = proxyscrapePool.usable().map((proxy) => ({
        scheme: proxy.scheme,
        host: proxy.host,
        port: proxy.port,
        username: proxy.username,
        password: proxy.password,
        status: proxy.status,
        cooldownUntil: proxy.cooldownUntil ?? 0,
      }));
      if (aliveOnly) {
        const { alive } = await probeProxies(rows, { timeoutMs: 4000, concurrency: 8 });
        rows = alive.map((item) => item.proxy);
      }
      if (limit > 0) rows = rows.slice(0, limit);
      const body = renderProxies(rows, format, { name: String(params.get("name") ?? "proxyscrape") });
      const name = proxyExportFileName(format);
      if (params.get("download") === "1") {
        const payload = Buffer.from(body, "utf8");
        res.writeHead(200, {
          "Content-Type": PROXY_FORMATS[format].contentType,
          "Content-Length": String(payload.length),
          "Content-Disposition": `attachment; filename="${name}"`,
          "Cache-Control": "no-store",
        });
        return res.end(payload);
      }
      return sendJson(res, 200, {
        ok: true,
        format,
        rows: rows.length,
        aliveOnly,
        body,
        formats: Object.keys(PROXY_FORMATS),
      });
    }

    if (path === "/api/admin/proxies/check" && req.method === "POST") {
      let body = {};
      try {
        body = await readJson(req);
      } catch {
        body = {};
      }
      const timeoutMs = Math.min(15000, Math.max(500, Number(body.timeoutMs ?? 4000) || 4000));
      const concurrency = Math.min(32, Math.max(1, Number(body.concurrency ?? 8) || 8));
      const rows = proxyscrapePool.usable().map((proxy) => ({
        endpoint: proxy.endpoint,
        scheme: proxy.scheme,
        host: proxy.host,
        port: proxy.port,
        username: proxy.username,
        password: proxy.password,
      }));
      const { alive, dead } = await probeProxies(rows, { timeoutMs, concurrency });
      for (const item of alive) proxyscrapePool.recordProxy(item.proxy.endpoint, { ok: true });
      for (const item of dead) {
        proxyscrapePool.recordProxy(item.proxy.endpoint, { ok: false, error: item.error ?? "unreachable" });
      }
      log("info", `proxies: 探测 ${rows.length} 条，活 ${alive.length}，死 ${dead.length}`);
      return sendJson(res, 200, {
        ok: true,
        total: rows.length,
        alive: alive.length,
        dead: dead.length,
        pool: safeStats(proxyscrapePool),
        results: [...alive, ...dead].map((item) => ({
          endpoint: `${item.proxy.scheme ?? "http"}://${item.proxy.host}:${item.proxy.port}`,
          ok: item.ok,
          ms: item.ms,
          error: item.error ?? null,
        })),
      });
    }

    // 代理池 → 注册机：把可用代理导成 --proxy 能吃的列表 / 文件。
    // 注册机每次启动前会来这里取，而不是自己去读某份静态配置。
    if (path === "/api/admin/proxies/pool/pick" && req.method === "GET") {
      const count = Math.min(50, Math.max(1, Number(new URL(req.url, "http://x").searchParams.get("count") ?? 1)));
      const list = pickForRegistrar(process.cwd(), { count, log });
      // 返回值**脱敏**：这是 HTTP 响应，不能把代理密码发给前端。
      return sendJson(res, 200, {
        ok: true,
        count: list.length,
        // 只回 host:port 形态，够面板显示「取到了几条」
        proxies: list.map((url) => url.replace(/\/\/[^@/]*@/, "//***@")),
      });
    }

    // 注册机的代理使用结果回写：读 data/proxy-report.jsonl → pool.recordResult
    if (path === "/api/admin/proxies/pool/ingest" && req.method === "POST") {
      const result = ingestProxyReport(process.cwd(), proxyscrapePool, { log });
      return sendJson(res, 200, { ok: true, ...result, pool: safeStats(proxyscrapePool) });
    }

    if (path === "/api/admin/proxies/pool/export" && req.method === "POST") {
      let body = {};
      try {
        body = await readJson(req);
      } catch {
        body = {};
      }
      const count = Math.min(5000, Math.max(0, Number(body.count ?? 0) || 0));
      const result = exportProxyList(process.cwd(), { count, log });
      log("info", `proxies: 导出 ${result.count} 条到 ${result.path}`);
      return sendJson(res, 200, { ok: true, ...result });
    }

    // 出口 IP 纯净度：给每条代理打 S/A/B/C/D。
    // 注册成功率很大程度上取决于出口 IP —— 机房 IP 直接被目标站判死。
    if (path === "/api/admin/proxies/score" && req.method === "POST") {
      let body = {};
      try {
        body = await readJson(req);
      } catch {
        body = {};
      }
      const concurrency = Math.min(8, Math.max(1, Number(body.concurrency ?? 4) || 4));
      const timeoutMs = Math.min(20000, Math.max(1000, Number(body.timeoutMs ?? 8000) || 8000));
      const targetCountry = String(body.country ?? "").toUpperCase();

      const rows = proxyscrapePool.usable().map((proxy) => ({
        scheme: proxy.scheme ?? "http",
        host: proxy.host,
        port: proxy.port,
        username: proxy.username,
        password: proxy.password,
      }));

      if (body.endpoint) {
        // 单条模式：允许直接传一个代理 URL 来试分
        const single = await scoreIp({ proxyUrl: String(body.endpoint), timeoutMs, targetCountry });
        return sendJson(res, 200, { ok: true, results: [single] });
      }

      const urls = rows.map((row) => {
        const auth = row.username ? `${encodeURIComponent(row.username)}:${encodeURIComponent(row.password ?? "")}@` : "";
        return `${row.scheme}://${auth}${row.host}:${row.port}`;
      });
      const results = await scoreBatch(urls, { concurrency, timeoutMs, targetCountry });
      const summary = results.reduce((acc, row) => {
        const grade = row?.grade ?? "D";
        acc[grade] = (acc[grade] ?? 0) + 1;
        return acc;
      }, {});
      log("info", `proxies: 纯净度打分 ${results.length} 条，分布 ${JSON.stringify(summary)}`);
      return sendJson(res, 200, { ok: true, total: results.length, summary, results });
    }

    if (path === "/api/admin/proxies/shares" && req.method === "GET") {
      return sendJson(res, 200, {
        ok: true,
        publicBase,
        shares: proxyShares.list().map((share) => ({
          ...maskProxyShare(share),
          url: share.revoked ? null : shareUrlFor(share.token),
        })),
      });
    }

    if (path === "/api/admin/proxies/share" && req.method === "POST") {
      let body = {};
      try {
        body = await readJson(req);
      } catch {
        body = {};
      }
      const minted = proxyShares.mint({
        name: String(body.name ?? ""),
        format: String(body.format ?? DEFAULT_PROXY_FORMAT),
        note: String(body.note ?? ""),
      });
      return sendJson(res, minted.reused ? 200 : 201, {
        ok: true,
        reused: minted.reused,
        share: maskProxyShare(minted),
        token: minted.token,
        url: shareUrlFor(minted.token),
        format: minted.format,
      });
    }

    const shareDelete = /^\/api\/admin\/proxies\/shares\/([^/]+)$/.exec(path);
    if (shareDelete && req.method === "DELETE") {
      const target = decodeURIComponent(shareDelete[1]);
      const hard = ["1", "true"].includes(String(params.get("purge") ?? "").toLowerCase());
      // 面板只拿得到打码令牌，所以也允许按 name 撤销
      const share = proxyShares.find(target) ?? proxyShares.list().find((row) => row.name === target) ?? null;
      if (!share) {
        return sendJson(res, 404, errorBody("没有这条订阅。", "invalid_request_error", "not_found"));
      }
      const done = hard ? proxyShares.remove(share.token) : proxyShares.revoke(share.token);
      if (!done) {
        return sendJson(res, 404, errorBody("没有这条订阅。", "invalid_request_error", "not_found"));
      }
      return sendJson(res, 200, {
        ok: true,
        purged: hard,
        name: share.name,
        shares: proxyShares.list().map(maskProxyShare),
      });
    }
    return undefined;
  };
}
