// AWS Quick（quickwork）会话池 + 中继。
//
// 逆向结论（见 docs/QUICKWORK-REVERSE.md）：
//   * quick.aws.com 直接 302 到 /sn/start（ServiceNow SSO），**没有注册入口**
//   * 认证是 instance token + 本地 outpost（默认 http://localhost:8780），
//     outpost 再用 SigV4 打 bedrock-agentcore / quicksight
//
// 所以这条线不产出 Key，也不注册账号：它把"已登录会话"池化，
// 网关以 OpenAI 兼容的形状转给本地 outpost。
import { LinePool, defineLine, maskAccount } from "./openai-lines.mjs";

export const POOL_SCHEMA = "dcg.pool/quickwork@1";
export const OUTPOST_DEFAULT = "http://localhost:8780";
export const LOCAL_ROUTES = [
  "/local/invoke_tool",
  "/local/disabled-skills",
  "/local/code-mode/credentials",
  "/local/code-mode/grants",
  "/local/dev-mode/pty",
];

export const LINE = defineLine({
  id: "quickwork",
  name: "AWS Quick（会话中继）",
  // 会话线：没有注册、没有模型列表，上游是**每个账号自己的本地 outpost**
  kind: "session-pool",
  baseUrl: "https://quick.aws.com",
  apiBase: OUTPOST_DEFAULT,
  keyPrefix: "",
  anonymous: false,
  models: [],
  envPrefix: "QUICKWORK_",
  docs: ["docs/QUICKWORK-REVERSE.md"],
  note: "SSO 专属，无注册入口；复用已登录的 instance token + 本地 outpost",
});

export const at = (dataDir, options) => LinePool.at(LINE, dataDir, options);
export const mask = maskAccount;

/** 池概览：多少会话、多少 outpost 在线、多少 token 过期。 */
export function sessionSummary(pool) {
  const rows = pool.accounts.map((account) => ({
    label: account.name || account.email,
    email: account.email,
    outpost: account.outpost || OUTPOST_DEFAULT,
    healthy: account.healthy !== false,
    lastError: account.lastError ?? null,
  }));
  return {
    total: rows.length,
    healthy: rows.filter((row) => row.healthy).length,
    outposts: [...new Set(rows.map((row) => row.outpost))].length,
    rows,
  };
}

/**
 * 中继一次请求到该会话自己的 outpost。
 *
 * OpenAI 形状的 `/v1/chat/completions` 会映射到 outpost 的 `/local/invoke_tool`
 * （逆向里唯一确认的推理入口）；其它路径按原样透传，方便调试。
 */
export async function forward({ account, req, path, body = null, headers = {}, timeoutMs = 120_000 }) {
  const outpost = String(account.outpost || OUTPOST_DEFAULT).replace(/\/+$/, "");
  const target = path === "/v1/chat/completions" || path === "/v1/completions" ? "/local/invoke_tool" : path;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(`${outpost}${target}`, {
      method: req.method,
      headers: {
        "Content-Type": headers["content-type"] ?? "application/json",
        Accept: headers.accept ?? "application/json",
        Authorization: `Bearer ${account.apiKey}`,
        ...(account.outpost ? { "X-Quick-Outpost": "1" } : {}),
      },
      ...(body && req.method !== "GET" && req.method !== "HEAD" ? { body } : {}),
      signal: controller.signal,
    });
  } finally {
    clearTimeout(timer);
  }
}

/** 探一条会话：outpost 通不通、token 认不认。 */
export async function probeSession(account, { timeoutMs = 8000 } = {}) {
  const outpost = String(account.outpost || OUTPOST_DEFAULT).replace(/\/+$/, "");
  const results = [];
  let reachable = false;
  let authorized = null;
  for (const route of LOCAL_ROUTES) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const response = await fetch(`${outpost}${route}`, {
        headers: { Authorization: `Bearer ${account.apiKey}`, Accept: "application/json" },
        signal: controller.signal,
      });
      reachable = true;
      results.push({ route, status: response.status });
      if (response.status === 401) authorized = false;
      else if (response.status < 500 && authorized === null) authorized = true;
    } catch (error) {
      results.push({ route, error: String(error.message ?? error).slice(0, 80) });
    } finally {
      clearTimeout(timer);
    }
  }
  return {
    outpost,
    reachable,
    authorized,
    ok: reachable && authorized !== false,
    results,
  };
}
