// Quadcode AI 线 —— 特殊的一条：**反代目标是桌面应用的本地口，不是云网关。**
//
// 逆向结论（来源：官方 /for-agents/install.md + connect.md，已核对）：
//   GET  http://127.0.0.1:47823/ping       → {"status":"ok"}
//   GET  http://127.0.0.1:47823/instances  → [{name, host, port, token, ws_url}]
//   MCP  http://127.0.0.1:<port>/sse
//   WS   ws://<host>:<port>/?token=<token>
//   登录：浏览器登录后经 127.0.0.1 一次性回调把 token 交回应用
//
// 所以：
//   * 池里存 **账号 + 会话**（email/password/session），不是云端 sk- key；
//   * 一条号 = 一台跑着应用（且已登录）的机器 → `apiBase` 记该机器的 127.0.0.1:47823；
//   * 模型选择与扣费由应用决定（credits），网关只负责把请求转进本地口。
import { defineLine } from "./openai-lines.mjs";

export const POOL_SCHEMA = "dcg.pool/quadcode@1";

/** 桌面应用本地口（MCP/WS 用；不是模型网关）。 */
export const QUADCODE_APP_BASE = process.env.QUADCODE_APP_BASE || "http://127.0.0.1:47823";

/** 真正的云端 API —— 逆向确认：登录走 POST /engine/v1/login {login,password} → bearer。 */
export const QUADCODE_API_BASE = process.env.QUADCODE_API_BASE || "https://api.neteragen.ai";

export const QUADCODE_LINE = defineLine({
  id: "quadcode",
  name: "Quadcode AI（桌面应用本地口）",
  baseUrl: "https://quadcode.ai",
  apiBase: QUADCODE_API_BASE,
  // 会话 token 不是 sk- 前缀；留空表示不按前缀校验
  keyPrefix: "",
  // 模型由应用按项目配置决定，这里不硬编码
  models: [],
  envPrefix: "QUADCODE_",
  schema: POOL_SCHEMA,
  docs: ["docs/QUADCODE-POOL.md"],
  note: "注册要 Turnstile（keyreg:quadcode）；登录走协议 /engine/v1/login；桌面应用本地口 47823 另用",
});

/** 该地址是否指向本机应用（决定是否允许无 key 访问）。 */
export const isLoopbackApp = (base) =>
  /^http:\/\/(127\.0\.0\.1|localhost|\[::1\]):\d+$/.test(String(base ?? ""));
